"""Relationships."""

from __future__ import annotations

from uuid import uuid5
from world_engine.domain.travel_journey_events import (
    TravelJourneyChangedEvent,
    travel_event_id,
    travel_journey_visibility,
)
from world_engine.domain.travel_journeys import active_travel_journey, delay_travel_journey
from world_engine.domain.relationship_invitation_events import (
    RelationInvitationChangedEvent,
    invitation_event_id,
    participant_visibility,
)
from world_engine.domain.relationship_reflection_events import (
    MeetingReflectionRecordedEvent,
    meeting_reflection_event_id,
    meeting_reflection_visibility,
)
from world_engine.domain.relationship_invitations import (
    InvitationMeetingUnavailable,
    accept_relationship_invitation,
    attend_relationship_meeting,
    decline_relationship_invitation,
    end_relationship_invitation,
    propose_relationship_invitation,
    withdraw_relationship_invitation,
)
from world_engine.domain.relationship_reflections import plan_meeting_reflection
from world_engine.domain.relationship_partnership_events import (
    RelationshipPartnershipChangedEvent,
    partnership_event_id,
    partnership_visibility,
)
from world_engine.domain.relationship_disclosure_events import plan_relationship_disclosure
from world_engine.domain.relationship_partnerships import plan_relationship_partnership
from world_engine.domain.occupation_events import (
    OccupationAppointedEvent,
    OccupationResignedEvent,
    occupation_event_id,
)
from world_engine.domain.occupation_settlement import plan_occupation_change
from world_engine.domain.work_shift import (
    WorkShiftError,
    plan_paid_work_shift,
    registered_work_shift_terms,
    select_wage_holder_account,
)
from world_engine.domain.work_shift_events import WorkShiftPaidEvent, work_shift_paid_event_id
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.errors import DomainError
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.reducers import apply_event
from ..contracts import (
    AttendRelationshipMeetingIntent,
    TakeJobIntent,
    ResignJobIntent,
    WorkShiftIntent,
    ConsumeIntent,
    DiscloseRelationshipPartnershipIntent,
    RestIntent,
    ProposeRelationshipInvitationIntent,
    ProposeRelationshipPartnershipIntent,
    RecordMeetingReflectionIntent,
    ResolveRelationshipInvitationIntent,
    ResolveRelationshipPartnershipIntent,
    UpdateRelationshipPartnershipProposalIntent,
    RuleContext,
    RuleResolution,
    WaitIntent,
)


