"""World advance."""

from __future__ import annotations

from uuid import UUID, uuid5
from world_engine.domain import LifeEndedEvent, WorldState
from world_engine.domain.components import PlaceComponent
from world_engine.rules.contracts import RuleContext, RuleOutcome
from world_engine.rules.engine import RULES_VERSION
from world_engine.rules.contracts import (
    ConsumeIntent,
    MoveIntent,
    ProduceIntent,
    RestIntent,
    TrainIntent,
    WaitIntent,
)
from ..contracts import Interruption, LongActionPlan, SimulationContext, SimulationResolution, WorldAdvancePlan
from .shared import _PHASE_ORDER

class WorldAdvanceHandlers:
    def _advance_world_window(
        self,
        state: WorldState,
        plan: WorldAdvancePlan,
        context: SimulationContext,
        to_tick: int,
        reason: str,
        reference_id: UUID | None,
        subject_id: UUID | None,
    ) -> SimulationResolution:
        self._reject_unconsumed_decisions(context)
        resolver = getattr(self.rule_engine, "resolve_background_window", None)
        if not callable(resolver):
            return self._empty(
                state, context, outcome="rule_required", reason="background_window_resolver_unavailable",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code="background_window_resolver_unavailable",
                ),
            )
        owner_actor_id = context.command_actor_id or context.world_id
        command_id = uuid5(
            context.command_id,
            f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:world-advance:{to_tick}",
        )
        rule_context = RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=command_id,
            actor_id=owner_actor_id,
            ruleset_version=context.ruleset_version or RULES_VERSION,
        )
        resolution = resolver(
            state,
            from_tick=state.current_tick,
            to_tick=to_tick,
            context=rule_context,
            choices=(),
            include_actor=True,
        )
        if resolution.outcome.status == "rejected" and resolution.outcome.code == "background_deprivation_pending":
            proposed_boundary = resolution.outcome.details.get("boundary_tick")
            if isinstance(proposed_boundary, int) and state.current_tick < proposed_boundary < to_tick:
                # The rule engine refused the broad routine interval because
                # finite stock runs out before an exact deprivation tick. Retry
                # only to that recorded boundary; the following zero-time pass
                # resolves damage before another routine window can begin.
                to_tick = proposed_boundary
                reason = "background_deprivation_boundary"
                reference_id = None
                subject_id = None
                boundary_command_id = uuid5(
                    context.command_id,
                    f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:routine-boundary:{to_tick}",
                )
                boundary_context = rule_context.model_copy(update={"command_id": boundary_command_id})
                resolution = resolver(
                    state,
                    from_tick=state.current_tick,
                    to_tick=to_tick,
                    context=boundary_context,
                    choices=(),
                    include_actor=True,
                )

        scheduled = next((item for item in state.scheduled_events if item.id == reference_id), None) if reference_id else None
        events = list(resolution.events)
        actual_tick = state.current_tick + resolution.elapsed_ticks
        if scheduled is not None and actual_tick == to_tick and _PHASE_ORDER[scheduled.phase] < _PHASE_ORDER["resolution"]:
            # The scheduled phase owns same-tick ordering; close lifespans only
            # after the earlier phase has committed.
            events = [event for event in events if not isinstance(event, LifeEndedEvent)]
            if resolution.outcome.code == "lifespan_expired":
                resolution = resolution.model_copy(update={
                    "events": events,
                    "outcome": RuleOutcome(
                        status="succeeded", code="scheduled_event_boundary",
                        message="The earlier scheduled phase must resolve before lifespan closures at this tick.",
                        details={"scheduled_event_id": str(scheduled.id)},
                    ),
                })
        self._validate_rule_batch(state, resolution)
        actual_tick = state.current_tick + resolution.elapsed_ticks
        continuation = self._continuation(plan, state.current_tick)
        if resolution.outcome.status in {"rejected", "failed"}:
            return self._resolved(
                state, context, resolution, outcome="rule_required", boundary=resolution.outcome.code,
                interruption=Interruption(
                    kind="rule_required", tick=actual_tick,
                    reason_code=resolution.outcome.code, subject_id=subject_id, reference_id=reference_id,
                ),
            )
        if actual_tick < to_tick:
            return self._resolved(
                state, context, resolution, outcome="stopped", boundary="rule_window_ended_early",
                interruption=Interruption(
                    kind="boundary", tick=actual_tick, reason_code="rule_window_ended_early",
                    subject_id=subject_id,
                ),
            )
        if scheduled is not None and actual_tick == scheduled.due_tick:
            # A due scheduled event is a hard boundary even when it coincides
            # with the requested target. The next lease iteration resolves its
            # phase before the job may complete.
            return self._resolved(
                state, context, resolution, outcome="advanced", boundary=reason,
                interruption=None, continuation=continuation,
            )
        exact_deprivation_due = (
            isinstance(resolution.outcome.details.get("boundary_tick"), int)
            and resolution.outcome.details["boundary_tick"] == actual_tick
        )
        if reason in {"background_deprivation_boundary", "npc_work_boundary", "npc_routine_boundary", "npc_plan_due",
                      "autonomous_vacancy_year_boundary", "npc_meeting_start"} or exact_deprivation_due or any(
            isinstance(event, LifeEndedEvent) for event in resolution.events
        ):
            # Damage/death cleanup and any same-tick succession gate are part
            # of the requested interval's boundary, even when it is the target.
            # Keep the lease alive for the zero-time follow-up pass.
            return self._resolved(
                state, context, resolution, outcome="advanced", boundary=reason,
                interruption=None, continuation=continuation,
            )
        if reason == "stop_condition_boundary" or any(
            self._stop_satisfied_after(state, tuple(resolution.events), condition)
            for condition in plan.stop_conditions
        ):
            return self._resolved(
                state, context, resolution, outcome="stopped", boundary="stop_condition_satisfied",
                interruption=Interruption(
                    kind="stop_condition", tick=actual_tick, reason_code="stop_condition_satisfied",
                ),
            )
        if actual_tick >= plan.target_tick:
            return self._resolved(
                state, context, resolution, outcome="completed", boundary="target_reached",
                interruption=None,
            )
        # Keep the job leased across normal time, care, schedule, and death
        # boundaries so the next deterministic resolution runs at that tick.
        return self._resolved(
            state, context, resolution, outcome="advanced", boundary=reason,
            interruption=None, continuation=continuation,
        )

    def _action(self, state, plan: LongActionPlan, activity: str, food_resource: str | None, water_resource: str | None):
        if activity == "wait":
            duration = max(1, self.policy.max_macro_step_seconds)
            return (WaitIntent(duration_ticks=duration), duration, False)
        if activity == "rest":
            duration = max(60, self.policy.max_macro_step_seconds)
            return (RestIntent(duration_ticks=duration), duration, False)
        if activity == "eat":
            if food_resource is None:
                return None
            return (ConsumeIntent(need="food", resource_id=food_resource, quantity="1"), 300, True)
        if activity == "drink":
            if water_resource is None:
                return None
            return (ConsumeIntent(need="water", resource_id=water_resource, quantity="1"), 60, True)
        if activity == "travel":
            if plan.route_id is None:
                raise ValueError("Travel action is missing its route id.")
            actor = state.entities[plan.actor_id]
            if actor.location_id is None:
                raise ValueError("A character must have a current location before travel.")
            origin = state.entities[actor.location_id]
            from world_engine.domain.components import PlaceComponent

            place = PlaceComponent.model_validate(origin.components.get("place"))
            route = next((item for item in place.routes if item.route_id == plan.route_id), None)
            if route is None:
                raise ValueError("The selected route is not registered at the actor's current location.")
            return (MoveIntent(destination_id=route.to_place_id, route_id=route.route_id), route.travel_ticks, True)
        if activity == "study":
            if plan.skill_id is None:
                raise ValueError("Study action is missing skill_id.")
            duration = min(8 * 60 * 60, state.calendar.day_seconds, self.policy.max_macro_step_seconds)
            return (TrainIntent(skill_id=plan.skill_id, duration_ticks=max(1, duration)), duration, False)
        if activity == "produce":
            if plan.producer_id is None or plan.recipe_id is None:
                raise ValueError("Production action is missing producer_id or recipe_id.")
            producer = state.entities.get(plan.producer_id)
            if producer is None:
                raise ValueError("Production site does not exist.")
            from world_engine.domain.components import ProductionComponent

            production = ProductionComponent.model_validate(producer.components.get("production"))
            recipe = next((item for item in production.recipes if item.recipe_id == plan.recipe_id), None)
            if recipe is None:
                raise ValueError("Production recipe is not registered for this producer.")
            return (ProduceIntent(producer_id=plan.producer_id, recipe_id=plan.recipe_id), recipe.duration_ticks, False)
        return None
