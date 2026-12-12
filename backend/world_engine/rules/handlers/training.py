"""Training."""

from __future__ import annotations

from decimal import Decimal, localcontext
from world_engine.domain.cultivation_breakthrough import (
    CULTIVATION_BREAKTHROUGH_ROLL_LABEL,
    CultivationBreakthroughError,
    registered_cultivation_breakthrough_policy,
    plan_cultivation_breakthrough,
)
from world_engine.domain.cultivation_breakthrough_events import breakthrough_effect_events
from world_engine.domain.ruleset_versions import CULTIVATION_DISABLED_CODE, CULTIVATION_DISABLED_MESSAGE
from world_engine.domain.components import ProgressionComponent, SkillsComponent
from world_engine.domain.gameplay_events import (
    ComponentReplacedEvent,
    DamageAppliedEvent,
    HealthRestoredEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.combat import active_combat_opponent
from world_engine.domain.training_tools import training_tool_deadlines
from ..contracts import (
    AttemptCultivationBreakthroughIntent,
    RuleContext,
    RuleOutcome,
    RuleResolution,
    RuleRoll,
    TrainIntent,
    WaitIntent,
)
from ..versions import cultivation_disabled_by_world_rules
from .shared import _HOUR_SECONDS

class TrainingHandlers:
    def _train(self, state: WorldState, actor: WorldEntity, intent: TrainIntent, context: RuleContext) -> RuleResolution:
        duration = intent.duration_ticks
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        progress = self._training_progress(state, actor, intent, context, trained_at_tick=state.current_tick + duration)
        if progress.outcome.status == "rejected":
            return progress
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events = [item for item in (needs_event, *progress.events, deprivation) if item is not None]
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)
        status, code, message = progress.outcome.status, progress.outcome.code, progress.outcome.message
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "Training completed as the character reached the end of their lifespan."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "Training completed, but hunger or thirst caused an injury."
        return self._resolution(
            state, context, status=status, code=code, message=message, details=progress.outcome.details,
            elapsed_ticks=duration, events=events,
        )

    def _training_progress(
        self, state: WorldState, actor: WorldEntity, intent: TrainIntent, context: RuleContext, *, trained_at_tick: int,
    ) -> RuleResolution:
        """Compute the registered training gains without advancing time or needs."""
        duration = intent.duration_ticks
        skills_raw = actor.components.get("skills")
        try:
            skills = SkillsComponent.model_validate(skills_raw) if skills_raw is not None else SkillsComponent()
        except Exception:
            return self._rejected(context, "skills_unavailable", "The character's registered skills are invalid.")
        current = skills.skills.get(intent.skill_id)
        if current is None:
            return self._rejected(context, "skill_not_registered", "The selected skill is not registered for this character.")
        tool = current.required_training_tool
        if tool is not None:
            through = training_tool_deadlines(state, actor, {tool}).get(tool)
            if through is None or through < trained_at_tick:
                return self._rejected(
                    context, "required_tool_missing",
                    f"Training requires one usable {tool} in your inventory through the end of the session.",
                )
        if context.explicit_training_window is not None:
            start, end = context.explicit_training_window
            prior_ticks, total_ticks = trained_at_tick - duration - start, trained_at_tick - start
            if not 0 <= prior_ticks < total_ticks <= end - start:
                return self._rejected(context, "training_window_invalid", "Training must stay within its authorized interval.")
        # Scheduling boundaries, save/resume and independent chat commands
        # share one per-skill clock. A short completed first lesson earns an
        # advance against the first unit, not another point on each submit.
        total = current.trained_ticks + duration
        complete_lesson = (
            trained_at_tick == context.explicit_training_window[1]
            if context.explicit_training_window is not None else not context.continuous_training
        )
        advance = total < 300 and (current.first_point_advanced or complete_lesson)
        experience_gained = (
            total // 300 + int(advance) - current.trained_ticks // 300
            - int(current.first_point_advanced and current.trained_ticks < 300)
        )
        with localcontext() as decimal_context:
            decimal_context.prec = 50
            level = min(Decimal("100"), current.level + Decimal(experience_gained) / Decimal("100"))
        trained = current.model_copy(
            update={
                "level": level,
                "experience": current.experience + experience_gained,
                "trained_ticks": total,
                "first_point_advanced": advance,
                "last_practiced_tick": trained_at_tick,
                "revision": current.revision + 1,
            }
        )
        next_skills = skills.model_copy(
            update={"revision": skills.revision + 1,
                    "skills": {**skills.skills, intent.skill_id: trained}}
        )
        skills_event = ComponentReplacedEvent(
            event_id=self._event_id(context, "training.skill"),
            entity_id=actor.id,
            component_name="skills",
            expected_revision=skills.revision,
            replacement=next_skills.model_dump(mode="json"),
        )
        progression_raw = actor.components.get("progression")
        try:
            progression = ProgressionComponent.model_validate(progression_raw) if progression_raw is not None else ProgressionComponent()
        except Exception:
            return self._rejected(context, "progression_unavailable", "The character's registered progression is invalid.")
        total_experience = progression.experience + experience_gained
        next_level = progression.level
        threshold = progression.next_threshold or next_level * 1000
        milestones = list(progression.milestones)
        while total_experience >= threshold:
            next_level += 1
            milestones.append(f"level.{next_level}")
            threshold = next_level * 1000
        next_progression = progression.model_copy(
            update={"experience": total_experience, "level": next_level,
                    "next_threshold": threshold, "milestones": milestones,
                    "revision": progression.revision + 1 if progression_raw is not None else 1}
        )
        progression_event = ComponentReplacedEvent(
            event_id=self._event_id(context, "training.progression"),
            entity_id=actor.id,
            component_name="progression",
            expected_revision=progression.revision if progression_raw is not None else None,
            replacement=next_progression.model_dump(mode="json"),
        )
        return RuleResolution(
            ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(
                status="succeeded", code="training_completed",
                message="Training advanced the selected registered skill and character experience.",
                details={"skill_id": intent.skill_id, "experience_gained": experience_gained,
                         "skill_level": format(level, "f"), "duration_seconds": duration},
            ),
            events=[skills_event, progression_event],
        )

    def _attempt_cultivation_breakthrough(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: AttemptCultivationBreakthroughIntent,
        context: RuleContext,
    ) -> RuleResolution:
        """Resolve one timed attempt using only its server-registered policy."""
        if cultivation_disabled_by_world_rules(context.ruleset_version, state.metadata):
            return self._rejected(context, CULTIVATION_DISABLED_CODE, CULTIVATION_DISABLED_MESSAGE)

        policy = registered_cultivation_breakthrough_policy(state, intent.policy_id)
        if policy is None:
            return self._rejected(
                context,
                "cultivation_breakthrough_policy_unavailable",
                "That cultivation breakthrough policy is not registered for this world.",
            )

        if active_combat_opponent(state, actor) is not None:
            return self._rejected(
                context,
                "cultivation_breakthrough_combat_blocked",
                "A character cannot attempt a cultivation breakthrough during active combat.",
            )
        if any(
            journey.actor_id == actor.id and journey.status == "in_transit"
            for journey in state.travel_journeys
        ):
            return self._rejected(
                context,
                "cultivation_breakthrough_travel_blocked",
                "A character cannot attempt a cultivation breakthrough while traveling.",
            )

        duration = policy.duration_ticks
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        try:
            plan = plan_cultivation_breakthrough(
                state,
                actor_id=actor.id,
                policy=policy,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
            )
            # The domain event builder binds the plan's exact FIFO allocations,
            # ledger CAS expectations, result and consequences into replayable
            # events. It intentionally never plans or publishes partial costs.
            events = breakthrough_effect_events(state, plan)
        except CultivationBreakthroughError as exc:
            return self._rejected(context, exc.code, str(exc))
        except ValueError:
            return self._rejected(
                context,
                "cultivation_breakthrough_unavailable",
                "The registered cultivation breakthrough cannot be resolved from the current state.",
            )

        health = self._health(actor)
        breakthrough_damage = sum(
            event.damage
            for event in events
            if isinstance(event, DamageAppliedEvent) and event.target_id == actor.id
        )
        breakthrough_damage_is_terminal = (
            health is not None and breakthrough_damage >= health.current
        )

        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        # A terminal breakthrough injury ends the character at the completion
        # tick. Avoid emitting any later actor component or damage event against
        # that newly terminal entity.
        if not breakthrough_damage_is_terminal:
            if needs_event is not None:
                events.append(needs_event)
            if deprivation is not None:
                # The breakthrough's failure injury is applied first and bumps
                # health once, so advance the deprivation CAS accordingly.
                prior_actor_damage_count = sum(
                    1
                    for event in events
                    if isinstance(event, DamageAppliedEvent) and event.target_id == actor.id
                )
                if prior_actor_damage_count:
                    deprivation = deprivation.model_copy(update={
                        "expected_health_revision": (
                            deprivation.expected_health_revision + prior_actor_damage_count
                        ),
                    })
                events.append(deprivation)

        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)

        if plan.outcome == "succeeded":
            status, code, message = (
                "succeeded",
                "cultivation_breakthrough_succeeded",
                "The cultivation breakthrough succeeded and advanced the character's realm.",
            )
            if deprivation is not None and not breakthrough_damage_is_terminal:
                status, code, message = (
                    "partial",
                    "cultivation_breakthrough_survival_pressure",
                    "The cultivation breakthrough succeeded, but hunger or thirst caused an injury.",
                )
        else:
            status, code, message = (
                "failed",
                "cultivation_breakthrough_failed",
                "The cultivation breakthrough failed; the registered qi cost and failure injury were resolved.",
            )

        return self._resolution(
            state,
            context,
            status=status,
            code=code,
            message=message,
            details={
                "policy_id": plan.policy_id,
                "policy_version": plan.policy_version,
                "source_realm": plan.source_realm,
                "target_realm": plan.target_realm,
                "breakthrough_outcome": plan.outcome,
                "roll": plan.roll,
                "chance_percent": plan.chance_percent,
                "qi_cost": format(plan.qi_cost, "f"),
                "duration_seconds": duration,
            },
            elapsed_ticks=duration,
            events=events,
            rolls=[RuleRoll(
                label=CULTIVATION_BREAKTHROUGH_ROLL_LABEL,
                value=plan.roll,
                maximum=100,
                outcome=plan.outcome,
                digest=plan.roll_digest,
            )],
        )

    def _rest(
        self, state: WorldState, actor: WorldEntity, duration: int, context: RuleContext, *, rest_start_tick: int | None = None,
    ) -> RuleResolution:
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        component_event, deprivation = self._time_need_effects(
            state, actor, duration, context, rest_delta=-1
        )
        events: list[DomainEvent] = [item for item in (component_event,) if item is not None]
        health = self._health(actor)
        health_restored = False
        if health is not None and health.current < health.maximum:
            elapsed = 0 if rest_start_tick is None else state.current_tick - rest_start_tick
            recovery_period = 2 * _HOUR_SECONDS
            periods = (elapsed + duration) // recovery_period - elapsed // recovery_period
            amount = min(1_000_000, health.maximum - health.current, periods)
            if amount > 0:
                events.append(
                    HealthRestoredEvent(
                        event_id=self._event_id(context, "rest.health"),
                        target_id=actor.id,
                        amount=amount,
                        method="core.rest",
                        expected_health_revision=health.revision,
                    )
                )
                health_restored = True
        if deprivation is not None:
            if health_restored:
                deprivation = deprivation.model_copy(
                    update={"expected_health_revision": deprivation.expected_health_revision + 1}
                )
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)
        status, code, message = "succeeded", "rested", "The character rested and recovered some rest need."
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "The character reached the end of their lifespan while resting."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "The character rested while hunger or thirst caused injury."
        return self._resolution(
            state, context, status=status, code=code, message=message,
            details={"duration_seconds": duration}, elapsed_ticks=duration, events=events,
        )

    def _wait(self, state: WorldState, actor: WorldEntity, intent: WaitIntent, context: RuleContext) -> RuleResolution:
        issue = self._duration_issue(state, actor, intent.duration_ticks)
        if issue is not None:
            return self._rejected(context, *issue)
        component_event, deprivation = self._time_need_effects(
            state, actor, intent.duration_ticks, context, rest_delta=0
        )
        events: list[DomainEvent] = [item for item in (component_event, deprivation) if item is not None]
        life_event = self._lifespan_event(state, actor, intent.duration_ticks, context, events)
        if life_event is not None:
            events.append(life_event)
        killed = deprivation is not None and self._damage_is_lethal(actor, deprivation.damage)
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "The character reached the end of their lifespan while waiting."
        elif killed:
            status, code, message = "failed", "died_of_deprivation", "The character died from hunger or thirst while waiting."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "Waiting caused an injury from hunger or thirst."
        else:
            status, code, message = "succeeded", "waited", "The character waited; hunger, thirst and fatigue advanced with time."
        return self._resolution(
            state, context, status=status, code=code, message=message,
            details={"duration_seconds": intent.duration_ticks}, elapsed_ticks=intent.duration_ticks, events=events,
        )
