"""Plans."""

from __future__ import annotations

from typing import cast
from ..errors import InvalidEvent
from ..npc_plan_events import NpcPlanCreatedEvent, NpcPlanRevisedEvent
from ..npc_plans import apply_npc_plan_created, apply_npc_plan_revised
from ..npc_plan_review_events import (
    NpcPlanReviewResolvedEvent,
    NpcPlanReviewScheduledEvent,
    apply_npc_plan_review_resolved,
    apply_npc_plan_review_scheduled,
)
from ..family_events import KinshipLinkEndedEvent, KinshipLinkRecordedEvent
from ..npc_attendance import npc_attendance_is_valid, plan_npc_attendance_start
from ..npc_attendance_events import (
    NpcAttendanceCancelledEvent,
    NpcAttendanceSettledEvent,
    NpcAttendanceStartedEvent,
)
from ..npc_work_shift import plan_attended_work_shift
from ..safe_conduct_events import SafeConductChangedEvent
from ..safe_conduct_state import apply_safe_conduct
from ..work_shift import WorkShiftError, registered_work_shift_terms, revalidate_paid_work_shift
from ..work_shift_events import WorkShiftPaidEvent
from ..market_pricing_events import MarketPriceReviewResolvedEvent
from ..market_pricing_reducers import apply_market_price_review
from ..promise_events import (
    PromiseDeadlineBreachedEvent,
    PromiseItemReturnedEvent,
    PromiseReleasedEvent,
    RelationshipPromiseRecordedEvent,
)
from ..promise_reducers import apply_promise_event
from ..promise_trust_events import PromiseDeadlineBreachedWithTrustEvent, PromiseItemReturnedWithTrustEvent
from ..promise_late_return_event import PromiseItemReturnedLateEvent
from ..promise_trust_settlement import apply_trusted_promise_settlement, configured_promise_trust_policy
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_plans(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, SafeConductChangedEvent):
        return _validated_state(state, {"safe_conduct_treaties": apply_safe_conduct(state, event)})
    if isinstance(event, NpcPlanCreatedEvent):
        return apply_npc_plan_created(state, event)
    if isinstance(event, NpcPlanRevisedEvent):
        return apply_npc_plan_revised(state, event)
    if isinstance(event, NpcPlanReviewScheduledEvent):
        return _validated_state(state, {"scheduled_events": apply_npc_plan_review_scheduled(state, event)})
    if isinstance(event, NpcPlanReviewResolvedEvent):
        return apply_npc_plan_review_resolved(state, event)
    if isinstance(event, NpcAttendanceStartedEvent):
        record = event.attendance
        previous = next((row for row in state.npc_attendance if row.assignment_id == record.assignment_id), None)
        if previous is not None and (
            previous.work_job_id is None or record.work_job_id is None or previous.work_job_id == record.work_job_id
            or previous.worked_through_tick != previous.starts_at_tick
        ):
            raise InvalidEvent("The NPC assignment already has an open attendance interval.")
        if record != plan_npc_attendance_start(state, record.assignment_id, work_job_id=record.work_job_id):
            raise InvalidEvent("NPC attendance must start at its exact registered work time and workplace.")
        records = sorted([*(row for row in state.npc_attendance if row != previous), record],
                         key=lambda row: str(row.assignment_id))
        return _validated_state(state, {"npc_attendance": records})
    if isinstance(event, NpcAttendanceCancelledEvent):
        record = event.attendance
        if event.effective_tick != state.current_tick or record not in state.npc_attendance:
            raise InvalidEvent("NPC attendance cancellation must match the open interval and current tick.")
        if npc_attendance_is_valid(state, record):
            raise InvalidEvent("NPC attendance can be interrupted only when its registered conditions no longer hold.")
        return _validated_state(state, {"npc_attendance": [row for row in state.npc_attendance if row != record]})
    if isinstance(event, NpcAttendanceSettledEvent):
        record = event.attendance
        if event.effective_tick != state.current_tick or record not in state.npc_attendance:
            raise InvalidEvent("NPC attendance settlement must match the recorded interval and current tick.")
        if state.current_tick < record.ends_at_tick:
            raise InvalidEvent("NPC attendance can be settled only at or after its scheduled end.")

        expected_payment = plan_attended_work_shift(state, record)
        if event.payment != expected_payment:
            raise InvalidEvent("NPC attendance payment must exactly match its eligible completed work shift.")

        updates: dict[str, object] = {
            "npc_attendance": [row for row in state.npc_attendance if row != record],
        }
        if event.payment is not None:
            resources = dict(state.resources)
            for entry in event.payment.ledger_entries:
                resources[entry.account_id] = resources[entry.account_id].model_copy(
                    update={"balance": entry.balance_after},
                )
            updates["resources"] = resources
        return _validated_state(state, updates)
    if isinstance(event, WorkShiftPaidEvent):
        terms = registered_work_shift_terms(state).get(event.plan.terms.posting_id)
        if terms is None:
            raise InvalidEvent("Work-shift payment requires registered posting terms.")
        try:
            payment = revalidate_paid_work_shift(state, event.plan, terms=terms, actor_id=event.actor_id)
        except WorkShiftError as exc:
            raise InvalidEvent(str(exc)) from exc
        resources = dict(state.resources)
        for entry in payment.ledger_entries:
            resources[entry.account_id] = resources[entry.account_id].model_copy(update={"balance": entry.balance_after})
        return _validated_state(state, {"resources": resources})
    if isinstance(event, (KinshipLinkRecordedEvent, KinshipLinkEndedEvent)):
        if event.effective_tick != state.current_tick:
            raise InvalidEvent("Kinship changes must use the current world tick.")
        links = list(state.kinship_links)
        if isinstance(event, KinshipLinkRecordedEvent):
            links.append(event.link)
        else:
            index = next((i for i, link in enumerate(links) if link.link_id == event.link_id), None)
            if index is None:
                raise InvalidEvent("Kinship link does not exist.")
            link = links[index]
            if (link.ended_tick is not None or link.created_tick != event.expected_created_tick
                    or (event.expected_relationship is not None and event.expected_relationship != link.relationship)):
                raise InvalidEvent("Kinship link does not match the expected active record.")
            links[index] = link.model_copy(update={"ended_tick": event.effective_tick})
        return _validated_state(state, {"kinship_links": links})
    if isinstance(event, MarketPriceReviewResolvedEvent):
        return apply_market_price_review(state, event)
    if isinstance(event, (PromiseItemReturnedWithTrustEvent, PromiseDeadlineBreachedWithTrustEvent, PromiseItemReturnedLateEvent)):
        return apply_trusted_promise_settlement(state, event)
    if (isinstance(event, RelationshipPromiseRecordedEvent)
            and event.promise.trust_policy_id != configured_promise_trust_policy(state)):
        raise InvalidEvent("New promises must pin the installed world trust policy.")
    if isinstance(event, (PromiseItemReturnedEvent, PromiseDeadlineBreachedEvent)) and any(
        promise.id == event.promise_id and promise.trust_policy_id is not None
        for promise in state.relationship_promises
    ):
        raise InvalidEvent("A trust-enabled promise requires its atomic v2 settlement event.")
    if isinstance(event, (RelationshipPromiseRecordedEvent, PromiseItemReturnedEvent,
                          PromiseReleasedEvent, PromiseDeadlineBreachedEvent)):
        return cast(WorldState, apply_promise_event(state, event))
    raise InvalidEvent(f"Unexpected event {event.type!r} in plans reducer.")
