from __future__ import annotations

from typing import Any
from uuid import UUID

from world_engine.domain.components import GovernanceComponent, SkillsComponent
from world_engine.domain.models import WorldState
from world_engine.domain.organization_strategy import (
    OrganizationalStrategy,
    OrganizationalStrategyReviewRecord,
    StrategyConditionEvaluation,
    StrategyGoalEvaluation,
    StrategySkillDevelopmentAction,
    StrategyWorkApplicationOfferAction,
    _skill_development_opportunity_ref,
    evaluate_organizational_strategy_current_state,
)


def organization_strategy_diagnostics(state: WorldState) -> dict[str, dict[str, Any]]:
    """Build author-only, read-only strategy diagnostics from a verified state snapshot.

    Persisted review receipts and today's assessment are deliberately separate
    objects with explicit source labels. This projection never writes to state.
    """
    result: dict[str, dict[str, Any]] = {}
    for organization_id, strategy in sorted(
        state.organizational_strategies.items(), key=lambda row: str(row[0]),
    ):
        previous = state.organizational_strategy_reviews.get(organization_id)
        if previous is not None and not isinstance(previous, OrganizationalStrategyReviewRecord):
            previous = OrganizationalStrategyReviewRecord.model_validate(previous)
        if previous is not None and previous.strategy_id != strategy.strategy_id:
            previous = None

        completed_reviews = previous.review_index if previous is not None else 0
        next_review_tick = (
            strategy.first_review_tick + completed_reviews * strategy.review_interval_ticks
            if completed_reviews < strategy.max_reviews else None
        )
        schedule = {
            "first_review_tick": strategy.first_review_tick,
            "review_interval_ticks": strategy.review_interval_ticks,
            "max_reviews": strategy.max_reviews,
            "completed_reviews": completed_reviews,
            "next_review_tick": next_review_tick,
            "review_due": next_review_tick is not None and state.current_tick >= next_review_tick,
        }
        previous_projection = None if previous is None else {
            "source": "persisted_review_receipt",
            "record": previous.model_dump(mode="json", exclude_none=True),
        }

        try:
            assessment = evaluate_organizational_strategy_current_state(state, strategy)
            current_projection = _current_projection(state, strategy, assessment)
        except (TypeError, ValueError, KeyError, ArithmeticError):
            # Keep a world inspectable if a legacy profile cannot be assessed.
            # Do not guess which current blocker caused the failure.
            current_projection = {
                "source": "current_state_re_evaluation",
                "as_of_tick": state.current_tick,
                "organization_active": (
                    state.entities.get(organization_id) is not None
                    and state.entities[organization_id].status == "active"
                ),
                "authority": None,
                "findings": [_finding(
                    "unknown", strategy.mission,
                    {"scope": "current_assessment", "reason": "assessment_unavailable"},
                )],
                "goals": [{
                    "goal_id": goal.goal_id,
                    "title": goal.title,
                    "action_kind": goal.action.kind,
                    "conditions_satisfied": None,
                    "action_available": None,
                    "evaluation": None,
                    "findings": [_finding(
                        "unknown", goal.title,
                        {"scope": "goal_assessment", "reason": "assessment_unavailable"},
                    )],
                } for goal in strategy.goals],
            }

        organization = state.entities.get(organization_id)
        result[str(organization_id)] = {
            "organization_id": str(organization_id),
            "organization_name": organization.name if organization is not None else None,
            "strategy_id": strategy.strategy_id,
            "strategy_title": strategy.mission,
            "as_of_tick": state.current_tick,
            "schedule": schedule,
            "recorded_previous_review": previous_projection,
            "current_assessment": current_projection,
        }
    return _browser_ticks(result)


def _browser_ticks(value: Any, field: str = "") -> Any:
    """Preserve exact world-clock integers across JavaScript's safe boundary."""
    if isinstance(value, dict):
        return {key: _browser_ticks(item, key) for key, item in value.items()}
    if isinstance(value, list):
        return [_browser_ticks(item, field) for item in value]
    if (type(value) is int and abs(value) >= 2**53
            and (field == "tick" or field.endswith(("_tick", "_ticks")))):
        return str(value)
    return value


