"""Shipments."""

from __future__ import annotations

from decimal import Decimal, localcontext
from uuid import UUID, uuid5
from ..errors import InvalidEvent
from ..shipment_relief import plan_shipment_relief
from ..shipment_relief_events import ShipmentReliefDistributedEvent
from ..gameplay_events import (
    ShipmentDispatchedEvent,
    ShipmentArrivalDeliveredEvent,
    ShipmentArrivalDeferredEvent,
    ShipmentReceiptAcceptedEvent,
)
from ..components import InventoryComponent, InventoryLot, PlaceComponent, ScheduledEventRecord
from ..inventory import FifoLotAllocation, reduce_fifo_inventory
from ..shipment import (
    ShipmentCargoManifest,
    ShipmentComponent,
    ShipmentDeliveredLot,
    active_shipments_on_route,
    plan_dispatch_lots,
    shipment_destination_available,
)
from ..models import ResourceAccount, WorldEntity, WorldState
from . import _validated_state

def _apply_shipment_dispatched(state: WorldState, event: ShipmentDispatchedEvent) -> WorldState:
    if state.current_tick != event.departure_tick:
        raise InvalidEvent("Shipment dispatch must occur at its recorded departure tick.")
    if event.shipment_id in state.entities or event.transit_account_id in state.resources:
        raise InvalidEvent("Shipment entity or transit account already exists.")
    if any(item.id == event.arrival_schedule_id for item in state.scheduled_events):
        raise InvalidEvent("Shipment arrival schedule already exists.")
    sender = state.entities.get(event.sender_id)
    origin = state.entities.get(event.origin_place_id)
    destination = state.entities.get(event.destination_place_id)
    receiver = state.entities.get(event.destination_owner_id)
    if sender is None or sender.kind not in {"character", "person"} or sender.status != "active":
        raise InvalidEvent("Shipment sender must be an active character.")
    if event.source_owner_id != sender.id or sender.location_id != event.origin_place_id:
        raise InvalidEvent("Shipment source must be the sender's current physical location and stock owner.")
    if origin is None or origin.kind not in {"place", "location"}:
        raise InvalidEvent("Shipment origin must be a registered place.")
    if destination is None or destination.kind not in {"place", "location"} or destination.status != "active":
        raise InvalidEvent("Shipment destination must be an active registered place.")
    if not shipment_destination_available(state, event.destination_owner_id, event.destination_place_id):
        raise InvalidEvent("The named shipment receiver must be present at dispatch.")
    try:
        origin_place = PlaceComponent.model_validate(origin.components.get("place"))
    except Exception as exc:
        raise InvalidEvent("Shipment origin has no valid registered route map.") from exc
    route = next((item for item in origin_place.routes if item.route_id == event.route_id), None)
    if (
        route is None
        or not route.is_open
        or route.from_place_id != event.origin_place_id
        or route.to_place_id != event.destination_place_id
        or event.arrival_tick - event.departure_tick != route.travel_ticks
    ):
        raise InvalidEvent("Shipment must use an open registered route and its exact duration.")
    if route.capacity is not None and active_shipments_on_route(state, route.route_id) >= route.capacity:
        raise InvalidEvent("The registered route has no free shipment slot.")
    source_account = state.resources.get(event.source_account_id)
    destination_account = state.resources.get(event.destination_account_id)
    if (
        source_account is None
        or source_account.account_type != "holder"
        or source_account.owner_id != sender.id
        or source_account.resource_id != event.resource_id
        or source_account.balance != event.expected_source_account_balance
        or source_account.balance < event.quantity
    ):
        raise InvalidEvent("Shipment source holder account is missing, stale, or underfunded.")
    if (
        destination_account is None
        or destination_account.account_type != "holder"
        or destination_account.owner_id != event.destination_owner_id
        or destination_account.resource_id != event.resource_id
        or event.destination_account_id in {event.source_account_id, event.transit_account_id}
    ):
        raise InvalidEvent("Shipment destination account is missing or has the wrong owner/resource.")
    if event.transit_account_id == event.source_account_id or event.transit_account_id == event.destination_account_id:
        raise InvalidEvent("Shipment source, transit, and destination accounts must be distinct.")
    try:
        source_inventory = InventoryComponent.model_validate(sender.components.get("inventory"))
        InventoryComponent.model_validate(receiver.components.get("inventory"))
    except Exception as exc:
        raise InvalidEvent("Shipment source and receiver must have valid typed inventories.") from exc
    if source_inventory.revision != event.expected_source_inventory_revision:
        raise InvalidEvent("Shipment source inventory expected_revision does not match stored inventory.")
    try:
        allocations = plan_dispatch_lots(
            source_inventory,
            source_account_id=event.source_account_id,
            resource_id=event.resource_id,
            quantity=event.quantity,
            arrival_tick=event.arrival_tick,
        )
    except Exception as exc:
        raise InvalidEvent("Shipment must be backed by exact FIFO lots that remain unexpired at arrival.") from exc
    if len(allocations) != len(event.lot_transfers):
        raise InvalidEvent("Shipment lot manifest does not match the exact FIFO allocation.")
    for allocated, supplied in zip(allocations, event.lot_transfers, strict=True):
        if allocated.lot_id != supplied.source_lot_id or allocated.quantity != supplied.quantity:
            raise InvalidEvent("Shipment lot manifest does not match the exact FIFO allocation.")
    if len({lot.transit_lot_id for lot in event.lot_transfers}) != len(event.lot_transfers):
        raise InvalidEvent("Shipment transit lot IDs must be unique.")

    original_lots = {lot.lot_id: lot for lot in source_inventory.lots}
    transit_lots = [
        InventoryLot(
            lot_id=transfer.transit_lot_id,
            account_id=event.transit_account_id,
            resource_id=event.resource_id,
            quantity=transfer.quantity,
            quality=original_lots[transfer.source_lot_id].quality,
            expiry_tick=original_lots[transfer.source_lot_id].expiry_tick,
            origin_event_id=event.event_id,
        )
        for transfer in event.lot_transfers
    ]
    expected_spoilage_due = min(
        (lot.expiry_tick for lot in transit_lots if lot.expiry_tick is not None),
        default=None,
    )
    if event.lifecycle_version == "expiry_v2":
        if event.spoilage_due_tick != expected_spoilage_due or (
            (event.spoilage_schedule_id is None) != (expected_spoilage_due is None)
        ):
            raise InvalidEvent("Shipment dispatch must schedule its exact earliest in-transit lot expiry.")
    elif event.spoilage_schedule_id is not None or event.spoilage_due_tick is not None:
        raise InvalidEvent("Legacy shipment dispatch replay cannot introduce spoilage schedules.")
    shipment = ShipmentComponent(
        dispatch_event_id=event.event_id,
        arrival_schedule_id=event.arrival_schedule_id,
        sender_id=event.sender_id,
        source_owner_id=event.source_owner_id,
        destination_owner_id=event.destination_owner_id,
        origin_place_id=event.origin_place_id,
        destination_place_id=event.destination_place_id,
        route_id=event.route_id,
        departure_tick=event.departure_tick,
        arrival_tick=event.arrival_tick,
        lifecycle_version=event.lifecycle_version,
        spoilage_schedule_id=event.spoilage_schedule_id,
        cargo=[ShipmentCargoManifest(
            resource_id=event.resource_id,
            source_account_id=event.source_account_id,
            transit_account_id=event.transit_account_id,
            destination_account_id=event.destination_account_id,
            quantity=event.quantity,
            lots=event.lot_transfers,
        )],
    )
    shipment_entity = WorldEntity(
        id=event.shipment_id,
        kind="shipment",
        name=f"Shipment {event.shipment_id.hex[:8]}",
        status="active",
        location_id=None,
        components={
            "shipment": shipment.model_dump(mode="json"),
            "inventory": InventoryComponent(lots=transit_lots).model_dump(mode="json"),
            "hidden": True,
        },
    )
    schedule = ScheduledEventRecord(
        id=event.arrival_schedule_id,
        due_tick=event.arrival_tick,
        phase="delivery",
        handler_id="shipment.arrival",
        handler_version="1.0.0",
        max_runs=1,
        payload={"shipment_id": str(event.shipment_id)},
    )
    added_schedules = [schedule]
    if event.spoilage_schedule_id is not None and event.spoilage_due_tick is not None:
        added_schedules.append(ScheduledEventRecord(
            id=event.spoilage_schedule_id,
            due_tick=event.spoilage_due_tick,
            phase="delivery",
            dependencies=[event.arrival_schedule_id],
            handler_id="shipment.spoilage",
            handler_version="1.0.0",
            max_runs=1,
            payload={"shipment_id": str(event.shipment_id)},
        ))
    reduced_source_inventory = reduce_fifo_inventory(
        source_inventory,
        [FifoLotAllocation(item.source_lot_id, event.source_account_id, item.quantity) for item in event.lot_transfers],
    )
    updated_sender = sender.model_copy(update={
        "components": {**sender.components, "inventory": reduced_source_inventory.model_dump(mode="json")}
    })
    resources = dict(state.resources)
    resources[event.source_account_id] = source_account.model_copy(
        update={"balance": source_account.balance - event.quantity}
    )
    resources[event.transit_account_id] = ResourceAccount(
        resource_id=event.resource_id,
        balance=event.quantity,
        owner_id=event.shipment_id,
        account_type="holder",
    )
    entities = {**state.entities, sender.id: updated_sender, event.shipment_id: shipment_entity}
    return _validated_state(state, {
        "entities": entities,
        "resources": resources,
        "scheduled_events": [*state.scheduled_events, *added_schedules],
    })


