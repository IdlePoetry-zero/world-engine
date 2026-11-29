from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from world_engine.content import ContentCatalog
from world_engine.content.gensokyo_world import CHAPTERS, build_opening
from world_engine.domain.models import TimeAdvancedEvent, WorldState
from world_engine.domain.organization_strategy import (
    evaluate_organizational_strategy_review,
    organization_strategy_schedule_id,
)
from world_engine.domain.reducers import apply_event
from world_engine.rules import RuleContext, RuleEngine


@pytest.fixture(scope="module")
def catalog() -> ContentCatalog:
    return ContentCatalog()


def _first_reviews(state: WorldState) -> dict[UUID, object]:
    return {
        organization_id: evaluate_organizational_strategy_review(
            state.model_copy(update={"current_tick": strategy.first_review_tick}), strategy, 1,
        )
        for organization_id, strategy in state.organizational_strategies.items()
    }


def test_modern_215_strategy_snapshot_remains_reproducible_and_legacy(catalog: ContentCatalog) -> None:
    draft = catalog.build_world(
        "modern_city", "A New World", "Player", seed=19, pack_version="2.15.0",
    )
    repeated = catalog.build_world(
        "modern_city", "A New World", "Player", seed=19, pack_version="2.15.0",
    )

    assert draft.state == repeated.state
    assert len(draft.state.organizational_strategies) == 48
    assert {strategy.strategy_id for strategy in draft.state.organizational_strategies.values()} == {
        "internal_reserves",
    }
    assert {
        tuple(goal.goal_id for goal in strategy.goals)
        for strategy in draft.state.organizational_strategies.values()
    } == {("reserve.operations", "reserve.development")}
    assert {review.selected_goal_id for review in _first_reviews(draft.state).values()} == {
        "reserve.operations",
    }


def test_modern_216_uses_charter_role_and_owned_resource_to_form_distinct_strategies(
    catalog: ContentCatalog,
) -> None:
    draft = catalog.build_world(
        "modern_city", "A New World", "Player", seed=19, pack_version="2.16.0",
    )
    state = draft.state
    reviews = _first_reviews(state)

    assert draft.pack_version == "2.16.0"
    assert len(state.organizational_strategies) == 48
    assert {strategy.strategy_id for strategy in state.organizational_strategies.values()} == {
        "mission_reserves",
    }
    assert len({review.selected_goal_id for review in reviews.values()}) >= 6
    assert len({review.transfer.resource_id for review in reviews.values() if review.transfer}) >= 4

    for organization_id, strategy in state.organizational_strategies.items():
        organization = state.entities[organization_id]
        governance = organization.components["governance"]
        primary = strategy.goals[0]
        focus_condition = next(
            condition for condition in primary.conditions if condition.condition_id == "mission_resource_ready"
        )
        focus_account = state.resources[focus_condition.account_id]
        primary_source = state.resources[primary.action.from_account_id]
        continuity_source = state.resources[strategy.goals[1].action.from_account_id]
        assert strategy.mission == governance["charter"]
        assert strategy.charter_clause_id in governance["charter_clause_ids"]
        assert strategy.authority_tag in governance["authority_tags"]
        assert organization.components["public_role"] in primary.description
        assert focus_account.owner_id == organization_id
        assert focus_account.account_type == "holder"
        assert focus_condition.account_id == primary.action.from_account_id
        assert primary_source.resource_id != continuity_source.resource_id
        for goal in strategy.goals:
            source = state.resources[goal.action.from_account_id]
            target = state.resources[goal.action.to_account_id]
            assert source.owner_id == target.owner_id == organization_id
            assert source.resource_id == target.resource_id == goal.action.resource_id

    round_trip = WorldState.model_validate(state.model_dump(mode="python"))
    assert round_trip == state


def test_new_profile_resource_transfer_recomputes_and_replays(catalog: ContentCatalog) -> None:
    draft = catalog.build_world(
        "modern_city", "A New World", "Player", seed=19, pack_version="2.16.0",
    )
    state = draft.state
    reviews = _first_reviews(state)
    target_id = min(
        (
            organization_id
            for organization_id, review in reviews.items()
            if review.selected_goal_id not in {None, "reserve.continuity"}
        ),
        key=lambda organization_id: (
            state.organizational_strategies[organization_id].first_review_tick,
            str(organization_id),
        ),
    )
    target_strategy = state.organizational_strategies[target_id]
    current = state
    due_state = None
    event = None
    engine = RuleEngine()
    for organization_id, strategy in sorted(
        state.organizational_strategies.items(),
        key=lambda item: (item[1].first_review_tick, str(item[0])),
    ):
        if strategy.first_review_tick > target_strategy.first_review_tick:
            break
        if current.current_tick < strategy.first_review_tick:
            current = apply_event(current, TimeAdvancedEvent(to_tick=strategy.first_review_tick))
        schedule = next(
            row for row in current.scheduled_events
            if row.id == organization_strategy_schedule_id(strategy)
        )
        leader_id = current.entities[organization_id].components["governance"]["leader_id"]
        resolution = engine.resolve_scheduled(current, schedule, RuleContext(
            world_id=draft.world_id,
            branch_id=draft.branch_id,
            command_id=uuid4(),
            actor_id=UUID(leader_id),
            ruleset_version=draft.ruleset_version,
        ))
        due_state = current
        event = resolution.events[0]
        current = apply_event(current, event)
        if organization_id == target_id:
            break

    assert due_state is not None and event is not None
    assert event.review.selected_goal_id not in {None, "reserve.continuity"}
    committed = current
    replayed = apply_event(due_state, event)
    transfer = event.review.transfer
    assert transfer is not None
    assert committed.resources[transfer.from_account_id].balance == transfer.source_balance_after
    assert committed.resources[transfer.to_account_id].balance == transfer.target_balance_after
    assert replayed == committed


@pytest.mark.parametrize("pack_id", ("modern_city", "low_magic_feudal", "long_life_cultivation"))
def test_heterogeneous_profile_interpreter_is_pack_independent(catalog: ContentCatalog, pack_id: str) -> None:
    draft = catalog.build_world(pack_id, "Institutional Variety", "Player", seed=19, pack_version="2.16.0")

    assert len(draft.state.organizational_strategies) == 48
    assert len({strategy.goals[0].goal_id for strategy in draft.state.organizational_strategies.values()}) >= 3


def test_gensokyo_18_uses_operating_roles_while_17_keeps_legacy_profiles() -> None:
    archived = WorldState.model_validate(build_opening(
        CHAPTERS[-1], causal_world=True, pack_version="1.7.0",
    )["scenario"])
    current = WorldState.model_validate(build_opening(
        CHAPTERS[-1], causal_world=True, pack_version="1.8.0",
    )["scenario"])

    assert len(archived.organizational_strategies) == len(current.organizational_strategies) == 10
    assert {strategy.strategy_id for strategy in archived.organizational_strategies.values()} == {
        "internal_reserves",
    }
    assert {strategy.strategy_id for strategy in current.organizational_strategies.values()} == {
        "mission_reserves",
    }
    assert len({strategy.goals[0].goal_id for strategy in current.organizational_strategies.values()}) >= 5

    outcomes = _first_reviews(current)
    assert len({review.selected_goal_id for review in outcomes.values() if review.selected_goal_id}) >= 3
    for organization_id, strategy in current.organizational_strategies.items():
        primary = strategy.goals[0]
        focus_condition = next(
            condition for condition in primary.conditions if condition.condition_id == "mission_resource_ready"
        )
        assert focus_condition.account_id == primary.action.from_account_id
        assert current.resources[focus_condition.account_id].owner_id == organization_id
