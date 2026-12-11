"""Background."""

from __future__ import annotations

from typing import Iterable
from uuid import UUID
from world_engine.domain.components import NeedPressureComponent
from world_engine.domain.models import WorldState
from world_engine.domain.npc_plans import occupied_npc_ids
from world_engine.domain.needs import next_deprivation_damage_tick
from ..contracts import ActionIntent, BackgroundAgentChoice, RuleContext, RuleResolution, WaitIntent
from .shared import RuleInvariantError

class BackgroundHandlers:
    def evaluate_world_action(
        self,
        state: WorldState,
        intent: ActionIntent | dict[str, object],
        context: RuleContext,
        choices: Iterable[BackgroundAgentChoice | dict[str, object]],
        *,
        include_actor: bool = False,
    ) -> RuleResolution:
        """Evaluate the player/NPC action and trusted background choices atomically."""
        try:
            background_context = self._context_with_background_choices(
                context, choices, include_actor=include_actor
            )
        except Exception as exc:
            return self._rejected(context, "background_choices_invalid", str(exc))
        return self.evaluate(state, intent, background_context)

    def evaluate_rest_window(
        self, state: WorldState, *, started_tick: int, duration: int, context: RuleContext,
        choices: Iterable[BackgroundAgentChoice],
    ) -> RuleResolution:
        """Apply a host-authorized slice of one explicit, continuous rest interval."""
        actor = state.entities.get(context.actor_id)
        if (actor is None or actor.kind not in {"person", "character"} or actor.status != "active"
            or actor.id in occupied_npc_ids(state, state.current_tick)):
            return self._rejected(context, "rest_actor_unavailable", "The character cannot rest at this boundary.")
        if context.simulation_command_id is None or started_tick > state.current_tick or duration < 1:
            return self._rejected(context, "rest_window_invalid", "The rest slice must belong to a running simulation.")
        background_context = self._context_with_background_choices(context, choices, include_actor=False)
        return self._stationary_action(state, actor, WaitIntent(duration_ticks=duration), background_context,
                                       rest_start_tick=started_tick)

    def resolve_background_window(
        self,
        state: WorldState,
        *,
        from_tick: int,
        to_tick: int,
        context: RuleContext,
        choices: Iterable[BackgroundAgentChoice | dict[str, object]],
        include_actor: bool = False,
    ) -> RuleResolution:
        """Advance an idle/simulation window and apply all background choices together."""
        if from_tick != state.current_tick or to_tick <= from_tick:
            return self._rejected(
                context,
                "background_window_clock_mismatch",
                "Background windows must begin at the current tick and advance world time.",
            )
        actor = state.entities.get(context.actor_id)
        if not include_actor and (actor is None or actor.kind not in {"character", "person"}):
            return self._rejected(context, "actor_missing", "The background window needs an existing acting character.")
        try:
            background_context = self._context_with_background_choices(
                context, choices, include_actor=include_actor
            )
        except Exception as exc:
            return self._rejected(context, "background_choices_invalid", str(exc))
        issue = self._duration_issue(
            state,
            actor if not include_actor else None,
            to_tick - from_tick,
            include_actor_background=include_actor,
            check_background_boundary=not include_actor,
        )
        if issue is not None:
            return self._rejected(background_context, *issue)
        return self._resolution(
            state,
            background_context,
            status="succeeded",
            code="background_window_advanced",
            message="The background window advanced with registered self-care choices.",
            details={"from_tick": from_tick, "to_tick": to_tick},
            elapsed_ticks=to_tick - from_tick,
        )

    @staticmethod
    def _context_with_background_choices(
        context: RuleContext,
        choices: Iterable[BackgroundAgentChoice | dict[str, object]],
        *,
        include_actor: bool | None = None,
    ) -> RuleContext:
        include_actor = context.include_actor_in_background if include_actor is None else include_actor
        typed_choices: list[BackgroundAgentChoice] = []
        for choice in choices:
            if isinstance(choice, BackgroundAgentChoice):
                typed_choices.append(choice)
                continue
            raw = choice.model_dump(mode="python") if hasattr(choice, "model_dump") else choice
            if not isinstance(raw, dict):
                raise ValueError("background choice must be a typed policy result or object")
            typed_choices.append(BackgroundAgentChoice.model_validate({
                "entity_id": raw.get("entity_id", raw.get("actor_id")),
                "action": raw.get("action", raw.get("activity")),
                "resource_id": raw.get("resource_id"),
                "quantity": raw.get("quantity"),
                "account_id": raw.get("account_id"),
                "reason_code": raw.get("reason_code"),
            }))
        return RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=context.actor_id,
            ruleset_version=context.ruleset_version,
            include_actor_in_background=include_actor,
            background_routine_mode=include_actor,
            background_choices=typed_choices,
            simulation_command_id=context.simulation_command_id,
            travelling_window=context.travelling_window,
            continuous_training=context.continuous_training,
            explicit_training_window=context.explicit_training_window,
        )

    def next_background_boundary(
        self,
        state: WorldState,
        *,
        actor_id: UUID | None = None,
        include_actor: bool = False,
    ) -> int | None:
        """Return the earliest exact NPC deprivation-damage boundary.

        The planned actor is excluded because their action-specific need effects
        are resolved in the same rules batch. A boundary at or before the current
        tick is returned as-is so simulation can pause for its registered outcome.
        """
        boundaries: list[int] = []
        for entity in state.entities.values():
            if (
                not include_actor and entity.id == actor_id
                or entity.kind not in {"character", "person"}
                or entity.status in {"dead", "retired"}
                or entity.components.get("needs") is None
            ):
                continue
            try:
                needs = self._needs(entity)
            except Exception as exc:
                raise RuleInvariantError("An active character has an invalid registered needs component.") from exc
            if needs is None:
                continue
            boundary = next_deprivation_damage_tick(
                needs,
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
                pressure=(NeedPressureComponent.model_validate(entity.components["need_pressure"])
                          if entity.components.get("need_pressure") is not None else None),
            )
            if boundary is not None:
                boundaries.append(boundary)
        return min(boundaries) if boundaries else None