def _validate_shipment_arrival_schedule(
    state: WorldState,
    *,
    shipment_id: UUID,
    shipment: ShipmentComponent,
    schedule_id: UUID,
    expected_schedule_revision: int,
) -> tuple[list[ScheduledEventRecord], int]:
    schedules = list(state.scheduled_events)
    index = next((i for i, item in enumerate(schedules) if item.id == schedule_id), None)
    if index is None:
        raise InvalidEvent("Shipment arrival schedule does not exist.")
    schedule = schedules[index]
    if (
        schedule.revision != expected_schedule_revision
        or schedule.status != "queued"
        or schedule.phase != "delivery"
        or schedule.handler_id != "shipment.arrival"
        or schedule.handler_version != "1.0.0"
        or schedule.due_tick != state.current_tick
        or schedule.due_tick != shipment.arrival_tick
        or schedule.max_runs != 1
        or schedule.repeat_ticks is not None
        or schedule.completed_runs != 0
        or schedule.payload != {"shipment_id": str(shipment_id)}
    ):
        raise InvalidEvent("Shipment arrival schedule is stale or does not match its exact delivery boundary.")
    by_id = {item.id: item for item in schedules}
    if any(by_id[dependency].status != "completed" for dependency in schedule.dependencies):
        raise InvalidEvent("Shipment delivery cannot precede its scheduled dependencies.")
    schedules[index] = schedule.model_copy(update={
        "status": "completed",
        "completed_runs": 1,
        "revision": schedule.revision + 1,
    })
    return schedules, index


