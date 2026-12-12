from __future__ import annotations

from uuid import uuid4

import pytest

from world_engine.application.organization_strategy_diagnostics import organization_strategy_diagnostics
from world_engine.domain.components import GovernanceComponent, GoalCondition, GoalRecord, OfficeRecord
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState
from world_engine.domain.organization_strategy import (
    OrganizationalStrategy,
    OrganizationalStrategyGoal,
    StrategyCondition,
    StrategySkillDevelopmentAction,
    StrategyTransferAction,
    _skill_development_opportunity_ref,
    install_organizational_strategy,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules import RuleContext, RuleEngine


def _strategy_state(*, authorized: bool = True, source_balance: str = "20", skill_mode: str | None = None):
    organization_id, member_id, source_id, reserve_id, projects_id, player_id = (uuid4() for _ in range(6))
    authority = "authority.strategy_execute"
    clause = "charter.strategy_review"
    governance = GovernanceComponent(
        members=[member_id],
        authority_tags=[authority] if authorized else [],
        charter_clause_ids=[clause] if authorized else [],
        offices=[OfficeRecord(
            office_id="office.steward", title="Steward", holder_id=member_id,
            authority=[authority] if authorized else [],
        )],
    )
    member_components = {}
    if skill_mode == "satisfied":
        member_components["skills"] = {"skills": {"weaving": {"level": "40", "trained_ticks": 2}}}
    elif skill_mode in {"pending", "cooldown"}:
        member_components["skills"] = {"skills": {"weaving": {
            "level": "10", "trained_ticks": 2,
            "last_practiced_tick": 0 if skill_mode == "cooldown" else None,
        }}}
    state = WorldState(
        current_tick=1 if skill_mode == "cooldown" else 0,
        player_id=player_id,
        entities={
            organization_id: WorldEntity(
                id=organization_id, kind="company", name="Example organization",
                components={"governance": governance.model_dump(mode="json")},
            ),
            member_id: WorldEntity(
                id=member_id, kind="person", name="Authorized steward", components=member_components,
            ),
            player_id: WorldEntity(id=player_id, kind="character", name="Player"),
        },
        resources={
            source_id: ResourceAccount(resource_id="core.credit", balance=source_balance, owner_id=organization_id),
            reserve_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
            projects_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
        },
    )
    goals = [
        OrganizationalStrategyGoal(
            goal_id="reserve.operations", title="Maintain the operations reserve", priority=90,
            conditions=[
                StrategyCondition(condition_id="reserve_low", kind="account_balance_below",
                                  account_id=reserve_id, threshold="5"),
                StrategyCondition(condition_id="minimum_staffing", kind="active_member_count_at_least", threshold="1"),
            ],
            action=StrategyTransferAction(from_account_id=source_id, to_account_id=reserve_id,
                                          resource_id="core.credit", quantity="5", source_reserve_floor="2"),
        ),
        OrganizationalStrategyGoal(
            goal_id="reserve.projects", title="Maintain project funds", priority=40,
            conditions=[StrategyCondition(condition_id="projects_low", kind="account_balance_below",
                                          account_id=projects_id, threshold="2")],
            action=StrategyTransferAction(from_account_id=source_id, to_account_id=projects_id,
                                          resource_id="core.credit", quantity="2"),
        ),
    ]
    if skill_mode is not None:
        goals.append(OrganizationalStrategyGoal(
            goal_id="develop.weaving", title="Build the weaving capability", priority=20,
            conditions=[StrategyCondition(condition_id="staffed", kind="active_member_count_at_least", threshold="1")],
            action=StrategySkillDevelopmentAction(
                skill_id="weaving", mission_skill_floor="30", practice_ticks=30, cooldown_ticks=100,
                title="Optional weaving practice", description="Practice a registered work skill.",
            ),
        ))
    strategy = OrganizationalStrategy(
        strategy_id="internal_reserves", organization_id=organization_id,
        mission="Keep essential organizational reserves available.", charter_clause_id=clause,
        authority_tag=authority, rules_version="organization_strategy.v3" if skill_mode else "organization_strategy.v1",
        first_review_tick=1 if skill_mode == "cooldown" else 0, review_interval_ticks=10, max_reviews=3, goals=goals,
    )
    state = install_organizational_strategy(state, strategy)
    if skill_mode == "pending":
        offer = GoalRecord(
            id=uuid4(), owner_id=member_id, counterpart_id=organization_id,
            title="Earlier weaving practice offer", status="active", created_tick=0, updated_tick=0, deadline=10,
            conditions=[GoalCondition(kind="skill_practice_minimum", subject_id=member_id,
                                      skill_id="weaving", quantity=30)],
            evidence_refs=[_skill_development_opportunity_ref(organization_id, member_id, "weaving")],
        )
        state = WorldState.model_validate(state.model_dump(mode="python") | {"goals": [offer]})
    return state, strategy


def _context():
    return RuleContext(world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=uuid4(), ruleset_version="1.0.0")


def test_diagnostics_keep_persisted_receipt_separate_from_current_re_evaluation():
    state, strategy = _strategy_state()
    schedule = next(row for row in state.scheduled_events if row.payload.get("strategy_id") == strategy.strategy_id)
    event = RuleEngine().resolve_scheduled(state, schedule, _context()).events[0]
    reviewed = apply_event(state, event)
    before_hash = state_hash(reviewed)

    diagnostics = organization_strategy_diagnostics(reviewed)[str(strategy.organization_id)]
    previous = diagnostics["recorded_previous_review"]
    current = diagnostics["current_assessment"]
    first_goal = next(row for row in current["goals"] if row["goal_id"] == "reserve.operations")

    assert previous["source"] == "persisted_review_receipt"
    assert previous["record"]["reason"] == "action_executed"
    assert previous["record"]["selected_goal_id"] == "reserve.operations"
    assert current["source"] == "current_state_re_evaluation"
    assert current["as_of_tick"] == reviewed.current_tick
    assert first_goal["conditions_satisfied"] is False
    assert any(row["code"] == "timing_mismatch" for row in first_goal["findings"])
    assert state_hash(reviewed) == before_hash


def test_previous_review_feedback_finding_is_tied_to_the_persisted_receipt():
    state, strategy = _strategy_state()
    goals = list(strategy.goals)
    goals[0] = goals[0].model_copy(update={
        "conditions": (*goals[0].conditions, StrategyCondition(
            condition_id="prior_action_executed",
            kind="previous_review_action_feedback_is",
            expected_feedback="action_executed",
        )),
    })
    strategy = OrganizationalStrategy.model_validate(strategy.model_dump(mode="python") | {
        "rules_version": "organization_strategy.v4",
        "goals": goals,
    })
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "organizational_strategies": {strategy.organization_id: strategy},
    })
    schedule = next(row for row in state.scheduled_events if row.payload.get("strategy_id") == strategy.strategy_id)
    event = RuleEngine().resolve_scheduled(state, schedule, _context()).events[0]
    reviewed = apply_event(state, event)

    diagnostics = organization_strategy_diagnostics(reviewed)[str(strategy.organization_id)]
    previous = diagnostics["recorded_previous_review"]
    current_goal = next(
        row for row in diagnostics["current_assessment"]["goals"]
        if row["goal_id"] == "reserve.operations"
    )
    feedback = next(row for row in current_goal["findings"] if row["code"] == "previous_review_feedback")

    assert previous["record"]["reason"] == "action_executed"
    assert feedback["evidence"]["source"] == "persisted_review_receipt"
    assert feedback["evidence"]["review_index"] == previous["record"]["review_index"]
    assert feedback["evidence"]["reason"] == previous["record"]["reason"]
    assert feedback["evidence"]["selected_goal_id"] == previous["record"]["selected_goal_id"]


