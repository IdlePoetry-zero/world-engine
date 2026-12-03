from uuid import uuid4, uuid5

import pytest

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.visibility import project_player_state
from world_engine.domain.components import NarrativeArtifactComponent, PlaceComponent, PlaceRoute
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.models import TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.open_actions import (
    ArtifactTransferPrimitive,
    OpenActionResolvedEvent,
    OpenOutcomePrimitives,
    open_action_chance,
    open_action_outcome,
    open_action_roll_digest,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.travel_journey_events import (
    TravelJourneyChangedEvent,
    travel_event_id,
    travel_journey_visibility,
)
from world_engine.domain.travel_journeys import plan_travel_departure, plan_travel_resolution
from world_engine.rules.contracts import OpenActionIntent, RuleContext
from world_engine.rules.engine import RuleEngine


def _world(*, tracked: bool = True, hidden: bool = False, current_tick: int = 100):
    place_a, place_b = uuid4(), uuid4()
    actor_id, friend_id, item_id = uuid4(), uuid4(), uuid4()
    route_id = uuid4()
    route = PlaceRoute(
        route_id=route_id,
        from_place_id=place_a,
        to_place_id=place_b,
        travel_ticks=10,
    )
    artifact = {
        "holder_id": str(actor_id),
        "origin_event_id": str(uuid4()),
        "created_tick": 20,
    }
    if tracked:
        artifact["tracking_version"] = "held_item_location.v1"
    entities = {
        place_a: WorldEntity(
            id=place_a,
            kind="place",
            name="Origin",
            components={"place": PlaceComponent(routes=[route]).model_dump(mode="json")},
        ),
        place_b: WorldEntity(
            id=place_b,
            kind="place",
            name="Destination",
            components={"place": PlaceComponent().model_dump(mode="json")},
        ),
        actor_id: WorldEntity(id=actor_id, kind="character", name="Holder", location_id=place_a),
        friend_id: WorldEntity(id=friend_id, kind="character", name="Friend", location_id=place_a),
        item_id: WorldEntity(
            id=item_id,
            kind="item",
            name="Unique object",
            location_id=place_a,
            components={"hidden": hidden, "narrative_artifact": artifact},
        ),
    }
    state = WorldState(player_id=actor_id, current_tick=current_tick, entities=entities)
    return state, actor_id, friend_id, item_id, place_a, place_b, route_id


def test_typed_artifact_component_preserves_legacy_json_and_is_item_only():
    holder_id, origin_event_id = uuid4(), uuid4()
    legacy = {
        "holder_id": str(holder_id),
        "origin_event_id": str(origin_event_id),
        "created_tick": 12,
    }
    parsed = NarrativeArtifactComponent.model_validate(legacy)
    assert parsed.model_dump(mode="json") == legacy
    item = WorldEntity(id=uuid4(), kind="item", components={"narrative_artifact": legacy})
    assert item.components["narrative_artifact"] == legacy
    with pytest.raises(ValueError, match="not valid for entity kind"):
        WorldEntity(id=uuid4(), kind="character", components={"narrative_artifact": legacy})


def test_only_current_holder_can_transfer_a_carried_artifact():
    state, actor_id, friend_id, item_id, _place_a, _place_b, _route_id = _world(tracked=False)
    transfer = ArtifactTransferPrimitive(artifact_id=item_id, new_holder_id=friend_id)
    intent = OpenActionIntent(
        category="daily_life",
        action_summary="Transfer the object to the actor.",
        difficulty="trivial",
        participant_ids=(),
        on_success=OpenOutcomePrimitives(transfer_artifact=transfer),
        on_partial=OpenOutcomePrimitives(transfer_artifact=transfer),
    )
    context = RuleContext(
        world_id=uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=friend_id,
        ruleset_version="1.0.0",
    )

    result = RuleEngine().evaluate(state, intent, context)
    assert result.outcome.status == "rejected"
    assert result.outcome.code == "open_action_artifact_not_holder"


def test_carried_artifact_is_readable_by_holder_but_hidden_from_others_in_transit():
    state, actor_id, friend_id, item_id, place_a, _place_b, route_id = _world(hidden=True)
    world_id, branch_id, command_id = uuid4(), uuid4(), uuid4()
    journey = plan_travel_departure(
        state,
        journey_id=uuid4(),
        actor_id=actor_id,
        route_id=route_id,
        hazard=False,
    )
    departure = TravelJourneyChangedEvent(
        event_id=travel_event_id(command_id, "1.0.0", "depart", journey.journey_id),
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        actor_id=actor_id,
        ruleset_version="1.0.0",
        operation="depart",
        journey=journey,
        visibility=travel_journey_visibility(actor_id),
    )

    departed = apply_event(state, departure)
    assert departed.entities[actor_id].location_id is None
    assert departed.entities[item_id].location_id is None
    assert str(item_id) in project_player_state(departed.model_dump(mode="json"), str(actor_id))["entities"]
    assert str(item_id) not in project_player_state(departed.model_dump(mode="json"), str(friend_id))["entities"]
    holder_context = build_open_action_context(departed, actor_id)
    assert next(row for row in holder_context["local_items"] if row["id"] == str(item_id))["holder_name"] == "Holder"
    friend_context = build_open_action_context(departed, friend_id)
    assert all(row["id"] != str(item_id) for row in friend_context["local_items"])

    advanced = apply_event(departed, TimeAdvancedEvent(to_tick=journey.arrival_tick))
    arrival_command_id = uuid4()
    arrived_journey = plan_travel_resolution(
        advanced,
        journey_id=journey.journey_id,
        actor_id=actor_id,
        operation="arrive",
    )
    arrival = TravelJourneyChangedEvent(
        event_id=travel_event_id(arrival_command_id, "1.0.0", "arrive", journey.journey_id),
        world_id=world_id,
        branch_id=branch_id,
        command_id=arrival_command_id,
        actor_id=actor_id,
        ruleset_version="1.0.0",
        operation="arrive",
        journey=arrived_journey,
        visibility=travel_journey_visibility(actor_id),
    )
    arrived = apply_event(advanced, arrival)
    assert arrived.entities[actor_id].location_id == arrived_journey.to_place_id
    assert arrived.entities[item_id].location_id == arrived_journey.to_place_id
    replayed = state
    for event in (departure, TimeAdvancedEvent(to_tick=journey.arrival_tick), arrival):
        replayed = apply_event(replayed, event)
    assert state_hash(arrived) == state_hash(replayed)
    assert place_a != arrived_journey.to_place_id


@pytest.mark.parametrize("tracked", [True, False])
def test_immediate_movement_updates_new_items_and_keeps_legacy_replay_shape(tracked: bool):
    state, actor_id, _friend_id, item_id, place_a, place_b, route_id = _world(
        tracked=tracked,
        hidden=False,
        current_tick=110,
    )
    movement = MovementCompletedEvent(
        actor_id=actor_id,
        route_id=route_id,
        from_place_id=place_a,
        to_place_id=place_b,
        started_tick=100,
        arrived_tick=110,
    )
    moved = apply_event(state, movement)
    expected_item_location = place_b if tracked else place_a
    assert moved.entities[item_id].location_id == expected_item_location
    context = build_open_action_context(moved, actor_id)
    assert any(row["id"] == str(item_id) for row in context["local_items"])
    assert state_hash(moved) == state_hash(apply_event(state, movement))


def test_legacy_open_action_event_keeps_unversioned_payload_shape():
    state, actor_id, friend_id, _item_id, place_a, _place_b, _route_id = _world(tracked=False)
    command_id, world_id, branch_id = uuid4(), uuid4(), uuid4()
    chance = open_action_chance(state.entities[actor_id], difficulty="trivial")
    digest = open_action_roll_digest(
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
    )
    roll = int(digest, 16) % 100 + 1
    event = OpenActionResolvedEvent(
        event_id=uuid5(command_id, "1.0.0:open_action.resolved"),
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        ruleset_version="1.0.0",
        actor_id=actor_id,
        location_id=place_a,
        participant_ids=(friend_id,),
        category="daily_life",
        action_summary="Create an item.",
        difficulty="trivial",
        started_tick=100,
        resolved_tick=100,
        logical_duration_seconds=300,
        chance_percent=chance,
        roll=roll,
        roll_digest=digest,
        outcome=open_action_outcome(roll, chance),
        create_artifact={"name": "Object", "description": "A unique object."},
    )
    assert "artifact_tracking_version" not in event.model_dump(mode="json")
