from uuid import uuid4

import pytest

from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.domain.components import PlaceComponent, PlaceRoute
from world_engine.domain.macro_evolution import MacroStateComponent, RumorNote
from world_engine.domain.models import AccessScope, NewWorld, JobStatus, WorldEntity, WorldState
from world_engine.domain.reducers import state_hash
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.domain.gameplay_events import LivingNpcActionRejectedEvent
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.simulation.contracts import DecisionResponse, SimulationResolution, LongActionPlan, WorldAdvancePlan
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


DAY = 86_400


def _travel_world():
    origin_id, destination_id, player_id, npc_id, route_id, rumor_id = (uuid4() for _ in range(6))
    rumor_text = "有人说旧码头的灯塔仍保留着第一版航图。"
    state = WorldState(
        player_id=player_id,
        metadata={"pack_id": "modern_city", "title": "Living NPC leased travel"},
        entities={
            origin_id: WorldEntity(
                id=origin_id, kind="place", name="Harbor",
                components={"place": {"place_type": "site"}},
            ),
            destination_id: WorldEntity(
                id=destination_id, kind="place", name="Old Harbor",
                components={"place": {"place_type": "site"}},
            ),
            player_id: WorldEntity(id=player_id, kind="character", name="Player", location_id=origin_id),
            npc_id: WorldEntity(
                id=npc_id, kind="character", name="Sora", location_id=origin_id,
                components={"capabilities": {"grants": ["world.travel"], "restrictions": []}},
            ),
        },
    )
    state = attach_living_world_v2(state, spotlight_limit=1, npc_beat_days=1, macro_beat_days=30)
    entities = dict(state.entities)
    origin = entities[origin_id]
    components = dict(origin.components)
    place = PlaceComponent.model_validate(components["place"])
    components["place"] = place.model_copy(update={"routes": [PlaceRoute(
        route_id=route_id, from_place_id=origin_id, to_place_id=destination_id,
        travel_ticks=3600, risk="0",
    )]}).model_dump(mode="json")
    macro = MacroStateComponent.model_validate(components["macro_state"])
    rumor = RumorNote(rumor_id=rumor_id, text=rumor_text, updated_tick=0)
    components["macro_state"] = macro.model_copy(update={
        "local_rumors": (rumor,), "public_rumor_ids": (rumor_id,),
    }).model_dump(mode="json")
    entities[origin_id] = origin.model_copy(update={"components": components})
    return state.model_copy(update={"entities": entities}), origin_id, destination_id, npc_id, rumor_id, rumor_text