def test_diagnostics_separate_authority_funding_and_unregistered_operations():
    state, strategy = _strategy_state(authorized=False, source_balance="1")
    current = organization_strategy_diagnostics(state)[str(strategy.organization_id)]["current_assessment"]
    codes = {row["code"] for row in current["findings"]}
    goal_codes = {row["code"] for goal in current["goals"] for row in goal["findings"]}

    assert "authority_blocked" in codes
    assert "no_registered_business" in codes
    assert "funding_blocked" in goal_codes
    assert "currently_feasible" not in goal_codes


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("satisfied", "capability_satisfied"),
        ("missing", "qualified_beneficiary_missing"),
        ("pending", "invitation_pending"),
        ("cooldown", "timing_mismatch"),
    ],
)
def test_skill_offer_diagnostics_name_only_supported_current_blocker(mode, expected):
    state, strategy = _strategy_state(skill_mode=mode)
    current = organization_strategy_diagnostics(state)[str(strategy.organization_id)]["current_assessment"]
    goal = next(row for row in current["goals"] if row["goal_id"] == "develop.weaving")

    assert expected in {row["code"] for row in goal["findings"]}
    assert goal["title"] == "Build the weaving capability"

def test_strategy_clock_does_not_round_far_future_receipts_or_change_small_ticks():
    from world_engine.application.organization_strategy_diagnostics import _browser_ticks

    distant = 2**53 + 1
    source = {"as_of_tick": 1, "rows": [{"reviewed_tick": -distant, "period_ticks": distant}]}
    assert _browser_ticks(source) == {
        "as_of_tick": 1, "rows": [{"reviewed_tick": str(-distant), "period_ticks": str(distant)}]
    }
    assert source["rows"][0]["reviewed_tick"] == -distant
