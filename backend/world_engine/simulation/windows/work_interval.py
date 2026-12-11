"""Determine exact work, study and rest boundaries before planning a window."""

from dataclasses import dataclass
from uuid import UUID

from world_engine.domain.work_shift import WorkShiftTerms
from ..contracts import Interruption, SimulationResolution, WorkPurchaseAffordabilityReceipt


@dataclass(frozen=True, slots=True)
class WorkInterval:
    work_terms: WorkShiftTerms | None = None
    work_account_id: UUID | None = None
    work_location_id: UUID | None = None
    next_work_shift_tick: int | None = None
    next_work_rest_tick: int | None = None
    next_work_rest_duration: int | None = None
    next_routine_study_tick: int | None = None
    between_work_shifts: bool = False
    work_shift_due: bool = False
    split_work_shift: bool = False


class WorkIntervalPlanner:
    def _plan_work_interval(self, state, plan, context) -> WorkInterval | SimulationResolution:
        work_terms: WorkShiftTerms | None = None
        work_account_id: UUID | None = None
        work_location_id: UUID | None = None
        next_work_shift_tick: int | None = None
        next_work_rest_tick: int | None = None
        next_work_rest_duration: int | None = None
        next_routine_study_tick: int | None = None
        between_work_shifts = False
        work_shift_due = False
        split_work_shift = False
        if plan.activity == "work":
            work_details = self._routine_work_details(state, plan)
            if isinstance(work_details, str):
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state, context, outcome="stopped", reason=work_details,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code=work_details, subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id if plan.work_schedule else None,
                    ),
                )
            work_terms, work_account_id, work_location_id = work_details
            assert plan.work_schedule is not None
            wage_account = state.resources[work_account_id]
            purchase_target = plan.work_schedule.purchase_target
            if purchase_target is not None:
                try:
                    quote = self._work_purchase_quote(
                        state, purchase_target, actor_id=plan.actor_id, workplace_id=work_location_id,
                        wage_resource_id=wage_account.resource_id,
                    )
                except ValueError:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state, context, outcome="stopped", reason="work_purchase_target_unavailable",
                        interruption=Interruption(
                            kind="rule_required", tick=state.current_tick,
                            reason_code="work_purchase_target_unavailable", subject_id=plan.actor_id,
                            reference_id=purchase_target.listing_id,
                        ),
                    )
                if wage_account.balance >= quote:
                    routine = self._resolve_npc_routine(state, plan, context)
                    if routine is not None:
                        return routine
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state, context, outcome="completed", reason="work_purchase_target_affordable",
                        work_purchase_affordability=WorkPurchaseAffordabilityReceipt(
                            listing_id=purchase_target.listing_id,
                            quantity=purchase_target.quantity,
                            currency_resource_id=purchase_target.currency_resource_id,
                            total_price_minor=quote,
                            wage_balance=wage_account.balance,
                            confirmed_tick=state.current_tick,
                        ),
                    )
            if (
                plan.work_schedule.balance_target is not None
                and wage_account.balance >= plan.work_schedule.balance_target
            ):
                routine = self._resolve_npc_routine(state, plan, context)
                if routine is not None:
                    return routine
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state, context, outcome="completed", reason="work_balance_target_reached",
                )
            cadence_ticks = plan.work_schedule.repeat_every_days * state.calendar.day_seconds
            if cadence_ticks < work_terms.duration_seconds:
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state, context, outcome="stopped", reason="work_schedule_overlapping_shifts",
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code="work_schedule_overlapping_shifts", subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id,
                    ),
                )
            if plan.routine_study_schedule is not None:
                study_schedule = plan.routine_study_schedule
                first_study_end = study_schedule.first_study_tick + study_schedule.duration_seconds
                first_next_shift = plan.work_schedule.first_shift_tick + cadence_ticks
                if (
                    study_schedule.first_study_tick < plan.work_schedule.first_shift_tick + work_terms.duration_seconds
                    or first_study_end > first_next_shift
                    or first_study_end > plan.target_tick
                ):
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state, context, outcome="stopped", reason="routine_study_schedule_invalid",
                        interruption=Interruption(
                            kind="rule_required", tick=state.current_tick,
                            reason_code="routine_study_schedule_invalid", subject_id=plan.actor_id,
                            reference_id=plan.work_schedule.assignment_id,
                        ),
                    )
                next_routine_study_tick = self._next_routine_study_tick(
                    state.current_tick,
                    first_study_tick=study_schedule.first_study_tick,
                    cadence_ticks=cadence_ticks,
                )
                if (next_routine_study_tick is not None
                    and next_routine_study_tick + study_schedule.duration_seconds > plan.target_tick):
                    next_routine_study_tick = None
            next_work_shift_tick, schedule_error = self._next_routine_work_tick(
                state.current_tick,
                first_shift_tick=plan.work_schedule.first_shift_tick,
                cadence_ticks=cadence_ticks,
                shift_duration=work_terms.duration_seconds,
            )
            if schedule_error is not None:
                self._reject_unconsumed_decisions(context)
                return self._empty(
                    state, context, outcome="stopped", reason=schedule_error,
                    interruption=Interruption(
                        kind="boundary", tick=state.current_tick,
                        reason_code=schedule_error, subject_id=plan.actor_id,
                        reference_id=plan.work_schedule.assignment_id,
                    ),
                )
            if (
                next_work_shift_tick is not None
                and (next_work_shift_tick >= plan.target_tick
                     or next_work_shift_tick + work_terms.duration_seconds > plan.target_tick)
            ):
                # There is not enough time to finish the next registered shift.
                # Let the fixed plan deadline close the job without beginning
                # or paying for an incomplete shift.
                next_work_shift_tick = None
            if next_work_shift_tick is not None and state.current_tick < next_work_shift_tick:
                rest_plan = self._routine_work_rest_plan(
                    state, plan.actor_id, next_work_shift_tick,
                )
                if rest_plan is not None:
                    next_work_rest_tick, next_work_rest_duration = rest_plan
            between_work_shifts = (
                next_work_shift_tick is None
                or state.current_tick < next_work_shift_tick
            )
            work_shift_due = (
                next_work_shift_tick is not None
                and state.current_tick == next_work_shift_tick
            )
            if next_work_shift_tick == state.current_tick and work_terms is not None:
                # Keep the ordinary atomic rule when its full interval is quiet.
                # A leased shift can commit attendance and share the clock with
                # independent world events inside the interval.
                shift_end = state.current_tick + work_terms.duration_seconds
                if shift_end > 2**63 - 1:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state, context, outcome="stopped", reason="work_shift_tick_overflow",
                        interruption=Interruption(
                            kind="rule_required", tick=state.current_tick,
                            reason_code="work_shift_tick_overflow", subject_id=plan.actor_id,
                            reference_id=plan.work_schedule.assignment_id,
                        ),
                    )
                interior = self._next_external_boundary(
                    state, shift_end - 1, actor_id=plan.actor_id,
                    externally_controlled_actor_ids=context.externally_controlled_actor_ids,
                    include_meeting_start=context.allow_autonomous_meeting_attendance,
                )
                interior = self._with_npc_work_boundary(state, shift_end - 1, plan, context, interior)
                if context.work_job_id is not None:
                    interior = self._with_npc_routine_boundary(state, shift_end - 1, plan, context, interior)
                if interior is not None and interior[0] > state.current_tick and context.work_job_id is None:
                    self._reject_unconsumed_decisions(context)
                    return self._empty(
                        state, context, outcome="stopped", reason="work_shift_boundary_required",
                        interruption=Interruption(
                            kind="boundary", tick=interior[0],
                            reason_code="work_shift_boundary_required",
                            subject_id=interior[3], reference_id=interior[2],
                        ),
                    )
                split_work_shift = interior is not None and interior[0] > state.current_tick
        return WorkInterval(
            work_terms=work_terms,
            work_account_id=work_account_id,
            work_location_id=work_location_id,
            next_work_shift_tick=next_work_shift_tick,
            next_work_rest_tick=next_work_rest_tick,
            next_work_rest_duration=next_work_rest_duration,
            next_routine_study_tick=next_routine_study_tick,
            between_work_shifts=between_work_shifts,
            work_shift_due=work_shift_due,
            split_work_shift=split_work_shift,
        )
