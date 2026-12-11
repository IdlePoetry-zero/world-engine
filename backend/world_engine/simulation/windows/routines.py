"""Routines."""

from __future__ import annotations

from uuid import UUID
from world_engine.domain import WorldState
from world_engine.domain.models import TimeAdvancedEvent
from world_engine.domain.npc_attendance import NpcAttendance, npc_attendance_is_valid
from world_engine.domain.npc_attendance_events import (
    NpcAttendanceCancelledEvent,
    NpcAttendanceSettledEvent,
    NpcAttendanceStartedEvent,
    npc_attendance_event_id,
)
from world_engine.domain.npc_work_shift import plan_attended_work_shift
from world_engine.domain.travel_journeys import travel_resolution_schedule_id
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from ..contracts import (
    Interruption,
    LongActionPlan,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
    WorldAdvancePlan,
)
from ..npc_work_schedule import NpcWorkTransition, next_npc_work_tick, npc_work_transition
from ..npc_routine_departure import plan_npc_routine_departure
from ..npc_routine_schedule import next_npc_routine_tick
from ..npc_meeting_attendance import (
    NPC_MEETING_ATTENDANCE_DECISION_KIND,
    next_npc_meeting_attendance_candidate,
    npc_meeting_attendance_request,
)
from .shared import StaleDecisionResponse