@pytest.mark.parametrize("target, long_action", [(DAY, False), (DAY + 3600, False), (DAY, True)])
def test_living_npc_travel_commits_departure_and_arrival_under_world_advance_lease(target, long_action):
    database = Database("sqlite:///:memory:")
    database.create_schema()
    try:
        repository = WorldRepository(database)
        jobs = SimulationJobs(repository)
        scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        state, origin_id, destination_id, npc_id, rumor_id, rumor_text = _travel_world()
        created = repository.create_world(scope, NewWorld(title="Living NPC travel", state=state))

        plan = (LongActionPlan(actor_id=state.player_id, activity="wait", started_tick=0, target_tick=target)
                if long_action else WorldAdvancePlan(started_tick=0, target_tick=target))
        job = jobs.enqueue(
            scope, created.world.world_id, created.branch.branch_id, plan,
            idempotency_key="living-npc-travel", speed="balanced", depth="standard",
        )
        lease = repository.claim_job("living-npc-travel-worker", job_type=job.job_type)
        assert lease is not None

        decision_request = None
        for _ in range(8):
            resolution = jobs.advance(scope, lease)
            assert isinstance(resolution, SimulationResolution)
            if resolution.decision_requests:
                (decision_request,) = resolution.decision_requests
                break
        assert decision_request is not None
        checkpoint = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert checkpoint.state.current_tick == DAY
        response = DecisionResponse(
            request_id=decision_request.request_id,
            state_version=checkpoint.branch.state_version,
            at_tick=checkpoint.state.current_tick,
            source="model",
            option_id="living_npc",
            living_npc_decision="travel",
            living_npc_travel_destination_id=destination_id,
            living_npc_carried_rumor=rumor_text,
            living_npc_carried_rumor_source_id=rumor_id,
            living_npc_state_hash=state_hash(checkpoint.state),
        )

        departure = jobs.advance(scope, lease, model_decision=response)
        assert isinstance(departure, SimulationResolution)
        journey_event = next(
            event for event in departure.events
            if isinstance(event, TravelJourneyChangedEvent) and event.operation == "depart"
        )
        assert journey_event.actor_id == npc_id
        assert journey_event.journey.from_place_id == origin_id
        assert journey_event.journey.to_place_id == destination_id
        assert journey_event.journey.carried_rumor_source_id == rumor_id
        assert repository.read_world(scope, created.world.world_id, created.branch.branch_id).state.current_tick == DAY

        if target == DAY:
            # Departures due exactly at the endpoint can settle without spending future travel time.
            checkpoint = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
            assert checkpoint.state.entities[npc_id].location_id is None
            assert checkpoint.state.travel_journeys[-1].to_place_id == destination_id
            assert repository.replay(scope, created.world.world_id, created.branch.branch_id).state_hash == checkpoint.state_hash
            return

        arrival_event = None
        for _ in range(8):
            resolution = jobs.advance(scope, lease)
            if isinstance(resolution, JobStatus):
                break
            assert isinstance(resolution, SimulationResolution)
            arrival_event = next((
                event for event in resolution.events
                if isinstance(event, TravelJourneyChangedEvent) and event.operation == "arrive"
            ), arrival_event)
            if arrival_event is not None:
                break
        assert arrival_event is not None
        arrived = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        journey = next(row for row in arrived.state.travel_journeys if row.journey_id == arrival_event.journey.journey_id)
        assert journey.status == "arrived"
        assert arrived.state.entities[npc_id].location_id == destination_id
        assert repository.replay(scope, created.world.world_id, created.branch.branch_id).state_hash == arrived.state_hash
    finally:
        database.dispose()


def test_living_npc_rule_rejection_receipt_is_recomputed_before_storage_commit():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    try:
        repository = WorldRepository(database)
        jobs = SimulationJobs(repository)
        scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        place_id, player_id, npc_id, companion_id = (uuid4() for _ in range(4))
        state = WorldState(
            player_id=player_id,
            metadata={"pack_id": "modern_city", "title": "Living NPC rejection"},
            entities={
                place_id: WorldEntity(
                    id=place_id, kind="place", name="Tea House",
                    components={"place": {"place_type": "site", "routes": []}},
                ),
                player_id: WorldEntity(id=player_id, kind="character", name="Player", location_id=place_id),
                npc_id: WorldEntity(id=npc_id, kind="character", name="Sora", location_id=place_id),
                companion_id: WorldEntity(id=companion_id, kind="character", name="Mina", location_id=place_id),
            },
        )
        state = attach_living_world_v2(state, spotlight_limit=1, npc_beat_days=1, macro_beat_days=30)
        created = repository.create_world(scope, NewWorld(title="Living NPC rejection", state=state))
        job = jobs.enqueue_world_advance(
            scope, created.world.world_id, created.branch.branch_id,
            WorldAdvancePlan(started_tick=0, target_tick=DAY),
            idempotency_key="living-npc-rejected-action", speed="balanced", depth="standard",
        )
        lease = repository.claim_job("living-npc-rejection-worker", job_type="simulation.world_advance")
        assert lease is not None

        decision_request = None
        for _ in range(8):
            resolution = jobs.advance(scope, lease)
            assert isinstance(resolution, SimulationResolution)
            if resolution.decision_requests:
                (decision_request,) = resolution.decision_requests
                break
        assert decision_request is not None and decision_request.kind == LIVING_NPC_BEAT_HANDLER
        checkpoint = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        participant_id = companion_id if decision_request.actor_id == npc_id else npc_id
        response = DecisionResponse(
            request_id=decision_request.request_id,
            state_version=checkpoint.branch.state_version,
            at_tick=checkpoint.state.current_tick,
            source="model",
            option_id="living_npc",
            living_npc_decision="execute",
            living_npc_state_hash=state_hash(checkpoint.state),
            living_npc_intent={
                "kind": "open_action",
                "category": "social_gathering",
                "action_summary": "Read together at the tea house",
                "duration_seconds": 3600,
                "difficulty": "trivial",
                "participant_ids": [str(participant_id)],
                "on_success": {
                    "relation_labels": [{
                        "target_id": str(uuid4()), "new_label": "friend", "reason": "shared reading",
                    }],
                },
            },
        )

        resolution = jobs.advance(scope, lease, model_decision=response)
        assert isinstance(resolution, SimulationResolution)
        assert resolution.outcome in {"completed", "advanced"}
        (receipt,) = [event for event in resolution.events if isinstance(event, LivingNpcActionRejectedEvent)]
        assert receipt.rule_code == "open_action_relation_nonparticipant"

        committed = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert committed.state.current_tick == checkpoint.state.current_tick
        assert repository.replay(scope, created.world.world_id, created.branch.branch_id).state_hash == committed.state_hash
        persisted = [
            event for event in repository.list_events(scope, created.world.world_id, created.branch.branch_id).events
            if event.type == "core.living_npc_action_rejected.v1"
        ]
        assert len(persisted) == 1
        assert persisted[0].payload["rule_code"] == "open_action_relation_nonparticipant"
    finally:
        database.dispose()


