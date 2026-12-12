"""Actor-safe continuity facts for autonomous NPC choices and plan review.

This projection separates consumed plan steps from current, rule-verified goal
conditions. It contains no persistence hooks and cannot advance or alter state.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from world_engine.domain.components import GovernanceComponent
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.macro_evolution import project_public_macro_state
from world_engine.domain.models import WorldState
from world_engine.domain.npc_goal_completion import goal_condition_met
from world_engine.domain.relationship_policy import relationship_observation_for_viewer


_MAX_GOALS = 8
_MAX_ATTEMPTS_PER_GOAL = 3
_MAX_STEPS_PER_ATTEMPT = 4
_SUBSTANTIVE_EXCLUSIONS = frozenset({"reach_location", "goal_completed"})
_ORGANIZATION_KINDS = frozenset({"organization", "polity", "faction", "company", "government"})

_STEP_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "world.action.move.v1": ("destination_id", "route_id"),
    "world.action.retreat.v1": ("destination_id", "route_id"),
    "world.action.explore.v1": ("place_id", "focus", "topic_record_id"),
    "world.action.speak.v1": (
        "target_ids", "channel", "reply_to_memory_id", "topic_record_id", "dialogue_action",
        "dialogue_request_id", "dialogue_question_memory_id", "dialogue_defer_until_tick",
    ),
    "world.action.train.v1": ("skill_id", "duration_ticks", "place_id"),
    "world.action.trade.v1": ("listing_id", "quantity"),
    "world.action.offer_private_gift.v1": ("recipient_id", "resource_id", "quantity", "expires_at_tick"),
    "world.action.resolve_private_gift.v1": ("gift_id", "expected_revision", "operation"),
    "world.action.produce.v1": ("producer_id", "recipe_id"),
    "world.action.take_job.v1": ("posting_id",),
}


def build_npc_continuation_context(
    state: WorldState,
    actor_id: UUID,
    *,
    goal_ids: Collection[UUID] | None = None,
) -> dict[str, Any]:
    """Return compact continuity, relationship, and organization facts for one actor.

    Only the actor's own goals, plans, directional relation records and current
    memberships are included. Goal progress is calculated from present typed
    conditions; a plan's existence or movement alone is not treated as
    substantive progress.
    """
    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in {"character", "person"}:
        return {"goals": [], "own_relationships": [], "own_organizations": []}

    allowed_ids = set(goal_ids) if goal_ids is not None else None
    goals = sorted(
        (
            goal for goal in state.goals
            if goal.owner_id == actor_id and goal.status == "active"
            and goal.created_tick <= state.current_tick
            and (goal.deadline is None or goal.deadline >= state.current_tick)
            and (allowed_ids is None or goal.id in allowed_ids)
        ),
        key=lambda goal: (-goal.priority, goal.deadline if goal.deadline is not None else 2**63 - 1, str(goal.id)),
    )[:_MAX_GOALS]

    day_ticks = max(1, state.calendar.day_seconds)
    earliest_tick = state.current_tick - 120 * day_ticks
    goal_rows: list[dict[str, Any]] = []
    for goal in goals:
        statuses: list[dict[str, Any]] = []
        for condition in goal.conditions[:16]:
            try:
                satisfied = goal_condition_met(state, actor_id, condition, goal_id=goal.id)
            except (KeyError, TypeError, ValueError):
                satisfied = False
            condition_data = _condition_view(condition)
            statuses.append({"condition": condition_data, "satisfied_now": satisfied})

        substantive = [
            row for row in statuses
            if row["condition"].get("kind") not in _SUBSTANTIVE_EXCLUSIONS
        ]
        plans = sorted(
            (
                plan for plan in state.npc_plans
                if plan.actor_id == actor_id and goal.id in plan.goal_ids
                and plan.updated_tick <= state.current_tick
                and (plan.status in {"ready", "running", "blocked"}
                     or earliest_tick <= plan.updated_tick)
                and (plan.current_step > 0 or plan.status in {"ready", "running", "blocked"})
            ),
            key=lambda plan: (
                plan.status not in {"running", "blocked", "ready"},
                -plan.updated_tick,
                str(plan.plan_id),
            ),
        )[:_MAX_ATTEMPTS_PER_GOAL]

        attempts = []
        for plan in plans:
            taken = [
                _step_view(step)
                for step in plan.steps[:min(plan.current_step, _MAX_STEPS_PER_ATTEMPT)]
            ]
            row: dict[str, Any] = {
                "plan_status": plan.status,
                "updated_tick": plan.updated_tick,
                "steps_already_taken": taken,
                "steps_already_taken_truncated": plan.current_step > len(taken),
                "remaining_step_count": max(0, len(plan.steps) - plan.current_step),
            }
            if plan.current_step < len(plan.steps):
                row["next_step_not_yet_taken"] = _step_view(plan.steps[plan.current_step])
            if plan.status == "blocked" and plan.current_step < len(plan.steps):
                row["blocked_step"] = _step_view(plan.steps[plan.current_step])
            if plan.active_execution is not None:
                row["active_execution"] = {
                    "kind": plan.active_execution.kind,
                    "due_tick": plan.active_execution.due_tick,
                }
            attempts.append(row)

        goal_rows.append({
            "goal_id": str(goal.id),
            "title": goal.title[:240],
            "status": goal.status,
            "recorded_progress": goal.progress,
            "typed_conditions_available": bool(goal.conditions),
            "current_conditions": statuses,
            "verified_substantive_conditions_satisfied": sum(
                row["satisfied_now"] for row in substantive
            ),
            "substantive_conditions_checked": len(substantive),
            "verified_conditions_satisfied": sum(row["satisfied_now"] for row in statuses),
            "condition_count": len(goal.conditions),
            "conditions_truncated": len(goal.conditions) > len(statuses),
            "prior_plan_attempts": attempts,
        })

    return {
        "goals": goal_rows,
        "own_relationships": _own_relationships(state, actor_id),
        "own_organizations": _own_organizations(state, actor_id),
    }


def _condition_view(condition: Any) -> dict[str, Any]:
    fields = (
        "kind", "target_id", "resource_id", "quantity", "dimension", "threshold",
        "status", "evidence_id", "skill_id", "capability_id", "argument_key", "argument_value",
    )
    result = {}
    for key in fields:
        value = getattr(condition, key, None)
        if value is None:
            continue
        if isinstance(value, UUID):
            result[key] = str(value)
        elif key in {"quantity", "threshold"}:
            result[key] = str(value)
        elif isinstance(value, str):
            result[key] = value[:500]
        else:
            result[key] = value
    return result


def _step_view(step: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for key in _STEP_ARGUMENTS.get(step.capability_id, ()):
        value = step.arguments.get(key)
        if isinstance(value, str):
            arguments[key] = value[:200]
        elif type(value) in {int, bool}:
            arguments[key] = value
        elif key == "target_ids" and isinstance(value, list):
            arguments[key] = [item[:80] for item in value[:8] if isinstance(item, str)]
    return {"capability_id": step.capability_id, **({"arguments": arguments} if arguments else {})}


def _own_relationships(state: WorldState, actor_id: UUID) -> list[dict[str, Any]]:
    rows = []
    for relation in state.relations:
        if relation.from_id != actor_id:
            continue
        observation = relationship_observation_for_viewer(state, relation, actor_id)
        if observation is None:
            continue
        other = state.entities.get(relation.to_id)
        if (
            other is None or other.status != "active" or other.components.get("hidden") is True
        ):
            continue
        row: dict[str, Any] = {
            "person_id": str(other.id),
            "name": (other.name or str(other.id))[:120],
            "label": (relation.label or "acquaintance")[:120],
            "dimensions": {
                key: str(value) for key, value in sorted(observation.perceived_dimensions.items())
            },
            "base_dimensions": {
                key: str(value) for key, value in sorted(observation.base_dimensions.items())
            },
            "experience_semantics": observation.experience_semantics,
        }
        obligations = [
            {
                "kind": obligation.kind,
                "description": obligation.description[:180],
                "due_tick": obligation.due_tick,
                "status": obligation.status,
            }
            for obligation in relation.obligations
            if obligation.status == "active"
        ][:4]
        if obligations:
            row["active_obligations"] = obligations
        rows.append(row)
    return sorted(rows, key=lambda row: (row["name"].casefold(), row["person_id"]))[:12]


_ORGANIZATION_EFFECT_FIELDS = {
    "transfer": {"resource_id", "quantity", "from_account_id", "to_account_id"},
    "office_appointment": {"office_id", "member_id"},
    "work_posting_change": {"posting_id", "resulting_status"},
    "service_provision": {"recipient_id", "resource_id", "quantity", "service_site_id"},
    "skill_development_offer": {"recipient_id", "skill_id"},
    "work_application_offer": {"recipient_id", "posting_id"},
}


def _own_organizations(state: WorldState, actor_id: UUID) -> list[dict[str, Any]]:
    memberships: dict[UUID, dict[str, Any]] = {}
    for entity in state.entities.values():
        if (
            entity.kind not in _ORGANIZATION_KINDS or entity.status != "active"
            or entity.components.get("hidden") is True
        ):
            continue
        try:
            governance = GovernanceComponent.model_validate(entity.components.get("governance", {}))
        except (TypeError, ValueError):
            continue
        if actor_id not in governance.members:
            continue
        held_offices = [
            {
                "office_id": office.office_id,
                "title": office.title[:120],
                "authority": office.authority[:16],
                "term_end_tick": office.term_end_tick,
            }
            for office in governance.offices if office.holder_id == actor_id
        ][:8]
        memberships[entity.id] = {
            "organization_id": str(entity.id),
            "name": (entity.name or str(entity.id))[:120],
            "is_leader": governance.leader_id == actor_id,
            "own_offices": held_offices,
        }

    if not memberships:
        return []
    # A decision implemented under this member's authority is a different
    # source from a stance announced publicly. Project its effect, never the
    # private charter, rejected options or other people's needs/balances.
    for org_id, organization in memberships.items():
        record = state.organizational_strategy_reviews.get(org_id)
        if (record is None or record.authorized_actor_id != actor_id
                or record.reason != "action_executed" or record.reviewed_tick > state.current_tick):
            continue
        for kind, fields in _ORGANIZATION_EFFECT_FIELDS.items():
            receipt = getattr(record, kind)
            if receipt is not None:
                organization["latest_authorized_effect"] = {
                    "kind": kind, "tick": record.reviewed_tick,
                    **receipt.model_dump(mode="json", include=fields),
                }
                break
    # Only public stances published in the actor's current visible location
    # can add context; do not inspect remote regions or private strategies.
    actor = state.entities.get(actor_id)
    location = state.entities.get(actor.location_id) if actor and actor.location_id else None
    if (
        location is not None and location.status == "active"
        and entity_visible_to_actor(state, actor_id, location.id)
    ):
        public = project_public_macro_state(
            location.components.get("macro_state"), current_tick=state.current_tick,
        )
        stances = public.get("org_stances", []) if isinstance(public, dict) else []
        for stance in stances:
            if not isinstance(stance, dict):
                continue
            organization_id = stance.get("organization_id")
            membership = next((row for key, row in memberships.items() if str(key) == organization_id), None)
            if membership is None:
                continue
            membership.setdefault("current_local_public_stances", []).append({
                "summary": str(stance.get("summary", ""))[:180],
                "updated_tick": stance.get("updated_tick"),
            })
            membership["current_local_public_stances"] = membership["current_local_public_stances"][:4]
    return sorted(memberships.values(), key=lambda row: (row["name"].casefold(), row["organization_id"]))[:8]