class RoutinesHandlers:
    def _plan_world_advance(
        self,
        state: WorldState,
        plan: WorldAdvancePlan,
        context: SimulationContext,
    ) -> SimulationResolution:
        """Advance every resident under ordinary policy without choosing a focal actor."""
        if plan.started_tick is not None and plan.started_tick > state.current_tick:
            raise ValueError("World-advance started_tick cannot be in the future.")
        if plan.target_tick < state.current_tick:
            raise ValueError("World-advance target_tick cannot precede the current world tick.")

        due_now = self._next_external_boundary(
            state, state.current_tick, externally_controlled_actor_ids=context.externally_controlled_actor_ids,
        )
        if due_now is not None:
            _tick, reason, reference_id, subject_id = due_now
            if reason == "npc_plan_due":
                return self._resolve_npc_plan_execution(state, plan, context, reference_id)
            if reason == "background_deprivation_pending":
                self._reject_unconsumed_decisions(context)
                return self._resolve_background_deprivation(state, plan, context, subject_id)
            scheduled = next((event for event in state.scheduled_events if event.id == reference_id), None) if reference_id else None
            if scheduled is not None:
                if scheduled.due_tick < state.current_tick:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state,
                        context,
                        outcome="rule_required",
                        reason="scheduled_event_overdue_reconciliation_required",
                        interruption=Interruption(
                            kind="rule_required", tick=state.current_tick,
                            reason_code="scheduled_event_overdue_reconciliation_required",
                            reference_id=scheduled.id,
                        ),
                    )
                if scheduled.phase == "decision" and not self._scheduled_handler_supported(scheduled):
                    return self._decision_gate(
                        state, context, self._scheduled_decision_request(state, context, scheduled),
                        continuation=plan,
                    )
                return self._resolve_scheduled_event(state, scheduled, context, plan)
            return self._resolve_current_lifespan_boundary(state, context, subject_id, plan)

        succession_request = self._pending_succession_request(state, context)
        if succession_request is not None:
            return self._decision_gate(state, context, succession_request, continuation=plan)
        vacancy_resolution = self.resolve_autonomous_vacancy(state, plan, context)
        if vacancy_resolution is not None:
            return vacancy_resolution

        has_work = bool(state.npc_attendance) or any(row.ended_tick is None for row in state.work_assignments)
        work = npc_work_transition(state, excluded_actor_ids=context.externally_controlled_actor_ids) if has_work else None
        if work is not None:
            self._reject_unconsumed_decisions(context)
            return self._resolve_npc_work(state, plan, context, work)
        meeting_resolution = self.resolve_autonomous_meeting_attendance(state, plan, context)
        if meeting_resolution is not None:
            return meeting_resolution

        if self._stop_satisfied(state, plan.stop_conditions):
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state, context, outcome="stopped", reason="stop_condition_already_satisfied",
                interruption=Interruption(
                    kind="stop_condition", tick=state.current_tick,
                    reason_code="stop_condition_already_satisfied",
                ),
            )
        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        if plan.target_tick == state.current_tick:
            self._reject_unconsumed_decisions(context)
            return self._empty(state, context, outcome="completed", reason="target_reached")

        steady_macro_days = context.max_steady_macro_days
        if steady_macro_days is None:
            # Jobs persisted before the depth profile cap retain the original
            # one-month steady-state horizon.
            steady_macro_days = 30
        horizon = min(
            plan.target_tick,
            state.current_tick + context.max_step_ticks,
            state.current_tick + self.policy.max_macro_step_seconds,
            # Background routine aggregation is bounded by the selected depth
            # profile. Each horizon remains an auditable checkpoint before
            # another harvest/deprivation/lifespan boundary is planned.
            state.current_tick + steady_macro_days * state.calendar.day_seconds,
        )
        external = self._next_external_boundary(
            state, horizon, externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
        )
        if context.allow_autonomous_vacancy:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            review_tick = next_vacancy_year_boundary(state, horizon)
            if review_tick is not None and (external is None or review_tick < external[0]):
                external = (review_tick, "autonomous_vacancy_year_boundary", None, None)
        reason = "world_advance_window"
        reference_id = subject_id = None
        to_tick = horizon
        if external is not None:
            to_tick, reason, reference_id, subject_id = external
            if to_tick <= state.current_tick:
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state, context, outcome="rule_required", reason=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick, reason_code=reason,
                        subject_id=subject_id, reference_id=reference_id,
                    ),
                )

        work_tick = (
            next_npc_work_tick(state, to_tick, excluded_actor_ids=context.externally_controlled_actor_ids)
            if has_work else None
        )
        if work_tick is not None and (external is None or work_tick < to_tick):
            to_tick, reason = work_tick, "npc_work_boundary"
            reference_id = subject_id = None

        routine_tick = self._next_npc_routine_tick(state, to_tick, plan, context)
        if routine_tick is not None and (routine_tick < to_tick or reason == "world_advance_window"):
            to_tick, reason = routine_tick, "npc_routine_boundary"
            reference_id = subject_id = None

        stop_boundary = self._next_background_stop_boundary(state, plan.stop_conditions)
        if stop_boundary is not None and state.current_tick < stop_boundary <= to_tick and (
            stop_boundary < to_tick or external is None and reason not in {"npc_work_boundary", "npc_routine_boundary"}
        ):
            to_tick = stop_boundary
            reason = "stop_condition_boundary"
            reference_id = subject_id = None

        return self._advance_world_window(
            state, plan, context, to_tick, reason, reference_id, subject_id,
        )

    def _npc_routine_hosted(self, context: SimulationContext) -> bool:
        return (
            context.allow_npc_routine_mobility and context.command_actor_id is not None
            and callable(getattr(self.rule_engine, "evaluate_travel_departure", None))
        )

    @staticmethod
    def _npc_routine_exclusions(plan: SimulationPlan, context: SimulationContext) -> frozenset[UUID]:
        controlled = context.externally_controlled_actor_ids
        return controlled | {plan.actor_id} if isinstance(plan, LongActionPlan) else controlled

    def _next_npc_routine_tick(self, state, horizon, plan, context) -> int | None:
        if not self._npc_routine_hosted(context):
            return None
        return next_npc_routine_tick(state, horizon, excluded_actor_ids=self._npc_routine_exclusions(plan, context))

    def _recent_hosted_trip_during_rest(self, state: WorldState, plan: LongActionPlan, context: SimulationContext) -> bool:
        if not self._npc_routine_hosted(context) or plan.started_tick is None or plan.started_tick >= state.current_tick:
            return False
        excluded = self._npc_routine_exclusions(plan, context)
        earliest = max(plan.started_tick, state.current_tick - 59)
        return any(
            journey.actor_id not in excluded
            and (journey.departed_tick >= earliest or journey.resolved_tick is not None and journey.resolved_tick >= earliest)
            and "routine_mobility" in state.entities[journey.actor_id].components
            for journey in state.travel_journeys
        )

    def _with_npc_routine_boundary(self, state, horizon, plan, context, external):
        limit = min(horizon, external[0]) if external is not None else horizon
        routine_tick = self._next_npc_routine_tick(state, limit, plan, context)
        if routine_tick is not None and (external is None or routine_tick < external[0]):
            return routine_tick, "npc_routine_boundary", None, None
        return external

    def _with_npc_work_boundary(self, state, horizon, plan, context, external):
        if context.work_job_id is None or not context.allow_npc_routine_mobility:
            return external
        limit = min(horizon, external[0]) if external is not None else horizon
        tick = next_npc_work_tick(state, limit, excluded_actor_ids=self._npc_routine_exclusions(plan, context))
        if tick is not None and (external is None or tick < external[0]):
            return tick, "npc_work_boundary", None, None
        return external

    def _advance_attended_work(
        self, state: WorldState, plan: LongActionPlan, context: SimulationContext, attendance: NpcAttendance,
    ) -> SimulationResolution:
        end = attendance.ends_at_tick
        if state.current_tick == end:
            self._reject_unconsumed_decisions(context)
            payment = plan_attended_work_shift(state, attendance)
            return self._resolve_npc_work(state, plan, context, NpcWorkTransition("settled", attendance, payment))
        if not npc_attendance_is_valid(state, attendance):
            self._reject_unconsumed_decisions(context)
            return self._resolve_npc_work(state, plan, context, NpcWorkTransition("cancelled", attendance))
        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        meeting = self.resolve_autonomous_meeting_attendance(state, plan, context)
        if meeting is not None:
            return meeting
        horizon = min(end, state.current_tick + context.max_step_ticks,
                      state.current_tick + self.policy.max_macro_step_seconds)
        boundary = self._next_external_boundary(
            state, horizon, actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
        )
        boundary = self._with_npc_work_boundary(state, horizon, plan, context, boundary)
        boundary = self._with_npc_routine_boundary(state, horizon, plan, context, boundary)
        tick, reason, reference, subject = boundary or (horizon, "work_attendance_boundary", None, plan.actor_id)
        return self._advance_to_boundary(state, plan, context, tick, reason, reference, subject, "work",
                                         work_job_id=attendance.work_job_id)

    def _advance_stationary_action(self, state, plan, context, journey):
        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        horizon = min(plan.target_tick, state.current_tick + context.max_step_ticks,
                      state.current_tick + self.policy.max_macro_step_seconds, state.current_tick + 30 * state.calendar.day_seconds)
        if plan.activity == "study":
            horizon = min(horizon, state.current_tick + 8 * 60 * 60)
        boundary = self._next_external_boundary(
            state, horizon, actor_id=plan.actor_id, externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
            include_player_commitments=self._player_commitment_guard_enabled(state, plan, context),
            deferred_travel_schedule_id=travel_resolution_schedule_id(journey.journey_id) if journey else None,
        )
        if context.allow_autonomous_vacancy:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            year_tick = next_vacancy_year_boundary(state, horizon)
            if year_tick is not None and (boundary is None or year_tick < boundary[0]):
                boundary = (year_tick, "autonomous_vacancy_year_boundary", None, None)
        boundary = self._with_npc_routine_boundary(state, horizon, plan, context, boundary)
        tick, reason, reference, subject = boundary or (horizon, "stationary_action_window", None, plan.actor_id)
        return self._advance_to_boundary(state, plan, context, tick, reason, reference, subject, plan.activity)

    def _resolve_npc_routine(
        self, state: WorldState, plan: SimulationPlan, context: SimulationContext, *,
        protected_interval: tuple[int, int] | None = None,
    ) -> SimulationResolution | None:
        if not self._npc_routine_hosted(context):
            return None
        resolution = plan_npc_routine_departure(
            state, RuleContext(
                world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                actor_id=context.command_actor_id, ruleset_version=context.ruleset_version,
            ), excluded_actor_ids=self._npc_routine_exclusions(plan, context), rules=self.rule_engine,
        )
        if resolution is None:
            return None
        if protected_interval is not None:
            # Work and study preserve their original settlement intervals.
            # The routine may resolve at either endpoint.
            departure = next(event for event in resolution.events if isinstance(event, TravelJourneyChangedEvent))
            journey = departure.journey
            due = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
            if protected_interval[0] < due < protected_interval[1]:
                return None
        self._reject_unconsumed_decisions(context)
        self._validate_rule_batch(state, resolution)
        return self._resolved(
            state, context, resolution, outcome="advanced", boundary="npc_routine_departed",
            interruption=None, continuation=plan,
        )

    def resolve_autonomous_meeting_attendance(
        self, state: WorldState, plan: SimulationPlan, context: SimulationContext,
    ) -> SimulationResolution | None:
        if not context.allow_autonomous_meeting_attendance or not state.relationship_invitations:
            return None
        controlled = context.externally_controlled_actor_ids
        if isinstance(plan, LongActionPlan):
            controlled = controlled | {plan.actor_id}
        candidate = next_npc_meeting_attendance_candidate(state, externally_controlled_actor_ids=controlled)
        if candidate is None:
            return None
        request = npc_meeting_attendance_request(candidate, context.command_id, context.state_version)
        response = self._matching_response(context, request)
        if response is None:
            return self._decision_gate(state, context, request, continuation=plan)
        if (response.source != "model" or response.option_id not in {"attend", "defer"}
                or response.npc_planning_status is not None):
            raise StaleDecisionResponse("An NPC attendance request requires one of its model-owned choices.")

        from world_engine.domain.npc_meeting_attendance import build_npc_meeting_attendance_decision_events

        events = build_npc_meeting_attendance_decision_events(
            state, world_id=context.world_id, branch_id=context.branch_id,
            command_id=context.command_id, actor_id=candidate.actor_id, ruleset_version=context.ruleset_version,
            invitation_id=candidate.invitation_id, source_invitation_revision=candidate.expected_invitation_revision,
            choice=response.option_id,
        )
        resolution = RuleResolution(
            events=list(events), elapsed_ticks=0, ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(status="succeeded", code=NPC_MEETING_ATTENDANCE_DECISION_KIND,
                                message="An NPC meeting decision was recorded."),
        )
        return self._resolved(
            state, context, resolution, outcome="advanced", boundary="npc_meeting_attendance_resolved",
            interruption=None, continuation=plan, accepted_decisions=(response,),
        )

    def _resolve_npc_work(
        self, state: WorldState, plan: SimulationPlan, context: SimulationContext, work: NpcWorkTransition,
    ) -> SimulationResolution:
        if context.command_actor_id is None:
            return self._empty(
                state, context, outcome="rule_required", reason="npc_work_command_actor_required",
                interruption=Interruption(kind="rule_required", tick=state.current_tick,
                                          reason_code="npc_work_command_actor_required"),
            )
        fields = {
            "event_id": npc_attendance_event_id(context.command_id, context.ruleset_version,
                                                work.operation, work.attendance.assignment_id),
            "world_id": context.world_id, "branch_id": context.branch_id,
            "command_id": context.command_id, "actor_id": context.command_actor_id,
            "ruleset_version": context.ruleset_version, "attendance": work.attendance,
        }
        if work.operation == "started":
            event = NpcAttendanceStartedEvent(**fields)
        elif work.operation == "cancelled":
            event = NpcAttendanceCancelledEvent(**fields, effective_tick=state.current_tick)
        else:
            event = NpcAttendanceSettledEvent(**fields, effective_tick=state.current_tick, payment=work.payment)
        boundary = f"npc_work_{work.operation}" if work.attendance.work_job_id is None else {
            "started": "work_attendance_started", "cancelled": "work_shift_interrupted",
            "settled": "work_shift_complete" if work.payment is not None else "work_shift_not_paid",
        }[work.operation]
        resolution = RuleResolution(
            events=[event], outcome=RuleOutcome(status="succeeded", code=boundary, message="Work attendance updated."),
            elapsed_ticks=0, ruleset_version=context.ruleset_version,
        )
        self._validate_rule_batch(state, resolution)
        if boundary in {"work_shift_interrupted", "work_shift_not_paid"}:
            return self._resolved(state, context, resolution, outcome="stopped", boundary=boundary,
                                  interruption=Interruption(kind="boundary", tick=state.current_tick,
                                                            reason_code=boundary, subject_id=work.attendance.actor_id))
        return self._resolved(state, context, resolution, outcome="advanced", boundary=boundary,
                              interruption=None, continuation=plan)

    def _resolve_npc_plan_execution(self, state, continuation, context, plan_id):
        from ..npc_plan_execution import build_npc_plan_execution_transition
        from world_engine.domain.npc_plan_events import NpcPlanRevisedEvent, npc_plan_event_id
        from world_engine.domain.npc_plan_review import with_npc_failure_review

        self._reject_unconsumed_decisions(context)
        transition = build_npc_plan_execution_transition(
            state, plan_id, context, rule_engine=self.rule_engine, registry=self.npc_capability_registry,
            journey_resolution_receipts=context.journey_resolution_receipts,
        )
        events = list(transition.events)
        if transition.outcome == "interval_required":
            # The interval adapter must own shared-clock accounting. Record an
            # explicit blocked plan instead of applying a player's time-advance
            # events independently for every NPC.
            old = next(item for item in state.npc_plans if item.plan_id == plan_id)
            next_review = state.current_tick + state.calendar.day_seconds
            if next_review > 2**63 - 1:
                raise ValueError("NPC plan retry exceeds the world-clock range.")
            blocked = old.model_copy(update={
                "revision": old.revision + 1, "status": "blocked", "updated_tick": state.current_tick,
                "next_review_tick": next_review, "active_execution": None, "attempts": old.attempts + 1,
                "last_failure": "npc_interval_adapter_required",
                "reason": "This capability requires a registered shared-clock interval executor.",
            })
            events = [with_npc_failure_review(state, NpcPlanRevisedEvent(
                event_id=npc_plan_event_id(context.command_id, context.ruleset_version, "revised", plan_id, blocked.revision),
                world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                actor_id=old.actor_id, ruleset_version=context.ruleset_version,
                expected_revision=old.revision, plan=blocked,
            ))]
        if not events:
            return self._empty(
                state, context, outcome="rule_required", reason="npc_plan_execution_not_resolved",
                interruption=Interruption(kind="rule_required", tick=state.current_tick,
                                          reason_code="npc_plan_execution_not_resolved", reference_id=plan_id),
            )
        if any(isinstance(event, TimeAdvancedEvent) for event in events):
            raise ValueError("NPC plan execution must use the shared world clock.")
        resolution = RuleResolution(
            events=events, elapsed_ticks=0, ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(status="succeeded", code="npc_plan_execution_resolved", message="An NPC plan transition was recorded."),
        )
        self._validate_rule_batch(state, resolution)
        return self._resolved(state, context, resolution, outcome="advanced", boundary="npc_plan_execution_resolved",
                              interruption=None, continuation=continuation)