def _apply_shipment_arrival_deferred(state: WorldState, event: ShipmentArrivalDeferredEvent) -> WorldState:
    shipment_entity = state.entities.get(event.shipment_id)
    if shipment_entity is None or shipment_entity.kind != "shipment":
        raise InvalidEvent("Deferred shipment does not exist.")
    try:
        shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
    except Exception as exc:
        raise InvalidEvent("Deferred shipment component is invalid.") from exc
    if (
        shipment.revision != event.expected_shipment_revision
        or shipment.status != "in_transit"
        or shipment.arrival_tick != event.arrival_tick
        or event.arrival_tick != state.current_tick
        or shipment.arrival_schedule_id != event.scheduled_event_id
        or shipment_destination_available(state, shipment.destination_owner_id, shipment.destination_place_id)
    ):
        raise InvalidEvent("Shipment deferral requires its exact due tick and an unavailable receiver.")
    schedules, _ = _validate_shipment_arrival_schedule(
        state,
        shipment_id=shipment_entity.id,
        shipment=shipment,
        schedule_id=event.scheduled_event_id,
        expected_schedule_revision=event.expected_schedule_revision,
    )
    next_shipment = shipment.model_copy(update={
        "status": "awaiting_receipt",
        "arrived_tick": state.current_tick,
        "revision": shipment.revision + 1,
    })
    updated = shipment_entity.model_copy(update={
        "location_id": shipment.destination_place_id,
        "components": {**shipment_entity.components, "shipment": next_shipment.model_dump(mode="json")},
    })
    return _validated_state(state, {
        "entities": {**state.entities, shipment_entity.id: updated},
        "scheduled_events": schedules,
    })


