from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.domain.components import NpcInnerStateComponent, PlaceRoute
from world_engine.domain.macro_evolution import (
    MACRO_EVOLUTION_BEAT_HANDLER,
    MacroStateComponent,
    MacroEvolutionRecordedEvent,
    RumorNote,
    project_public_macro_state,
)
from world_engine.domain.models import TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.npc_simulation_tier_events import NpcSimulationTierPromotedEvent
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, OpenActionResolvedEvent
from world_engine.domain.gameplay_events import (
    LivingNpcActionRejectedEvent,
    ScheduledEventCompletedEvent,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.world_constraints import LIVING_WORLD_TIER_PROMOTION_METADATA_KEY
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.domain.travel_journeys import travel_resolution_schedule_id
from world_engine.simulation.contracts import DecisionResponse, SimulationContext, WorldAdvancePlan
from world_engine.simulation.engine import SimulationEngine


def _world():
    place_id, player_id, npc_id, companion_id = (uuid4() for _ in range(4))
    state = WorldState.model_validate(
        {
            "player_id": str(player_id),
            "metadata": {
                "pack_id": "modern_city",
                "title": "Living World Beat Test",
                "living_world_profile": {
                    "profile_id": "tests.living-world-beats",
                    "version": "1.0.0",
                    "life_pursuits": ["照料茶馆来客，再继续自己的阅读"],
                    "regional_questions": ["茶馆周边的居民有哪些日常往来？"],
                    "growth_tracks": ["待客与阅读"],
                    "macro_clock": {
                        "title": "街区茶馆与公共服务",
                        "category": "infrastructure",
                        "consequence": "街区公共服务的变化须有真实行动和资源依据。",
                    },
                },
            },
            "entities": {
                str(place_id): {
                    "id": str(place_id),
                    "kind": "place",
                    "name": "老街茶馆",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(player_id): {
                    "id": str(player_id),
                    "kind": "character",
                    "name": "玩家",
                    "location_id": str(place_id),
                },
                str(npc_id): {
                    "id": str(npc_id),
                    "kind": "character",
                    "name": "林默",
                    "location_id": str(place_id),
                    "components": {"needs": {"social": {"value": 40}}},
                },
                str(companion_id): {
                    "id": str(companion_id),
                    "kind": "character",
                    "name": "苏青",
                    "location_id": str(place_id),
                },
            },
        }
    )
    return attach_living_world_v2(state, spotlight_limit=2, npc_beat_days=1, macro_beat_days=1), place_id, npc_id, companion_id


def test_attach_living_world_v2_wires_inner_state_clocks_and_schedules():
    world, place_id, npc_id, _ = _world()
    assert "inner_state" in world.entities[npc_id].components
    assert world.entities[npc_id].components["inner_state"]["life_pursuit"]
    assert "macro_state" in world.entities[place_id].components
    assert len(world.entities[place_id].components["macro_state"]["clocks"]) == 1
    public_macro = project_public_macro_state(world.entities[place_id].components["macro_state"])
    assert public_macro is not None and public_macro["clocks"][0]["title"]
    assert "consequence_summary" not in str(public_macro)
    handlers = {s.handler_id for s in world.scheduled_events}
    assert LIVING_NPC_BEAT_HANDLER in handlers
    assert MACRO_EVOLUTION_BEAT_HANDLER in handlers


def test_simulation_engine_settles_living_npc_and_macro_beats_deterministically():
    world, place_id, npc_id, companion_id = _world()
    npc_schedule = next(
        s for s in world.scheduled_events
        if s.handler_id == LIVING_NPC_BEAT_HANDLER and s.payload["actor_id"] == str(npc_id)
    )
    due_world = world.model_copy(update={"current_tick": npc_schedule.due_tick})
    engine = SimulationEngine()
    ctx = SimulationContext(
        world_id=UUID(int=1),
        branch_id=UUID(int=2),
        command_id=UUID(int=3),
        ruleset_version="1.0.0",
        state_version=1,
        world_seed="living-seed",
    )
    req = engine._scheduled_decision_request(due_world, ctx, npc_schedule)
    assert req.kind == LIVING_NPC_BEAT_HANDLER

    gate1 = engine._living_npc_beat_gate(due_world, ctx, req, None)
    assert gate1.outcome == "decision_required"

    resp = DecisionResponse(
        request_id=req.request_id,
        state_version=1,
        at_tick=due_world.current_tick,
        source="model",
        option_id="living_npc",
        living_npc_decision="execute",
        living_npc_state_hash=state_hash(due_world),
        living_npc_intent={
            "kind": "open_action",
            "category": "social_gathering",
            "action_summary": "在茶馆和苏青一起读书喝茶",
            "duration_seconds": 3600,
            "difficulty": "trivial",
            "participant_ids": [str(companion_id)],
            "on_success": {
                "need_shifts": [{"need_key": "social", "delta": 25}],
                "relation_labels": [{"target_id": str(companion_id), "new_label": "friend", "reason": "书友相投"}],
                "resulting_mood": "愉悦",
                "resulting_whim": "下次带一本新游记分享",
            },
        },
    )
    ctx_with_resp = ctx.model_copy(update={"decision_responses": (resp,)})
    gate2 = engine._living_npc_beat_gate(due_world, ctx_with_resp, req, None)
    assert gate2.outcome == "completed"
    assert any(isinstance(e, OpenActionResolvedEvent) for e in gate2.events)

    after = due_world
    for event in gate2.events:
        after = apply_event(after, event)
    updated_schedule = next(s for s in after.scheduled_events if s.id == npc_schedule.id)
    assert updated_schedule.due_tick > npc_schedule.due_tick

    # Verify macro evolution beat advances cleanly too.
    macro_schedule = next(s for s in after.scheduled_events if s.handler_id == MACRO_EVOLUTION_BEAT_HANDLER)
    macro_due = after.model_copy(update={"current_tick": macro_schedule.due_tick})
    m_ctx = ctx.model_copy(update={"command_id": UUID(int=4), "state_version": 2})
    m_req = engine._scheduled_decision_request(macro_due, m_ctx, macro_schedule)
    clock_id = macro_due.entities[place_id].components["macro_state"]["clocks"][0]["clock_id"]
    m_event = MacroEvolutionRecordedEvent(
        region_id=place_id,
        recorded_tick=macro_due.current_tick,
        prosperity_delta=2,
        clock_tick_id=UUID(clock_id),
        clock_tick_delta=-1,
        reason="居民定期维护公共设施，隐患回退。",
    )
    m_resp = DecisionResponse(
        request_id=m_req.request_id,
        state_version=2,
        at_tick=macro_due.current_tick,
        source="model",
        option_id="macro_evolution",
        macro_evolution_decision="record",
        macro_evolution_event=m_event,
        macro_evolution_state_hash=state_hash(macro_due),
    )
    m_gate = engine._macro_evolution_beat_gate(
        macro_due, m_ctx.model_copy(update={"decision_responses": (m_resp,)}), m_req, None,
    )
    assert m_gate.outcome == "completed"
    assert any(isinstance(e, MacroEvolutionRecordedEvent) for e in m_gate.events)


def test_living_npc_rule_rejection_is_audited_and_consumes_only_its_beat():
    world, _place_id, npc_id, companion_id = _world()
    schedule = next(
        row for row in world.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.payload["actor_id"] == str(npc_id)
    )
    due = world.model_copy(update={"current_tick": schedule.due_tick})
    engine = SimulationEngine()
    context = SimulationContext(
        world_id=UUID(int=51), branch_id=UUID(int=52), command_id=UUID(int=53),
        ruleset_version="1.0.0", state_version=7, world_seed="living-rejection-seed",
    )
    request = engine._scheduled_decision_request(due, context, schedule)
    response = DecisionResponse(
        request_id=request.request_id,
        state_version=context.state_version,
        at_tick=due.current_tick,
        source="model",
        option_id="living_npc",
        living_npc_decision="execute",
        living_npc_state_hash=state_hash(due),
        living_npc_intent={
            "kind": "open_action",
            "category": "social_gathering",
            "action_summary": "在茶馆和苏青一起读书喝茶",
            "duration_seconds": 3600,
            "difficulty": "trivial",
            "participant_ids": [str(companion_id)],
            "on_success": {
                "relation_labels": [{"target_id": str(uuid4()), "new_label": "friend", "reason": "书友相投"}],
            },
        },
    )
    resolution = engine._living_npc_beat_gate(
        due, context.model_copy(update={"decision_responses": (response,)}), request, None,
    )

    assert resolution.outcome == "completed"
    receipt, completion = resolution.events
    assert isinstance(receipt, LivingNpcActionRejectedEvent)
    assert isinstance(completion, ScheduledEventCompletedEvent)
    assert receipt.rule_code == "open_action_relation_nonparticipant"
    assert receipt.decision == "execute"
    assert receipt.request_id == request.request_id
    assert receipt.decision_state_hash == state_hash(due)

    after = due
    for event in resolution.events:
        after = apply_event(after, event)
    schedule_only = apply_event(due, completion)
    assert state_hash(after) == state_hash(schedule_only)
    advanced_schedule = next(row for row in after.scheduled_events if row.id == schedule.id)
    assert advanced_schedule.completed_runs == schedule.completed_runs + 1
    assert advanced_schedule.due_tick > schedule.due_tick


def test_living_npc_beat_promotes_eligible_npc_only_in_opted_in_worlds():
    world, place_id, npc_id, _companion_id = _world()
    passerby_id = uuid4()
    entities = dict(world.entities)
    entities[passerby_id] = WorldEntity(
        id=passerby_id,
        kind="character",
        name="老陈",
        location_id=place_id,
        components={"inner_state": NpcInnerStateComponent(
            public_reputation=["热心修船匠"],
        ).model_dump(mode="json")},
    )
    opted_in = world.model_copy(update={"entities": entities})
    schedule = next(
        row for row in opted_in.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.payload["actor_id"] == str(npc_id)
    )
    due = opted_in.model_copy(update={"current_tick": schedule.due_tick})
    context = SimulationContext(
        world_id=UUID(int=41),
        branch_id=UUID(int=42),
        command_id=UUID(int=43),
        ruleset_version="1.0.0",
        state_version=1,
        world_seed="tier-promotion-seed",
    )
    engine = SimulationEngine()
    request = engine._scheduled_decision_request(due, context, schedule)
    response = DecisionResponse(
        request_id=request.request_id,
        state_version=1,
        at_tick=due.current_tick,
        source="model",
        option_id="living_npc",
        living_npc_decision="defer",
        living_npc_state_hash=state_hash(due),
    )
    promoted_gate = engine._living_npc_beat_gate(
        due,
        context.model_copy(update={"decision_responses": (response,)}),
        request,
        None,
    )
    promotion_events = [event for event in promoted_gate.events if isinstance(event, NpcSimulationTierPromotedEvent)]
    assert len(promotion_events) == 1
    after = due
    for event in promoted_gate.events:
        after = apply_event(after, event)
    assert after.entities[passerby_id].components["inner_state"]["simulation_tier"] == "supporting"
    support_schedule = next(
        row for row in after.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.payload["actor_id"] == str(passerby_id)
    )
    assert support_schedule.payload["check_every_days"] == 10

    # An archived v2 world without the new marker keeps its prior tier state and schedules.
    legacy_metadata = dict(opted_in.metadata)
    legacy_metadata.pop(LIVING_WORLD_TIER_PROMOTION_METADATA_KEY)
    legacy = opted_in.model_copy(update={"metadata": legacy_metadata})
    legacy_due = legacy.model_copy(update={"current_tick": schedule.due_tick})
    legacy_context = context.model_copy(update={"command_id": UUID(int=44)})
    legacy_request = engine._scheduled_decision_request(legacy_due, legacy_context, schedule)
    legacy_response = response.model_copy(update={
        "request_id": legacy_request.request_id,
        "living_npc_state_hash": state_hash(legacy_due),
    })
    legacy_gate = engine._living_npc_beat_gate(
        legacy_due,
        legacy_context.model_copy(update={"decision_responses": (legacy_response,)}),
        legacy_request,
        None,
    )
    assert not any(isinstance(event, NpcSimulationTierPromotedEvent) for event in legacy_gate.events)
    legacy_after = legacy_due
    for event in legacy_gate.events:
        legacy_after = apply_event(legacy_after, event)
    assert legacy_after.entities[passerby_id].components["inner_state"].get(
        "simulation_tier", "background",
    ) == "background"


def _living_npc_travel(risk: str, *, route_available: bool = True, travel_permission: bool = True):
    world, origin_id, actor_id, _ = _world()
    beat = next(
        row for row in world.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.payload["actor_id"] == str(actor_id)
    )
    destination_id, route_id, source_id = uuid4(), uuid4(), uuid4()
    rumor_text = "听说北码头昨晚停了一艘挂蓝灯的怪船。"
    raw = world.model_dump(mode="json")
    raw["current_tick"] = beat.due_tick
    origin = raw["entities"][str(origin_id)]
    origin["components"]["place"]["routes"] = (
        [PlaceRoute(
            route_id=route_id,
            from_place_id=origin_id,
            to_place_id=destination_id,
            travel_ticks=600,
            risk=risk,
        ).model_dump(mode="json")]
        if route_available else []
    )
    macro = MacroStateComponent.model_validate(origin["components"]["macro_state"])
    rumor = RumorNote(
        rumor_id=source_id,
        text=rumor_text,
        source_event_id=uuid4(),
        updated_tick=beat.due_tick,
    )
    macro_payload = macro.model_dump(mode="json") | {
        "local_rumors": [rumor.model_dump(mode="json")],
        "public_rumor_ids": [str(source_id)],
    }
    origin["components"]["macro_state"] = macro_payload
    raw["entities"][str(destination_id)] = {
        "id": str(destination_id),
        "kind": "place",
        "name": "北码头",
        "components": {"place": {"place_type": "site", "routes": []}},
    }
    raw["entities"][str(actor_id)]["components"]["capabilities"] = {
        "grants": ["world.travel"] if travel_permission else [],
        "restrictions": [],
    }
    state = WorldState.model_validate(raw)
    engine = SimulationEngine()
    context = SimulationContext(
        world_id=UUID(int=101),
        branch_id=UUID(int=102),
        command_id=UUID(int=103),
        ruleset_version="1.0.0",
        state_version=1,
        world_seed="living-npc-travel-seed",
    )
    request = engine._scheduled_decision_request(state, context, beat)
    response = DecisionResponse(
        request_id=request.request_id,
        state_version=context.state_version,
        at_tick=state.current_tick,
        source="model",
        option_id="living_npc",
        living_npc_decision="travel",
        living_npc_travel_destination_id=destination_id,
        living_npc_carried_rumor=rumor_text,
        living_npc_carried_rumor_source_id=source_id,
        living_npc_state_hash=state_hash(state),
    )
    departure = engine._living_npc_beat_gate(
        state, context.model_copy(update={"decision_responses": (response,)}), request, None,
    )
    return engine, state, context, departure, origin_id, actor_id, destination_id, source_id, rumor_text


@pytest.mark.parametrize(
    ("route_available", "travel_permission", "expected_code"),
    [
        (False, True, "travel_route_unavailable"),
        (True, False, "travel_capability_required"),
    ],
)
def test_living_npc_rejected_travel_consumes_beat_without_departure(
    route_available, travel_permission, expected_code,
):
    _engine, initial, _context, resolution, _origin, _actor, _destination, _source, _text = _living_npc_travel(
        "0", route_available=route_available, travel_permission=travel_permission,
    )

    assert resolution.outcome == "completed"
    receipt, completion = resolution.events
    assert isinstance(receipt, LivingNpcActionRejectedEvent)
    assert isinstance(completion, ScheduledEventCompletedEvent)
    assert receipt.decision == "travel"
    assert receipt.rule_code == expected_code
    assert not any(isinstance(event, TravelJourneyChangedEvent) for event in resolution.events)

    after = initial
    for event in resolution.events:
        after = apply_event(after, event)
    schedule_only = apply_event(initial, completion)
    assert state_hash(after) == state_hash(schedule_only)


def test_living_npc_travel_is_durable_and_publishes_only_at_replayable_arrival():
    engine, initial, context, departure, origin_id, actor_id, destination_id, source_id, text = _living_npc_travel("0")
    assert departure.outcome == "completed"
    assert not any(isinstance(event, TimeAdvancedEvent) for event in departure.events)
    assert not any(isinstance(event, MacroEvolutionRecordedEvent) for event in departure.events)
    assert any(isinstance(event, TravelJourneyChangedEvent) and event.operation == "depart" for event in departure.events)

    departed = initial
    for event in departure.events:
        departed = apply_event(departed, event)
    journey, = departed.travel_journeys
    assert journey.status == "in_transit"
    assert journey.carried_rumor == text
    assert journey.carried_rumor_source_id == source_id
    assert departed.entities[actor_id].location_id is None
    assert departed.current_tick == journey.departed_tick

    scheduled = next(row for row in departed.scheduled_events if row.id == travel_resolution_schedule_id(journey.journey_id))
    at_arrival = apply_event(departed, TimeAdvancedEvent(to_tick=journey.arrival_tick))
    arrival_context = context.model_copy(update={"command_id": UUID(int=104), "state_version": 2})
    arrival = engine._resolve_scheduled_travel(
        at_arrival, scheduled, arrival_context, WorldAdvancePlan(target_tick=journey.arrival_tick),
    )
    assert arrival.next_tick == journey.arrival_tick
    assert any(isinstance(event, TravelJourneyChangedEvent) and event.operation == "arrive" for event in arrival.events)
    rumor_event, = [event for event in arrival.events if isinstance(event, MacroEvolutionRecordedEvent)]
    assert rumor_event.add_rumor is not None
    assert rumor_event.add_rumor.source_refs == (source_id,)
    assert rumor_event.add_rumor.text == text
    assert rumor_event.add_rumor.subject_ids == ()

    after_arrival = at_arrival
    for event in arrival.events:
        after_arrival = apply_event(after_arrival, event)
    assert after_arrival.current_tick == journey.arrival_tick
    assert after_arrival.entities[actor_id].location_id == destination_id
    public_macro = project_public_macro_state(after_arrival.entities[destination_id].components["macro_state"])
    assert public_macro is not None
    assert [row["text"] for row in public_macro["local_rumors"]] == [text]

    replayed = initial
    for event in departure.events:
        replayed = apply_event(replayed, event)
    replayed = apply_event(replayed, TimeAdvancedEvent(event_id=UUID(int=105), to_tick=journey.arrival_tick))
    for event in arrival.events:
        replayed = apply_event(replayed, event)
    assert state_hash(replayed) == state_hash(after_arrival)


def test_living_npc_route_hazard_interrupts_before_rumor_propagation():
    engine, initial, context, departure, origin_id, actor_id, destination_id, source_id, text = _living_npc_travel("1")
    departed = initial
    for event in departure.events:
        departed = apply_event(departed, event)
    journey, = departed.travel_journeys
    assert journey.hazard_tick is not None
    assert journey.hazard_tick < journey.arrival_tick

    scheduled = next(row for row in departed.scheduled_events if row.id == travel_resolution_schedule_id(journey.journey_id))
    at_hazard = apply_event(departed, TimeAdvancedEvent(to_tick=journey.hazard_tick))
    hazard_context = context.model_copy(update={"command_id": UUID(int=106), "state_version": 2})
    interruption = engine._resolve_scheduled_travel(
        at_hazard, scheduled, hazard_context, WorldAdvancePlan(target_tick=journey.arrival_tick),
    )
    assert not any(isinstance(event, MacroEvolutionRecordedEvent) for event in interruption.events)
    after_hazard = at_hazard
    for event in interruption.events:
        after_hazard = apply_event(after_hazard, event)
    assert after_hazard.travel_journeys[0].status == "interrupted"
    assert after_hazard.entities[actor_id].location_id == origin_id
    destination_macro = after_hazard.entities[destination_id].components.get("macro_state")
    assert project_public_macro_state(destination_macro) is None
    origin_public = project_public_macro_state(after_hazard.entities[origin_id].components["macro_state"])
    assert origin_public is not None and origin_public["local_rumors"][0]["text"] == text


def test_invalid_living_model_output_can_defer_but_policy_cannot_act():
    from uuid import uuid4
    import pytest
    from pydantic import ValidationError
    from world_engine.simulation.contracts import DecisionResponse

    receipt = dict(request_id=uuid4(), state_version=1, at_tick=1, option_id="living_npc",
                   source="policy", living_npc_decision="defer", living_npc_state_hash="1" * 64)
    assert DecisionResponse.model_validate(receipt).living_npc_decision == "defer"
    with pytest.raises(ValidationError):
        DecisionResponse.model_validate({**receipt, "living_npc_decision": "execute"})
