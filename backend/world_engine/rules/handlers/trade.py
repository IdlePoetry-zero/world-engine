"""Trade."""

from __future__ import annotations

from decimal import Decimal, localcontext
from hashlib import sha256
from uuid import UUID
from world_engine.domain.components import (
    InventoryComponent,
    InventoryLot,
    MarketComponent,
    ProductionComponent,
)
from world_engine.domain.received_supply_goal_receipts import build_received_supply_goal_receipts
from world_engine.domain.gameplay_events import (
    ComponentReplacedEvent,
    ConsumedResourceFlow,
    MarketTradeExecutedEvent,
    ProducedResourceFlow,
    ProvenanceReference,
    ResourceAccountOpenedEvent,
    ResourceConversion,
    ResourceProducedEvent,
)
from world_engine.domain.models import DomainEvent, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_plans import NPC_TRADE_TICKS
from ..contracts import ProduceIntent, RuleContext, RuleOutcome, RuleResolution, TradeIntent
from .shared import _CONSUMPTION_SINK_TYPES, _fits_resource_balance, _observed_entities

class TradeHandlers:
    def _trade(self, state: WorldState, actor: WorldEntity, intent: TradeIntent, context: RuleContext) -> RuleResolution:
        duration = NPC_TRADE_TICKS
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        settlement = self._trade_settlement(state, actor, intent, context)
        if settlement.outcome.status == "rejected":
            return settlement
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events: list[DomainEvent] = [item for item in (needs_event,) if item is not None]
        events.extend(settlement.events)
        if deprivation is not None:
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        status, code, message = settlement.outcome.status, settlement.outcome.code, settlement.outcome.message
        if life_event is not None:
            events.append(life_event)
            status, code, message = "partial", "lifespan_expired", "The trade settled as the character reached the end of their lifespan."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "The trade settled, but hunger or thirst caused an injury."
        return self._resolution(
            state, context, status=status, code=code, message=message,
            details=settlement.outcome.details, elapsed_ticks=duration, events=events,
        )

    def npc_trade_quote(
        self, state: WorldState, actor: WorldEntity, intent: TradeIntent, context: RuleContext,
    ) -> RuleResolution:
        """Preflight one proposed order before it enters the shared clock."""
        return self._trade_settlement(state, actor, intent, context, quote_only=True)

    def _trade_settlement(
        self, state: WorldState, actor: WorldEntity, intent: TradeIntent, context: RuleContext,
        *, quote_only: bool = False, public_terms_only: bool = False,
    ) -> RuleResolution:
        """Build the atomic exchange against current stock, cash and the current listing."""
        market_entity = state.entities.get(actor.location_id) if actor.location_id is not None else None
        if market_entity is None or market_entity.status != "active":
            return self._rejected(context, "market_unavailable", "The character must be at an active market.")
        if market_entity.components.get("hidden") is True and market_entity.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "market_unavailable", "The character must be at an active market.")
        try:
            market = MarketComponent.model_validate(market_entity.components.get("market"))
        except Exception:
            return self._rejected(context, "market_unavailable", "There is no valid registered market here.")
        ceiling = intent.price_ceiling
        if ceiling is not None and ceiling.currency_resource_id != market.currency_resource_id:
            return self._rejected(
                context,
                "price_ceiling_currency_mismatch",
                "The market currency no longer matches the purchase price ceiling.",
            )
        offer = next((candidate for candidate in market.offers if candidate.listing_id == intent.listing_id), None)
        if offer is None or not offer.active:
            return self._rejected(context, "listing_unavailable", "That market listing is not active.")
        seller = state.entities.get(offer.seller_id)
        if offer.seller_id == actor.id and (not quote_only or public_terms_only):
            return self._rejected(context, "trade_own_listing", "A character cannot buy their own market listing.")
        if (seller is not None and seller.id != actor.id and seller.components.get("hidden") is True
                and seller.id not in _observed_entities(state, actor.id)):
            return self._rejected(context, "listing_unavailable", "That market listing is not active.")
        if intent.quantity < offer.minimum_quantity:
            return self._rejected(context, "below_minimum_quantity", "The requested quantity is below the listing minimum.")
        if offer.resource_id == market.currency_resource_id:
            return self._rejected(context, "invalid_market_offer", "A listing cannot sell the market's own currency for itself.")
        if seller is None or seller.status != "active" or seller.location_id != market_entity.id:
            return self._rejected(context, "seller_unavailable", "The listed seller is not present at this market.")
        if not public_terms_only:
            try:
                stock = state.resources[offer.stock_account_id]
                seller_inventory = InventoryComponent.model_validate(seller.components.get("inventory"))
            except Exception:
                return self._rejected(context, "listing_unavailable", "The listing has no valid seller stock account or inventory.")
            if stock.account_type != "holder" or stock.owner_id != seller.id or stock.resource_id != offer.resource_id:
                return self._rejected(context, "listing_unavailable", "The listing stock account does not belong to its seller.")
        buyer_money = self._holder_account(state, actor.id, market.currency_resource_id)
        buyer_goods = self._holder_account(state, actor.id, offer.resource_id)
        with localcontext() as decimal_context:
            decimal_context.prec = 80
            payment = intent.quantity * offer.unit_price_minor
        if payment != payment.to_integral_value():
            return self._rejected(context, "fractional_minor_unit", "The requested quantity does not resolve to an integer minor-unit payment.")
        if ceiling is not None and payment > ceiling.max_total_minor:
            return self._rejected(
                context,
                "price_ceiling_exceeded",
                "The current whole-transaction payment exceeds the purchase price ceiling.",
            )
        if buyer_money is None or buyer_money.balance < payment:
            return self._rejected(context, "insufficient_currency", "The character does not hold enough market currency.")
        if public_terms_only:
            # This is a candidate for a buyer, never an execution receipt.
            # Real orders still go through inventory, provenance and settlement.
            return RuleResolution(
                outcome=RuleOutcome(status="succeeded", code="listing_payable",
                                    message="The posted terms fit the buyer's budget. Availability is unconfirmed."),
                ruleset_version=context.ruleset_version,
            )
        seller_money = self._holder_account(state, seller.id, market.currency_resource_id)
        seller_money_balance = seller_money.balance if seller_money is not None else Decimal("0")
        buyer_goods_balance = buyer_goods.balance if buyer_goods is not None else Decimal("0")
        if not _fits_resource_balance(seller_money_balance + payment):
            return self._rejected(context, "currency_balance_limit", "The seller's currency account cannot hold the sale proceeds.")
        if not _fits_resource_balance(buyer_goods_balance + intent.quantity):
            return self._rejected(context, "resource_balance_limit", "The buyer's resource account cannot hold this quantity.")
        try:
            _, source_lot_ids = self._inventory_reduction(
                state,
                seller,
                [(offer.stock_account_id, offer.resource_id, intent.quantity)],
                context,
                "trade.inventory.plan",
            )
        except ValueError as exc:
            return self._rejected(context, "insufficient_stock", str(exc))
        account_events: list[DomainEvent] = []

        def ensure_holder(owner: WorldEntity, resource_id: str, current: ResourceAccount | None, label: str) -> UUID:
            if current is not None:
                return self._account_id(state, current)
            new_id = self._event_id(context, f"trade.account.{label}.{owner.id}.{resource_id}")
            account_events.append(
                ResourceAccountOpenedEvent(
                    event_id=self._event_id(context, f"trade.account_opened.{label}"),
                    account_id=new_id,
                    owner_id=owner.id,
                    resource_id=resource_id,
                )
            )
            return new_id

        buyer_goods_id = ensure_holder(actor, offer.resource_id, buyer_goods, "buyer_goods")
        buyer_money_id = ensure_holder(actor, market.currency_resource_id, buyer_money, "buyer_currency")
        seller_money_id = ensure_holder(seller, market.currency_resource_id, seller_money, "seller_currency")
        buyer_inventory_raw = actor.components.get("inventory")
        try:
            buyer_inventory = InventoryComponent.model_validate(buyer_inventory_raw) if buyer_inventory_raw is not None else None
        except Exception:
            return self._rejected(context, "invalid_inventory", "The buyer inventory is invalid.")
        trade = MarketTradeExecutedEvent(
            event_id=self._event_id(context, "trade.settled"),
            buyer_id=actor.id,
            seller_id=seller.id,
            market_id=market_entity.id,
            listing_id=offer.listing_id,
            resource_id=offer.resource_id,
            currency_resource_id=market.currency_resource_id,
            quantity=intent.quantity,
            unit_price_minor=offer.unit_price_minor,
            stock_account_id=offer.stock_account_id,
            buyer_resource_account_id=buyer_goods_id,
            buyer_currency_account_id=buyer_money_id,
            seller_currency_account_id=seller_money_id,
            source_lot_ids=source_lot_ids,
            buyer_lot_id=self._event_id(context, "trade.buyer_lot"),
            expected_seller_inventory_revision=seller_inventory.revision,
            expected_buyer_inventory_revision=buyer_inventory.revision if buyer_inventory else None,
        )
        # This is a proposal. The caller validates the final ordered batch at
        # the instant when its accounts and inventory will actually change.
        receipt_updates = () if quote_only else build_received_supply_goal_receipts(
            state, receiver_id=actor.id, resource_id=offer.resource_id,
            quantity=intent.quantity, receipt_event_id=trade.event_id,
        )
        return RuleResolution(
            ruleset_version=context.ruleset_version, events=[*account_events, trade, *receipt_updates],
            outcome=RuleOutcome(
                status="succeeded", code="trade_completed", message="The market trade settled against the registered offer.",
                details={"listing_id": str(offer.listing_id), "resource_id": offer.resource_id,
                         "quantity": format(intent.quantity, "f"), "payment_minor": format(payment, "f")},
            ),
        )

    def _produce(self, state: WorldState, actor: WorldEntity, intent: ProduceIntent, context: RuleContext) -> RuleResolution:
        settlement = self._production_settlement(state, actor, intent, context, check_advance=True)
        if settlement.outcome.status == "rejected":
            return settlement
        duration = int(settlement.outcome.details["duration_seconds"])
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events: list[DomainEvent] = []
        for event in settlement.events:
            if isinstance(event, ResourceProducedEvent) and needs_event is not None:
                events.append(needs_event)
            events.append(event)
        if deprivation is not None:
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)
        status, code, message = settlement.outcome.status, settlement.outcome.code, settlement.outcome.message
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "Production completed as the character reached the end of their lifespan."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "Production completed, but hunger or thirst caused an injury."
        return self._resolution(
            state, context, status=status, code=code, message=message, details=settlement.outcome.details,
            elapsed_ticks=duration, events=events,
        )

    def _production_settlement(
        self, state: WorldState, actor: WorldEntity, intent: ProduceIntent, context: RuleContext, *, check_advance: bool = False,
    ) -> RuleResolution:
        """Build the registered, atomic inventory conversion without advancing time."""
        producer = state.entities.get(intent.producer_id)
        if producer is None or producer.status != "active":
            return self._rejected(context, "producer_unavailable", "The registered producer is not active.")
        colocated = producer.id == actor.id or actor.location_id == producer.id or (
            producer.location_id is not None and producer.location_id == actor.location_id
        )
        if not colocated:
            return self._rejected(context, "producer_unavailable", "The character must be present at the producer.")
        try:
            production = ProductionComponent.model_validate(producer.components.get("production"))
        except Exception:
            return self._rejected(context, "recipe_unavailable", "The producer has no valid registered production recipes.")
        recipe = next((entry for entry in production.recipes if entry.recipe_id == intent.recipe_id), None)
        if recipe is None:
            return self._rejected(context, "recipe_unavailable", "That recipe is not registered for this producer.")
        if recipe.required_skill is not None and self._skill_level(actor, recipe.required_skill) < recipe.required_skill_level:
            return self._rejected(context, "skill_requirement_unmet", "The character lacks the required skill level for this recipe.")
        with localcontext() as decimal_context:
            decimal_context.prec = 50
            input_requirements = [
                (flow.resource_id, flow.quantity * intent.batch_count) for flow in recipe.inputs
            ]
            output_requirements = [
                (flow.resource_id, flow.quantity * intent.batch_count) for flow in recipe.outputs
            ]
        duration = recipe.duration_ticks * intent.batch_count
        if check_advance:
            issue = self._duration_issue(state, actor, duration)
            if issue is not None:
                return self._rejected(context, *issue)

        input_flows: list[ConsumedResourceFlow] = []
        inventory_requirements: list[tuple[UUID, str, Decimal]] = []
        for resource_id, quantity in input_requirements:
            holder = self._holder_account(state, producer.id, resource_id)
            sink = self._system_account(state, resource_id, _CONSUMPTION_SINK_TYPES)
            if holder is None or sink is None:
                return self._rejected(context, "production_account_missing", f"No holder or consumption sink exists for {resource_id}.")
            if holder.balance < quantity:
                return self._rejected(context, "insufficient_input", f"The producer lacks enough {resource_id} for this recipe.")
            inventory_requirements.append((self._account_id(state, holder), resource_id, quantity))
            input_flows.append(
                ConsumedResourceFlow(
                    holder_account_id=self._account_id(state, holder),
                    sink_account_id=self._account_id(state, sink),
                    resource_id=resource_id,
                    quantity=quantity,
                )
            )

        output_flows: list[ProducedResourceFlow] = []
        account_events: list[DomainEvent] = []
        for resource_id, quantity in output_requirements:
            source = next(
                (
                    account for account in state.resources.values()
                    if account.account_type == "production_source"
                    and account.owner_id == producer.id
                    and account.resource_id == resource_id
                ),
                None,
            )
            if source is None or source.credit_limit is None:
                return self._rejected(context, "production_quota_missing", f"No finite producer quota exists for {resource_id}.")
            with localcontext() as decimal_context:
                decimal_context.prec = 50
                if source.balance - quantity < source.credit_limit.copy_negate():
                    return self._rejected(context, "production_quota_exhausted", f"The finite production quota for {resource_id} is exhausted.")
            holder = self._holder_account(state, producer.id, resource_id)
            current_output_balance = holder.balance if holder is not None else Decimal("0")
            if not _fits_resource_balance(current_output_balance + quantity):
                return self._rejected(context, "resource_balance_limit", f"The producer cannot hold more {resource_id}.")
            if holder is None:
                holder_id = self._event_id(context, f"produce.account.{producer.id}.{resource_id}")
                account_events.append(
                    ResourceAccountOpenedEvent(
                        event_id=self._event_id(context, f"produce.account_opened.{resource_id}"),
                        account_id=holder_id,
                        owner_id=producer.id,
                        resource_id=resource_id,
                    )
                )
            else:
                holder_id = self._account_id(state, holder)
            output_flows.append(
                ProducedResourceFlow(
                    source_account_id=self._account_id(state, source),
                    holder_account_id=holder_id,
                    resource_id=resource_id,
                    quantity=quantity,
                )
            )

        try:
            inventory_event, _ = self._inventory_reduction(
                state, producer, inventory_requirements, context, "produce.inventory_inputs"
            )
            if inventory_event is None:
                return self._rejected(context, "invalid_recipe", "A production recipe must consume registered inventory lots.")
            reduced_inventory = InventoryComponent.model_validate(inventory_event.replacement)
        except ValueError as exc:
            return self._rejected(context, "insufficient_input_lots", str(exc))

        conversions: list[ResourceConversion] = []
        steps = max(len(input_requirements), len(output_requirements))
        for index in range(steps):
            input_resource, input_quantity = input_requirements[index] if index < len(input_requirements) else (output_requirements[index][0], Decimal("0"))
            output_resource, output_quantity = output_requirements[index] if index < len(output_requirements) else (input_resource, Decimal("0"))
            conversions.append(
                ResourceConversion(
                    step_id=f"recipe.step.{index}",
                    input_resource_id=input_resource,
                    input_quantity=input_quantity,
                    output_resource_id=output_resource,
                    output_quantity=output_quantity,
                )
            )
        try:
            produced = ResourceProducedEvent(
                event_id=self._event_id(context, "produce.completed"),
                producer_id=producer.id,
                recipe_id=recipe.recipe_id,
                batch_count=intent.batch_count,
                consumed_inputs=input_flows,
                produced_outputs=output_flows,
                conversions=conversions,
                provenance=[
                    ProvenanceReference(
                        kind="rule",
                        reference_id=f"{context.ruleset_version}:production:{recipe.recipe_id}",
                        notes="Validated registered producer recipe and finite source quota.",
                    )
                ],
            )
        except Exception as exc:
            return self._rejected(context, "invalid_recipe_batch", f"The selected batch exceeds a registered quantity bound: {exc}")

        output_lots = [
            InventoryLot(
                lot_id=self._event_id(context, f"produce.output_lot.{index}"),
                account_id=flow.holder_account_id,
                resource_id=flow.resource_id,
                quantity=flow.quantity,
                origin_event_id=produced.event_id,
            )
            for index, flow in enumerate(output_flows)
        ]
        output_inventory = reduced_inventory.model_copy(
            update={"revision": reduced_inventory.revision + 1, "lots": [*reduced_inventory.lots, *output_lots]}
        )
        inventory_output_event = ComponentReplacedEvent(
            event_id=self._event_id(context, "produce.inventory_outputs"),
            entity_id=producer.id,
            component_name="inventory",
            expected_revision=reduced_inventory.revision,
            replacement=output_inventory.model_dump(mode="json"),
        )
        details: dict[str, object] = {
            "producer_id": str(producer.id), "recipe_id": recipe.recipe_id,
            "batch_count": intent.batch_count, "duration_seconds": duration,
        }
        if not check_advance:
            details["recipe_terms_hash"] = sha256(recipe.model_dump_json().encode("utf-8")).hexdigest()
        return RuleResolution(
            ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(
                status="succeeded", code="production_completed",
                message="The registered recipe consumed inputs and produced its listed outputs.", details=details,
            ),
            events=[*account_events, inventory_event, produced, inventory_output_event],
        )
