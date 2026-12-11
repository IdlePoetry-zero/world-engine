"""Shipments."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid5
from world_engine.domain.shipment_relief import plan_shipment_relief
from world_engine.domain.shipment_relief_events import (
    ShipmentReliefDistributedEvent,
    shipment_relief_event_id,
    shipment_relief_visibility,
)
from world_engine.domain.components import InventoryComponent, PlaceComponent, ScheduledEventRecord
from world_engine.domain.shipment import (
    ShipmentAccountFlow,
    ShipmentComponent,
    ShipmentLotManifest,
    ShipmentLotReceipt,
    ShipmentSpoiledLot,
    active_shipments_on_route,
    plan_dispatch_lots,
    shipment_destination_available,
)
from world_engine.domain.errors import DomainError
from world_engine.domain.gameplay_events import (
    ShipmentDispatchedEvent,
    ShipmentArrivalDeliveredEvent,
    ShipmentArrivalDeferredEvent,
    ShipmentReceiptAcceptedEvent,
    ShipmentSpoilageResolvedEvent,
)
from world_engine.domain.models import WorldEntity, WorldState
from ..contracts import (
    DistributeShipmentReliefIntent,
    DispatchShipmentIntent,
    ReceiveShipmentIntent,
    RuleContext,
    RuleResolution,
)
from .shared import _fits_resource_balance, route_access_reason

class ShipmentsHandlers:
    def _dispatch_shipment(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: DispatchShipmentIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if intent.source_owner_id != actor.id:
            return self._rejected(
                context, "shipment_source_not_owned", "The sender must own the source stock account."
            )
        if actor.location_id is None:
            return self._rejected(context, "shipment_origin_missing", "The sender has no physical origin place.")
        origin = state.entities.get(actor.location_id)
        try:
            origin_place = PlaceComponent.model_validate(origin.components.get("place")) if origin else None
        except Exception:
            origin_place = None
        if origin is None or origin_place is None:
            return self._rejected(context, "shipment_origin_invalid", "The sender's location has no registered route map.")
        route = next((item for item in origin_place.routes if item.route_id == intent.route_id), None)
        if route is None or route.from_place_id != origin.id or not route.is_open:
            return self._rejected(context, "shipment_route_unavailable", "The shipment route is not open at the sender's origin.")
        destination_place = state.entities.get(route.to_place_id)
        if destination_place is None or destination_place.status != "active":
            return self._rejected(context, "shipment_destination_unavailable", "The registered destination is unavailable.")
        access_issue = route_access_reason(state, actor, route, destination_place)
        if access_issue is not None:
            return self._rejected(context, *access_issue)
        # Delivery/environment/decision phases own a due tick. Do not let a
        # zero-duration dispatch run ahead of those same-tick events.
        if any(
            item.status == "queued" and item.due_tick <= state.current_tick
            for item in state.scheduled_events
        ):
            return self._rejected(
                context, "scheduled_event_due", "A due world schedule must resolve before another shipment dispatch."
            )
        if not shipment_destination_available(state, intent.destination_owner_id, route.to_place_id):
            return self._rejected(
                context,
                "shipment_receiver_not_present",
                "The named receiver must be active at the registered destination when the shipment is dispatched.",
            )
        source_account = state.resources.get(intent.source_account_id)
        destination_account = state.resources.get(intent.destination_account_id)
        if (
            source_account is None
            or source_account.account_type != "holder"
            or source_account.owner_id != actor.id
            or source_account.resource_id != intent.resource_id
        ):
            return self._rejected(context, "shipment_source_account_invalid", "Source stock is not held by the local sender.")
        if (
            destination_account is None
            or destination_account.account_type != "holder"
            or destination_account.owner_id != intent.destination_owner_id
            or destination_account.resource_id != intent.resource_id
            or intent.destination_account_id == intent.source_account_id
        ):
            return self._rejected(
                context, "shipment_destination_account_invalid", "The destination account does not belong to the named receiver."
            )
        if source_account.balance < intent.quantity:
            return self._rejected(context, "shipment_stock_unavailable", "The sender does not hold enough stock.")
        try:
            source_inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
            InventoryComponent.model_validate(state.entities[intent.destination_owner_id].components.get("inventory"))
        except Exception:
            return self._rejected(
                context, "shipment_inventory_unavailable", "Source and receiver must have typed inventories."
            )
        arrival_tick = state.current_tick + route.travel_ticks
        if arrival_tick > 2**63 - 1:
            return self._rejected(context, "shipment_tick_overflow", "The route arrival exceeds the world clock range.")
        if route.capacity is not None and active_shipments_on_route(state, route.route_id) >= route.capacity:
            return self._rejected(
                context,
                "shipment_route_capacity_full",
                "The registered route has no free in-transit shipment slot.",
            )
        try:
            allocations = plan_dispatch_lots(
                source_inventory,
                source_account_id=intent.source_account_id,
                resource_id=intent.resource_id,
                quantity=intent.quantity,
                arrival_tick=arrival_tick,
            )
        except ValueError:
            return self._rejected(
                context,
                "shipment_stock_expires_before_arrival",
                "Unexpired FIFO lots do not cover the shipment through its exact arrival tick.",
            )

        dispatch_event_id = self._event_id(context, "shipment.dispatched")
        shipment_id = self._event_id(context, "shipment.entity")
        transit_account_id = self._event_id(context, f"shipment.transit-account:{intent.resource_id}")
        arrival_schedule_id = self._event_id(context, "shipment.arrival-schedule")
        lot_transfers = [
            ShipmentLotManifest(
                source_lot_id=allocation.lot_id,
                transit_lot_id=self._event_id(context, f"shipment.transit-lot:{allocation.lot_id}"),
                quantity=allocation.quantity,
            )
            for allocation in allocations
        ]
        source_lots_by_id = {lot.lot_id: lot for lot in source_inventory.lots}
        spoilage_due_tick = min(
            (
                source_lots_by_id[allocation.lot_id].expiry_tick
                for allocation in allocations
                if source_lots_by_id[allocation.lot_id].expiry_tick is not None
            ),
            default=None,
        )
        spoilage_schedule_id = (
            uuid5(dispatch_event_id, f"shipment.spoilage-schedule:{shipment_id}:{spoilage_due_tick}")
            if spoilage_due_tick is not None else None
        )
        visible_to = sorted({str(actor.id), str(intent.destination_owner_id)})
        event = ShipmentDispatchedEvent(
            event_id=dispatch_event_id,
            shipment_id=shipment_id,
            sender_id=actor.id,
            source_owner_id=intent.source_owner_id,
            destination_owner_id=intent.destination_owner_id,
            origin_place_id=origin.id,
            destination_place_id=route.to_place_id,
            route_id=route.route_id,
            resource_id=intent.resource_id,
            quantity=intent.quantity,
            source_account_id=intent.source_account_id,
            transit_account_id=transit_account_id,
            destination_account_id=intent.destination_account_id,
            arrival_schedule_id=arrival_schedule_id,
            departure_tick=state.current_tick,
            arrival_tick=arrival_tick,
            lifecycle_version="expiry_v2",
            spoilage_schedule_id=spoilage_schedule_id,
            spoilage_due_tick=spoilage_due_tick,
            expected_source_inventory_revision=source_inventory.revision,
            expected_source_account_balance=source_account.balance,
            lot_transfers=lot_transfers,
            visibility={"policy": "subject_ids", "subject_ids": visible_to},
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="shipment_dispatched",
            message="The FIFO cargo has left the sender's stock and is in shipment custody until its scheduled arrival.",
            details={"shipment_id": str(shipment_id), "arrival_tick": arrival_tick},
            events=[event],
        )

    def _resolve_shipment_arrival(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: RuleContext,
    ) -> RuleResolution:
        if scheduled.handler_version != "1.0.0" or set(scheduled.payload) != {"shipment_id"}:
            return self._rejected(context, "shipment_schedule_invalid", "The shipment arrival schedule is not valid version 1.0.0.")
        try:
            shipment_id = UUID(str(scheduled.payload["shipment_id"]))
        except (TypeError, ValueError):
            return self._rejected(context, "shipment_schedule_invalid", "The shipment arrival schedule has an invalid identifier.")
        shipment_entity = state.entities.get(shipment_id)
        if shipment_entity is None or shipment_entity.kind != "shipment":
            return self._rejected(context, "shipment_missing", "The scheduled shipment does not exist.")
        try:
            shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
        except Exception:
            return self._rejected(context, "shipment_invalid", "The scheduled shipment state is invalid.")
        if (
            shipment.status != "in_transit"
            or shipment.arrival_schedule_id != scheduled.id
            or shipment.arrival_tick != state.current_tick
            or scheduled.phase != "delivery"
            or scheduled.max_runs != 1
        ):
            return self._rejected(context, "shipment_arrival_stale", "The shipment is not awaiting this exact arrival boundary.")
        visible_to = sorted({str(shipment.sender_id), str(shipment.destination_owner_id)})
        visibility = {"policy": "subject_ids", "subject_ids": visible_to}
        if not shipment_destination_available(state, shipment.destination_owner_id, shipment.destination_place_id):
            event = ShipmentArrivalDeferredEvent(
                event_id=self._event_id(context, f"shipment.arrival-deferred:{shipment_entity.id}:{scheduled.id}"),
                shipment_id=shipment_entity.id,
                expected_shipment_revision=shipment.revision,
                scheduled_event_id=scheduled.id,
                expected_schedule_revision=scheduled.revision,
                arrival_tick=state.current_tick,
                visibility=visibility,
            )
            return self._resolution(
                state,
                context,
                status="partial",
                code="shipment_receipt_pending",
                message="The shipment reached its destination, but its named receiver is unavailable; cargo remains in shipment custody.",
                events=[event],
            )

        if len(shipment.cargo) != 1:
            return self._rejected(context, "shipment_manifest_unsupported", "This resolver version accepts one resource per shipment manifest.")
        cargo = shipment.cargo[0]
        spoilage_schedule = next(
            (item for item in state.scheduled_events if item.id == shipment.spoilage_schedule_id),
            None,
        )
        receiver = state.entities[shipment.destination_owner_id]
        try:
            inventory = InventoryComponent.model_validate(receiver.components.get("inventory"))
        except Exception:
            return self._rejected(context, "shipment_receiver_inventory_invalid", "The shipment receiver has no valid inventory.")
        account = state.resources.get(cargo.destination_account_id)
        if account is None or not _fits_resource_balance(account.balance + cargo.quantity):
            return self._rejected(context, "shipment_receiver_account_limit", "The receiver account cannot hold the arriving quantity.")
        transit_inventory = InventoryComponent.model_validate(shipment_entity.components.get("inventory"))
        lot_by_id = {lot.lot_id: lot for lot in transit_inventory.lots}
        remaining_lots = shipment.remaining_lot_quantities()
        receipts: list[ShipmentLotReceipt] = []
        for manifest_lot in cargo.lots:
            if manifest_lot.transit_lot_id not in remaining_lots:
                continue
            lot = lot_by_id.get(manifest_lot.transit_lot_id)
            if (
                lot is None
                or lot.quantity != remaining_lots[manifest_lot.transit_lot_id]
                or lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick
            ):
                return self._rejected(
                    context,
                    "shipment_spoilage_requires_resolution",
                    "An expired in-transit lot requires the registered spoilage handler before delivery.",
                )
            receipts.append(
                ShipmentLotReceipt(
                    transit_lot_id=lot.lot_id,
                    destination_lot_id=self._event_id(context, f"shipment.receipt-lot:{shipment_entity.id}:{lot.lot_id}"),
                    quantity=lot.quantity,
                )
            )
        event = ShipmentArrivalDeliveredEvent(
            event_id=self._event_id(context, f"shipment.arrival:{shipment_entity.id}:{scheduled.id}"),
            shipment_id=shipment_entity.id,
            expected_shipment_revision=shipment.revision,
            scheduled_event_id=scheduled.id,
            expected_schedule_revision=scheduled.revision,
            expected_spoilage_schedule_revision=(
                spoilage_schedule.revision if spoilage_schedule is not None else None
            ),
            arrival_tick=state.current_tick,
            expected_transit_inventory_revision=transit_inventory.revision,
            expected_destination_inventory_revision=inventory.revision,
            expected_destination_account_balance=account.balance,
            flows=[ShipmentAccountFlow(
                resource_id=cargo.resource_id,
                transit_account_id=cargo.transit_account_id,
                destination_account_id=cargo.destination_account_id,
                quantity=shipment.remaining_quantity,
            )],
            receipts=receipts,
            visibility=visibility,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="shipment_arrived",
            message="The shipment arrived and the named receiver accepted the exact FIFO manifest.",
            details={"shipment_id": str(shipment_entity.id), "arrival_tick": state.current_tick},
            events=[event],
        )

    def _receive_shipment(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: ReceiveShipmentIntent,
        context: RuleContext,
    ) -> RuleResolution:
        shipment_entity = state.entities.get(intent.shipment_id)
        if shipment_entity is None or shipment_entity.kind != "shipment":
            return self._rejected(context, "shipment_missing", "The shipment is unavailable.")
        try:
            shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
        except Exception:
            return self._rejected(context, "shipment_invalid", "The shipment state is invalid.")
        if (
            shipment.status != "awaiting_receipt"
            or shipment.destination_owner_id != actor.id
            or not shipment_destination_available(state, actor.id, shipment.destination_place_id)
        ):
            return self._rejected(
                context,
                "shipment_receipt_unavailable",
                "Only the designated active receiver at the destination can accept this deferred shipment.",
            )
        if len(shipment.cargo) != 1:
            return self._rejected(context, "shipment_manifest_unsupported", "This resolver version accepts one resource per shipment manifest.")
        cargo = shipment.cargo[0]
        if any(item.status == "queued" and item.due_tick <= state.current_tick for item in state.scheduled_events):
            return self._rejected(
                context, "scheduled_event_due", "A due world schedule must resolve before shipment receipt."
            )
        spoilage_schedule = next(
            (item for item in state.scheduled_events if item.id == shipment.spoilage_schedule_id),
            None,
        )
        try:
            inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
            transit_inventory = InventoryComponent.model_validate(shipment_entity.components.get("inventory"))
        except Exception:
            return self._rejected(context, "shipment_inventory_invalid", "The shipment or receiver inventory is invalid.")
        account = state.resources.get(cargo.destination_account_id)
        if account is None or not _fits_resource_balance(account.balance + cargo.quantity):
            return self._rejected(context, "shipment_receiver_account_limit", "The receiver account cannot hold the shipment quantity.")
        lot_by_id = {lot.lot_id: lot for lot in transit_inventory.lots}
        remaining_lots = shipment.remaining_lot_quantities()
        receipts: list[ShipmentLotReceipt] = []
        for manifest_lot in cargo.lots:
            if manifest_lot.transit_lot_id not in remaining_lots:
                continue
            lot = lot_by_id.get(manifest_lot.transit_lot_id)
            if lot is None or lot.quantity != remaining_lots[manifest_lot.transit_lot_id]:
                return self._rejected(context, "shipment_manifest_invalid", "Shipment custody no longer matches its FIFO manifest.")
            if lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick:
                return self._rejected(
                    context,
                    "shipment_spoilage_requires_resolution",
                    "An expired in-transit lot requires the registered spoilage handler before receipt.",
                )
            receipts.append(
                ShipmentLotReceipt(
                    transit_lot_id=lot.lot_id,
                    destination_lot_id=self._event_id(context, f"shipment.receipt-lot:{shipment_entity.id}:{lot.lot_id}"),
                    quantity=lot.quantity,
                )
            )
        visible_to = sorted({str(shipment.sender_id), str(actor.id)})
        event = ShipmentReceiptAcceptedEvent(
            event_id=self._event_id(context, f"shipment.received:{shipment_entity.id}"),
            shipment_id=shipment_entity.id,
            expected_shipment_revision=shipment.revision,
            receiver_id=actor.id,
            received_tick=state.current_tick,
            expected_spoilage_schedule_revision=(
                spoilage_schedule.revision if spoilage_schedule is not None else None
            ),
            expected_transit_inventory_revision=transit_inventory.revision,
            expected_destination_inventory_revision=inventory.revision,
            expected_destination_account_balance=account.balance,
            flows=[ShipmentAccountFlow(
                resource_id=cargo.resource_id,
                transit_account_id=cargo.transit_account_id,
                destination_account_id=cargo.destination_account_id,
                quantity=shipment.remaining_quantity,
            )],
            receipts=receipts,
            visibility={"policy": "subject_ids", "subject_ids": visible_to},
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="shipment_received",
            message="The designated receiver accepted the deferred shipment from shipment custody.",
            details={"shipment_id": str(shipment_entity.id)},
            events=[event],
        )

    def _distribute_shipment_relief(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: DistributeShipmentReliefIntent,
        context: RuleContext,
    ) -> RuleResolution:
        from ..engine import plan_shipment_relief, apply_event
        try:
            plan = plan_shipment_relief(
                state,
                actor_id=actor.id,
                organization_id=intent.organization_id,
                shipment_id=intent.shipment_id,
                recipient_id=intent.recipient_id,
                quantity=intent.quantity,
            )
        except DomainError:
            return self._rejected(
                context,
                "shipment_relief_unavailable",
                "This shipment relief distribution is unavailable in the current state.",
            )

        event = ShipmentReliefDistributedEvent(
            event_id=shipment_relief_event_id(
                context.command_id,
                context.ruleset_version,
                plan.shipment_id,
                plan.recipient_id,
            ),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=actor.id,
            ruleset_version=context.ruleset_version,
            plan=plan,
            visibility=shipment_relief_visibility(actor.id, plan.recipient_id),
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="shipment_relief_distributed",
            message="Shipment relief was distributed according to the registered plan.",
            events=[event],
        )

    def _resolve_shipment_spoilage(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: RuleContext,
    ) -> RuleResolution:
        if scheduled.handler_version != "1.0.0" or set(scheduled.payload) != {"shipment_id"}:
            return self._rejected(context, "shipment_spoilage_schedule_invalid", "The shipment spoilage schedule is not valid version 1.0.0.")
        try:
            shipment_id = UUID(str(scheduled.payload["shipment_id"]))
        except (TypeError, ValueError):
            return self._rejected(context, "shipment_spoilage_schedule_invalid", "The shipment spoilage schedule has an invalid identifier.")
        shipment_entity = state.entities.get(shipment_id)
        if shipment_entity is None or shipment_entity.kind != "shipment":
            return self._rejected(context, "shipment_missing", "The scheduled shipment does not exist.")
        try:
            shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
            transit_inventory = InventoryComponent.model_validate(shipment_entity.components.get("inventory"))
        except Exception:
            return self._rejected(context, "shipment_invalid", "The shipment state is invalid.")
        if (
            shipment.lifecycle_version != "expiry_v2"
            or shipment.status not in {"in_transit", "awaiting_receipt"}
            or shipment.spoilage_schedule_id != scheduled.id
            or scheduled.phase != "delivery"
            or scheduled.due_tick != state.current_tick
            or scheduled.max_runs != 1
            or scheduled.repeat_ticks is not None
        ):
            return self._rejected(context, "shipment_spoilage_stale", "The shipment is not at this exact expiry boundary.")
        if shipment.status == "in_transit":
            return self._rejected(context, "shipment_arrival_pending", "The shipment arrival must resolve before cargo expiry.")
        if len(shipment.cargo) != 1:
            return self._rejected(context, "shipment_manifest_unsupported", "This expiry handler accepts one resource per shipment manifest.")
        cargo = shipment.cargo[0]
        transit_account = state.resources.get(cargo.transit_account_id)
        if transit_account is None:
            return self._rejected(context, "shipment_transit_account_missing", "Shipment custody account is unavailable.")
        current_due = min(
            (lot.expiry_tick for lot in transit_inventory.lots if lot.expiry_tick is not None),
            default=None,
        )
        if current_due != state.current_tick:
            return self._rejected(context, "shipment_spoilage_boundary_mismatch", "The schedule must match the earliest remaining cargo expiry.")
        expired_lots = sorted(
            (lot for lot in transit_inventory.lots if lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick),
            key=lambda lot: str(lot.lot_id),
        )
        if not expired_lots:
            return self._rejected(context, "shipment_spoilage_nothing_due", "No transit lot has reached its expiry boundary.")

        roles = state.metadata.get("resource_roles", {})
        configured = roles.get("destruction_sink_account_ids", {}) if isinstance(roles, dict) else {}
        has_configured_sink = isinstance(configured, dict) and cargo.resource_id in configured
        if has_configured_sink:
            try:
                sink_id = UUID(str(configured[cargo.resource_id]))
            except (TypeError, ValueError):
                return self._rejected(context, "shipment_destruction_sink_invalid", "The configured destruction sink ID is invalid.")
            if sink_id not in state.resources:
                return self._rejected(context, "shipment_destruction_sink_missing", "The configured destruction sink account is missing.")
        else:
            sink_id = uuid5(context.world_id, f"resource-destruction-sink:{cargo.resource_id}")
        sink = state.resources.get(sink_id)
        create_sink = sink is None
        if sink is not None and (
            sink.account_type != "destruction_sink"
            or sink.owner_id is not None
            or sink.resource_id != cargo.resource_id
        ):
            return self._rejected(context, "shipment_destruction_sink_collision", "The stable destruction sink ID is occupied by an incompatible account.")
        if create_sink and has_configured_sink:
            return self._rejected(context, "shipment_destruction_sink_missing", "A configured destruction sink cannot be synthesized during expiry.")
        expired_ids = {lot.lot_id for lot in expired_lots}
        remaining_inventory = [lot for lot in transit_inventory.lots if lot.lot_id not in expired_ids]
        next_due = min(
            (lot.expiry_tick for lot in remaining_inventory if lot.expiry_tick is not None),
            default=None,
        )
        event_id = self._event_id(context, f"shipment.spoilage:{shipment_entity.id}:{scheduled.id}")
        spoiled = [
            ShipmentSpoiledLot(
                transit_lot_id=lot.lot_id,
                quantity=lot.quantity,
                spoiled_tick=state.current_tick,
                event_id=event_id,
                destruction_sink_account_id=sink_id,
            )
            for lot in expired_lots
        ]
        next_schedule_id = (
            self._event_id(context, f"shipment.spoilage-schedule:{shipment_entity.id}:{next_due}")
            if next_due is not None else None
        )
        event = ShipmentSpoilageResolvedEvent(
            event_id=event_id,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            shipment_id=shipment_entity.id,
            expected_shipment_revision=shipment.revision,
            scheduled_event_id=scheduled.id,
            expected_schedule_revision=scheduled.revision,
            spoiled_tick=state.current_tick,
            expected_transit_inventory_revision=transit_inventory.revision,
            expected_transit_account_balance=transit_account.balance,
            resource_id=cargo.resource_id,
            transit_account_id=cargo.transit_account_id,
            destruction_sink_account_id=sink_id,
            expected_destruction_sink_balance=sink.balance if sink is not None else None,
            create_destruction_sink=create_sink,
            spoiled_lots=spoiled,
            next_spoilage_schedule_id=next_schedule_id,
            next_spoilage_due_tick=next_due,
            visibility={
                "policy": "subject_ids",
                "subject_ids": sorted({str(shipment.sender_id), str(shipment.destination_owner_id)}),
            },
        )
        remaining_quantity = shipment.remaining_quantity - sum(
            (lot.quantity for lot in expired_lots), Decimal("0")
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="shipment_spoiled" if remaining_quantity == 0 else "shipment_partial_spoilage",
            message=(
                "All remaining shipment cargo expired in custody."
                if remaining_quantity == 0
                else "Expired shipment lots were recorded; unexpired lots remain in shipment custody."
            ),
            details={
                "shipment_id": str(shipment_entity.id),
                "spoiled_quantity": str(sum((lot.quantity for lot in expired_lots), Decimal("0"))),
                "remaining_quantity": str(remaining_quantity),
                "spoiled_tick": state.current_tick,
            },
            events=[event],
        )