class RelationshipsHandlers:
    def _stationary_action(
        self, state: WorldState, actor: WorldEntity, action: ConsumeIntent | RestIntent | WaitIntent,
        context: RuleContext, *, rest_start_tick: int | None = None,
    ) -> RuleResolution:
        delay = None
        journey = None if context.travelling_window or actor.location_id is not None else active_travel_journey(state, actor.id)
        if journey is not None:
            duration = action.duration_ticks
            start, end = state.current_tick, state.current_tick + duration
            due = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
            if due == start:
                return self._rejected(context, "scheduled_event_due", "The journey must settle before this action can advance time.")
            try:
                delayed = delay_travel_journey(journey, start, end)
            except DomainError:
                return self._rejected(context, "travel_delay_unavailable", "The journey cannot be delayed at this clock boundary.")
            command = context.simulation_command_id or context.command_id
            delay = TravelJourneyChangedEvent(
                event_id=travel_event_id(command, context.ruleset_version, "delay", journey.journey_id),
                world_id=context.world_id, branch_id=context.branch_id, command_id=command,
                actor_id=actor.id, ruleset_version=context.ruleset_version, operation="delay",
                journey=delayed, visibility=travel_journey_visibility(actor.id),
                stationary_from_tick=start, stationary_until_tick=end,
            )
            state = apply_event(state, delay)
        if isinstance(action, ConsumeIntent):
            result = self._consume(state, actor, action, context)
        elif isinstance(action, RestIntent) or rest_start_tick is not None:
            result = self._rest(state, actor, action.duration_ticks, context, rest_start_tick=rest_start_tick)
        else:
            result = self._wait(state, actor, action, context)
        if delay is not None and result.elapsed_ticks:
            return result.model_copy(update={"events": [delay, *result.events]})
        return result

    def _relationship_invitation_change(
        self,
        state: WorldState,
        actor: WorldEntity,
        action: ProposeRelationshipInvitationIntent | ResolveRelationshipInvitationIntent | AttendRelationshipMeetingIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if isinstance(action, ProposeRelationshipInvitationIntent):
            target = state.entities.get(action.target_id)
            if target is None or not entity_visible_to_actor(state, actor.id, target.id):
                return self._rejected(
                    context,
                    "relationship_invitation_target_not_visible",
                    "The other character must be visible to you here.",
                )
            invitation_id = uuid5(context.command_id, "relationship-invitation")
            operation = "propose"
            expected_revision = 0
            try:
                resulting = propose_relationship_invitation(
                    state,
                    state.relationship_invitations,
                    invitation_id=invitation_id,
                    proposer_id=actor.id,
                    invitee_id=action.target_id,
                    meeting=action.meeting,
                )
            except InvitationMeetingUnavailable:
                return self._rejected(
                    context,
                    "relationship_invitation_meeting_unavailable",
                    "That proposed meeting is no longer available, so this invitation cannot proceed with that time.",
                )
            except DomainError:
                return self._rejected(
                    context,
                    "relationship_invitation_unavailable",
                    "A new invitation is not available for these characters in the current scene.",
                )
        elif isinstance(action, AttendRelationshipMeetingIntent):
            current = next(
                (item for item in state.relationship_invitations if item.invitation_id == action.invitation_id),
                None,
            )
            if current is None:
                return self._rejected(
                    context,
                    "relationship_meeting_attendance_unavailable",
                    "The scheduled relationship meeting is unavailable for attendance.",
                )
            operation = "attend"
            expected_revision = current.revision
            try:
                resulting = attend_relationship_meeting(
                    state,
                    state.relationship_invitations,
                    invitation_id=action.invitation_id,
                    actor_id=actor.id,
                    expected_revision=expected_revision,
                    check_work_calendar=True,
                )
            except DomainError:
                return self._rejected(
                    context,
                    "relationship_meeting_attendance_unavailable",
                    "The scheduled relationship meeting is unavailable for attendance.",
                )
        else:
            current = next(
                (item for item in state.relationship_invitations if item.invitation_id == action.invitation_id),
                None,
            )
            if current is None:
                return self._rejected(
                    context,
                    "relationship_invitation_unavailable",
                    "That invitation is no longer available.",
                )
            transitions = {
                "accept": accept_relationship_invitation,
                "decline": decline_relationship_invitation,
                "withdraw": withdraw_relationship_invitation,
                "end": end_relationship_invitation,
            }
            operation = action.operation
            expected_revision = current.revision
            try:
                resulting = transitions[operation](
                    state,
                    state.relationship_invitations,
                    invitation_id=action.invitation_id,
                    actor_id=actor.id,
                    expected_revision=expected_revision,
                )
            except InvitationMeetingUnavailable:
                return self._rejected(
                    context,
                    "relationship_invitation_meeting_unavailable",
                    "That proposed meeting is no longer available, so this invitation cannot proceed with that time.",
                )
            except DomainError:
                return self._rejected(
                    context,
                    "relationship_invitation_unavailable",
                    "That invitation cannot be changed by this character in the current scene.",
                )

        event = RelationInvitationChangedEvent(
            event_id=invitation_event_id(
                context.command_id, context.ruleset_version, operation, resulting.invitation_id,
            ),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=actor.id,
            ruleset_version=context.ruleset_version,
            operation=operation,
            expected_revision=expected_revision,
            resulting_invitation=resulting,
            visibility=participant_visibility(resulting.proposer_id, resulting.invitee_id),
            work_calendar_checked=True if operation == "attend" else None,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=f"relationship_invitation_{operation}",
            message=(
                "Attendance at a private relationship meeting was recorded."
                if operation == "attend"
                else "A private relationship invitation was updated."
            ),
            details={"invitation_id": str(resulting.invitation_id), "status": resulting.status},
            events=[event],
        )

    def _record_meeting_reflection(
        self,
        state: WorldState,
        actor: WorldEntity,
        action: RecordMeetingReflectionIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            reflection = plan_meeting_reflection(
                state,
                invitation_id=action.invitation_id,
                actor_id=actor.id,
                outlook=action.outlook,
            )
        except DomainError:
            return self._rejected(
                context,
                "meeting_reflection_unavailable",
                "A private meeting reflection cannot be recorded in the current state.",
            )

        event = MeetingReflectionRecordedEvent(
            event_id=meeting_reflection_event_id(
                context.command_id, context.ruleset_version, action.invitation_id,
            ),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=actor.id,
            ruleset_version=context.ruleset_version,
            reflection=reflection,
            visibility=meeting_reflection_visibility(actor.id),
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="meeting_reflection_recorded",
            message="Your private meeting reflection was recorded.",
            events=[event],
        )

    def _relationship_partnership_change(
        self,
        state: WorldState,
        actor: WorldEntity,
        action: (
            ProposeRelationshipPartnershipIntent
            | ResolveRelationshipPartnershipIntent
            | UpdateRelationshipPartnershipProposalIntent
        ),
        context: RuleContext,
    ) -> RuleResolution:
        if isinstance(action, ProposeRelationshipPartnershipIntent):
            partner = state.entities.get(action.partner_id)
            if partner is None or not entity_visible_to_actor(state, actor.id, partner.id):
                return self._rejected(
                    context,
                    "relationship_partnership_target_not_visible",
                    "The other character must be visible to you here.",
                )
            partnership_id = uuid5(context.command_id, "relationship-partnership")
            operation = "propose"
            expected_revision = 0
            partner_id = action.partner_id
        else:
            partnership_id = action.partnership_id
            operation = action.operation
            expected_revision = action.expected_revision
            partner_id = None

        try:
            resulting = plan_relationship_partnership(
                state,
                operation=operation,
                partnership_id=partnership_id,
                actor_id=actor.id,
                partner_id=partner_id,
                expected_revision=expected_revision,
                proposal_terms=(
                    action.proposal_terms
                    if isinstance(action, (ProposeRelationshipPartnershipIntent, UpdateRelationshipPartnershipProposalIntent))
                    else ()
                ),
            )
        except DomainError:
            return self._rejected(
                context,
                "relationship_partnership_unavailable",
                "That relationship partnership cannot be changed by this character in the current state.",
            )

        if operation in {"propose", "accept"}:
            from world_engine.domain.world_constraints import actor_has_hard_guard

            if actor_has_hard_guard(state, resulting.proposer_id, "no_romance") or actor_has_hard_guard(
                state, resulting.partner_id, "no_romance"
            ):
                return self._rejected(
                    context,
                    "world_constraint_no_romance",
                    "对方有自己的界限，这段关系无法发展为伴侣。",
                )

        event = RelationshipPartnershipChangedEvent(
            event_id=partnership_event_id(
                context.command_id, context.ruleset_version, operation, resulting.partnership_id,
            ),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=actor.id,
            ruleset_version=context.ruleset_version,
            operation=operation,
            expected_revision=expected_revision,
            resulting_partnership=resulting,
            visibility=partnership_visibility(resulting.proposer_id, resulting.partner_id),
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=f"relationship_partnership_{operation}",
            message=(
                "A private relationship partnership proposal was recorded."
                if operation == "propose"
                else "A private relationship partnership was updated."
            ),
            details={
                "partnership_id": str(resulting.partnership_id),
                "status": resulting.status,
            },
            events=[event],
        )

    def _disclose_relationship_partnership(
        self,
        state: WorldState,
        actor: WorldEntity,
        action: DiscloseRelationshipPartnershipIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            event = plan_relationship_disclosure(
                state,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                actor_id=actor.id,
                partnership_id=action.partnership_id,
                expected_revision=action.expected_revision,
                recipient_id=action.recipient_id,
            )
        except DomainError:
            return self._rejected(
                context,
                "relationship_disclosure_unavailable",
                "That statement cannot be disclosed in the current state.",
            )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="relationship_disclosure_recorded",
            message="Your statement was shared privately with the selected character.",
            events=[event],
        )

    def _occupation_change(
        self, state: WorldState, action: TakeJobIntent | ResignJobIntent, context: RuleContext,
    ) -> RuleResolution:
        resign = isinstance(action, ResignJobIntent)
        if resign:
            subject_id = action.assignment_id
            row = next((assignment for assignment in state.work_assignments if assignment.assignment_id == subject_id), None)
        else:
            subject_id = action.posting_id
            row = next((posting for posting in state.work_postings if posting.posting_id == subject_id), None)
        if row is None:
            return self._rejected(context, "occupation_unavailable", "The requested occupation is unavailable.")
        event_id = occupation_event_id(
            context.command_id, context.ruleset_version, "resigned" if resign else "appointed", context.actor_id, subject_id,
        )
        try:
            assignment = plan_occupation_change(
                state, actor_id=context.actor_id, event_id=event_id, subject_id=subject_id,
                expected_revision=row.revision, resign=resign,
            )
        except DomainError:
            return self._rejected(context, "occupation_unavailable", "The requested occupation is unavailable.")
        fields = dict(event_id=event_id, world_id=context.world_id, branch_id=context.branch_id,
                      command_id=context.command_id, ruleset_version=context.ruleset_version, actor_id=context.actor_id,
                      effective_tick=state.current_tick, resulting_assignment=assignment)
        if resign:
            event = OccupationResignedEvent(**fields, assignment_id=subject_id, expected_assignment_revision=row.revision)
        else:
            event = OccupationAppointedEvent(**fields, posting_id=subject_id, expected_posting_revision=row.revision)
        return self._resolution(state, context, status="succeeded", code=action.kind,
                                message="The occupation change was recorded.", events=[event])

    def _work_shift(
        self, state: WorldState, actor: WorldEntity, action: WorkShiftIntent, context: RuleContext,
    ) -> RuleResolution:
        assignment = next((item for item in state.work_assignments if item.assignment_id == action.assignment_id
                           and item.actor_id == actor.id and item.ended_tick is None), None)
        if assignment is None or assignment.location_id != actor.location_id:
            return self._rejected(context, "work_shift_unavailable", "The worker must hold this job and be at its workplace.")
        terms = registered_work_shift_terms(state).get(assignment.posting_id)
        posting = next((item for item in state.work_postings if item.posting_id == assignment.posting_id), None)
        if terms is None or posting is None:
            return self._rejected(context, "work_shift_unavailable", "This job has no registered paid shift.")
        worker_account_id = select_wage_holder_account(state, actor.id, terms.resource_id)
        if worker_account_id is None:
            return self._rejected(context, "work_shift_unavailable", "The worker has no registered wage account.")
        duration = terms.duration_seconds
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context, rest_delta=1)
        effects = [event for event in (needs_event, deprivation) if event is not None]
        timeline = self._resolution(state, context, status="succeeded", code="work_shift",
                                    message="The registered work shift was completed.",
                                    elapsed_ticks=duration, events=effects)
        if not timeline.events:
            return timeline
        completed = state
        for event in timeline.events:
            completed = apply_event(completed, event)
        try:
            payment = plan_paid_work_shift(
                completed, terms=terms, actor_id=actor.id, assignment_id=assignment.assignment_id,
                worker_account_id=worker_account_id, shift_started_tick=state.current_tick,
                expected_posting_revision=posting.revision, expected_assignment_revision=assignment.revision,
            )
        except WorkShiftError as exc:
            return self._rejected(context, exc.code, str(exc))
        wage = WorkShiftPaidEvent(
            event_id=work_shift_paid_event_id(context.command_id, context.ruleset_version, assignment.assignment_id),
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=context.actor_id, ruleset_version=context.ruleset_version, plan=payment,
        )
        return timeline.model_copy(update={"events": [*timeline.events, wage]})
