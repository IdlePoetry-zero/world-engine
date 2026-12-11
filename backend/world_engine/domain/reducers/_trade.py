"""Trade."""

from __future__ import annotations

from decimal import Decimal, localcontext
from uuid import UUID, uuid5
from ..errors import InsufficientResources, InvalidEvent
from ..gameplay_events import MarketTradeExecutedEvent
from ..components import InventoryComponent, InventoryLot, MarketComponent
from ..models import WorldState
from ._ledger import _ledger_precision, ledger_postings, validate_ledger_postings
from . import _validated_state

def _apply_market_trade(state: WorldState, event: MarketTradeExecutedEvent) -> WorldState:
    """Atomically settle one listing against account balances and inventory lots."""
    buyer = state.entities.get(event.buyer_id)
    seller = state.entities.get(event.seller_id)
    market_entity = state.entities.get(event.market_id)
    if buyer is None or buyer.kind not in {"character", "person"} or buyer.status != "active":
        raise InvalidEvent("Market buyer must be an active character.")
    if seller is None or seller.status != "active" or seller.id == buyer.id:
        raise InvalidEvent("Market seller must be another active entity.")
    if market_entity is None or market_entity.status != "active":
        raise InvalidEvent("Market must be an active registered entity.")
    if buyer.location_id != event.market_id or seller.location_id != event.market_id:
        raise InvalidEvent("Both buyer and seller must be present at the market.")
    try:
        market = MarketComponent.model_validate(market_entity.components.get("market"))
        seller_inventory = InventoryComponent.model_validate(seller.components.get("inventory"))
        buyer_inventory_raw = buyer.components.get("inventory")
        buyer_inventory = InventoryComponent.model_validate(buyer_inventory_raw) if buyer_inventory_raw is not None else None
    except Exception as exc:
        raise InvalidEvent("Trade participants or market have invalid registered components.") from exc
    offer = next((item for item in market.offers if item.listing_id == event.listing_id), None)
    if (
        offer is None
        or not offer.active
        or offer.seller_id != event.seller_id
        or offer.resource_id != event.resource_id
        or offer.stock_account_id != event.stock_account_id
        or market.currency_resource_id != event.currency_resource_id
        or offer.unit_price_minor != event.unit_price_minor
        or event.quantity < offer.minimum_quantity
    ):
        raise InvalidEvent("Trade does not match an active registered market offer.")

    if event.expected_seller_inventory_revision != seller_inventory.revision:
        raise InvalidEvent("Trade seller inventory revision does not match stored inventory.")
    current_buyer_revision = buyer_inventory.revision if buyer_inventory is not None else None
    if event.expected_buyer_inventory_revision != current_buyer_revision:
        raise InvalidEvent("Trade buyer inventory revision does not match stored inventory.")

    stock = state.resources.get(event.stock_account_id)
    buyer_goods = state.resources.get(event.buyer_resource_account_id)
    buyer_money = state.resources.get(event.buyer_currency_account_id)
    seller_money = state.resources.get(event.seller_currency_account_id)
    expected_accounts = (
        (stock, event.resource_id, "holder", event.seller_id, "market stock"),
        (buyer_goods, event.resource_id, "holder", event.buyer_id, "buyer goods"),
        (buyer_money, event.currency_resource_id, "holder", event.buyer_id, "buyer currency"),
        (seller_money, event.currency_resource_id, "holder", event.seller_id, "seller currency"),
    )
    for account, resource_id, account_type, owner_id, label in expected_accounts:
        if (
            account is None
            or account.resource_id != resource_id
            or account.account_type != account_type
            or account.owner_id != owner_id
        ):
            raise InvalidEvent(f"Trade {label} account is missing or has the wrong owner/resource.")

    eligible = [
        lot for lot in seller_inventory.lots
        if lot.account_id == event.stock_account_id
        and lot.resource_id == event.resource_id
        and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)
    ]
    remaining = event.quantity
    sold_ids: list[UUID] = []
    seller_lots: list[InventoryLot] = []
    with localcontext() as decimal_context:
        decimal_context.prec = 50
        for lot in seller_inventory.lots:
            if lot not in eligible or remaining <= 0:
                seller_lots.append(lot)
                continue
            taken = min(lot.quantity, remaining)
            if taken <= 0:
                seller_lots.append(lot)
                continue
            sold_ids.append(lot.lot_id)
            remaining -= taken
            if taken < lot.quantity:
                seller_lots.append(lot.model_copy(update={"quantity": lot.quantity - taken, "revision": lot.revision + 1}))
        if remaining != 0:
            raise InsufficientResources("The seller does not have enough unexpired listed stock lots.")
        if sold_ids != event.source_lot_ids:
            raise InvalidEvent("Trade source_lot_ids must identify the exact deterministic FIFO lots sold.")

    buyer_lot_ids = {lot.lot_id for lot in (buyer_inventory.lots if buyer_inventory else [])}
    if event.buyer_lot_id in buyer_lot_ids:
        raise InvalidEvent("Trade buyer_lot_id already exists in buyer inventory.")
    if event.resource_id == event.currency_resource_id:
        raise InvalidEvent("A market listing cannot exchange a resource for itself.")
    with localcontext() as decimal_context:
        decimal_context.prec = 80
        payment = Decimal(event.unit_price_minor) * event.quantity

    # Currency may also have an inventory subledger. Keep those lots in sync
    # with the debited buyer balance and represent seller proceeds as a new lot.
    buyer_lots = list(buyer_inventory.lots if buyer_inventory else [])
    remaining_payment = payment
    paid_currency_lots: list[InventoryLot] = []
    with localcontext() as decimal_context:
        decimal_context.prec = 80
        for lot in buyer_lots:
            if (
                remaining_payment > 0
                and lot.account_id == event.buyer_currency_account_id
                and lot.resource_id == event.currency_resource_id
                and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)
            ):
                taken = min(lot.quantity, remaining_payment)
                remaining_payment -= taken
                if taken < lot.quantity:
                    paid_currency_lots.append(
                        lot.model_copy(update={"quantity": lot.quantity - taken, "revision": lot.revision + 1})
                    )
            else:
                paid_currency_lots.append(lot)
        buyer_lot = InventoryLot(
            lot_id=event.buyer_lot_id,
            account_id=event.buyer_resource_account_id,
            resource_id=event.resource_id,
            quantity=event.quantity,
            quality=min((lot.quality for lot in eligible if lot.lot_id in sold_ids), default=100),
            origin_event_id=event.event_id,
        )
        next_buyer_inventory = InventoryComponent(
            revision=(buyer_inventory.revision + 1 if buyer_inventory else 1),
            lots=[*paid_currency_lots, buyer_lot],
        )
        seller_lot_id = uuid5(event.event_id, "market.seller_currency_lot")
        if payment > 0:
            if any(lot.lot_id == seller_lot_id for lot in seller_lots):
                raise InvalidEvent("Trade seller currency lot id already exists in seller inventory.")
            seller_lots.append(
                InventoryLot(
                    lot_id=seller_lot_id,
                    account_id=event.seller_currency_account_id,
                    resource_id=event.currency_resource_id,
                    quantity=payment,
                    origin_event_id=event.event_id,
                )
            )
        next_seller_inventory = seller_inventory.model_copy(
            update={"revision": seller_inventory.revision + 1, "lots": seller_lots}
        )

    postings = ledger_postings(event)
    validate_ledger_postings(postings)
    deltas: dict[UUID, Decimal] = {}
    with localcontext() as decimal_context:
        decimal_context.prec = _ledger_precision(postings)
        for posting in postings:
            deltas[posting.account_id] = deltas.get(posting.account_id, Decimal("0")) + posting.delta
        resources = dict(state.resources)
        for account_id, delta in deltas.items():
            account = state.resources[account_id]
            balance = account.balance + delta
            if account.account_type == "holder" and balance < 0:
                raise InsufficientResources(f"Account {account_id} has insufficient {account.resource_id}.")
            resources[account_id] = account.model_copy(update={"balance": balance})

    entities = dict(state.entities)
    entities[seller.id] = seller.model_copy(
        update={"components": {**seller.components, "inventory": next_seller_inventory.model_dump(mode="json")}}
    )
    entities[buyer.id] = buyer.model_copy(
        update={"components": {**buyer.components, "inventory": next_buyer_inventory.model_dump(mode="json")}}
    )
    return _validated_state(state, {"entities": entities, "resources": resources})
