"""Pure batch-validator dispatch for persisted domain events.

The repository owns identity, authorization, transaction, and history-provenance
checks. This module groups deterministic domain batch rules used at commit and
replay boundaries so those responsibilities stay reviewable without importing
repository/session behavior into the domain validators.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from world_engine.domain.family_events import validate_kinship_batch
from world_engine.domain.institutional_finance_batch import validate_institutional_finance_batch
from world_engine.domain.leadership_ballot_state import validate_leadership_ballot_batch
from world_engine.domain.npc_meeting_attendance import (
    NPC_MEETING_ATTENDANCE_COMMAND,
    NpcMeetingAttendanceDecisionRecordedEvent,
    validate_npc_meeting_attendance_decision_batch,
)
from world_engine.domain.npc_simulation_tier_events import validate_npc_simulation_tier_promotion_scope
from world_engine.domain.occupation_events import validate_occupation_batch
from world_engine.domain.private_gift_validation import validate_private_gift_batch
from world_engine.domain.received_supply_goal_receipts import validate_received_supply_goal_receipts
from world_engine.domain.relationship_disclosure_events import validate_relationship_disclosure_batch
from world_engine.domain.relationship_invitation_state import validate_relationship_invitation_batch
from world_engine.domain.relationship_partnership_events import validate_relationship_partnership_batch
from world_engine.domain.relationship_reflection_events import validate_meeting_reflection_batch
from world_engine.domain.safe_conduct_state import validate_safe_conduct_batch
from world_engine.domain.shipment_relief_events import validate_shipment_relief_batch
from world_engine.domain.travel_journey_events import validate_travel_journey_scope
from world_engine.domain.waypoint_opportunity_events import validate_waypoint_opportunity_batch
from world_engine.domain.models import DomainEvent, WorldState
from world_engine.rules.work_shift_validation import validate_completed_work_shift


@dataclass(frozen=True, slots=True)
class DomainBatchContext:
    """Command envelope values already checked by the storage boundary."""

    events: Sequence[DomainEvent]
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    actor_id: UUID
    ruleset_version: str
    command_type: str | None
    command_payload: Mapping[str, object] | None


def validate_commit_preflight_batches(
    context: DomainBatchContext,
    *,
    skip_relationship_invitation: bool = False,
    require_work_calendar_checked: bool = True,
) -> None:
    """Run the pure family, occupation, relationship, and governance checks.

    Keep this call order aligned with the commit boundary: validation failures
    remain deterministic when a command contains more than one invalid domain
    fact.
    """
    validate_npc_simulation_tier_promotion_scope(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        ruleset_version=context.ruleset_version,
    )
    validate_kinship_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
    )
    validate_occupation_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    if not skip_relationship_invitation:
        validate_relationship_invitation_batch(
            context.events,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=context.actor_id,
            ruleset_version=context.ruleset_version,
            command_type=context.command_type,
            command_payload=context.command_payload,
            require_work_calendar_checked=require_work_calendar_checked,
        )
    validate_meeting_reflection_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_relationship_partnership_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_shipment_relief_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_leadership_ballot_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_safe_conduct_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )


def validate_replay_relationship_batches(
    context: DomainBatchContext,
    *,
    state: WorldState,
    state_version: int,
) -> None:
    """Revalidate relationship, travel, finance, and employment batch rules.

    Persisted event facts are checked here; repository-only causation proof,
    lease, and command-row checks stay with the caller.
    """
    validate_npc_simulation_tier_promotion_scope(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        ruleset_version=context.ruleset_version,
    )
    validate_waypoint_opportunity_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
        state_version=state_version,
    )
    meeting_decision = next(
        (event for event in context.events if isinstance(event, NpcMeetingAttendanceDecisionRecordedEvent)),
        None,
    )
    if meeting_decision is not None or context.command_type == NPC_MEETING_ATTENDANCE_COMMAND:
        validate_npc_meeting_attendance_decision_batch(
            context.events,
            pre_state=state,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=meeting_decision.actor_id if meeting_decision is not None else context.actor_id,
            ruleset_version=context.ruleset_version,
            command_type=context.command_type,
            command_payload=context.command_payload,
        )
    else:
        validate_relationship_invitation_batch(
            context.events,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=context.actor_id,
            ruleset_version=context.ruleset_version,
            command_type=context.command_type,
            command_payload=context.command_payload,
        )
    validate_private_gift_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
        day_seconds=state.calendar.day_seconds,
    )
    validate_received_supply_goal_receipts(state, context.events)
    validate_meeting_reflection_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_relationship_partnership_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_relationship_disclosure_batch(
        context.events,
        state=state,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_shipment_relief_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_travel_journey_scope(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        ruleset_version=context.ruleset_version,
    )
    validate_leadership_ballot_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_safe_conduct_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_kinship_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
    )
    validate_occupation_batch(
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
    validate_completed_work_shift(
        state,
        context.events,
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=context.command_id,
        actor_id=context.actor_id,
        ruleset_version=context.ruleset_version,
        command_type=context.command_type,
        command_payload=context.command_payload,
    )