def _current_projection(state, strategy: OrganizationalStrategy, assessment) -> dict[str, Any]:
    evaluations = {row.goal_id: row for row in assessment.goal_evaluations}
    authority_ok = (
        assessment.organization_active
        and assessment.charter_clause_present
        and assessment.organization_authority_present
        and assessment.authorized_actor_id is not None
    )
    findings: list[dict[str, Any]] = []
    if not authority_ok:
        findings.append(_finding(
            "authority_blocked", strategy.mission,
            {
                "organization_active": assessment.organization_active,
                "charter_clause_present": assessment.charter_clause_present,
                "authority_tag_present": assessment.organization_authority_present,
                "authorized_actor_present": assessment.authorized_actor_id is not None,
                "source": "current_state_re_evaluation",
            },
        ))

    active_business_kinds = {
        "set_work_posting_status", "offer_work_application",
        "provide_existing_supply", "offer_skill_development",
    }
    registered_action_kinds = sorted({goal.action.kind for goal in strategy.goals})
    if not any(kind in active_business_kinds for kind in registered_action_kinds):
        findings.append(_finding(
            "no_registered_business", strategy.mission,
            {
                "registered_action_kinds": registered_action_kinds,
                "source": "registered_strategy_profile",
            },
        ))

    goals: list[dict[str, Any]] = []
    for goal in strategy.goals:
        evaluation = evaluations.get(goal.goal_id)
        goal_findings = _goal_findings(
            state, strategy, goal.title, goal.action, evaluation, authority_ok,
        )
        findings.extend(goal_findings)
        goals.append({
            "goal_id": goal.goal_id,
            "title": goal.title,
            "action_kind": goal.action.kind,
            "conditions_satisfied": evaluation.conditions_satisfied if evaluation is not None else None,
            "action_available": evaluation.action_fundable if evaluation is not None else None,
            "evaluation": evaluation.model_dump(mode="json", exclude_none=True) if evaluation is not None else None,
            "findings": goal_findings,
        })
    return {
        "source": "current_state_re_evaluation",
        "as_of_tick": state.current_tick,
        "organization_active": assessment.organization_active,
        "authority": {
            "charter_clause_present": assessment.charter_clause_present,
            "authority_tag_present": assessment.organization_authority_present,
            "authorized_actor_present": assessment.authorized_actor_id is not None,
            "governance_revision": assessment.governance_revision,
        },
        "findings": findings,
        "goals": goals,
    }


def _goal_findings(state, strategy, title, action, evaluation: StrategyGoalEvaluation | None, authority_ok):
    if evaluation is None:
        return [_finding("unknown", title, {"reason": "goal_evaluation_missing"})]
    findings: list[dict[str, Any]] = []
    for condition in evaluation.conditions:
        if condition.kind == "previous_review_action_feedback_is":
            findings.append(_finding(
                "previous_review_feedback", title,
                _previous_feedback_evidence(state, strategy.organization_id, condition),
            ))
        elif not condition.satisfied:
            # The local service predicate also requires an authorized worker
            # at the registered site. Its false result alone cannot distinguish
            # a missing recipient from an unavailable distributor.
            code = "unknown" if condition.kind == "local_service_demand_exists" else "timing_mismatch"
            findings.append(_finding(
                code, title,
                {
                    "condition": condition.model_dump(mode="json", exclude_none=True),
                    "source": "current_state_re_evaluation",
                },
            ))

    if not evaluation.conditions_satisfied:
        return findings or [_finding(
            "unknown", title,
            {"reason": "conditions_not_satisfied", "source": "current_state_re_evaluation"},
        )]
    if evaluation.action_fundable and authority_ok:
        findings.append(_finding(
            "currently_feasible", title,
            {"source": "current_state_re_evaluation", "action_kind": evaluation.action_kind},
        ))
        return findings

    if evaluation.source_account_id is not None and evaluation.required_source_balance is not None:
        account = state.resources.get(evaluation.source_account_id)
        if account is not None and account.balance < evaluation.required_source_balance:
            findings.append(_finding(
                "funding_blocked", title,
                {
                    "source_account_id": str(evaluation.source_account_id),
                    "observed_balance": str(account.balance),
                    "required_balance": str(evaluation.required_source_balance),
                    "source": "current_state_re_evaluation",
                },
            ))
            return findings

    if isinstance(action, StrategySkillDevelopmentAction):
        findings.extend(_skill_action_findings(state, strategy, title, action))
    elif isinstance(action, StrategyWorkApplicationOfferAction):
        findings.extend(_work_application_findings(state, strategy, title, action))
    elif not evaluation.action_fundable:
        findings.append(_finding(
            "unknown", title,
            {
                "action_kind": evaluation.action_kind,
                "action_available": False,
                "source": "current_state_re_evaluation",
            },
        ))
    elif not authority_ok:
        findings.append(_finding(
            "authority_blocked", title,
            {"source": "current_state_re_evaluation"},
        ))
    if not findings:
        findings.append(_finding(
            "unknown", title,
            {"action_kind": evaluation.action_kind, "source": "current_state_re_evaluation"},
        ))
    return findings