def test_living_npc_travel_rule_rejection_receipt_is_recomputed_before_storage_commit():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    try:
        repository = WorldRepository(database)
        jobs = SimulationJobs(repository)
        scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        state, _origin_id, destination_id, npc_id, _rumor_id, _rumor_text = _travel_world()
        entities = dict(state.entities)
        npc = entities[npc_id]
        components = dict(npc.components)
        components["capabilities"] = {"grants": [], "restrictions": []}
        entities[npc_id] = npc.model_copy(update={"components": components})
        state = state.model_copy(update={"entities": entities})
        created = repository.create_world(scope, NewWorld(title="Living NPC travel rejection", state=state))
        job = jobs.enqueue_world_advance(
            scope, created.world.world_id, created.branch.branch_id,
            WorldAdvancePlan(started_tick=0, target_tick=DAY),
            idempotency_key="living-npc-rejected-travel", speed="balanced", depth="standard",
        )
        lease = repository.claim_job("living-npc-travel-rejection-worker", job_type="simulation.world_advance")
        assert lease is not None

        decision_request = None
        for _ in range(8):
            resolution = jobs.advance(scope, lease)
            assert isinstance(resolution, SimulationResolution)
            if resolution.decision_requests:
                (decision_request,) = resolution.decision_requests
                break
        assert decision_request is not None
        checkpoint = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        response = DecisionResponse(
            request_id=decision_request.request_id,
            state_version=checkpoint.branch.state_version,
            at_tick=checkpoint.state.current_tick,
            source="model",
            option_id="living_npc",
            living_npc_decision="travel",
            living_npc_travel_destination_id=destination_id,
            living_npc_state_hash=state_hash(checkpoint.state),
        )

        resolution = jobs.advance(scope, lease, model_decision=response)
        assert isinstance(resolution, SimulationResolution)
        (receipt,) = [event for event in resolution.events if isinstance(event, LivingNpcActionRejectedEvent)]
        assert receipt.rule_code == "travel_capability_required"
        assert not any(isinstance(event, TravelJourneyChangedEvent) for event in resolution.events)
        committed = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert committed.state.current_tick == checkpoint.state.current_tick
        assert repository.replay(scope, created.world.world_id, created.branch.branch_id).state_hash == committed.state_hash
    finally:
        database.dispose()