def _apply_shipment_arrival_delivered(state: WorldState, event: ShipmentArrivalDeliveredEvent) -> WorldState:
    shipment_entity = state.entities.get(event.shipment_id)
    if shipment_entity is None or shipment_entity.kind != "shipment":
        raise InvalidEvent("Delivered shipment does not exist.")
    try:
        shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
    except Exception as exc:
        raise InvalidEvent("Delivered shipment component is invalid.") from exc
    if (
        shipment.revision != event.expected_shipment_revision
        or shipment.status != "in_transit"
        or shipment.arrival_tick != event.arrival_tick
        or event.arrival_tick != state.current_tick
        or shipment.arrival_schedule_id != event.scheduled_event_id
        or not shipment_destination_available(state, shipment.destination_owner_id, shipment.destination_place_id)
    ):
        raise InvalidEvent("Shipment delivery requires its exact due tick and a present receiver.")
    return _apply_shipment_receipt(
        state,
        shipment_entity=shipment_entity,
        shipment=shipment,
        receiver_id=shipment.destination_owner_id,
        expected_transit_inventory_revision=event.expected_transit_inventory_revision,
        expected_destination_inventory_revision=event.expected_destination_inventory_revision,
        expected_destination_account_balance=event.expected_destination_account_balance,
        expected_spoilage_schedule_revision=event.expected_spoilage_schedule_revision,
        received_tick=event.arrival_tick,
        flows=event.flows,
        receipts=event.receipts,
        expected_status="in_transit",
        schedule_id=event.scheduled_event_id,
        expected_schedule_revision=event.expected_schedule_revision,
    )


def _apply_shipment_receipt_accepted(state: WorldState, event: ShipmentReceiptAcceptedEvent) -> WorldState:
    shipment_entity = state.entities.get(event.shipment_id)
    if shipment_entity is None or shipment_entity.kind != "shipment":
        raise InvalidEvent("Received shipment does not exist.")
    try:
        shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
    except Exception as exc:
        raise InvalidEvent("Received shipment component is invalid.") from exc
    if (
        shipment.revision != event.expected_shipment_revision
        or shipment.status != "awaiting_receipt"
        or event.received_tick != state.current_tick
        or shipment.arrived_tick is None
        or event.receiver_id != shipment.destination_owner_id
        or not shipment_destination_available(state, event.receiver_id, shipment.destination_place_id)
    ):
        raise InvalidEvent("Manual shipment receipt requires its designated present receiver.")
    return _apply_shipment_receipt(
        state,
        shipment_entity=shipment_entity,
        shipment=shipment,
        receiver_id=event.receiver_id,
        expected_transit_inventory_revision=event.expected_transit_inventory_revision,
        expected_destination_inventory_revision=event.expected_destination_inventory_revision,
        expected_destination_account_balance=event.expected_destination_account_balance,
        expected_spoilage_schedule_revision=event.expected_spoilage_schedule_revision,
        received_tick=event.received_tick,
        flows=event.flows,
        receipts=event.receipts,
        expected_status="awaiting_receipt",
        schedule_id=None,
        expected_schedule_revision=None,
    )


def _apply_shipment_relief(state: WorldState, event: ShipmentReliefDistributedEvent) -> WorldState:
    recorded = event.plan
    plan = plan_shipment_relief(
        state, actor_id=event.actor_id, organization_id=recorded.organization_id,
        shipment_id=recorded.shipment_id, recipient_id=recorded.recipient_id, quantity=recorded.quantity,
    )
    if plan != recorded:
        raise InvalidEvent("Stored shipment relief does not match the authorized stock allocation.")
    depot = state.entities[plan.depot_id]
    recipient = state.entities[plan.recipient_id]
    depot_inventory = InventoryComponent.model_validate(depot.components["inventory"])
    recipient_inventory = InventoryComponent.model_validate(recipient.components.get("inventory", {}))
    lots = {lot.lot_id: lot for lot in depot_inventory.lots}
    next_depot = reduce_fifo_inventory(depot_inventory, [
        FifoLotAllocation(row.destination_lot_id, row.account_id, row.quantity) for row in plan.allocations
    ])
    received = [
        InventoryLot(
            lot_id=uuid5(event.event_id, f"relief:{row.destination_lot_id}"),
            account_id=plan.recipient_account_id, resource_id=plan.resource_id, quantity=row.quantity,
            quality=lots[row.destination_lot_id].quality,
            expiry_tick=lots[row.destination_lot_id].expiry_tick, origin_event_id=event.event_id,
        )
        for row in plan.allocations
    ]
    next_recipient = InventoryComponent(
        lots=[*recipient_inventory.lots, *received],
        revision=recipient_inventory.revision + 1 if plan.expected_recipient_inventory_revision is not None else 1,
    )
    entities = dict(state.entities)
    for entity, inventory in ((depot, next_depot), (recipient, next_recipient)):
        entities[entity.id] = entity.model_copy(update={
            "components": {**entity.components, "inventory": inventory.model_dump(mode="json")},
        })
    resources = dict(state.resources)
    with localcontext() as context:
        context.prec = 80
        source, sink = resources[plan.source_account_id], resources[plan.recipient_account_id]
        resources[plan.source_account_id] = source.model_copy(update={"balance": source.balance - plan.quantity})
        resources[plan.recipient_account_id] = sink.model_copy(update={"balance": sink.balance + plan.quantity})
    return _validated_state(state, {"entities": entities, "resources": resources})