def _skill_action_findings(state, strategy, title, action: StrategySkillDevelopmentAction):
    organization = state.entities.get(strategy.organization_id)
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance")) if organization else None
    except (TypeError, ValueError):
        return [_finding("unknown", title, {"reason": "governance_unavailable"})]
    if governance is None:
        return [_finding("unknown", title, {"reason": "governance_unavailable"})]

    members = []
    for member_id in sorted(governance.members, key=str):
        member = state.entities.get(member_id)
        if member is None or member.kind not in {"character", "person"} or member.status != "active" or member_id == state.player_id:
            continue
        try:
            skills = SkillsComponent.model_validate(member.components.get("skills", {}))
        except (TypeError, ValueError):
            continue
        value = skills.skills.get(action.skill_id)
        if value is not None:
            members.append((member, value))
    if any(value.level >= action.mission_skill_floor for _, value in members):
        return [_finding(
            "capability_satisfied", title,
            {
                "skill_id": action.skill_id,
                "mission_skill_floor": str(action.mission_skill_floor),
                "qualified_member_count": sum(value.level >= action.mission_skill_floor for _, value in members),
                "source": "current_state_re_evaluation",
            },
        )]
    if not members:
        return [_finding(
            "qualified_beneficiary_missing", title,
            {"skill_id": action.skill_id, "registered_skill_holder_count": 0,
             "source": "current_state_re_evaluation"},
        )]

    blocked_by_cooldown = 0
    blocked_by_practice_after_offer = 0
    pending_member_count = 0
    for member, value in members:
        opportunity_ref = _skill_development_opportunity_ref(
            strategy.organization_id, member.id, action.skill_id,
        )
        earlier_offers = [
            goal for goal in state.goals
            if goal.owner_id == member.id and goal.counterpart_id == strategy.organization_id
            and opportunity_ref in goal.evidence_refs
        ]
        active_offer = any(
            goal.status == "active" and (goal.deadline is None or goal.deadline >= state.current_tick)
            for goal in earlier_offers
        )
        if active_offer:
            pending_member_count += 1
            continue
        if value.last_practiced_tick is not None and (
            value.last_practiced_tick > state.current_tick
            or state.current_tick - value.last_practiced_tick < action.cooldown_ticks
        ):
            blocked_by_cooldown += 1
            continue
        last_offer_tick = max((goal.created_tick for goal in earlier_offers), default=None)
        if last_offer_tick is not None and (
            value.last_practiced_tick is None or value.last_practiced_tick <= last_offer_tick
        ):
            blocked_by_practice_after_offer += 1

    if pending_member_count:
        return [_finding(
            "invitation_pending", title,
            {"skill_id": action.skill_id, "pending_member_count": pending_member_count,
             "source": "current_state_re_evaluation"},
        )]
    if blocked_by_cooldown or blocked_by_practice_after_offer:
        return [_finding(
            "timing_mismatch", title,
            {
                "skill_id": action.skill_id,
                "cooldown_blocked_member_count": blocked_by_cooldown,
                "awaiting_practice_after_previous_offer_count": blocked_by_practice_after_offer,
                "source": "current_state_re_evaluation",
            },
        )]
    return [_finding(
        "unknown", title,
        {"skill_id": action.skill_id, "reason": "candidate_evaluation_unresolved",
         "source": "current_state_re_evaluation"},
    )]


def _work_application_findings(state, strategy, title, action: StrategyWorkApplicationOfferAction):
    posting = next((row for row in state.work_postings if row.posting_id == action.posting_id), None)
    pending_count = 0
    for goal in state.goals:
        if (
            goal.status != "active" or goal.created_tick > state.current_tick
            or goal.deadline is not None and goal.deadline < state.current_tick
        ):
            continue
        if any(
            condition.kind == "npc_action_completed"
            and condition.capability_id == "world.action.take_job.v1"
            and condition.argument_key == "posting_id"
            and condition.argument_value == str(action.posting_id)
            for condition in goal.conditions
        ):
            pending_count += 1
    if pending_count:
        return [_finding(
            "invitation_pending", title,
            {"posting_id": str(action.posting_id), "pending_invitation_count": pending_count,
             "source": "current_state_re_evaluation"},
        )]
    if posting is not None and (
        posting.status != "open" or posting.valid_from_tick > state.current_tick
        or posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick
    ):
        return [_finding(
            "timing_mismatch", title,
            {"posting_id": str(posting.posting_id), "status": posting.status,
             "valid_from_tick": posting.valid_from_tick, "valid_until_tick": posting.valid_until_tick,
             "source": "current_state_re_evaluation"},
        )]
    return [_finding(
        "unknown", title,
        {"posting_id": str(action.posting_id), "reason": "no_current_applicant_or_other_action_blocker",
         "source": "current_state_re_evaluation"},
    )]


def _previous_feedback_evidence(
    state: WorldState, organization_id: UUID, condition: StrategyConditionEvaluation,
) -> dict[str, Any]:
    record = state.organizational_strategy_reviews.get(organization_id)
    evidence: dict[str, Any] = {
        "expected_feedback": condition.expected_feedback,
        "observed_feedback": condition.observed_previous_review_feedback,
        "condition_satisfied": condition.satisfied,
    }
    if record is None:
        evidence["source"] = "current_state_snapshot_no_persisted_receipt"
        return evidence
    if not isinstance(record, OrganizationalStrategyReviewRecord):
        record = OrganizationalStrategyReviewRecord.model_validate(record)
    evidence.update({
        "source": "persisted_review_receipt",
        "review_index": record.review_index,
        "reviewed_tick": record.reviewed_tick,
        "reason": record.reason,
        "selected_goal_id": record.selected_goal_id,
    })
    return evidence


def _finding(code: str, title: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {"code": code, "title": title, "evidence": evidence}