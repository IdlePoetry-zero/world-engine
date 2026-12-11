"""Advancement."""

from __future__ import annotations

from uuid import uuid5
from world_engine.domain import LifeEndedEvent
from world_engine.domain.models import TimeAdvancedEvent
from world_engine.domain.travel_journeys import TRAVEL_RESOLUTION_HANDLER_ID
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from world_engine.rules.engine import RULES_VERSION
from world_engine.rules.contracts import RestIntent, TrainIntent, WaitIntent
from ..contracts import Interruption


class AdvancementHandlers:
    def _advance_to_boundary(self, state, plan, context, tick, reason, reference, subject, activity, *, work_job_id=None):
        self._reject_unconsumed_decisions(context)
        duration = tick - state.current_tick
        if duration <= 0:
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason=reason,
                interruption=Interruption(kind="rule_required", tick=tick, reason_code=reason, subject_id=subject, reference_id=reference),
            )
        slice_command_id = uuid5(
            context.command_id,
            f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:boundary:{reason}:{activity}",
        )
        if activity == "study" and plan.skill_id is not None:
            boundary_intent = TrainIntent(skill_id=plan.skill_id, duration_ticks=duration)
        elif activity == "rest" and duration >= 60:
            boundary_intent = RestIntent(duration_ticks=duration)
        else:
            boundary_intent = WaitIntent(duration_ticks=duration)
        boundary_context = RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=slice_command_id,
            actor_id=plan.actor_id,
            ruleset_version=context.ruleset_version or RULES_VERSION,
            simulation_command_id=context.command_id,
            travelling_window=activity not in {"rest", "eat", "drink", "wait"},
            continuous_training=plan.activity == "study" and activity == "study",
            explicit_training_window=(plan.started_tick, plan.target_tick)
            if activity == "study" and plan.stationary_only and plan.started_tick is not None else None,
        )
        background_choices = self.agent_policy.choose_background(
            state,
            exclude_actor_ids=frozenset({plan.actor_id}),
        )
        world_action = getattr(self.rule_engine, "evaluate_world_action", None)
        capture_transit_projection = self._eligible_itinerary_transit_projection(
            state, plan, context, activity=activity, reason=reason,
            reference=reference, subject=subject,
        )
        if plan.stationary_only and activity == "rest" and plan.started_tick is not None:
            resolution = self.rule_engine.evaluate_rest_window(
                state, started_tick=plan.started_tick, duration=duration, context=boundary_context, choices=background_choices,
            )
        elif capture_transit_projection:
            with self.rule_engine._capture_validated_projection():
                resolution = (
                    world_action(state, boundary_intent, boundary_context, background_choices)
                    if callable(world_action)
                    else self.rule_engine.evaluate(state, boundary_intent, boundary_context)
                )
        else:
            resolution = (
                world_action(state, boundary_intent, boundary_context, background_choices)
                if callable(world_action)
                else self.rule_engine.evaluate(state, boundary_intent, boundary_context)
            )
        events = list(resolution.events)
        if work_job_id is not None and events and isinstance(events[0], TimeAdvancedEvent):
            events[0] = events[0].model_copy(update={"work_job_id": work_job_id})
        combined_outcome = resolution.outcome
        scheduled = next((item for item in state.scheduled_events if item.id == reference), None) if reference else None
        actual_tick = state.current_tick + resolution.elapsed_ticks
        deferred_lives = scheduled is not None and actual_tick == tick and any(
            isinstance(event, LifeEndedEvent) for event in events
        )
        if deferred_lives:
            events = [event for event in events if not isinstance(event, LifeEndedEvent)]
            if resolution.outcome.code == "lifespan_expired":
                combined_outcome = RuleOutcome(
                    status="succeeded",
                    code="scheduled_event_boundary",
                    message="The earlier scheduled phase must resolve before lifespan closures at this tick.",
                    details={"scheduled_event_id": str(scheduled.id)},
                )
        expired_ids = [event.entity_id for event in events if isinstance(event, LifeEndedEvent)]
        if expired_ids:
            combined_outcome = RuleOutcome(
                status="partial",
                code="lifespan_expired",
                message="One or more characters reached their typed lifespan boundary.",
                details={"expired_character_ids": [str(value) for value in expired_ids]},
            )
        combined = RuleResolution(
            events=events,
            outcome=combined_outcome,
            elapsed_ticks=resolution.elapsed_ticks,
            ruleset_version=resolution.ruleset_version,
        )
        self._validate_rule_batch(state, combined)
        actual_tick = state.current_tick + combined.elapsed_ticks
        continuation = self._continuation(plan, state.current_tick)
        if (
            combined.outcome.code == "survival_pressure"
            and scheduled is not None
            and scheduled.handler_id == TRAVEL_RESOLUTION_HANDLER_ID
            and actual_tick == scheduled.due_tick
            and plan.activity == "travel"
        ):
            return self._resolved(
                state, context, combined, outcome="advanced", boundary=reason,
                interruption=None, continuation=continuation,
            )
        if combined.outcome.code in {"died_of_deprivation", "survival_pressure"}:
            return self._resolved(
                state, context, combined, outcome="stopped", boundary=combined.outcome.code,
                interruption=Interruption(
                    kind="boundary", tick=actual_tick, reason_code=combined.outcome.code, subject_id=plan.actor_id
                ),
            )
        if plan.actor_id in expired_ids:
            return self._resolved(
                state, context, combined, outcome="stopped", boundary="actor_lifespan_expired",
                interruption=Interruption(
                    kind="boundary", tick=actual_tick, reason_code="actor_lifespan_expired", subject_id=plan.actor_id
                ),
            )
        if expired_ids:
            return self._resolved(
                state, context, combined, outcome="advanced", boundary="npc_lifespan_expired",
                interruption=None, continuation=continuation,
            )
        if combined.outcome.status in {"rejected", "failed"}:
            return self._resolved(
                state, context, combined, outcome="rule_required", boundary=combined.outcome.code,
                interruption=Interruption(
                    kind="rule_required", tick=actual_tick,
                    reason_code=combined.outcome.code, subject_id=plan.actor_id, reference_id=reference,
                ),
            )
        if actual_tick < tick:
            return self._resolved(
                state, context, combined, outcome="stopped", boundary="rule_window_ended_early",
                interruption=Interruption(
                    kind="boundary", tick=actual_tick, reason_code="rule_window_ended_early", subject_id=plan.actor_id
                ),
            )
        if reason == "npc_plan_due" or scheduled is not None and (
            scheduled.phase == "decision" or self._scheduled_handler_supported(scheduled)
        ):
            return self._resolved(
                state, context, combined, outcome="advanced", boundary=reason,
                interruption=None, continuation=continuation,
            )
        if reason in {
            "background_deprivation_boundary", "background_self_care_boundary", "travel_in_progress",
            "routine_work_shift_start", "routine_work_rest_start", "stop_condition_boundary",
            "routine_work_study_start",
            "itinerary_auto_care_threshold", "autonomous_vacancy_year_boundary",
            "npc_meeting_start", "player_commitment_boundary", "npc_routine_boundary", "npc_work_boundary", "work_attendance_boundary",
            "stationary_action_window",
        }:
            result = self._resolved(
                state, context, combined, outcome="advanced", boundary=reason,
                interruption=None, continuation=continuation,
            )
            if (capture_transit_projection
                and reason in {"travel_in_progress", "itinerary_auto_care_threshold"}
                and actual_tick == tick and not expired_ids):
                receipt = self._issue_itinerary_transit_projection_receipt(
                    state, context, plan, resolution, combined,
                    exact_events=tuple(events), boundary_tick=actual_tick,
                    reference=reference, subject=subject,
                )
                if receipt is not None:
                    result._itinerary_transit_projection_receipt = receipt
            return result
        return self._resolved(
            state, context, combined, outcome="rule_required", boundary=reason,
            interruption=Interruption(
                kind="rule_required", tick=actual_tick, reason_code=reason,
                subject_id=subject, reference_id=reference,
            ),
            continuation=continuation,
        )
