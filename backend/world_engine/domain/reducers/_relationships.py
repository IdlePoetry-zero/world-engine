"""Relationships."""

from __future__ import annotations

from ..social_affection import partnership_affection_update, private_gift_affection_update
from ..errors import InvalidEvent
from ..npc_meeting_attendance import (
    NpcMeetingAttendanceDecisionRecordedEvent,
    validate_npc_meeting_attendance_decision_transition,
)
from ..relationship_invitation_events import invitation_event_id
from ..private_gifts import PrivateGiftChangedEvent, apply_private_gift
from ..relationship_reflection_events import MeetingReflectionRecordedEvent
from ..relationship_reflections import plan_meeting_reflection
from ..relationship_partnership_events import RelationshipPartnershipChangedEvent
from ..relationship_partnerships import plan_relationship_partnership
from ..relationship_disclosure_events import RelationshipDisclosureRecordedEvent, plan_relationship_disclosure
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_relationships(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, NpcMeetingAttendanceDecisionRecordedEvent):
        record = event.record
        validate_npc_meeting_attendance_decision_transition(state, record)
        if record.choice == "attend" and record.linked_attendance_event_id != invitation_event_id(
            event.command_id,
            event.ruleset_version,
            "attend",
            record.invitation_id,
        ):
            raise InvalidEvent("An attended NPC decision must link its command's canonical attendance event.")
        return _validated_state(state, {
            "npc_meeting_attendance_decisions": [*state.npc_meeting_attendance_decisions, record],
        })
    if isinstance(event, PrivateGiftChangedEvent):
        updates = apply_private_gift(state, event)
        from ..npc_plan_review import review_on_received_gift

        review = review_on_received_gift(state, event)
        if review is not None:
            updates["scheduled_events"] = [row for row in state.scheduled_events if row.id != review.id] + [review]
        relations = private_gift_affection_update(state, event)
        if relations is not None:
            updates["relations"] = relations
        return _validated_state(state, updates)
    if isinstance(event, MeetingReflectionRecordedEvent):
        reflection = plan_meeting_reflection(
            state, invitation_id=event.reflection.invitation_id,
            actor_id=event.actor_id, outlook=event.reflection.outlook,
        )
        if event.requested_by is not None:
            invitation = next(row for row in state.relationship_invitations if row.invitation_id == reflection.invitation_id)
            if {event.actor_id, event.requested_by} != {invitation.proposer_id, invitation.invitee_id}:
                raise InvalidEvent("An NPC meeting reflection can only be requested by the other participant.")
        if reflection != event.reflection:
            raise InvalidEvent("Stored meeting reflection does not match its authoritative transition.")
        return _validated_state(state, {"relationship_reflections": [*state.relationship_reflections, reflection]})
    if isinstance(event, RelationshipPartnershipChangedEvent):
        stored = event.resulting_partnership
        expected = plan_relationship_partnership(
            state, operation=event.operation, partnership_id=stored.partnership_id,
            actor_id=event.actor_id, partner_id=stored.partner_id if event.operation == "propose" else None,
            expected_revision=event.expected_revision,
            proposal_terms=stored.proposal_terms if event.operation in {"propose", "revise", "counter"} else (),
        )
        if expected != stored:
            raise InvalidEvent("Stored relationship partnership does not match its authoritative transition.")
        records = state.relationship_partnerships
        updated = [*records, stored] if event.operation == "propose" else [
            stored if row.partnership_id == stored.partnership_id else row for row in records
        ]
        updates = {"relationship_partnerships": updated}
        relations = partnership_affection_update(state, event)
        if relations is not None:
            updates["relations"] = relations
        return _validated_state(state, updates)
    if isinstance(event, RelationshipDisclosureRecordedEvent):
        receipt = event.record.relationship_disclosure
        if receipt is None:
            raise InvalidEvent("A relationship disclosure event requires its typed receipt.")
        expected = plan_relationship_disclosure(
            state,
            world_id=event.world_id,
            branch_id=event.branch_id,
            command_id=event.command_id,
            ruleset_version=event.ruleset_version,
            actor_id=event.actor_id,
            partnership_id=receipt.source_partnership_id,
            expected_revision=receipt.source_revision,
            recipient_id=receipt.recipient_id,
        )
        if expected != event:
            raise InvalidEvent("Stored relationship disclosure does not match its authoritative transition.")
        if any(record.id == event.record.id for record in state.knowledge):
            raise InvalidEvent(f"Knowledge record {event.record.id} already exists.")
        return _validated_state(state, {"knowledge": [*state.knowledge, event.record]})
    raise InvalidEvent(f"Unexpected event {event.type!r} in relationships reducer.")
