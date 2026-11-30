"""Close narrowly scoped supply goals against authoritative receipt events."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from .errors import InvalidEvent
from .gameplay_events import GoalUpdatedEvent, MarketTradeExecutedEvent
from .private_gifts import PrivateGiftChangedEvent

if TYPE_CHECKING:
    from .models import WorldState


NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY = "npc_received_supply_goal_receipt_v1"
_RECEIPT_NAMESPACE = "npc.received_supply_goal_receipt.v1"


def build_received_supply_goal_receipts(
    state: WorldState,
    *,
    receiver_id: UUID,
    resource_id: str,
    quantity: Decimal,
    receipt_event_id: UUID,
    balance_before: Decimal | None = None,
) -> tuple[GoalUpdatedEvent, ...]:
    """Build deterministic updates for active, explicit one-balance goals only."""

    if state.metadata.get(NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY) is not True or quantity <= 0:
        return ()
    before = _holder_balance(state, receiver_id, resource_id) if balance_before is None else balance_before
    with localcontext() as context:
        context.prec = 80
        after = before + quantity
    updates = []
    for goal in _eligible_goals(state, receiver_id, resource_id):
        condition = goal.conditions[0]
        if condition.quantity is None or not before < condition.quantity <= after:
            continue
        updates.append(GoalUpdatedEvent(
            event_id=uuid5(receipt_event_id, f"{_RECEIPT_NAMESPACE}:{goal.id}"),
            goal_id=goal.id,
            expected_revision=goal.revision,
            progress=100,
            status="succeeded",
            evidence_refs=[receipt_event_id],
            visibility={"policy": "subject_ids", "subject_ids": [str(receiver_id)]},
        ))
    return tuple(updates)


def validate_received_supply_goal_receipts(state: WorldState, events: Sequence[object]) -> None:
    """Require receipt updates to be exactly re-derived from same-batch transfers.

    This intentionally validates only the two receipt types this policy closes:
    accepted private gifts and settled market purchases. Their reducers remain
    responsible for validating the underlying transfer itself.
    """

    receipts = [(index, event, _received_supply(event)) for index, event in enumerate(events)]
    receipts = [(index, event, value) for index, event, value in receipts if value is not None]
    if not receipts:
        return
    if state.metadata.get(NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY) is not True:
        if any(isinstance(event, PrivateGiftChangedEvent) for _, event, _ in receipts) and any(
            isinstance(event, GoalUpdatedEvent) for event in events
        ):
            raise InvalidEvent("Private gift goal updates require the opted-in receipt policy.")
        return

    expected: list[GoalUpdatedEvent] = []
    expected_source_positions: list[int] = []
    candidate_goal_ids: set[UUID] = set()
    has_private_accept = False
    balances: dict[tuple[UUID, str], Decimal] = {}
    for index, event, receipt in receipts:
        receiver_id, resource_id, quantity, receipt_event_id = receipt
        has_private_accept |= isinstance(event, PrivateGiftChangedEvent)
        eligible_goals = _eligible_goals(state, receiver_id, resource_id)
        candidate_goal_ids.update(goal.id for goal in eligible_goals)
        key = (receiver_id, resource_id)
        before = balances.get(key, _holder_balance(state, receiver_id, resource_id))
        with localcontext() as context:
            context.prec = 80
            after = before + quantity
        for update in build_received_supply_goal_receipts(
            state,
            receiver_id=receiver_id,
            resource_id=resource_id,
            quantity=quantity,
            receipt_event_id=receipt_event_id,
            balance_before=before,
        ):
            expected.append(update)
            expected_source_positions.append(index)
        balances[key] = after

    if not expected and not candidate_goal_ids and not has_private_accept:
        return
    all_goal_updates = [(index, event) for index, event in enumerate(events) if isinstance(event, GoalUpdatedEvent)]
    # Gift command validators constrain every companion to its accepted gift;
    # a market transaction can coexist with unrelated goal changes, so only
    # same-owner, same-resource supply goals are inspected there.
    actual = all_goal_updates if has_private_accept else [
        pair for pair in all_goal_updates if pair[1].goal_id in candidate_goal_ids
    ]
    if len(actual) != len(expected):
        raise InvalidEvent("Supply receipt goal updates must be exactly supported by same-batch receipts.")
    for (actual_index, actual_event), expected_event, source_index in zip(
        actual, expected, expected_source_positions, strict=True,
    ):
        if actual_index <= source_index or actual_event != expected_event:
            raise InvalidEvent("Supply receipt goal update does not match its owner, resource, threshold, or receipt.")


def _received_supply(event: object) -> tuple[UUID, str, Decimal, UUID] | None:
    if isinstance(event, PrivateGiftChangedEvent) and event.operation == "accept" and event.transfer is not None:
        return (
            event.offer.recipient_id,
            event.transfer.resource_id,
            event.transfer.quantity,
            event.event_id,
        )
    if isinstance(event, MarketTradeExecutedEvent):
        return event.buyer_id, event.resource_id, event.quantity, event.event_id
    return None


def _eligible_goals(state: WorldState, receiver_id: UUID, resource_id: str):
    """Filter by owner/resource before stable sorting; worlds may have many goals."""

    matching = []
    for goal in state.goals:
        if (
            goal.owner_id != receiver_id or goal.status != "active" or not goal.auto_complete
            or len(goal.conditions) != 1
            or goal.deadline is not None and state.current_tick > goal.deadline
        ):
            continue
        condition = goal.conditions[0]
        if (
            condition.kind == "resource_balance_minimum"
            and condition.subject_id == receiver_id
            and condition.resource_id == resource_id
            and condition.quantity is not None
        ):
            matching.append(goal)
    return tuple(sorted(matching, key=lambda item: str(item.id)))


def _holder_balance(state: WorldState, owner_id: UUID, resource_id: str) -> Decimal:
    accounts = (
        account.balance for account in state.resources.values()
        if account.owner_id == owner_id and account.account_type == "holder"
        and account.resource_id == resource_id
    )
    with localcontext() as context:
        context.prec = 80
        return sum(accounts, Decimal("0"))
