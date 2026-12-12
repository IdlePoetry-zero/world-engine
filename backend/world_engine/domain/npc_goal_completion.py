"""Evaluate explicitly authored conditions against authoritative world state."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from .components import HealthComponent, GoalCondition, GoalRecord
from .health_concerns import needs_health_response_choice
from .relationship_policy import relationship_dimensions_for_holder
from .social_contact_settlement import SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY

if TYPE_CHECKING:
    from .models import WorldState
    from .npc_plans import NpcPlan

NPC_GOAL_COMPLETION_POLICY = "npc_goal_completion_v1"
NPC_STEP_GOAL_COMPLETION_POLICY = "npc_goal_completion_each_step_v1"
NPC_GOAL_DEPENDENCY_COMPLETION_POLICY = "npc_goal_dependency_completion_v1"
NPC_ACTION_COMPLETION_POLICY = "npc_action_completed_v1"
NPC_CONDITION_GOAL_NAMESPACE = "npc.injury_choice.v1"
NPC_GOAL_CHOICE_IGNITION_POLICY = "npc_goal_choice_ignition_v1"


def build_npc_goal_ignition_candidates(
    state: WorldState, actor_id: UUID, *, allow_goal_less: bool, limit: int = 3,
) -> tuple[GoalRecord, ...]:
    """Build a bounded, deterministic set of new choices at an opted-in review.

    A concrete injury gets a place among the alternatives. The actor can still
    pursue an ordinary interest when the schedule permits a goal-less review.
    """
    if (
        allow_goal_less is not True
        or state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is not True
    ):
        return ()
    injury_goal = build_npc_injury_choice_goal(state, actor_id)
    from .npc_personal_initiative import (
        NPC_NEED_SUPPLY_PRIORITY_POLICY,
        npc_need_supply_goals,
        npc_personal_initiative_goals,
        npc_work_application_goal,
    )

    need_supply = npc_need_supply_goals(state, actor_id)
    personal = npc_personal_initiative_goals(state, actor_id, limit=limit)
    application = npc_work_application_goal(state, actor_id)
    pending_gift = _pending_gift_choice(state, actor_id)
    # If the short list is tight, keep an ordinary personal pursuit visible
    # alongside time-sensitive conditions. Supply routes (purchase and
    # voluntary inquiry) are combined in one stock-balance goal upstream.
    ordinary = [*personal]
    if application is not None:
        ordinary.append(application)
    if state.metadata.get(NPC_NEED_SUPPLY_PRIORITY_POLICY) is True:
        urgent = [goal for goal in (injury_goal, pending_gift) if goal is not None]
        ordinary.extend(need_supply)
        ordinary.sort(key=lambda goal: (
            -goal.priority,
            goal.deadline if goal.deadline is not None else 2**63 - 1,
            str(goal.id),
        ))
    else:
        # Preserve the already-deployed ordering for saved worlds without the
        # fresh-world priority policy.
        urgent = [goal for goal in (injury_goal, *need_supply, pending_gift) if goal is not None]
        urgent.sort(key=lambda goal: (
            -goal.priority,
            goal.deadline if goal.deadline is not None else 2**63 - 1,
            str(goal.id),
        ))
    choices = {}
    if urgent and ordinary and len(urgent) + len(ordinary) > limit:
        # Always leave one slot for a non-emergency pursuit when one exists;
        # an imminent medical or material issue can still occupy the others.
        selected = [*urgent[:max(0, limit - 1)], ordinary[0]]
    else:
        selected = [*urgent, *ordinary]
    for goal in selected:
        if goal is not None:
            choices.setdefault(goal.id, goal)
    return tuple(choices.values())[:limit]


def _pending_gift_choice(state: WorldState, actor_id: UUID) -> GoalRecord | None:
    actor = state.entities.get(actor_id)
    if (state.metadata.get("npc_private_gift_choices_v1") is not True or actor is None
            or actor.status != "active" or actor_id == state.player_id):
        return None
    available = (
        gift for gift in state.private_gifts
        if gift.recipient_id == actor_id and gift.status == "pending"
        and gift.offered_tick <= state.current_tick < gift.expires_at_tick
    )
    gift = min(available, key=lambda g: (g.expires_at_tick, str(g.gift_id)), default=None)
    if gift is None:
        return None
    return GoalRecord(
        id=uuid5(gift.gift_id, "recipient.consider_offer.v1"), owner_id=actor_id,
        title="Decide whether to accept the offered gift",
        description=f"Someone offered you {gift.quantity} of {gift.resource_id}. You may accept, decline or wait.",
        counterpart_id=gift.giver_id, priority=52, deadline=gift.expires_at_tick,
        created_tick=gift.offered_tick, updated_tick=gift.offered_tick, auto_complete=True,
        conditions=[GoalCondition(kind="npc_action_completed", subject_id=actor_id,
                                  capability_id="world.action.resolve_private_gift.v1",
                                  argument_key="gift_id", argument_value=str(gift.gift_id))],
    )


def build_npc_injury_choice_goal(state: WorldState, actor_id: UUID) -> GoalRecord | None:
    """Create one reviewable, non-prescriptive goal for a recorded injury episode."""
    actor = state.entities.get(actor_id)
    if actor is None or actor.status != "active" or actor_id == state.player_id:
        return None
    raw_health = actor.components.get("health")
    if not isinstance(raw_health, dict):
        return None
    try:
        health = HealthComponent.model_validate(raw_health)
    except Exception:
        return None
    untreated = sorted((item for item in health.injuries if not item.treated), key=lambda item: str(item.injury_id))
    if not needs_health_response_choice(health):
        return None

    episode = ",".join(str(item.injury_id) for item in untreated)
    if not episode:
        episode = f"severe-health-deficit:{health.current}:{health.maximum}"
    goal_id = uuid5(actor_id, f"{NPC_CONDITION_GOAL_NAMESPACE}:{episode}")
    if any(goal.id == goal_id for goal in state.goals):
        return None
    summary = (
        "An untreated recorded injury or a severe current health deficit needs a response decision. Consider whether to rest, seek treatment, ask for help, "
        "change the current plan, or continue ordinary life. None of those choices is required; choose based on the character's "
        "known circumstances and values, and give a brief reason if deferring."
    )
    return GoalRecord(
        id=goal_id,
        owner_id=actor_id,
        title="Decide how to respond to the injury",
        description=summary,
        priority=78,
        auto_complete=True,
        conditions=[GoalCondition(kind="injury_resolved", subject_id=actor_id)],
        created_tick=state.current_tick,
        updated_tick=state.current_tick,
    )


def known_inspection_topic(
    state: WorldState, *, actor_id: UUID, place_id: UUID, topic_id: UUID, observation_tick: int,
) -> bool:
    """An inspection must derive from an active goal with genuinely known evidence."""
    return any(
        record.id == topic_id and record.holder_id == actor_id and record.subject_id == place_id
        and record.received_tick <= state.current_tick
        and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
        and record.visibility.policy == "subject_ids" and actor_id in record.visibility.subject_ids
        for record in state.knowledge
    ) and any(
        goal.owner_id == actor_id and goal.status == "active" and goal.created_tick <= state.current_tick
        and (goal.deadline is None or observation_tick <= goal.deadline)
        and any(
            condition.kind == "inspect_known_topic" and condition.subject_id == actor_id
            and condition.target_id == place_id and condition.evidence_id == topic_id
            for condition in goal.conditions
        )
        for goal in state.goals
    )


def npc_goal_fulfillment_enabled(state: WorldState, goal: GoalRecord, *, plan_completed: bool) -> bool:
    return (
        goal.auto_complete or state.metadata.get(NPC_STEP_GOAL_COMPLETION_POLICY) is True
        or (plan_completed and state.metadata.get(NPC_GOAL_COMPLETION_POLICY) is True)
    )


def npc_goal_fulfillment_allows_continuation(state: WorldState, goal: GoalRecord) -> bool:
    return goal.status == "succeeded" and (
        goal.auto_complete or state.metadata.get(NPC_STEP_GOAL_COMPLETION_POLICY) is True
    )


def npc_goal_conditions_met(
    state: WorldState, goal: GoalRecord, *, fulfilled: frozenset[UUID] = frozenset(),
    plan_override: NpcPlan | None = None,
) -> bool:
    return (
        bool(goal.conditions)
        and (goal.deadline is None or state.current_tick <= goal.deadline)
        and all(
            goal_condition_met(
                state, goal.owner_id, condition, fulfilled=fulfilled,
                plan_override=plan_override, goal_id=goal.id,
            )
            for condition in goal.conditions
        )
    )


def npc_goal_fulfillment_closure(
    state: WorldState, goals: Iterable[GoalRecord], initially_fulfilled: Iterable[UUID] = (), *,
    plan_override: NpcPlan | None = None,
) -> frozenset[UUID]:
    """Find condition-satisfied goals, allowing only proven prerequisites in this revision."""
    remaining = [goal for goal in goals if goal.status == "active"]
    fulfilled = frozenset(initially_fulfilled)
    while remaining:
        ready = frozenset(
            goal.id for goal in remaining
            if npc_goal_conditions_met(state, goal, fulfilled=fulfilled, plan_override=plan_override)
        )
        ready -= fulfilled
        if not ready:
            break
        fulfilled |= ready
        remaining = [goal for goal in remaining if goal.id not in fulfilled]
    return fulfilled


def goal_condition_met(
    state: WorldState, owner_id: UUID, condition: GoalCondition, *, fulfilled: frozenset[UUID] = frozenset(),
    plan_override: NpcPlan | None = None, goal_id: UUID | None = None,
) -> bool:
    subject = state.entities.get(condition.subject_id)
    if condition.kind == "injury_resolved":
        if subject is None or subject.id != owner_id:
            return False
        try:
            health = HealthComponent.model_validate(subject.components.get("health"))
        except Exception:
            return False
        return health.current >= health.maximum and not any(not item.treated for item in health.injuries)
    if condition.kind == "reach_location":
        return bool(subject and subject.id == owner_id and subject.location_id == condition.target_id)
    if condition.kind == "resource_balance_minimum":
        if subject is None or subject.id != owner_id or condition.quantity is None:
            return False
        accounts = (
            account.balance for account in state.resources.values()
            if account.owner_id == owner_id and account.account_type == "holder"
            and account.resource_id == condition.resource_id
        )
        with localcontext() as context:
            context.prec = 50
            return sum(accounts, Decimal(0)) >= condition.quantity
    if condition.kind == "skill_practice_minimum":
        if subject is None or subject.id != owner_id or condition.quantity is None:
            return False
        skill = subject.components.get("skills", {}).get("skills", {}).get(condition.skill_id)
        return skill is not None and skill["trained_ticks"] >= condition.quantity
    if condition.kind == "npc_action_completed":
        if condition.subject_id != owner_id:
            return False
        plans = list(state.npc_plans)
        if plan_override is not None:
            plans = [plan for plan in plans if plan.plan_id != plan_override.plan_id]
            plans.append(plan_override)
        for plan in plans:
            if (
                plan.actor_id != owner_id or plan.status in {"cancelled", "abandoned"}
                or goal_id is not None and goal_id not in plan.goal_ids
            ):
                continue
            for step in plan.steps[:plan.current_step]:
                # Travel is preparatory progress, but does not prove that a
                # visit, report, treatment, or other substantive purpose was
                # carried out after reaching the destination.
                if step.capability_id == "world.action.move.v1":
                    continue
                if condition.capability_id is not None and step.capability_id != condition.capability_id:
                    continue
                if condition.target_id is not None and not _step_mentions_entity(
                    step.capability_id, step.arguments, condition.target_id,
                ):
                    continue
                if condition.skill_id is not None and (
                    step.capability_id != "world.action.train.v1"
                    or step.arguments.get("skill_id") != condition.skill_id
                ):
                    continue
                if condition.argument_key is not None and (
                    step.arguments.get(condition.argument_key) != condition.argument_value
                ):
                    continue
                if condition.evidence_id is not None and step.arguments.get("topic_record_id") != str(condition.evidence_id):
                    continue
                if plan.evidence_refs:
                    return True
        return False
    if condition.kind == "relationship_dimension_minimum":
        return (
            condition.subject_id == owner_id
            and condition.threshold is not None
            and any(
                row.from_id == owner_id and row.to_id == condition.target_id
                and (row.visibility.policy in {"public", "private"} or (
                    row.visibility.policy == "subject_ids" and owner_id in row.visibility.subject_ids
                ))
                and condition.dimension in relationship_dimensions_for_holder(
                    row, owner_id,
                    additive_private_dimensions=state.metadata.get(SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY) is True,
                )
                and relationship_dimensions_for_holder(
                    row, owner_id,
                    additive_private_dimensions=state.metadata.get(SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY) is True,
                )[condition.dimension] >= condition.threshold
                for row in state.relations
            )
        )
    if condition.kind == "entity_status":
        return bool(subject and subject.id == owner_id and subject.status == condition.status)
    if condition.kind == "discuss_known_topic":
        return condition.subject_id == owner_id and any(
            memory.kind == "memory" and memory.owner_id == owner_id and memory.holder_id == condition.target_id
            and memory.subject_id == owner_id and condition.evidence_id in memory.source_refs
            and memory.visibility.policy == "subject_ids" and set(memory.visibility.subject_ids) == {owner_id, condition.target_id}
            for memory in state.knowledge
        )
    if condition.kind == "inspect_known_topic":
        return condition.subject_id == owner_id and any(
            record.owner_id == owner_id and record.subject_id == condition.target_id
            and record.source_refs == [condition.evidence_id]
            and record.topic_inspection in {"discovered", "nothing_hidden_found"}
            for record in state.knowledge
        )
    if condition.kind == "report_topic_inspection":
        return condition.subject_id == owner_id and any(
            record.kind == "memory" and record.owner_id == owner_id and record.holder_id == condition.target_id
            and record.subject_id == owner_id and len(record.source_refs) == 2
            and record.source_refs[1] == condition.evidence_id
            and record.visibility.policy == "subject_ids"
            and set(record.visibility.subject_ids) == {owner_id, condition.target_id}
            and any(
                source.id == record.source_refs[0] and source.owner_id == owner_id
                and source.source_refs == [condition.evidence_id]
                and source.topic_inspection in {"discovered", "nothing_hidden_found"}
                for source in state.knowledge
            )
            for record in state.knowledge
        )
    return any(
        prerequisite.id == condition.target_id and prerequisite.owner_id == owner_id
        and (prerequisite.status == "succeeded" or prerequisite.id in fulfilled)
        for prerequisite in state.goals
    )


def _step_mentions_entity(capability_id: str, arguments: dict, target_id: UUID) -> bool:
    target = str(target_id)
    if capability_id == "world.action.move.v1":
        return arguments.get("destination_id") == target
    if capability_id == "world.action.explore.v1":
        return arguments.get("place_id") == target
    if capability_id == "world.action.speak.v1":
        targets = arguments.get("target_ids")
        return isinstance(targets, list) and target in targets
    if capability_id == "world.action.treat_injury.v1":
        return arguments.get("target_id") == target
    return target in {value for value in arguments.values() if isinstance(value, str)}
