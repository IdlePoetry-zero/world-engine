from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from world_engine.domain.components import GoalCondition, GoalRecord
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import GoalUpdatedEvent, MarketTradeExecutedEvent
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState
from world_engine.domain.received_supply_goal_receipts import (
    NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY,
    build_received_supply_goal_receipts,
    validate_received_supply_goal_receipts,
)


def _state(*, balance="3", threshold="4", extra_goal=False, enabled=True):
    buyer, other = uuid4(), uuid4()
    goal = GoalRecord(
        id=uuid4(), owner_id=buyer, title="Keep enough water available", auto_complete=True,
        conditions=[GoalCondition(
            kind="resource_balance_minimum", subject_id=buyer, resource_id="core.water", quantity=threshold,
        )],
    )
    goals = [goal]
    if extra_goal:
        goals.append(GoalRecord(
            id=uuid4(), owner_id=other, title="Unrelated personal milestone", auto_complete=True,
            conditions=[GoalCondition(
                kind="resource_balance_minimum", subject_id=other, resource_id="core.water", quantity="1",
            )],
        ))
    return WorldState(
        metadata={NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY: enabled},
        entities={buyer: WorldEntity(id=buyer, kind="character"), other: WorldEntity(id=other, kind="character")},
        resources={uuid4(): ResourceAccount(
            owner_id=buyer, resource_id="core.water", balance=balance,
        )},
        goals=goals,
    ), buyer, goal


def _trade(buyer_id, *, quantity="1", resource="core.water"):
    return MarketTradeExecutedEvent(
        buyer_id=buyer_id, seller_id=uuid4(), market_id=uuid4(), listing_id=uuid4(),
        resource_id=resource, currency_resource_id="core.coin", quantity=quantity,
        unit_price_minor=1, stock_account_id=uuid4(), buyer_resource_account_id=uuid4(),
        buyer_currency_account_id=uuid4(), seller_currency_account_id=uuid4(),
        source_lot_ids=[uuid4()], buyer_lot_id=uuid4(),
    )


def test_trade_receipt_closes_only_matching_owner_resource_goal_with_exact_event_evidence():
    state, buyer, goal = _state()
    trade = _trade(buyer)

    updates = build_received_supply_goal_receipts(
        state, receiver_id=buyer, resource_id="core.water", quantity=Decimal("1"),
        receipt_event_id=trade.event_id,
    )

    assert len(updates) == 1
    update, = updates
    assert (update.goal_id, update.expected_revision, update.progress, update.status) == (
        goal.id, goal.revision, 100, "succeeded",
    )
    assert update.evidence_refs == [trade.event_id]
    validate_received_supply_goal_receipts(state, [trade, update])

    forged = update.model_copy(update={"evidence_refs": [uuid4()]})
    with pytest.raises(InvalidEvent, match="Supply receipt goal update"):
        validate_received_supply_goal_receipts(state, [trade, forged])


def test_unmet_threshold_wrong_resource_and_old_policy_do_not_close_goals():
    state, buyer, _goal = _state(balance="3", threshold="5")
    trade = _trade(buyer)
    assert build_received_supply_goal_receipts(
        state, receiver_id=buyer, resource_id="core.water", quantity=Decimal("1"),
        receipt_event_id=trade.event_id,
    ) == ()
    validate_received_supply_goal_receipts(state, [trade])

    mismatched = _trade(buyer, resource="core.food")
    assert build_received_supply_goal_receipts(
        state, receiver_id=buyer, resource_id="core.food", quantity=Decimal("2"),
        receipt_event_id=mismatched.event_id,
    ) == ()

    old_state, old_buyer, _ = _state(enabled=False)
    ordinary = GoalUpdatedEvent(
        goal_id=uuid4(), expected_revision=1, progress=20,
    )
    # Ordinary goal work without an opted-in receipt remains unaffected.
    validate_received_supply_goal_receipts(old_state, [ordinary])
    validate_received_supply_goal_receipts(old_state, [_trade(old_buyer), ordinary])


def test_cumulative_receipts_use_the_running_balance_and_allow_unrelated_goal_updates():
    state, buyer, goal = _state(balance="2", threshold="4", extra_goal=True)
    first, second = _trade(buyer), _trade(buyer)
    first_updates = build_received_supply_goal_receipts(
        state, receiver_id=buyer, resource_id="core.water", quantity=Decimal("1"),
        receipt_event_id=first.event_id,
    )
    second_updates = build_received_supply_goal_receipts(
        state, receiver_id=buyer, resource_id="core.water", quantity=Decimal("1"),
        receipt_event_id=second.event_id, balance_before=Decimal("3"),
    )
    assert first_updates == ()
    assert len(second_updates) == 1 and second_updates[0].goal_id == goal.id
    unrelated = GoalUpdatedEvent(goal_id=state.goals[1].id, expected_revision=1, progress=10)

    validate_received_supply_goal_receipts(state, [first, second, unrelated, *second_updates])
