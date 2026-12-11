"""Resources."""

from __future__ import annotations

from decimal import localcontext
from ..errors import InsufficientResources, InvalidEvent
from ..story_nodes import STORY_NODE_HANDLER
from ..npc_attendance import npc_attendance_is_valid
from ..travel_journeys import COMPACT_ROUTINE_JOURNEY_POLICY, TRAVEL_RESOLUTION_HANDLER_ID
from ..gameplay_events import ResourceConsumedEvent, ResourceProducedEvent
from ..models import DomainEvent, ResourceTransferredEvent, TimeAdvancedEvent, WorldState
from ._ledger import _apply_resource_flow_event
from . import _validated_state

def reduce_resources(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, (ResourceConsumedEvent, ResourceProducedEvent)):
        return _apply_resource_flow_event(state, event)

    if isinstance(event, ResourceTransferredEvent):
        if event.from_account_id == event.to_account_id:
            raise InvalidEvent("A resource transfer must use two different accounts.")
        source = state.resources.get(event.from_account_id)
        target = state.resources.get(event.to_account_id)
        if source is None or target is None:
            raise InvalidEvent("Both resource accounts must exist before transfer.")
        if source.resource_id != event.resource_id or target.resource_id != event.resource_id:
            raise InvalidEvent("Both accounts and the transfer must use the same resource.")
        if source.account_type != "holder" or target.account_type != "holder":
            raise InvalidEvent("Direct transfers must move resources between holder accounts.")
        if source.balance < event.quantity:
            raise InsufficientResources(
                f"Account {event.from_account_id} has {source.balance} {event.resource_id}; "
                f"transfer requires {event.quantity}."
            )
        resources = dict(state.resources)
        with localcontext() as context:
            context.prec = 40
            source_balance = source.balance - event.quantity
            target_balance = target.balance + event.quantity
        resources[event.from_account_id] = source.model_copy(update={"balance": source_balance})
        resources[event.to_account_id] = target.model_copy(update={"balance": target_balance})
        return _validated_state(state, {"resources": resources})

    if isinstance(event, TimeAdvancedEvent):
        if event.to_tick <= state.current_tick:
            raise InvalidEvent("World time must advance monotonically.")
        if any(item.handler_id == STORY_NODE_HANDLER and item.status == "queued" and item.due_tick < event.to_tick
               for item in state.scheduled_events):
            raise InvalidEvent("World time cannot skip a queued story milestone.")
        updates = {"current_tick": event.to_tick}
        if state.metadata.get(COMPACT_ROUTINE_JOURNEY_POLICY) is True:
            cutoff = event.to_tick - state.calendar.day_seconds
            dependencies = {dependency for row in state.scheduled_events for dependency in row.dependencies}
            waypoint_journeys = {str(row.journey_id) for row in state.waypoint_opportunity_decisions}
            expired = {
                row.id: row.payload["journey_id"] for row in state.scheduled_events
                if row.handler_id == TRAVEL_RESOLUTION_HANDLER_ID and row.status == "completed"
                and row.due_tick < cutoff and row.payload.get("routine_history_only") is True
                and row.id not in dependencies and row.payload["journey_id"] not in waypoint_journeys
            }
            if expired:
                archived = set(expired.values())
                updates["scheduled_events"] = [row for row in state.scheduled_events if row.id not in expired]
                updates["travel_journeys"] = [row for row in state.travel_journeys if str(row.journey_id) not in archived]
        if event.work_job_id is not None or any(row.work_job_id is not None for row in state.npc_attendance):
            continuing = [row for row in state.npc_attendance
                          if row.work_job_id is not None and row.work_job_id == event.work_job_id]
            if event.work_job_id is not None and (
                len(continuing) != 1 or not npc_attendance_is_valid(state, continuing[0])
                or event.to_tick > continuing[0].ends_at_tick
            ):
                raise InvalidEvent("A work clock segment requires live attendance and its exact shift window.")
            # An unrelated clock advance cannot count toward a paused shift.
            updates["npc_attendance"] = [
                row if row.work_job_id is None else row.model_copy(update={"worked_through_tick": event.to_tick})
                for row in state.npc_attendance if row.work_job_id is None or row.work_job_id == event.work_job_id
            ]
        return state.model_copy(update=updates)
    raise InvalidEvent(f"Unexpected event {event.type!r} in resources reducer.")
