"""Ledger."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Protocol
from uuid import UUID
from ..errors import InsufficientResources, InvalidEvent
from ..challenges import ChallengeResolvedEvent
from ..story_nodes import StoryMilestoneResolvedEvent
from ..npc_attendance_events import NpcAttendanceSettledEvent
from ..institutional_credit_events import InstitutionalCreditChangedEvent
from ..institutional_treasury_reserve_events import InstitutionalTreasuryMobilizedEvent
from ..private_gifts import PrivateGiftChangedEvent
from ..shipment_relief_events import ShipmentReliefDistributedEvent
from ..organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from ..work_shift_events import WorkShiftPaidEvent
from ..promise_events import PromiseItemReturnedEvent
from ..promise_reducers import promise_ledger_postings
from ..promise_trust_events import PromiseItemReturnedWithTrustEvent
from ..promise_late_return_event import PromiseItemReturnedLateEvent
from ..gameplay_events import (
    BackgroundNeedsAdvancedEvent,
    BackgroundRoutineAdvancedEvent,
    ShipmentDispatchedEvent,
    ShipmentArrivalDeliveredEvent,
    ShipmentReceiptAcceptedEvent,
    ShipmentSpoilageResolvedEvent,
    MarketTradeExecutedEvent,
    ResourceConsumedEvent,
    ResourceProducedEvent,
    RenewableResourceHarvestedEvent,
    ConsumedResourceFlow,
)
from ..components import ProductionComponent
from ..models import DomainEvent, ResourceTransferredEvent, WorldState
from . import _validated_state

@dataclass(frozen=True, slots=True)
class LedgerPosting:
    """One balanced projection row emitted by a resource transfer."""

    account_id: UUID
    resource_id: str
    delta: Decimal


def ledger_postings(event: DomainEvent) -> tuple[LedgerPosting, ...]:
    """Return resource ledger rows for an event, preserving zero-sum per resource."""
    if isinstance(event, (PromiseItemReturnedWithTrustEvent, PromiseItemReturnedLateEvent)):
        event = event.settlement
    if isinstance(event, WorkShiftPaidEvent):
        postings = tuple(LedgerPosting(entry.account_id, entry.resource_id, entry.amount) for entry in event.plan.ledger_entries)
    elif isinstance(event, NpcAttendanceSettledEvent):
        postings = (
            tuple(LedgerPosting(entry.account_id, entry.resource_id, entry.amount) for entry in event.payment.ledger_entries)
            if event.payment is not None else ()
        )
    elif isinstance(event, PromiseItemReturnedEvent):
        postings = tuple(LedgerPosting(item.account_id, item.resource_id, item.delta) for item in promise_ledger_postings(event))
    elif isinstance(event, PrivateGiftChangedEvent) and event.transfer is not None:
        transfer = event.transfer
        postings = (
            LedgerPosting(transfer.from_account_id, transfer.resource_id, transfer.quantity.copy_negate()),
            LedgerPosting(transfer.to_account_id, transfer.resource_id, transfer.quantity),
        )
    elif isinstance(event, InstitutionalCreditChangedEvent) and event.transfer is not None:
        transfer = event.transfer
        amount = Decimal(transfer.amount_minor)
        postings = (
            LedgerPosting(transfer.from_account_id, transfer.currency_resource_id, amount.copy_negate()),
            LedgerPosting(transfer.to_account_id, transfer.currency_resource_id, amount),
        )
    elif isinstance(event, InstitutionalTreasuryMobilizedEvent):
        postings = (
            *(LedgerPosting(leg.account_id, event.currency_resource_id, leg.quantity.copy_negate()) for leg in event.allocations),
            LedgerPosting(event.destination_account_id, event.currency_resource_id, Decimal(event.amount_minor)),
        )
    elif isinstance(event, ResourceTransferredEvent):
        postings = (
            LedgerPosting(event.from_account_id, event.resource_id, event.quantity.copy_negate()),
            LedgerPosting(event.to_account_id, event.resource_id, event.quantity),
        )
    elif isinstance(event, OrganizationStrategyReviewResolvedEvent) and event.review.transfer is not None:
        transfer = event.review.transfer
        postings = (
            LedgerPosting(transfer.from_account_id, transfer.resource_id, transfer.quantity.copy_negate()),
            LedgerPosting(transfer.to_account_id, transfer.resource_id, transfer.quantity),
        )
    elif isinstance(event, OrganizationStrategyReviewResolvedEvent) and event.review.service_provision is not None:
        provision = event.review.service_provision
        postings = (
            LedgerPosting(provision.from_account_id, provision.resource_id, provision.quantity.copy_negate()),
            LedgerPosting(provision.to_account_id, provision.resource_id, provision.quantity),
        )
    elif isinstance(event, StoryMilestoneResolvedEvent) and event.transfer is not None:
        transfer = event.transfer
        postings = (
            LedgerPosting(transfer.from_account_id, transfer.resource_id, transfer.quantity.copy_negate()),
            LedgerPosting(transfer.to_account_id, transfer.resource_id, transfer.quantity),
        )
    elif isinstance(event, ChallengeResolvedEvent) and event.fee is not None:
        fee = event.fee
        postings = (
            LedgerPosting(fee.from_account_id, fee.resource_id, fee.quantity.copy_negate()),
            LedgerPosting(fee.to_account_id, fee.resource_id, fee.quantity),
        )
    elif isinstance(event, ShipmentReliefDistributedEvent):
        plan = event.plan
        postings = (
            LedgerPosting(plan.source_account_id, plan.resource_id, plan.quantity.copy_negate()),
            LedgerPosting(plan.recipient_account_id, plan.resource_id, plan.quantity),
        )
    elif isinstance(event, ResourceConsumedEvent):
        postings = tuple(
            posting
            for flow in event.flows
            for posting in (
                LedgerPosting(flow.holder_account_id, flow.resource_id, flow.quantity.copy_negate()),
                LedgerPosting(flow.sink_account_id, flow.resource_id, flow.quantity),
            )
        )
    elif isinstance(event, BackgroundNeedsAdvancedEvent):
        postings = tuple(
            posting
            for agent in event.expected_agents
            if agent.action in {"eat", "drink"}
            for lot in agent.consumption_lots
            for posting in (
                LedgerPosting(lot.account_id, agent.resource_id, lot.quantity.copy_negate()),
                LedgerPosting(agent.consumption_sink_account_id, agent.resource_id, lot.quantity),
            )
        )
    elif isinstance(event, BackgroundRoutineAdvancedEvent):
        postings = tuple(
            posting
            for agent in event.expected_agents
            for care in (agent.water, agent.food)
            if care is not None and care.action_count > 0 and care.sink_account_id is not None
            for lot in care.consumption_lots
            for posting in (
                LedgerPosting(lot.account_id, care.resource_id, lot.quantity.copy_negate()),
                LedgerPosting(care.sink_account_id, care.resource_id, lot.quantity),
            )
        )
    elif isinstance(event, ResourceProducedEvent):
        postings = tuple(
            posting
            for flow in event.consumed_inputs
            for posting in (
                LedgerPosting(flow.holder_account_id, flow.resource_id, flow.quantity.copy_negate()),
                LedgerPosting(flow.sink_account_id, flow.resource_id, flow.quantity),
            )
        ) + tuple(
            posting
            for flow in event.produced_outputs
            for posting in (
                LedgerPosting(flow.source_account_id, flow.resource_id, flow.quantity.copy_negate()),
                LedgerPosting(flow.holder_account_id, flow.resource_id, flow.quantity),
            )
        )
    elif isinstance(event, RenewableResourceHarvestedEvent):
        postings = tuple(
            posting
            for item in event.items
            for recipient in item.recipients
            for posting in (
                LedgerPosting(item.source_account_id, item.resource_id, recipient.quantity.copy_negate()),
                LedgerPosting(recipient.account_id, item.resource_id, recipient.quantity),
            )
        )
    elif isinstance(event, MarketTradeExecutedEvent):
        with localcontext() as context:
            context.prec = 80
            payment = Decimal(event.unit_price_minor) * event.quantity
        if payment != payment.to_integral_value():
            raise InvalidEvent("Market payment must resolve to an integer number of minor currency units.")
        postings = (
            LedgerPosting(event.stock_account_id, event.resource_id, event.quantity.copy_negate()),
            LedgerPosting(event.buyer_resource_account_id, event.resource_id, event.quantity),
            LedgerPosting(event.buyer_currency_account_id, event.currency_resource_id, payment.copy_negate()),
            LedgerPosting(event.seller_currency_account_id, event.currency_resource_id, payment),
        )
    elif isinstance(event, ShipmentDispatchedEvent):
        postings = (
            LedgerPosting(event.source_account_id, event.resource_id, event.quantity.copy_negate()),
            LedgerPosting(event.transit_account_id, event.resource_id, event.quantity),
        )
    elif isinstance(event, (ShipmentArrivalDeliveredEvent, ShipmentReceiptAcceptedEvent)):
        postings = tuple(
            posting
            for flow in event.flows
            for posting in (
                LedgerPosting(flow.transit_account_id, flow.resource_id, flow.quantity.copy_negate()),
                LedgerPosting(flow.destination_account_id, flow.resource_id, flow.quantity),
            )
        )
    elif isinstance(event, ShipmentSpoilageResolvedEvent):
        postings = tuple(
            posting
            for lot in event.spoiled_lots
            for posting in (
                LedgerPosting(event.transit_account_id, event.resource_id, lot.quantity.copy_negate()),
                LedgerPosting(lot.destruction_sink_account_id, event.resource_id, lot.quantity),
            )
        )
    else:
        return ()
    with localcontext() as context:
        context.prec = _ledger_precision(postings)
        for resource_id in {posting.resource_id for posting in postings}:
            total = sum(
                (posting.delta for posting in postings if posting.resource_id == resource_id),
                Decimal("0"),
            )
            if total != 0:
                raise InvalidEvent(f"Resource ledger postings for {resource_id} must sum to zero.")
    return postings


def _apply_resource_flow_event(
    state: WorldState,
    event: ResourceConsumedEvent | ResourceProducedEvent,
) -> WorldState:
    postings = ledger_postings(event)
    validate_ledger_postings(postings)
    deltas: dict[UUID, Decimal] = {}
    with localcontext() as context:
        context.prec = _ledger_precision(postings)
        for posting in postings:
            account = state.resources.get(posting.account_id)
            if account is None:
                raise InvalidEvent(f"Resource account {posting.account_id} does not exist.")
            if account.resource_id != posting.resource_id:
                raise InvalidEvent(f"Resource account {posting.account_id} has the wrong resource.")
            deltas[posting.account_id] = deltas.get(posting.account_id, Decimal("0")) + posting.delta

        if isinstance(event, ResourceConsumedEvent):
            if event.consumer_id is not None and event.consumer_id not in state.entities:
                raise InvalidEvent(f"Resource consumer {event.consumer_id} does not exist.")
            for flow in event.flows:
                _validate_flow_accounts(
                    state,
                    flow,
                    source_account_id=flow.holder_account_id,
                    target_account_id=flow.sink_account_id,
                    expected_source_type="holder",
                    expected_target_type="consumption_sink",
                )
                if (
                    event.consumer_id is not None
                    and state.resources[flow.holder_account_id].owner_id != event.consumer_id
                ):
                    raise InvalidEvent("Consumed holder account must belong to the declared consumer.")
        else:
            if event.producer_id is not None:
                _validate_production_recipe(state, event)
            for flow in event.consumed_inputs:
                _validate_flow_accounts(
                    state,
                    flow,
                    source_account_id=flow.holder_account_id,
                    target_account_id=flow.sink_account_id,
                    expected_source_type="holder",
                    expected_target_type="consumption_sink",
                )
                if (
                    event.producer_id is not None
                    and state.resources[flow.holder_account_id].owner_id != event.producer_id
                ):
                    raise InvalidEvent("Production input account must belong to the declared producer.")
            for flow in event.produced_outputs:
                source = state.resources.get(flow.source_account_id)
                target = state.resources.get(flow.holder_account_id)
                if source is None or target is None:
                    raise InvalidEvent("Production source and destination accounts must exist.")
                if source.resource_id != flow.resource_id or target.resource_id != flow.resource_id:
                    raise InvalidEvent("Production accounts and flow must use the same resource.")
                if source.account_type != "production_source" or target.account_type != "holder":
                    raise InvalidEvent("Production output requires a production source and holder account.")
                if event.producer_id is not None and source.owner_id != event.producer_id:
                    raise InvalidEvent("Production source quota must belong to the declared producer.")
                if event.producer_id is not None and target.owner_id != event.producer_id:
                    raise InvalidEvent("Production output holder must belong to the declared producer.")

        resources = dict(state.resources)
        for account_id, delta in deltas.items():
            account = state.resources[account_id]
            new_balance = account.balance + delta
            if account.account_type == "holder" and new_balance < 0:
                raise InsufficientResources(
                    f"Account {account_id} has {account.balance} {account.resource_id}; "
                    f"flow requires {-delta}."
                )
            producer_scoped_production = isinstance(event, ResourceProducedEvent) and event.producer_id is not None
            if account.account_type in {"production_source", "issuance_source"} and producer_scoped_production and (
                account.credit_limit is None or new_balance < account.credit_limit.copy_negate()
            ):
                raise InsufficientResources(
                    f"Source account {account_id} has exhausted its finite {account.resource_id} quota."
                )
            resources[account_id] = account.model_copy(update={"balance": new_balance})
    return _validated_state(state, {"resources": resources})


def _validate_production_recipe(state: WorldState, event: ResourceProducedEvent) -> None:
    producer = state.entities.get(event.producer_id)
    if producer is None:
        raise InvalidEvent(f"Production entity {event.producer_id} does not exist.")
    raw_production = producer.components.get("production")
    if raw_production is None:
        raise InvalidEvent("The declared producer has no registered production component.")
    try:
        production = ProductionComponent.model_validate(raw_production)
    except Exception as exc:
        raise InvalidEvent(f"The producer has an invalid production component: {exc}") from exc
    recipe = next((item for item in production.recipes if item.recipe_id == event.recipe_id), None)
    if recipe is None:
        raise InvalidEvent(f"Production recipe {event.recipe_id!r} is not registered for the producer.")

    with localcontext() as context:
        context.prec = 50
        expected_inputs: dict[str, Decimal] = {}
        expected_outputs: dict[str, Decimal] = {}
        for flow in recipe.inputs:
            expected_inputs[flow.resource_id] = (
                expected_inputs.get(flow.resource_id, Decimal("0")) + flow.quantity * event.batch_count
            )
        for flow in recipe.outputs:
            expected_outputs[flow.resource_id] = (
                expected_outputs.get(flow.resource_id, Decimal("0")) + flow.quantity * event.batch_count
            )
        actual_inputs = _flow_totals(event.consumed_inputs)
        actual_outputs = _flow_totals(event.produced_outputs)
    if actual_inputs != expected_inputs or actual_outputs != expected_outputs:
        raise InvalidEvent("Production flows must exactly match the registered recipe for the selected batch count.")


class _ResourceFlow(Protocol):
    resource_id: str
    quantity: Decimal


def _flow_totals(flows: Iterable[_ResourceFlow]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    with localcontext() as context:
        context.prec = 50
        for flow in flows:
            totals[flow.resource_id] = totals.get(flow.resource_id, Decimal("0")) + flow.quantity
    return totals


def _validate_flow_accounts(
    state: WorldState,
    flow: ConsumedResourceFlow,
    *,
    source_account_id: UUID,
    target_account_id: UUID,
    expected_source_type: str,
    expected_target_type: str,
) -> None:
    if source_account_id == target_account_id:
        raise InvalidEvent("A resource flow requires separate holder and system accounts.")
    source = state.resources.get(source_account_id)
    target = state.resources.get(target_account_id)
    if source is None or target is None:
        raise InvalidEvent("Resource flow source and destination accounts must exist.")
    if source.resource_id != flow.resource_id or target.resource_id != flow.resource_id:
        raise InvalidEvent("Resource flow accounts and flow must use the same resource.")
    if source.account_type != expected_source_type or target.account_type != expected_target_type:
        raise InvalidEvent("Resource flow account roles do not match the event type.")


def validate_ledger_postings(postings: tuple[LedgerPosting, ...]) -> None:
    totals: dict[str, Decimal] = {}
    with localcontext() as context:
        context.prec = _ledger_precision(postings)
        for posting in postings:
            if not posting.delta.is_finite():
                raise InvalidEvent("Ledger postings must be finite decimal values.")
            totals[posting.resource_id] = totals.get(posting.resource_id, Decimal("0")) + posting.delta
    unbalanced = {resource: total for resource, total in totals.items() if total != 0}
    if unbalanced:
        raise InvalidEvent(f"Ledger batch is unbalanced: {unbalanced}.")


def _ledger_precision(postings: tuple[LedgerPosting, ...]) -> int:
    max_digits = max((len(posting.delta.as_tuple().digits) for posting in postings), default=1)
    aggregation_margin = len(str(max(1, len(postings)))) + 2
    return max(40, max_digits + aggregation_margin)