def _apply_shipment_receipt(
    state: WorldState,
    *,
    shipment_entity: WorldEntity,
    shipment: ShipmentComponent,
    receiver_id: UUID,
    expected_transit_inventory_revision: int,
    expected_destination_inventory_revision: int,
    expected_destination_account_balance: Decimal,
    expected_spoilage_schedule_revision: int | None,
    received_tick: int,
    flows,
    receipts,
    expected_status: str,
    schedule_id: UUID | None,
    expected_schedule_revision: int | None,
) -> WorldState:
    if len(shipment.cargo) != 1 or len(flows) != 1:
        raise InvalidEvent("This shipment receipt handler accepts one registered resource manifest.")
    cargo = shipment.cargo[0]
    flow = flows[0]
    remaining_quantity = shipment.remaining_quantity
    if (
        flow.resource_id != cargo.resource_id
        or flow.transit_account_id != cargo.transit_account_id
        or flow.destination_account_id != cargo.destination_account_id
        or flow.quantity != remaining_quantity
    ):
        raise InvalidEvent("Shipment receipt account flow does not match its stored manifest.")
    receiver = state.entities.get(receiver_id)
    if receiver is None:
        raise InvalidEvent("Shipment receiver does not exist.")
    try:
        transit_inventory = InventoryComponent.model_validate(shipment_entity.components.get("inventory"))
        destination_inventory = InventoryComponent.model_validate(receiver.components.get("inventory"))
    except Exception as exc:
        raise InvalidEvent("Shipment or receiver inventory is invalid.") from exc
    if transit_inventory.revision != expected_transit_inventory_revision:
        raise InvalidEvent("Shipment transit inventory expected_revision does not match stored inventory.")
    if destination_inventory.revision != expected_destination_inventory_revision:
        raise InvalidEvent("Shipment destination inventory expected_revision does not match stored inventory.")
    transit_account = state.resources.get(cargo.transit_account_id)
    destination_account = state.resources.get(cargo.destination_account_id)
    if (
        transit_account is None
        or transit_account.account_type != "holder"
        or transit_account.owner_id != shipment_entity.id
        or transit_account.resource_id != cargo.resource_id
        or transit_account.balance != remaining_quantity
    ):
        raise InvalidEvent("Shipment transit account is missing or does not hold the exact manifest.")
    if (
        destination_account is None
        or destination_account.account_type != "holder"
        or destination_account.owner_id != receiver_id
        or destination_account.resource_id != cargo.resource_id
        or destination_account.balance != expected_destination_account_balance
    ):
        raise InvalidEvent("Shipment destination holder account is missing or stale.")
    if destination_account.balance + remaining_quantity > 10**30 - 1:
        raise InvalidEvent("Shipment receipt exceeds the destination resource account limit.")
    transit_by_id = {lot.lot_id: lot for lot in transit_inventory.lots}
    expected_receipts: list[tuple[UUID, Decimal]] = []
    remaining_lot_quantities = shipment.remaining_lot_quantities()
    for manifest_lot in cargo.lots:
        lot_remaining_quantity = remaining_lot_quantities.get(manifest_lot.transit_lot_id)
        if lot_remaining_quantity is None:
            continue
        transit_lot = transit_by_id.get(manifest_lot.transit_lot_id)
        if (
            transit_lot is None
            or transit_lot.account_id != cargo.transit_account_id
            or transit_lot.resource_id != cargo.resource_id
            or transit_lot.quantity != lot_remaining_quantity
        ):
            raise InvalidEvent("Shipment transit lot does not match the stored FIFO manifest.")
        if transit_lot.expiry_tick is not None and transit_lot.expiry_tick <= state.current_tick:
            raise InvalidEvent("Expired shipment lots require an explicit spoilage resolution before receipt.")
        expected_receipts.append((transit_lot.lot_id, lot_remaining_quantity))
    actual_receipts = [(item.transit_lot_id, item.quantity) for item in receipts]
    if actual_receipts != expected_receipts:
        raise InvalidEvent("Shipment receipt lots must match the exact stored transit FIFO manifest.")
    existing_lot_ids = {lot.lot_id for lot in destination_inventory.lots}
    if any(item.destination_lot_id in existing_lot_ids for item in receipts):
        raise InvalidEvent("Shipment receipt destination lot id already exists.")
    destination_lot_ids = {item.transit_lot_id: item.destination_lot_id for item in receipts}
    new_lots = [
        InventoryLot(
            lot_id=destination_lot_ids[lot.lot_id],
            account_id=cargo.destination_account_id,
            resource_id=lot.resource_id,
            quantity=lot.quantity,
            quality=lot.quality,
            expiry_tick=lot.expiry_tick,
            origin_event_id=shipment.dispatch_event_id,
        )
        for lot in transit_inventory.lots
    ]
    new_destination_inventory = destination_inventory.model_copy(update={
        "lots": [*destination_inventory.lots, *new_lots],
        "revision": destination_inventory.revision + 1,
    })
    new_transit_inventory = transit_inventory.model_copy(update={
        "lots": [],
        "revision": transit_inventory.revision + 1,
    })
    shipment_update: dict[str, object] = {
        "status": "delivered",
        "arrived_tick": shipment.arrival_tick,
        "revision": shipment.revision + 1,
    }
    if shipment.lifecycle_version == "expiry_v2":
        shipment_update["delivered_lots"] = [
            ShipmentDeliveredLot(
                transit_lot_id=item.transit_lot_id,
                destination_lot_id=item.destination_lot_id,
                quantity=item.quantity,
                received_tick=received_tick,
            )
            for item in sorted(receipts, key=lambda row: str(row.transit_lot_id))
        ]
        shipment_update["spoilage_schedule_id"] = None
    next_shipment = shipment.model_copy(update=shipment_update)
    entities = dict(state.entities)
    entities[receiver_id] = receiver.model_copy(update={
        "components": {**receiver.components, "inventory": new_destination_inventory.model_dump(mode="json")}
    })
    entities[shipment_entity.id] = shipment_entity.model_copy(update={
        "location_id": shipment.destination_place_id,
        "components": {
            **shipment_entity.components,
            "shipment": next_shipment.model_dump(mode="json"),
            "inventory": new_transit_inventory.model_dump(mode="json"),
        },
    })
    resources = dict(state.resources)
    resources[cargo.transit_account_id] = transit_account.model_copy(update={
        "balance": transit_account.balance - remaining_quantity
    })
    resources[cargo.destination_account_id] = destination_account.model_copy(update={
        "balance": destination_account.balance + remaining_quantity
    })
    updates = {"entities": entities, "resources": resources}
    schedules = list(state.scheduled_events)
    if schedule_id is not None:
        schedules, _ = _validate_shipment_arrival_schedule(
            state,
            shipment_id=shipment_entity.id,
            shipment=shipment,
            schedule_id=schedule_id,
            expected_schedule_revision=expected_schedule_revision,
        )
    if shipment.spoilage_schedule_id is not None:
        spoilage_index = next(
            (index for index, item in enumerate(schedules) if item.id == shipment.spoilage_schedule_id),
            None,
        )
        if spoilage_index is None:
            raise InvalidEvent("Shipment spoilage schedule is missing at delivery.")
        spoilage_schedule = schedules[spoilage_index]
        if (
            expected_spoilage_schedule_revision is None
            or spoilage_schedule.revision != expected_spoilage_schedule_revision
            or spoilage_schedule.status != "queued"
            or spoilage_schedule.handler_id != "shipment.spoilage"
            or spoilage_schedule.due_tick <= state.current_tick
        ):
            raise InvalidEvent("Shipment spoilage schedule is stale or already due at receipt.")
        schedules[spoilage_index] = spoilage_schedule.model_copy(update={
            "status": "cancelled",
            "revision": spoilage_schedule.revision + 1,
        })
    elif expected_spoilage_schedule_revision is not None:
        raise InvalidEvent("Unexpected shipment spoilage schedule revision on a nonperishable shipment.")
    if schedule_id is not None or shipment.spoilage_schedule_id is not None:
        updates["scheduled_events"] = schedules
    return _validated_state(state, updates)
