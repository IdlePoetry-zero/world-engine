"""Itinerary."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID
from world_engine.domain import LifeEndedEvent
from world_engine.domain.components import NeedPressureComponent, NeedsComponent
from world_engine.domain.needs import need_rates_per_day, next_need_threshold_tick
from world_engine.domain.travel_journeys import travel_resolution_schedule_id
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.rules.contracts import RuleContext
from world_engine.rules.engine import RULES_VERSION, RuleEngine
from world_engine.rules.itinerary_care_validation import evaluate_itinerary_care
from world_engine.rules.contracts import ConsumeIntent, RestIntent
from ..contracts import Interruption, SimulationResolution


class ItineraryHandlers:
    def _advance_exploration(self, state, plan, context, actor) -> SimulationResolution:
        intent = plan.exploration
        place = state.entities.get(intent.place_id)
        if (place is None or place.status != "active"
            or self.rule_engine._exploration_site_issue(state, actor, intent) is not None):
            self._reject_unconsumed_decisions(context)
            return self._stop_exploration(state, plan, context, "exploration_site_unavailable")
        if state.current_tick == plan.target_tick:
            self._reject_unconsumed_decisions(context)
            rule_context = RuleContext(
                world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                actor_id=plan.actor_id, ruleset_version=context.ruleset_version or RULES_VERSION,
            )
            resolution = self.rule_engine.settle_exploration(state, intent, rule_context)
            self._validate_rule_batch(state, resolution)
            return self._resolved(state, context, resolution, outcome="completed",
                                  boundary=resolution.outcome.code, interruption=None)
        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        horizon = min(plan.target_tick, state.current_tick + context.max_step_ticks,
                      state.current_tick + self.policy.max_macro_step_seconds)
        external = self._next_external_boundary(
            state, horizon, actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
        )
        external = self._with_npc_routine_boundary(state, horizon, plan, context, external)
        if external is not None:
            tick, reason, reference, subject = external
        else:
            tick, reason, reference, subject = horizon, "stationary_action_window", None, plan.actor_id
        return self._advance_to_boundary(state, plan, context, tick, reason, reference, subject, "wait")

    def _stop_exploration(self, state, plan, context, reason) -> SimulationResolution:
        return self._empty(
            state, context, outcome="stopped", reason=reason,
            interruption=Interruption(kind="boundary", tick=state.current_tick,
                                      reason_code=reason, subject_id=plan.actor_id),
        )

    def _execute_exact_consumption(self, state, plan, context) -> SimulationResolution:
        """Revalidate the requested stock and amount after same-tick work has settled."""
        self._reject_unconsumed_decisions(context)
        intent = plan.consumption
        if state.current_tick != plan.started_tick or intent is None:
            return self._empty(state, context, outcome="rule_required", reason="consumption_start_changed")
        rule_context = RuleContext(
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=plan.actor_id, ruleset_version=context.ruleset_version or RULES_VERSION,
        )
        choices = self.agent_policy.choose_background(
            state, exclude_actor_ids=frozenset({plan.actor_id}),
        )
        world_action = getattr(self.rule_engine, "evaluate_world_action", None)
        resolution = (
            world_action(state, intent, rule_context, choices) if callable(world_action)
            else self.rule_engine.evaluate(state, intent, rule_context)
        )
        self._validate_rule_batch(state, resolution)
        if resolution.elapsed_ticks == intent.duration_ticks:
            return self._resolved(state, context, resolution, outcome="completed",
                                  boundary=resolution.outcome.code, interruption=None)
        if resolution.elapsed_ticks != 0:
            raise RuntimeError("Exact consumption must run for its complete registered duration.")
        return self._resolved(
            state, context, resolution, outcome="rule_required", boundary=resolution.outcome.code,
            interruption=Interruption(kind="rule_required", tick=state.current_tick,
                                      reason_code=resolution.outcome.code, subject_id=plan.actor_id),
        )

    def _depart_travel_journey(self, state, plan, context) -> SimulationResolution:
        self._reject_unconsumed_decisions(context)
        rule_context = RuleContext(
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=plan.actor_id, ruleset_version=context.ruleset_version,
        )
        if context.itinerary_journey_id is None:
            resolution = self.rule_engine.evaluate_travel_departure(state, plan.route_id, rule_context)
        else:
            resolution = self.rule_engine.evaluate_travel_departure(
                state, plan.route_id, rule_context,
                itinerary_journey_id=context.itinerary_journey_id,
            )
        departure = next((event for event in resolution.events if isinstance(event, TravelJourneyChangedEvent)), None)
        if departure is not None and departure.journey.arrival_tick <= plan.target_tick:
            self._validate_rule_batch(state, resolution)
            return self._resolved(
                state, context, resolution, outcome="advanced", boundary="travel_departed",
                interruption=None, continuation=self._continuation(plan, state.current_tick),
            )
        reason = "travel_exceeds_requested_window" if departure is not None else resolution.outcome.code
        return self._empty(
            state, context, outcome="rule_required", reason=reason,
            interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code=reason, subject_id=plan.actor_id),
        )

    def _advance_travel_journey(self, state, plan, context, journey) -> SimulationResolution:
        if context.itinerary_auto_care:
            if context.itinerary_journey_id != journey.journey_id:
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
            return self._advance_travel_journey_with_itinerary_care(state, plan, context, journey)

        due = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
        horizon = min(plan.target_tick, due, state.current_tick + context.max_step_ticks,
                      state.current_tick + self.policy.max_macro_step_seconds)
        if context.allow_autonomous_vacancy:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            review_tick = next_vacancy_year_boundary(state, horizon)
            if review_tick is not None:
                horizon = min(horizon, review_tick)
        if horizon <= state.current_tick:
            self._reject_unconsumed_decisions(context)
            return self._empty(
                state, context, outcome="rule_required", reason="travel_arrival_after_target",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick, reason_code="travel_arrival_after_target",
                    subject_id=journey.actor_id,
                ),
            )
        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        external = self._next_external_boundary(
            state, horizon, actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
        )
        external = self._with_npc_routine_boundary(state, horizon, plan, context, external)
        if external is not None:
            boundary, reason, reference, subject = external
            return self._advance_to_boundary(state, plan, context, boundary, reason, reference, subject, "travel")
        return self._advance_to_boundary(state, plan, context, horizon, "travel_in_progress", None, journey.actor_id, "travel")

    def _advance_travel_journey_with_itinerary_care(self, state, plan, context, journey):
        """Advance a verified itinerary leg, resolving opted-in stock care in transit."""

        if journey.actor_id != plan.actor_id or journey.route_id != plan.route_id:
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
        if journey.arrival_tick > plan.target_tick:
            return self._itinerary_auto_care_stop(
                state, plan, context, journey, "itinerary_auto_care_deadline",
                kind="boundary",
            )

        due = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
        horizon = min(
            plan.target_tick,
            due,
            state.current_tick + context.max_step_ticks,
            state.current_tick + self.policy.max_macro_step_seconds,
        )
        if horizon <= state.current_tick:
            return self._itinerary_auto_care_stop(
                state, plan, context, journey, "itinerary_auto_care_deadline",
                kind="boundary",
            )

        needs = self._actor_needs(state, plan.actor_id)
        care = self._itinerary_care_candidates(state, plan.actor_id, needs)
        due_care = [item for item in care if item[0] <= state.current_tick]
        if due_care:
            # Match AgentPolicy's deterministic priority when multiple needs
            # reach their threshold on the same world tick: water, food, rest.
            _tick, _priority, need_name, resource_id, available = min(
                due_care, key=lambda item: (item[0], -item[1], item[2]),
            )
            if need_name in {"food", "water"}:
                if resource_id is None or available < Decimal("0.1"):
                    return self._itinerary_auto_care_stop(
                        state, plan, context, journey,
                        "itinerary_auto_care_resource_unavailable", kind="rule_required",
                    )
                intent = ConsumeIntent(
                    need=need_name,
                    resource_id=resource_id,
                    quantity=min(Decimal("1"), available),
                )
                return self._resolve_itinerary_auto_care(
                    state, plan, context, journey, intent, intent.duration_ticks,
                )

            duration = self._itinerary_rest_duration(state, plan.actor_id, needs)
            if duration is None:
                return self._itinerary_auto_care_stop(
                    state, plan, context, journey, "itinerary_auto_care_unsafe",
                    kind="boundary",
                )
            # RuleEngine's ordinary stationary-action guard will not cross a
            # still-queued route hazard/arrival tick. End this sleep slice at
            # that tick so the canonical delay event can move it by exactly
            # the stationary time actually committed.
            until_journey_boundary = due - state.current_tick
            if until_journey_boundary < 60:
                return self._advance_to_boundary(
                    state, plan, context, due, "travel_in_progress", None,
                    journey.actor_id, "travel",
                )
            duration = min(duration, until_journey_boundary)
            return self._resolve_itinerary_auto_care(
                state, plan, context, journey, RestIntent(duration_ticks=duration), duration,
            )

        routine = self._resolve_npc_routine(state, plan, context)
        if routine is not None:
            return routine
        # Atomic food and water care above completes on its registered tick.
        # Once care is current again, ordinary in-transit progress stops at
        # the annual review tick so the same lease can resolve governance
        # before the journey advances farther.
        if context.allow_autonomous_vacancy:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            review_tick = next_vacancy_year_boundary(state, horizon)
            if review_tick is not None:
                horizon = min(horizon, review_tick)

        care_tick = min((item[0] for item in care), default=None)
        external = self._next_external_boundary(
            state, horizon, actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            include_meeting_start=context.allow_autonomous_meeting_attendance,
        )
        external = self._with_npc_routine_boundary(state, horizon, plan, context, external)
        if external is not None and (care_tick is None or external[0] <= care_tick):
            boundary, reason, reference, subject = external
            if boundary <= state.current_tick:
                return self._empty(
                    state, context, outcome="rule_required", reason=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code=reason, subject_id=subject, reference_id=reference,
                    ),
                )
            return self._advance_to_boundary(
                state, plan, context, boundary, reason, reference, subject, "travel",
            )
        if care_tick is not None and state.current_tick < care_tick <= horizon:
            return self._advance_to_boundary(
                state, plan, context, care_tick, "itinerary_auto_care_threshold",
                None, plan.actor_id, "travel",
            )
        return self._advance_to_boundary(
            state, plan, context, horizon, "travel_in_progress", None, journey.actor_id, "travel",
        )

    def _itinerary_care_candidates(self, state, actor_id: UUID, needs: NeedsComponent):
        """Return exact future care thresholds and canonical owned stock per need."""

        food_resource = self._food_resource(state)
        water_resource = self._water_resource(state)
        food_threshold = int(getattr(self.agent_policy, "eat_when_below", 25))
        rest_threshold = int(getattr(self.agent_policy, "rest_when_below", 30))
        actor = state.entities.get(actor_id)
        raw_pressure = actor.components.get("need_pressure") if actor is not None else None
        pressure = NeedPressureComponent.model_validate(raw_pressure) if raw_pressure is not None else None
        rates = need_rates_per_day(pressure)
        candidates = []
        for name, priority, rate, resource_id in (
            ("water", 120, rates["water"], water_resource),
            ("food", 100, rates["food"], food_resource),
        ):
            need = getattr(needs, name)
            if need is None:
                continue
            threshold = min(food_threshold, need.critical_below)
            tick = next_need_threshold_tick(
                need, threshold=threshold, rate_per_day=rate,
                from_tick=state.current_tick, day_seconds=state.calendar.day_seconds,
            )
            available = (
                self._owned_inventory_quantity(state, actor_id, resource_id, at_tick=tick)
                if resource_id is not None else Decimal("0")
            )
            candidates.append((tick, priority, name, resource_id, available))
        if needs.rest is not None:
            tick = next_need_threshold_tick(
                needs.rest,
                threshold=min(99, rest_threshold),
                rate_per_day=rates["rest"],
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
            )
            candidates.append((tick, 80, "rest", None, Decimal("0")))
        return tuple(sorted(candidates, key=lambda item: (item[0], -item[1], item[2])))

    def _itinerary_rest_duration(self, state, actor_id: UUID, needs: NeedsComponent) -> int | None:
        need = needs.rest
        if need is None:
            return None
        threshold = min(99, int(getattr(self.agent_policy, "rest_when_below", 30)))
        day_seconds = state.calendar.day_seconds
        if need.value > threshold:
            return 60

        # Aim for twelve points of recovery (eight hours at the registered
        # rest rate), but retain the existing minimum needed to get above the
        # policy threshold. A low starting value may need another bounded
        # sleep window; one automatic window never exceeds eight game hours.
        target_value = min(100, max(threshold + 1, need.value + 12))
        actor = state.entities.get(actor_id)
        raw_pressure = actor.components.get("need_pressure") if actor is not None else None
        pressure = NeedPressureComponent.model_validate(raw_pressure) if raw_pressure is not None else None
        recovery_rate = pressure.rest_recovery_per_day if pressure is not None else 36
        if recovery_rate <= 0:
            return day_seconds // 3
        required_numerator = (target_value - need.value) * day_seconds + need.decay_remainder
        target_duration = max(60, (required_numerator + recovery_rate - 1) // recovery_rate)
        return min(max(60, day_seconds // 3), target_duration)

    @staticmethod
    def _actor_needs(state, actor_id: UUID) -> NeedsComponent:
        actor = state.entities.get(actor_id)
        raw_needs = actor.components.get("needs") if actor is not None else None
        return NeedsComponent.model_validate(raw_needs) if raw_needs is not None else NeedsComponent()

    def _resolve_itinerary_auto_care(self, state, plan, context, journey, intent, duration):
        from ..engine import evaluate_itinerary_care
        slack = plan.target_tick - journey.arrival_tick
        is_rest = isinstance(intent, RestIntent)
        if slack < 0:
            return self._itinerary_auto_care_stop(
                state, plan, context, journey, "itinerary_auto_care_deadline",
                kind="boundary",
            )
        # Rest is a splittable window but consumption remains one exact rule
        # action. Search only as far as the authorized deadline, and apply any
        # shortening after the first competing boundary has been selected.
        if is_rest:
            action_window = min(
                duration, slack, context.max_step_ticks, self.policy.max_macro_step_seconds,
            )
        elif duration > slack:
            # Inspect a due-now world boundary first, but never advance toward
            # a future boundary when an atomic care action cannot fit.
            action_window = 0
        else:
            action_window = duration
        action_end = state.current_tick + action_window
        external = self._next_external_boundary(
            state,
            max(state.current_tick, action_end - 1),
            actor_id=plan.actor_id,
            externally_controlled_actor_ids=context.externally_controlled_actor_ids,
            deferred_travel_schedule_id=travel_resolution_schedule_id(journey.journey_id),
            include_meeting_start=context.allow_autonomous_meeting_attendance and is_rest,
        )
        care_boundaries = [
            item[0] for item in self._itinerary_care_candidates(
                state, plan.actor_id, self._actor_needs(state, plan.actor_id),
            )
            if state.current_tick < item[0] < action_end
        ]
        care_boundary = min(care_boundaries, default=None)
        boundaries = []
        if external is not None:
            boundaries.append((external[0], 0, external[1], external[2], external[3]))
        if care_boundary is not None:
            # World events win same-tick ties with an ordinary care threshold.
            boundaries.append((care_boundary, 1, "itinerary_auto_care_threshold", None, plan.actor_id))
        if is_rest and context.allow_autonomous_vacancy:
            from ..autonomous_vacancy import next_vacancy_year_boundary

            review_tick = next_vacancy_year_boundary(state, action_end)
            if review_tick is not None:
                boundaries.append((review_tick, 2, "autonomous_vacancy_year_boundary", None, None))
        first_boundary = min(boundaries, default=None, key=lambda item: (item[0], item[1]))
        if first_boundary is not None:
            boundary, _priority, reason, reference, subject = first_boundary
            if boundary <= state.current_tick:
                return self._empty(
                    state, context, outcome="rule_required", reason=reason,
                    interruption=Interruption(
                        kind="rule_required", tick=state.current_tick,
                        reason_code=reason, subject_id=subject, reference_id=reference,
                    ),
                )

        if not is_rest and duration > slack:
            return self._itinerary_auto_care_stop(
                state, plan, context, journey, "itinerary_auto_care_deadline",
                kind="boundary",
            )

        if is_rest:
            if action_window < 60:
                return self._itinerary_auto_care_stop(
                    state, plan, context, journey, "itinerary_auto_care_deadline",
                    kind="boundary",
                )
            if first_boundary is not None and first_boundary[0] < action_end:
                boundary, _priority, reason, reference, subject = first_boundary
                duration = boundary - state.current_tick
                if duration < 60:
                    return self._advance_to_boundary(
                        state, plan, context, boundary, reason, reference, subject, "travel",
                    )
                intent = RestIntent(duration_ticks=duration)
            else:
                duration = action_window
                intent = RestIntent(duration_ticks=duration)
        else:
            if first_boundary is not None and first_boundary[0] < action_end:
                boundary, _priority, reason, reference, subject = first_boundary
                return self._advance_to_boundary(
                    state, plan, context, boundary, reason, reference, subject, "travel",
                )
            if duration > slack:
                return self._itinerary_auto_care_stop(
                    state, plan, context, journey, "itinerary_auto_care_deadline",
                    kind="boundary",
                )

        self._reject_unconsumed_decisions(context)
        rule_context = RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=plan.actor_id,
            ruleset_version=context.ruleset_version,
            simulation_command_id=context.command_id,
        )
        care_receipt = None
        if type(self.rule_engine) is RuleEngine:
            resolution, care_receipt = evaluate_itinerary_care(state, intent, rule_context)
        else:
            resolution = self.rule_engine.evaluate(state, intent, rule_context)
        if resolution.elapsed_ticks != duration or resolution.outcome.status != "succeeded":
            if is_rest and resolution.elapsed_ticks > 0:
                # A life/deprivation boundary that coincides with the end of a
                # sleep slice belongs to normal world-boundary resolution. Do
                # not turn a partial RestIntent into an itinerary-care pause.
                boundary = self._next_external_boundary(
                    state,
                    state.current_tick + max(duration, resolution.elapsed_ticks),
                    actor_id=plan.actor_id,
                    externally_controlled_actor_ids=context.externally_controlled_actor_ids,
                    deferred_travel_schedule_id=travel_resolution_schedule_id(journey.journey_id),
                )
                if boundary is not None and boundary[0] > state.current_tick:
                    tick, reason, reference, subject = boundary
                else:
                    tick = state.current_tick + resolution.elapsed_ticks
                    reason, reference, subject = resolution.outcome.code, None, plan.actor_id
                return self._advance_to_boundary(
                    state, plan, context, tick, reason, reference, subject, "travel",
                )
            reason = (
                "itinerary_auto_care_resource_unavailable"
                if resolution.outcome.status == "rejected"
                else "itinerary_auto_care_unsafe"
            )
            return self._itinerary_auto_care_stop(
                state, plan, context, journey, reason,
                kind="rule_required" if reason.endswith("unavailable") else "boundary",
            )
        self._validate_rule_batch(state, resolution)
        unsafe = any(
            isinstance(event, LifeEndedEvent) for event in resolution.events
        )
        reason = "itinerary_auto_care_unsafe" if unsafe else "itinerary_auto_care_completed"
        simulation_resolution = self._resolved(
            state, context, resolution,
            outcome="stopped" if unsafe else "advanced",
            boundary=reason,
            interruption=(
                Interruption(
                    kind="boundary", tick=state.current_tick + resolution.elapsed_ticks,
                    reason_code=reason, subject_id=plan.actor_id,
                    reference_id=journey.journey_id,
                ) if unsafe else None
            ),
            continuation=None if unsafe else self._continuation(plan, state.current_tick),
        )
        if care_receipt is not None and not unsafe:
            simulation_resolution._itinerary_care_receipt = care_receipt
        return simulation_resolution

    def _itinerary_auto_care_stop(self, state, plan, context, journey, reason, *, kind):
        self._reject_unconsumed_decisions(context)
        return self._empty(
            state, context, outcome="stopped", reason=reason,
            interruption=Interruption(
                kind=kind, tick=state.current_tick, reason_code=reason,
                subject_id=plan.actor_id, reference_id=journey.journey_id,
            ),
        )
