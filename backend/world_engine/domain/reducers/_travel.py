"""Travel."""

from __future__ import annotations

from ..async_letters import deliver_letters_for_actor, metadata_with_async_letters
from ..errors import InvalidEvent
from ..shipment_relief_events import ShipmentReliefDistributedEvent
from ..travel_journeys import (
    COMPACT_ROUTINE_JOURNEY_POLICY,
    TRAVEL_RESOLUTION_HANDLER_ID,
    TRAVEL_RESOLUTION_HANDLER_VERSION,
    delay_travel_journey,
    plan_travel_departure,
    plan_travel_resolution,
    travel_resolution_payload_matches,
    travel_resolution_schedule_id,
)
from ..travel_journey_events import TravelJourneyChangedEvent
from ..waypoint_opportunity_events import WaypointOpportunityDecisionRecordedEvent
from ..artifacts import synchronize_carried_artifacts
from ..components import PlaceComponent, ScheduledEventRecord
from ..models import DomainEvent, WorldState
from ._shipments import _apply_shipment_relief
from . import _validated_state

def reduce_travel(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, ShipmentReliefDistributedEvent):
        return _apply_shipment_relief(state, event)
    if isinstance(event, TravelJourneyChangedEvent):
        journey = event.journey
        actor = state.entities.get(event.actor_id)
        if actor is None:
            raise InvalidEvent("A travel journey requires a known character.")
        if event.operation == "depart":
            from ..world_constraints import actor_has_hard_guard

            if actor_has_hard_guard(state, actor.id, "no_departure"):
                raise InvalidEvent("A world constraint prohibits this character from departing.")
        if event.operation == "delay":
            previous = next((row for row in state.travel_journeys if row.journey_id == journey.journey_id), None)
            if (previous is None or previous.actor_id != actor.id or actor.status != "active"
                or actor.location_id is not None or event.stationary_from_tick != state.current_tick
                or event.stationary_until_tick is None):
                raise InvalidEvent("Travel delay does not match the active traveler and current clock.")
            planned = delay_travel_journey(previous, state.current_tick, event.stationary_until_tick)
            if planned != journey:
                raise InvalidEvent("Travel delay must preserve the journey and its remaining route.")
            schedule_id = travel_resolution_schedule_id(journey.journey_id)
            due = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
            return _validated_state(state, {
                "travel_journeys": [journey if row.journey_id == journey.journey_id else row for row in state.travel_journeys],
                "scheduled_events": [
                    row.model_copy(update={"due_tick": due, "revision": row.revision + 1})
                    if row.id == schedule_id else row for row in state.scheduled_events
                ],
            })
        if event.operation == "depart":
            planned = plan_travel_departure(
                state, journey_id=journey.journey_id, actor_id=event.actor_id,
                route_id=journey.route_id, hazard=journey.hazard_tick is not None,
                hazard_timing=event.hazard_timing,
                carried_rumor=journey.carried_rumor,
                carried_rumor_source_id=journey.carried_rumor_source_id,
            )
            records = [*state.travel_journeys, planned]
            location_id = None
            payload = {"journey_id": str(journey.journey_id)}
            if (event.routine_choice is not None and actor.id != state.player_id
                and state.metadata.get(COMPACT_ROUTINE_JOURNEY_POLICY) is True):
                payload["routine_history_only"] = True
            schedule = ScheduledEventRecord(
                id=travel_resolution_schedule_id(journey.journey_id),
                due_tick=journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick,
                phase="resolution", handler_id=TRAVEL_RESOLUTION_HANDLER_ID,
                handler_version=TRAVEL_RESOLUTION_HANDLER_VERSION, priority=-1,
                payload=payload,
            )
            if any(item.id == schedule.id for item in state.scheduled_events):
                raise InvalidEvent("Travel resolution schedule already exists.")
            schedules = [*state.scheduled_events, schedule]
        else:
            planned = plan_travel_resolution(
                state, journey_id=journey.journey_id, actor_id=event.actor_id,
                operation=event.operation,
            )
            records = [
                planned if item.journey_id == journey.journey_id else item
                for item in state.travel_journeys
            ]
            location_id = (
                journey.to_place_id if event.operation == "arrive" else
                journey.from_place_id if actor.status not in {"dead", "retired"} else None
            )
            schedule_id = travel_resolution_schedule_id(journey.journey_id)
            schedule = next((item for item in state.scheduled_events if item.id == schedule_id), None)
            if (
                schedule is None or schedule.status != "queued"
                or schedule.handler_id != TRAVEL_RESOLUTION_HANDLER_ID
                or schedule.handler_version != TRAVEL_RESOLUTION_HANDLER_VERSION
                or schedule.phase != "resolution" or schedule.due_tick != state.current_tick
                or not travel_resolution_payload_matches(schedule.payload, journey.journey_id)
            ):
                raise InvalidEvent("Travel resolution must settle its exact queued occurrence.")
            schedules = [
                item.model_copy(update={
                    "status": "completed", "completed_runs": 1, "revision": item.revision + 1,
                }) if item.id == schedule_id else item
                for item in state.scheduled_events
            ]
        if planned != journey:
            raise InvalidEvent("Stored journey does not match its authoritative transition.")
        entities = {**state.entities, actor.id: actor.model_copy(update={"location_id": location_id})}
        entities = synchronize_carried_artifacts(entities, actor.id, location_id)
        updates: dict[str, object] = {"entities": entities, "travel_journeys": records, "scheduled_events": schedules}
        if event.operation in {"arrive", "interrupt"} and location_id is not None:
            letters = deliver_letters_for_actor(
                state.async_letters, actor_id=actor.id, place_id=location_id,
                tick=state.current_tick, event_id=event.event_id,
            )
            if letters != state.async_letters:
                updates["metadata"] = metadata_with_async_letters(state.metadata, letters)
        updated = _validated_state(state, updates)
        if event.operation in {"arrive", "interrupt"}:
            from ..npc_plan_review import wake_npc_social_response_after_scene_change

            updated = wake_npc_social_response_after_scene_change(updated, actor.id)
        return updated
    if isinstance(event, WaypointOpportunityDecisionRecordedEvent):
        record = event.record
        if record.at_tick != state.current_tick:
            raise InvalidEvent("A waypoint opportunity decision must be recorded at the exact current world tick.")
        if any(row.journey_id == record.journey_id for row in state.waypoint_opportunity_decisions):
            raise InvalidEvent("A journey can have only one waypoint opportunity decision.")
        journey = next((row for row in state.travel_journeys if row.journey_id == record.journey_id), None)
        if (
            journey is None
            or journey.status != "arrived"
            or journey.resolved_tick != record.at_tick
            or journey.actor_id != record.actor_id
            or record.itinerary_started_tick > journey.departed_tick
        ):
            raise InvalidEvent("A waypoint opportunity decision requires its actor's actual arrival at this tick.")
        actor = state.entities.get(record.actor_id)
        if (
            actor is None
            or actor.kind not in {"character", "person"}
            or actor.status != "active"
            or actor.location_id != journey.to_place_id
        ):
            raise InvalidEvent("A waypoint opportunity decision requires its active actor at the arrived destination.")
        destination = state.entities.get(journey.to_place_id)
        if destination is None or destination.kind not in {"place", "location"}:
            raise InvalidEvent("A waypoint opportunity decision requires the journey's registered destination.")
        try:
            place = PlaceComponent.model_validate(destination.components.get("place"))
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("A waypoint opportunity decision requires a valid destination place component.") from exc
        opportunity = next(
            (item for item in place.waypoint_opportunities if item.opportunity_id == record.opportunity_id),
            None,
        )
        if opportunity is None or not opportunity.is_available(
            state.current_tick,
            state.current_tick - record.itinerary_started_tick,
        ):
            raise InvalidEvent("The selected waypoint opportunity is not registered and available at arrival.")
        return _validated_state(state, {
            "waypoint_opportunity_decisions": [*state.waypoint_opportunity_decisions, record],
        })
    raise InvalidEvent(f"Unexpected event {event.type!r} in travel reducer.")
