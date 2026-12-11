"""Accounts."""

from __future__ import annotations

from ..errors import InvalidEvent
from ..environmental_source_events import (
    EnvironmentalSourceAccountOpenedEvent,
    apply_environmental_source_account_opened,
)
from ..gameplay_events import (
    ShipmentDispatchedEvent,
    ShipmentArrivalDeliveredEvent,
    ShipmentArrivalDeferredEvent,
    ShipmentReceiptAcceptedEvent,
    ShipmentSpoilageResolvedEvent,
    MarketTradeExecutedEvent,
    ResourceAccountOpenedEvent,
)
from ..models import DomainEvent, ResourceAccount, WorldState
from ._trade import _apply_market_trade
from ._shipments import (
    _apply_shipment_arrival_deferred,
    _apply_shipment_arrival_delivered,
    _apply_shipment_dispatched,
    _apply_shipment_receipt_accepted,
)
from ._spoilage import _apply_shipment_spoilage_resolved
from . import _validated_state

def reduce_accounts(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, EnvironmentalSourceAccountOpenedEvent):
        return apply_environmental_source_account_opened(state, event)

    if isinstance(event, ResourceAccountOpenedEvent):
        if event.owner_id not in state.entities:
            raise InvalidEvent("A holder account owner must be an existing entity.")
        if event.account_id in state.resources:
            raise InvalidEvent(f"Resource account {event.account_id} already exists.")
        if any(
            account.account_type == "holder"
            and account.owner_id == event.owner_id
            and account.resource_id == event.resource_id
            for account in state.resources.values()
        ):
            raise InvalidEvent("The owner already has a holder account for this resource.")
        resources = {
            **state.resources,
            event.account_id: ResourceAccount(
                resource_id=event.resource_id,
                balance="0",
                owner_id=event.owner_id,
                account_type="holder",
            ),
        }
        return _validated_state(state, {"resources": resources})

    if isinstance(event, MarketTradeExecutedEvent):
        return _apply_market_trade(state, event)

    if isinstance(event, ShipmentDispatchedEvent):
        return _apply_shipment_dispatched(state, event)

    if isinstance(event, ShipmentArrivalDeliveredEvent):
        return _apply_shipment_arrival_delivered(state, event)

    if isinstance(event, ShipmentArrivalDeferredEvent):
        return _apply_shipment_arrival_deferred(state, event)

    if isinstance(event, ShipmentReceiptAcceptedEvent):
        return _apply_shipment_receipt_accepted(state, event)

    if isinstance(event, ShipmentSpoilageResolvedEvent):
        return _apply_shipment_spoilage_resolved(state, event)
    raise InvalidEvent(f"Unexpected event {event.type!r} in accounts reducer.")
