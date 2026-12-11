"""Planning."""

from __future__ import annotations

from uuid import UUID, uuid5
from world_engine.agents import AmbiguousGoalPriority
from world_engine.domain import LifeEndedEvent, WorldState
from .work_interval import WorkIntervalPlanner
from world_engine.domain.work_shift_events import WorkShiftPaidEvent
from world_engine.domain.npc_attendance import plan_npc_attendance_start
from world_engine.domain.travel_journeys import active_travel_journey, travel_resolution_schedule_id
from world_engine.domain.reducers import apply_event
from world_engine.rules.contracts import RuleContext
from world_engine.rules.engine import RULES_VERSION
from world_engine.rules.contracts import RestIntent, TrainIntent, WaitIntent, WorkShiftIntent
from ..contracts import (
    Interruption,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
    WorkPurchaseAffordabilityReceipt,
    WorldAdvancePlan,
)
from ..npc_work_schedule import NpcWorkTransition, npc_work_transition
from ..npc_routine_schedule import npc_routine_candidate


class PlanningHandlers(WorkIntervalPlanner):
    def plan_window(
        self,
        state: WorldState,
        plan: SimulationPlan,
        context: SimulationContext,
    ) -> SimulationResolution:
        """Plan the next bounded interval and return a pure, replayable proposal."""

        if isinstance(plan, WorldAdvancePlan):
            return self._plan_world_advance(state, plan, context)

        commitment_guard = self._player_commitment_guard_enabled(state, plan, context)
        if plan.consumption is not None and state.current_tick == plan.target_tick:
            self._reject_unconsumed_decisions(context)
            return self._empty(state, context, outcome="completed", reason="consumption_committed")

        due_now = self._next_external_boundary(
            state, state.current_tick, actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_player_commitments=commitment_guard,
            include_current_commitments=(
                commitment_guard and state.current_tick not in context.handled_commitment_ticks
            ),
        )
        if due_now is not None:
            _tick, reason, reference_id, subject_id = due_now
            if reason == "player_commitment_boundary":
                return self._player_commitment_conflict_gate(state, plan, context)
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
                            kind="rule_required",
                            tick=state.current_tick,
                            reason_code="scheduled_event_overdue_reconciliation_required",
                            reference_id=scheduled.id,
                        ),
                    )
                if scheduled.phase == "decision" and not self._scheduled_handler_supported(scheduled):
                    return self._decision_gate(
                        state, context, self._scheduled_decision_request(state, context, scheduled), continuation=plan
                    )
                return self._resolve_scheduled_event(state, scheduled, context, plan)
            return self._resolve_current_lifespan_boundary(state, context, subject_id, plan)

        succession_request = self._pending_succession_request(state, context)
        if succession_request is not None:
            return self._decision_gate(state, context, succession_request, continuation=plan)
        vacancy_resolution = self.resolve_autonomous_vacancy(state, plan, context)
        if vacancy_resolution is not None:
            return vacancy_resolution
        if context.work_job_id is not None and context.allow_npc_routine_mobility:
            work = npc_work_transition(state, excluded_actor_ids=self._npc_routine_exclusions(plan, context))
            if work is not None:
                self._reject_unconsumed_decisions(context)
                return self._resolve_npc_work(state, plan, context, work)
        attendance = next((row for row in state.npc_attendance if row.work_job_id is not None
                           and row.work_job_id == context.work_job_id), None)
        if attendance is not None:
            return self._advance_attended_work(state, plan, context, attendance)
        meeting_resolution = self.resolve_autonomous_meeting_attendance(state, plan, context)
        if meeting_resolution is not None:
            return meeting_resolution

        actor = state.entities.get(plan.actor_id)
        if actor is None or actor.kind not in {"character", "person"}:
            raise ValueError("Long-action actor must be a character in the current state.")
        if plan.exploration is not None and actor.status != "active":
            self._reject_unconsumed_decisions(context)
            return self._stop_exploration(state, plan, context, "explorer_unavailable")
        if actor.status in {"dead", "retired"}:
            raise ValueError(f"A {actor.status} character cannot act.")
        if actor.status == "incapacitated":
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state, context, outcome="stopped", reason="actor_incapacitated",
                interruption=Interruption(kind="boundary", tick=state.current_tick,
                                          reason_code="actor_incapacitated", subject_id=actor.id),
            )
        if plan.consumption is not None:
            return self._execute_exact_consumption(state, plan, context)
        if plan.target_tick < state.current_tick:
            raise ValueError("Long-action target_tick cannot precede the current world tick.")
        if plan.started_tick is not None and plan.started_tick > state.current_tick:
            raise ValueError("Long-action started_tick cannot be in the future.")
        if plan.exploration is not None:
            return self._advance_exploration(state, plan, context, actor)
        if self._stop_satisfied(state, plan.stop_conditions):
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state,
                context,
                outcome="stopped",
                reason="stop_condition_already_satisfied",
                interruption=Interruption(kind="stop_condition", tick=state.current_tick, reason_code="stop_condition_already_satisfied", subject_id=plan.actor_id),
            )

        work = self._plan_work_interval(state, plan, context)
        if isinstance(work, SimulationResolution):
            return work

        journey = next((row for row in state.travel_journeys
                        if row.actor_id == plan.actor_id and row.status == "in_transit"), None)
        if context.itinerary_auto_care and journey is not None:
            if context.itinerary_journey_id != journey.journey_id or journey.route_id != plan.route_id:
                self._reject_unconsumed_decisions(context)
                reason = "itinerary_auto_care_journey_mismatch"
                return self._empty(
                    state, context, outcome="stopped", reason=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code=reason, subject_id=plan.actor_id,
                        reference_id=journey.journey_id,
                    ),
                )
        if journey is not None and plan.activity == "travel" and journey.route_id == plan.route_id:
            return self._advance_travel_journey(state, plan, context, journey)

        if plan.target_tick == state.current_tick:
            may_close = plan.activity in {"work", "study", "wait"} or (
                plan.activity == "rest" and plan.started_tick is not None and plan.started_tick < state.current_tick
            )
            if may_close:
                routine = self._resolve_npc_routine(state, plan, context)
                if routine is not None:
                    return routine
            self._reject_unconsumed_decisions(context)
            if plan.activity == "rest" and plan.started_tick is not None and plan.started_tick < state.current_tick:
                # An annual decision can be resolved at the exact terminal
                # tick after the final rest slice has already committed. That
                # resumed lease may now close normally without starting a
                # second rest interval.
                return self._empty(state, context, outcome="completed", reason="target_reached")
            if plan.activity in {"travel", "produce", "eat", "drink", "rest"}:
                reason = f"{plan.activity}_not_started_before_target"
                return self._empty(
                    state,
                    context,
                    outcome="rule_required",
                    reason=reason,
                    interruption=Interruption(
                        kind="rule_required",
                        tick=state.current_tick,
                        reason_code=reason,
                        subject_id=plan.actor_id,
                    ),
                )
            return self._empty(state, context, outcome="completed", reason="target_reached")

        # A queued explicit move preserves the player's chosen action. The
        # journey still checks departure eligibility and advances through all
        # normal world and survival boundaries.
        if plan.depart_immediately:
            return self._depart_travel_journey(state, plan, context)
        if plan.stationary_only:
            return self._advance_stationary_action(state, plan, context, journey)

        food_resource = self._food_resource(state)
        water_resource = self._water_resource(state)
        food_stock_available = bool(self._food_stock_accounts(state, plan.actor_id, food_resource))
        water_stock_available = bool(self._food_stock_accounts(state, plan.actor_id, water_resource))
        try:
            # The explicit routine schedule owns the due work decision. Ask
            # AgentPolicy only whether critical self-care is needed; ordinary
            # player goals cannot replace an authorized paid shift.
            requested_activity = "wait" if plan.activity == "work" else plan.activity
            decision = self.agent_policy.choose(
                state,
                plan.actor_id,
                requested_activity,
                food_available=food_stock_available,
                water_available=water_stock_available,
            )
        except AmbiguousGoalPriority as conflict:
            request = self._goal_conflict_request(state, context, plan.actor_id, conflict.goal_ids)
            return self._decision_gate(state, context, request, continuation=plan)

        activity = decision.activity
        if activity == "eat" and not food_stock_available:
            activity = "wait"
        if activity == "drink" and not water_stock_available:
            activity = "wait"
        proactive_rest_due = (
            work.next_work_rest_tick is not None
            and state.current_tick == work.next_work_rest_tick
            and work.next_work_rest_duration is not None
        )
        if work.work_shift_due:
            if activity in {"eat", "drink", "rest"}:
                self._reject_unconsumed_decisions(context)
                reason = "work_shift_self_care_required"
                return self._empty(
                    state, context, outcome="stopped", reason=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code=reason, subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id if plan.work_schedule else None,
                    ),
                )
            activity = "work"
            if work.split_work_shift:
                blocked = any(row.assignment_id == plan.work_schedule.assignment_id and (
                    row.work_job_id is None or row.worked_through_tick != row.starts_at_tick
                ) for row in state.npc_attendance)
                if blocked:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(state, context, outcome="stopped", reason="work_slot_already_in_progress")
                attendance = plan_npc_attendance_start(state, plan.work_schedule.assignment_id, work_job_id=context.work_job_id)
                if attendance is None:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(state, context, outcome="stopped", reason="work_shift_unavailable")
                self._reject_unconsumed_decisions(context)
                return self._resolve_npc_work(state, plan, context, NpcWorkTransition("started", attendance))
        elif proactive_rest_due and activity == "wait":
            activity = "rest"
        routine_study_attending = (
            not work.work_shift_due
            and not proactive_rest_due
            and work.next_routine_study_tick == state.current_tick
            and plan.routine_study_schedule is not None
            and activity == "wait"
        )
        if routine_study_attending:
            activity = "study"
        if activity == "eat" and "do_not_eat" in plan.constraints:
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state,
                context,
                outcome="stopped",
                reason="plan_constraint_do_not_eat",
                interruption=Interruption(kind="stop_condition", tick=state.current_tick, reason_code="plan_constraint_do_not_eat", subject_id=plan.actor_id),
            )
        if activity == "drink" and "do_not_drink" in plan.constraints:
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state,
                context,
                outcome="stopped",
                reason="plan_constraint_do_not_drink",
                interruption=Interruption(kind="stop_condition", tick=state.current_tick, reason_code="plan_constraint_do_not_drink", subject_id=plan.actor_id),
            )
        if activity == "rest" and "do_not_rest" in plan.constraints:
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state,
                context,
                outcome="stopped",
                reason="plan_constraint_do_not_rest",
                interruption=Interruption(kind="stop_condition", tick=state.current_tick, reason_code="plan_constraint_do_not_rest", subject_id=plan.actor_id),
            )

        if activity == "travel" and plan.route_id is not None and callable(
            getattr(self.rule_engine, "evaluate_travel_departure", None)
        ):
            return self._depart_travel_journey(state, plan, context)

        if activity == "work" and plan.work_schedule is not None and work.work_terms is not None:
            action = (
                WorkShiftIntent(assignment_id=plan.work_schedule.assignment_id),
                work.work_terms.duration_seconds,
                True,
            )
        elif routine_study_attending and plan.routine_study_schedule is not None:
            action = (
                TrainIntent(
                    skill_id=plan.routine_study_schedule.skill_id,
                    duration_ticks=plan.routine_study_schedule.duration_seconds,
                ),
                plan.routine_study_schedule.duration_seconds,
                True,
            )
        elif proactive_rest_due and activity == "rest" and work.next_work_rest_duration is not None:
            action = (
                RestIntent(duration_ticks=work.next_work_rest_duration),
                work.next_work_rest_duration,
                False,
            )
        else:
            action = self._action(state, plan, activity, food_resource, water_resource)
        if isinstance(action, SimulationResolution):
            self._reject_unconsumed_decisions(context)
            return action
        if action is None:
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason=f"activity_{activity}_has_no_registered_rule",
                interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code=f"activity_{activity}_has_no_registered_rule", subject_id=plan.actor_id),
            )
        intent, natural_duration, one_shot = action
        splittable_for_routine = not one_shot and activity in {"wait", "rest"}
        if splittable_for_routine or work.work_shift_due or activity == "study":
            protected_interval = None
            if work.next_work_shift_tick is not None and work.work_terms is not None:
                protected_interval = (work.next_work_shift_tick, work.next_work_shift_tick + work.work_terms.duration_seconds)
            elif activity == "study" and natural_duration is not None:
                # Training awards experience per registered action. A fresh
                # commute must not create a new arrival inside that interval.
                training_end = min(
                    plan.target_tick,
                    state.current_tick + min(natural_duration, context.max_step_ticks, self.policy.max_macro_step_seconds),
                )
                protected_interval = (state.current_tick, training_end)
            routine = self._resolve_npc_routine(state, plan, context, protected_interval=protected_interval)
            if routine is not None:
                return routine

        remaining_plan_ticks = plan.target_tick - state.current_tick
        requested_action_exceeds_window = (
            natural_duration is not None
            and natural_duration > remaining_plan_ticks
            and activity == plan.activity
            and activity in {"eat", "drink"}
        )
        if natural_duration is not None and natural_duration > remaining_plan_ticks:
            if activity in {"eat", "drink"} and not requested_action_exceeds_window:
                # One-shot care cannot be truncated without changing its
                # registered rule. Use the remaining interval as a wait; it
                # still applies the survival rules and cannot cross the target.
                activity = "wait"
                intent = WaitIntent(duration_ticks=remaining_plan_ticks)
                natural_duration = remaining_plan_ticks
                one_shot = False

        horizon = min(
            plan.target_tick,
            state.current_tick + context.max_step_ticks,
            state.current_tick + self.policy.max_macro_step_seconds,
            state.current_tick + 30 * state.calendar.day_seconds,
        )
        external_horizon = horizon
        if natural_duration is not None:
            action_horizon = min(plan.target_tick, state.current_tick + natural_duration)
            if activity == "work" and action_horizon > state.current_tick:
                # WorkShiftIntent owns an atomic registered interval. Future
                # events strictly inside the shift are handled by the preflight
                # above; a boundary exactly at shift completion is resolved in
                # the next window after this one exact settlement.
                external_horizon = action_horizon - 1
            elif routine_study_attending and action_horizon > state.current_tick:
                # Resolve earlier system boundaries before this exact session;
                # a missed window is not resumed or credited later.
                external_horizon = action_horizon - 1
            elif activity in {"travel", "produce"} or one_shot:
                external_horizon = action_horizon
            else:
                external_horizon = min(horizon, action_horizon)
        stationary_journey = active_travel_journey(state, plan.actor_id) if activity in {"rest", "eat", "drink", "wait"} else None
        external = self._next_external_boundary(
            state,
            external_horizon,
            actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_player_commitments=commitment_guard,
            deferred_travel_schedule_id=travel_resolution_schedule_id(stationary_journey.journey_id) if stationary_journey else None,
            include_meeting_start=context.allow_autonomous_meeting_attendance
            and activity in {"wait", "study", "rest"} and not one_shot,
        )
        external = self._with_npc_work_boundary(state, external_horizon, plan, context, external)
        autonomous_vacancy_tick = None
        actor_care_tick = None
        if (plan.activity in {"study", "rest", "wait"} or work.between_work_shifts) and not one_shot:
            candidate = self._next_actor_self_care_boundary(
                state,
                plan.actor_id,
                food_available=food_stock_available,
                water_available=water_stock_available,
            )
            if candidate is not None and state.current_tick < candidate <= external_horizon:
                actor_care_tick = candidate
        if actor_care_tick is not None and actor_care_tick > horizon:
            actor_care_tick = None
        if work.between_work_shifts and work.next_work_shift_tick is not None:
            if (
                activity == "wait"
                and work.next_work_rest_tick is not None
                and state.current_tick < work.next_work_rest_tick < work.next_work_shift_tick
                and work.next_work_rest_tick <= external_horizon
                and (external is None or work.next_work_rest_tick < external[0])
            ):
                external = (
                    work.next_work_rest_tick,
                    "routine_work_rest_start",
                    None,
                    plan.actor_id,
                )
            if (
                not one_shot
                and work.next_work_shift_tick <= external_horizon
                and (external is None or work.next_work_shift_tick < external[0])
            ):
                external = (
                    work.next_work_shift_tick,
                    "routine_work_shift_start",
                    None,
                    plan.actor_id,
                )
        if (
            work.between_work_shifts
            and activity == "wait"
            and not one_shot
            and work.next_routine_study_tick is not None
            and state.current_tick < work.next_routine_study_tick <= external_horizon
            and (external is None or work.next_routine_study_tick < external[0])
        ):
            external = (
                work.next_routine_study_tick,
                "routine_work_study_start",
                None,
                plan.actor_id,
            )
        if work.between_work_shifts:
            stop_boundary = self._next_background_stop_boundary(state, plan.stop_conditions)
            if (
                stop_boundary is not None
                and state.current_tick < stop_boundary <= external_horizon
                and (external is None or stop_boundary < external[0])
            ):
                external = (stop_boundary, "stop_condition_boundary", None, plan.actor_id)
        safe_for_vacancy_boundary = (
            context.allow_autonomous_vacancy
            and not one_shot
            and activity in {"wait", "study", "rest"}
            and (
                plan.activity in {"wait", "study", "rest"}
                or plan.activity == "work" and work.between_work_shifts
            )
        )
        if safe_for_vacancy_boundary:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            action_limit = min(horizon, plan.target_tick)
            if natural_duration is not None:
                action_limit = min(action_limit, state.current_tick + natural_duration)
            candidate = next_vacancy_year_boundary(state, action_limit)
            if candidate is not None and (external is None or candidate < external[0]):
                autonomous_vacancy_tick = candidate
                horizon = min(horizon, candidate)
                # Later world/schedule boundaries are re-read after the annual
                # review. Advancing directly to them would cross the exact
                # year tick before the decision gate gets its turn.
                external = None
                if actor_care_tick is not None and actor_care_tick > candidate:
                    actor_care_tick = None
        routine_tick = None
        if splittable_for_routine:
            routine_tick = self._next_npc_routine_tick(state, min(horizon, external_horizon), plan, context)
            if routine_tick is not None and (
                external is not None and external[0] <= routine_tick
                or actor_care_tick is not None and actor_care_tick < routine_tick
            ):
                routine_tick = None
            if routine_tick is not None:
                horizon = routine_tick
                external = None
                if actor_care_tick is not None and actor_care_tick > routine_tick:
                    actor_care_tick = None
        if external is not None and (actor_care_tick is None or external[0] <= actor_care_tick):
            boundary_tick, reason, reference_id, subject_id = external
            if boundary_tick <= state.current_tick:
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state,
                    context,
                    outcome="rule_required",
                    reason=reason,
                    interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code=reason, subject_id=subject_id, reference_id=reference_id),
                )
            # Do not run an action over a due system event or a lifetime boundary.
            # Commit clock progress to the exact boundary, then let the worker
            # process it before asking for another action proposal.
            return self._advance_to_boundary(state, plan, context, boundary_tick, reason, reference_id, subject_id, activity)

        if (
            work.between_work_shifts
            and work.next_work_shift_tick is not None
            and one_shot
            and natural_duration is not None
            and state.current_tick + natural_duration > work.next_work_shift_tick
        ):
            # Atomic eat/drink care cannot be cut at a work start. Preserve the
            # authorized time exactly and let the player resolve the urgent
            # need or choose a new start time.
            self._reject_unconsumed_decisions(context)
            reason = "work_shift_self_care_required"
            return self._empty(
                state, context, outcome="stopped", reason=reason,
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code=reason, subject_id=plan.actor_id,
                    reference_id=plan.work_schedule.assignment_id if plan.work_schedule else None,
                ),
            )


        if actor_care_tick is not None:
            # Keep the already selected adaptive action active through its first
            # stocked food/water policy boundary. Replanning after that tick lets
            # AgentPolicy select the matching care action without erasing study
            # progress or crossing a competing event horizon.
            action_ticks = actor_care_tick - state.current_tick
            if activity == "rest" and action_ticks < 60:
                activity = "wait"
                intent = WaitIntent(duration_ticks=action_ticks)
            else:
                intent = self._with_duration(intent, action_ticks)
            natural_duration = action_ticks

        if requested_action_exceeds_window:
            self._reject_unconsumed_decisions(context)
            reason = f"{activity}_exceeds_requested_window"
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason=reason,
                interruption=Interruption(
                    kind="rule_required",
                    tick=state.current_tick,
                    reason_code=reason,
                    subject_id=plan.actor_id,
                ),
            )

        # A route and a recipe are atomic registered actions. They may take longer
        # than the normal macro cap, but may never cross the command target, a due
        # event, or a known lifespan boundary.
        if natural_duration is not None:
            if natural_duration <= 0:
                raise ValueError("Registered action duration must be positive.")
            if activity in {"travel", "produce"}:
                action_end = state.current_tick + natural_duration
                if action_end > plan.target_tick:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state,
                        context,
                        outcome="rule_required",
                        reason=f"{activity}_exceeds_requested_window",
                        interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code=f"{activity}_exceeds_requested_window", subject_id=plan.actor_id),
                    )
            elif not one_shot and natural_duration > horizon - state.current_tick:
                available_ticks = horizon - state.current_tick
                if available_ticks <= 0:
                    return self._empty(state, context, outcome="completed", reason="target_reached")
                if activity == "rest" and available_ticks < 60:
                    slice_end = state.current_tick + available_ticks
                    routine_split = routine_tick == slice_end and plan.target_tick - state.current_tick >= 60
                    if (
                        activity == plan.activity and autonomous_vacancy_tick != slice_end and not routine_split
                        and not self._recent_hosted_trip_during_rest(state, plan, context)
                    ):
                        self._reject_unconsumed_decisions(context)
                        reason = "rest_below_minimum_duration"
                        return self._empty(
                            state,
                            context,
                            outcome="rule_required",
                            reason=reason,
                            interruption=Interruption(
                                kind="rule_required",
                                tick=state.current_tick,
                                reason_code=reason,
                                subject_id=plan.actor_id,
                            ),
                        )
                    # RestIntent has a 60-second minimum. A shorter incidental
                    # rest slice becomes a bounded wait, preserving survival
                    # checks and the original plan target. The same conversion
                    # handles a sub-minute governance or routine boundary without
                    # discarding the already-authorized rest window.
                    activity = "wait"
                    intent = WaitIntent(duration_ticks=available_ticks)
                    natural_duration = available_ticks
                else:
                    natural_duration = available_ticks
                    intent = self._with_duration(intent, natural_duration)

        action_end = state.current_tick + (natural_duration or 0)
        for condition in plan.stop_conditions:
            stop_boundary = self._stop_boundary(state, condition, activity, plan, natural_duration)
            if stop_boundary is not None and stop_boundary < action_end:
                if stop_boundary <= state.current_tick:
                    return self._empty(
                        state,
                        context,
                        outcome="stopped",
                        reason="stop_condition_already_satisfied",
                        interruption=Interruption(kind="stop_condition", tick=state.current_tick, reason_code="stop_condition_already_satisfied", subject_id=condition.subject_id),
                    )
                if routine_study_attending:
                    # The exact recurring session was interrupted before its
                    # authorized duration. Advance to the interrupt without
                    # invoking the training rule or crediting attendance.
                    intent = WaitIntent(duration_ticks=stop_boundary - state.current_tick)
                    activity = "wait"
                    routine_study_attending = False
                    one_shot = False
                else:
                    intent = self._with_duration(intent, stop_boundary - state.current_tick)
                natural_duration = stop_boundary - state.current_tick
                action_end = stop_boundary

        self._reject_unconsumed_decisions(context)
        slice_command_id = uuid5(
            context.command_id,
            f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:{activity}:{intent.kind}",
        )
        rule_context = RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=slice_command_id,
            actor_id=plan.actor_id,
            ruleset_version=context.ruleset_version or RULES_VERSION,
            simulation_command_id=context.command_id,
            continuous_training=activity == "study" and (
                plan.activity == "study" or routine_study_attending
            ),
        )
        is_paid_work_shift = plan.activity == "work" and activity == "work"
        if is_paid_work_shift:
            # The repository validates a paid work batch by replaying the
            # canonical action.work_shift command. Keep its command identity
            # and event list exactly equal to one ordinary RuleEngine call.
            rule_context = rule_context.model_copy(update={"command_id": context.command_id})
            resolution = self.rule_engine.evaluate(state, intent, rule_context)
        else:
            background_choices = self.agent_policy.choose_background(
                state,
                food_resource_id=food_resource,
                exclude_actor_ids=frozenset({plan.actor_id}),
            )
            world_action = getattr(self.rule_engine, "evaluate_world_action", None)
            resolution = (
                world_action(state, intent, rule_context, background_choices)
                if callable(world_action)
                else self.rule_engine.evaluate(state, intent, rule_context)
            )
        self._validate_rule_batch(state, resolution)
        to_tick = state.current_tick + resolution.elapsed_ticks
        if to_tick > plan.target_tick:
            raise RuntimeError("RuleEngine returned an event batch beyond the requested target tick.")
        if natural_duration is not None and to_tick > state.current_tick + natural_duration:
            raise RuntimeError("RuleEngine elapsed time exceeds the registered activity duration.")
        if resolution.outcome.code == "lifespan_expired":
            expired_ids = {
                event.entity_id for event in resolution.events if isinstance(event, LifeEndedEvent)
            }
            actor_expired = plan.actor_id in expired_ids
            return self._resolved(
                state,
                context,
                resolution,
                outcome="stopped" if actor_expired else "advanced",
                boundary="actor_lifespan_expired" if actor_expired else "npc_lifespan_expired",
                interruption=(
                    Interruption(kind="boundary", tick=to_tick, reason_code="actor_lifespan_expired", subject_id=plan.actor_id)
                    if actor_expired else None
                ),
                continuation=None if actor_expired else self._continuation(plan, to_tick),
            )
        if resolution.outcome.code in {"survival_pressure", "died_of_deprivation"}:
            return self._resolved(
                state,
                context,
                resolution,
                outcome="stopped",
                boundary=resolution.outcome.code,
                interruption=Interruption(kind="rule_required", tick=to_tick, reason_code=resolution.outcome.code, subject_id=plan.actor_id),
            )
        for condition in plan.stop_conditions:
            if self._stop_satisfied_after(state, resolution.events, condition):
                interruption = Interruption(kind="stop_condition", tick=to_tick, reason_code="stop_condition_reached", subject_id=condition.subject_id)
                return self._resolved(
                    state,
                    context,
                    resolution,
                    outcome="stopped",
                    boundary="stop_condition",
                    interruption=interruption,
                    continuation=None,
                )

        if resolution.interruptions:
            first = resolution.interruptions[0]
            interruption = Interruption(
                kind="boundary",
                tick=first.at_tick if first.at_tick is not None else to_tick,
                reason_code=first.code,
                subject_id=plan.actor_id,
            )
            return self._resolved(state, context, resolution, outcome="stopped", boundary=first.code, interruption=interruption)

        if resolution.outcome.status in {"failed", "rejected"}:
            if is_paid_work_shift:
                reason = f"work_shift_{resolution.outcome.code}"
                return self._resolved(
                    state, context, resolution, outcome="stopped", boundary=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=to_tick, reason_code=reason,
                        subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id if plan.work_schedule else None,
                    ),
                )
            return self._resolved(
                state,
                context,
                resolution,
                outcome="stopped",
                boundary=resolution.outcome.code,
                interruption=Interruption(kind="rule_required", tick=to_tick, reason_code=resolution.outcome.code, subject_id=plan.actor_id),
            )

        if is_paid_work_shift:
            paid_event = next((event for event in resolution.events if isinstance(event, WorkShiftPaidEvent)), None)
            if paid_event is None:
                reason = "work_shift_not_paid"
                return self._resolved(
                    state, context, resolution, outcome="stopped", boundary=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=to_tick, reason_code=reason,
                        subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id if plan.work_schedule else None,
                    ),
                )
            balance_target = plan.work_schedule.balance_target if plan.work_schedule is not None else None
            worker_balance_after = paid_event.plan.ledger_entries[0].balance_after
            pending_at_completion = self._next_external_boundary(
                state, to_tick, actor_id=plan.actor_id,
                externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            )
            pending_at_completion = self._with_npc_work_boundary(state, to_tick, plan, context, pending_at_completion)
            vacancy_due_after_shift = False
            if context.allow_autonomous_vacancy:
                from ..autonomous_vacancy import next_vacancy_year_boundary

                vacancy_tick = next_vacancy_year_boundary(state, to_tick)
                vacancy_due_after_shift = vacancy_tick is not None and vacancy_tick <= to_tick
            same_tick_boundary_pending = (
                pending_at_completion is not None
                and pending_at_completion[0] == to_tick
            ) or vacancy_due_after_shift
            settled_state = None
            if not same_tick_boundary_pending and self._npc_routine_hosted(context) and any(
                "routine_mobility" in entity.components for entity in state.entities.values()
            ):
                settled_state = state
                for event in resolution.events:
                    settled_state = apply_event(settled_state, event)
                same_tick_boundary_pending = npc_routine_candidate(
                    settled_state, excluded_actor_ids=self._npc_routine_exclusions(plan, context),
                ) is not None
            if (
                not same_tick_boundary_pending
                and balance_target is not None
                and worker_balance_after >= balance_target
            ):
                return self._resolved(
                    state, context, resolution, outcome="completed",
                    boundary="work_balance_target_reached", interruption=None,
                )
            purchase_target = plan.work_schedule.purchase_target if plan.work_schedule is not None else None
            if not same_tick_boundary_pending and purchase_target is not None:
                if settled_state is None:
                    settled_state = state
                    for event in resolution.events:
                        settled_state = apply_event(settled_state, event)
                try:
                    purchase_quote = self._work_purchase_quote(
                        settled_state, purchase_target, actor_id=plan.actor_id,
                        workplace_id=work.work_location_id,
                        wage_resource_id=settled_state.resources[work.work_account_id].resource_id,
                    )
                except ValueError:
                    return self._resolved(
                        state, context, resolution, outcome="stopped",
                        boundary="work_purchase_target_unavailable",
                        interruption=Interruption(
                            kind="rule_required", tick=to_tick,
                            reason_code="work_purchase_target_unavailable", subject_id=plan.actor_id,
                            reference_id=purchase_target.listing_id,
                        ),
                    )
                if settled_state.resources[work.work_account_id].balance >= purchase_quote:
                    return self._resolved(
                        state, context, resolution, outcome="completed",
                        boundary="work_purchase_target_affordable", interruption=None,
                        work_purchase_affordability=WorkPurchaseAffordabilityReceipt(
                            listing_id=purchase_target.listing_id,
                            quantity=purchase_target.quantity,
                            currency_resource_id=purchase_target.currency_resource_id,
                            total_price_minor=purchase_quote,
                            wage_balance=settled_state.resources[work.work_account_id].balance,
                            confirmed_tick=settled_state.current_tick,
                        ),
                    )
            if not same_tick_boundary_pending and to_tick >= plan.target_tick:
                return self._resolved(
                    state, context, resolution, outcome="completed",
                    boundary="target_reached", interruption=None,
                )
            return self._resolved(
                state, context, resolution, outcome="advanced",
                boundary=(
                    "work_shift_complete_pending_boundary"
                    if same_tick_boundary_pending else "work_shift_complete"
                ),
                interruption=None,
                continuation=self._continuation(plan, to_tick),
            )

        actor_policy_boundary_reached = actor_care_tick is not None and to_tick == actor_care_tick

        if plan.activity in {"travel", "produce"} and activity != plan.activity:
            if to_tick >= plan.target_tick:
                reason = f"{plan.activity}_not_started_before_target"
                return self._resolved(
                    state,
                    context,
                    resolution,
                    outcome="rule_required",
                    boundary=reason,
                    interruption=Interruption(
                        kind="rule_required",
                        tick=to_tick,
                        reason_code=reason,
                        subject_id=plan.actor_id,
                    ),
                )
            return self._resolved(
                state,
                context,
                resolution,
                outcome="advanced",
                boundary="incidental_care_before_atomic_action",
                interruption=Interruption(
                    kind="boundary",
                    tick=to_tick,
                    reason_code="incidental_care_completed",
                    subject_id=plan.actor_id,
                ),
                continuation=self._continuation(plan, to_tick),
            )

        requested_one_shot_completed = one_shot and activity == plan.activity
        target_reached = to_tick >= plan.target_tick
        if autonomous_vacancy_tick is not None and to_tick == autonomous_vacancy_tick:
            return self._resolved(
                state,
                context,
                resolution,
                outcome="advanced",
                boundary="autonomous_vacancy_year_boundary",
                interruption=None,
                continuation=self._continuation(plan, to_tick),
            )
        if routine_tick is not None and to_tick == routine_tick:
            return self._resolved(
                state, context, resolution, outcome="advanced", boundary="npc_routine_boundary",
                interruption=None, continuation=self._continuation(plan, state.current_tick),
            )
        if activity == "study" and target_reached and self._npc_routine_hosted(context) and any(
            "routine_mobility" in entity.components for entity in state.entities.values()
        ):
            studied_state = state
            for event in resolution.events:
                studied_state = apply_event(studied_state, event)
            if npc_routine_candidate(studied_state, excluded_actor_ids=self._npc_routine_exclusions(plan, context)) is not None:
                return self._resolved(
                    state, context, resolution, outcome="advanced", boundary="npc_routine_boundary",
                    interruption=None, continuation=self._continuation(plan, state.current_tick),
                )
        if requested_one_shot_completed or target_reached:
            outcome = "completed"
            continuation = None
            interruption = None
        else:
            outcome = "advanced"
            continuation = plan.model_copy(update={"started_tick": state.current_tick if plan.started_tick is None else plan.started_tick})
            interruption = Interruption(
                kind="boundary", tick=to_tick,
                reason_code=(
                    "actor_self_care_threshold" if actor_policy_boundary_reached
                    else "incidental_care_completed" if one_shot
                    else "action_step_complete"
                ),
                subject_id=plan.actor_id,
            )
        boundary = (
            f"{activity}_complete" if requested_one_shot_completed
            else "target_reached" if target_reached
            else "actor_self_care_threshold" if actor_policy_boundary_reached
            else "incidental_care_completed" if one_shot
            else "adaptive_step"
        )
        return self._resolved(
            state,
            context,
            resolution,
            outcome=outcome,
            boundary=boundary,
            interruption=interruption,
            continuation=continuation,
        )
