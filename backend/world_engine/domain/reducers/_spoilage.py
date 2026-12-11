"""Spoilage."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid5
from ..errors import InvalidEvent
from ..gameplay_events import ShipmentSpoilageResolvedEvent
from ..components import InventoryComponent, ScheduledEventRecord
from ..shipment import ShipmentComponent
from ..models import ResourceAccount, WorldState
from . import _validated_state

def _apply_shipment_spoilage_resolved(
    state: WorldState,
    event: ShipmentSpoilageResolvedEvent,
) -> WorldState:
    if event.spoiled_tick != state.current_tick:
        raise InvalidEvent("Shipment spoilage must commit at its exact world-time boundary.")
    shipment_entity = state.entities.get(event.shipment_id)
    if shipment_entity is None or shipment_entity.kind != "shipment":
        raise InvalidEvent("Shipment spoilage target does not exist.")
    try:
        shipment = ShipmentComponent.model_validate(shipment_entity.components.get("shipment"))
        inventory = InventoryComponent.model_validate(shipment_entity.components.get("inventory"))
    except Exception as exc:
        raise InvalidEvent("Shipment spoilage target has invalid custody components.") from exc
    if (
        shipment.lifecycle_version != "expiry_v2"
        or shipment.revision != event.expected_shipment_revision
        or shipment.status != "awaiting_receipt"
        or shipment.spoilage_schedule_id != event.scheduled_event_id
        or shipment.arrived_tick is None
        or len(shipment.cargo) != 1
    ):
        raise InvalidEvent("Shipment spoilage event does not match an active deferred manifest.")
    arrival_schedule = next((item for item in state.scheduled_events if item.id == shipment.arrival_schedule_id), None)
    if arrival_schedule is None or arrival_schedule.status != "completed":
        raise InvalidEvent("Shipment arrival must complete before its cargo spoilage schedule.")
    schedule_index = next(
        (index for index, item in enumerate(state.scheduled_events) if item.id == event.scheduled_event_id),
        None,
    )
    if schedule_index is None:
        raise InvalidEvent("Shipment spoilage schedule does not exist.")
    schedule = state.scheduled_events[schedule_index]
    if (
        schedule.revision != event.expected_schedule_revision
        or schedule.status != "queued"
        or schedule.handler_id != "shipment.spoilage"
        or schedule.handler_version != "1.0.0"
        or schedule.phase != "delivery"
        or schedule.due_tick != state.current_tick
        or schedule.max_runs != 1
        or schedule.repeat_ticks is not None
        or schedule.payload != {"shipment_id": str(shipment_entity.id)}
        or schedule.dependencies != [shipment.arrival_schedule_id]
    ):
        raise InvalidEvent("Shipment spoilage schedule is stale or does not match the exact expiry boundary.")
    schedules_by_id = {item.id: item for item in state.scheduled_events}
    if any(
        dependency not in schedules_by_id or schedules_by_id[dependency].status != "completed"
        for dependency in schedule.dependencies
    ):
        raise InvalidEvent("Shipment spoilage schedule cannot precede its arrival dependency.")

    cargo = shipment.cargo[0]
    transit_account = state.resources.get(cargo.transit_account_id)
    if (
        event.resource_id != cargo.resource_id
        or event.transit_account_id != cargo.transit_account_id
        or inventory.revision != event.expected_transit_inventory_revision
        or transit_account is None
        or transit_account.account_type != "holder"
        or transit_account.owner_id != shipment_entity.id
        or transit_account.resource_id != cargo.resource_id
        or transit_account.balance != event.expected_transit_account_balance
        or transit_account.balance != shipment.remaining_quantity
    ):
        raise InvalidEvent("Shipment spoilage custody or account compare-and-swap failed.")
    next_expiry = min(
        (lot.expiry_tick for lot in inventory.lots if lot.expiry_tick is not None),
        default=None,
    )
    if next_expiry != state.current_tick:
        raise InvalidEvent("Shipment spoilage must run at the earliest remaining lot expiry.")
    due_lots = sorted(
        (lot for lot in inventory.lots if lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick),
        key=lambda item: str(item.lot_id),
    )
    if not due_lots or len(due_lots) != len(event.spoiled_lots):
        raise InvalidEvent("Shipment spoilage receipt must list every lot due at this boundary exactly once.")
    for stored, supplied in zip(due_lots, event.spoiled_lots, strict=True):
        if (
            stored.lot_id != supplied.transit_lot_id
            or stored.quantity != supplied.quantity
            or supplied.spoiled_tick != state.current_tick
            or supplied.event_id != event.event_id
            or supplied.destruction_sink_account_id != event.destruction_sink_account_id
        ):
            raise InvalidEvent("Shipment spoilage lot record does not match its exact FIFO custody lot.")
    manifest_quantities = shipment.remaining_lot_quantities()
    if any(manifest_quantities.get(lot.lot_id) != lot.quantity for lot in due_lots):
        raise InvalidEvent("Shipment spoilage lot quantities do not match the immutable dispatch manifest remainder.")

    roles = state.metadata.get("resource_roles", {})
    configured_sinks = roles.get("destruction_sink_account_ids", {}) if isinstance(roles, dict) else {}
    configured = isinstance(configured_sinks, dict) and cargo.resource_id in configured_sinks
    if configured:
        try:
            configured_id = UUID(str(configured_sinks[cargo.resource_id]))
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("Configured resource destruction sink ID is invalid.") from exc
        if configured_id != event.destruction_sink_account_id:
            raise InvalidEvent("Shipment spoilage must use the configured resource destruction sink.")
    else:
        expected_sink_id = uuid5(event.world_id, f"resource-destruction-sink:{cargo.resource_id}")
        if event.destruction_sink_account_id != expected_sink_id:
            raise InvalidEvent("Unconfigured destruction sink must use its stable world/resource UUID.")
    sink = state.resources.get(event.destruction_sink_account_id)
    if event.create_destruction_sink:
        if configured or sink is not None or event.expected_destruction_sink_balance is not None:
            raise InvalidEvent("Shipment spoilage may create only an absent deterministic unconfigured sink.")
        sink = ResourceAccount(
            resource_id=cargo.resource_id,
            balance="0",
            owner_id=None,
            account_type="destruction_sink",
        )
    elif (
        sink is None
        or sink.account_type != "destruction_sink"
        or sink.owner_id is not None
        or sink.resource_id != cargo.resource_id
        or sink.balance != event.expected_destruction_sink_balance
    ):
        raise InvalidEvent("Shipment spoilage destruction sink is missing, incompatible or stale.")
    assert sink is not None

    spoiled_total = sum((lot.quantity for lot in due_lots), Decimal("0"))
    if transit_account.balance < spoiled_total:
        raise InvalidEvent("Shipment transit account cannot cover the expired lot quantity.")
    new_sink_balance = sink.balance + spoiled_total
    try:
        updated_sink = sink.model_copy(update={"balance": new_sink_balance})
        ResourceAccount.model_validate(updated_sink.model_dump(mode="json"))
    except Exception as exc:
        raise InvalidEvent("Shipment destruction sink would exceed its bounded resource balance.") from exc

    remaining_inventory_lots = [lot for lot in inventory.lots if lot.lot_id not in {item.lot_id for item in due_lots}]
    next_due_tick = min(
        (lot.expiry_tick for lot in remaining_inventory_lots if lot.expiry_tick is not None),
        default=None,
    )
    if event.next_spoilage_due_tick != next_due_tick:
        raise InvalidEvent("Shipment spoilage event does not name the exact next remaining expiry.")
    if next_due_tick is None:
        if event.next_spoilage_schedule_id is not None:
            raise InvalidEvent("Shipment with no expiring cargo cannot schedule another spoilage occurrence.")
    else:
        expected_next_id = uuid5(
            event.command_id,
            f"{event.ruleset_version}:shipment.spoilage-schedule:{shipment_entity.id}:{next_due_tick}",
        )
        if event.next_spoilage_schedule_id != expected_next_id:
            raise InvalidEvent("Shipment next spoilage schedule ID is not deterministic for this command.")

    completed_schedule = schedule.model_copy(update={
        "status": "completed",
        "completed_runs": 1,
        "revision": schedule.revision + 1,
    })
    schedules = list(state.scheduled_events)
    schedules[schedule_index] = completed_schedule
    if event.next_spoilage_schedule_id is not None and next_due_tick is not None:
        if any(item.id == event.next_spoilage_schedule_id for item in schedules):
            raise InvalidEvent("Shipment next spoilage schedule ID already exists.")
        schedules.append(ScheduledEventRecord(
            id=event.next_spoilage_schedule_id,
            due_tick=next_due_tick,
            phase="delivery",
            dependencies=[shipment.arrival_schedule_id],
            handler_id="shipment.spoilage",
            handler_version="1.0.0",
            max_runs=1,
            payload={"shipment_id": str(shipment_entity.id)},
        ))

    spoiled_records = sorted(
        [*shipment.spoiled_lots, *event.spoiled_lots],
        key=lambda item: str(item.transit_lot_id),
    )
    remaining_quantity = shipment.remaining_quantity - spoiled_total
    next_shipment = shipment.model_copy(update={
        "status": "spoiled" if remaining_quantity == 0 else shipment.status,
        "spoilage_schedule_id": event.next_spoilage_schedule_id,
        "spoiled_lots": spoiled_records,
        "revision": shipment.revision + 1,
    })
    next_inventory = inventory.model_copy(update={
        "lots": remaining_inventory_lots,
        "revision": inventory.revision + 1,
    })
    entities = dict(state.entities)
    entities[shipment_entity.id] = shipment_entity.model_copy(update={
        "components": {
            **shipment_entity.components,
            "shipment": next_shipment.model_dump(mode="json"),
            "inventory": next_inventory.model_dump(mode="json"),
        },
    })
    resources = dict(state.resources)
    resources[cargo.transit_account_id] = transit_account.model_copy(update={
        "balance": transit_account.balance - spoiled_total,
    })
    resources[event.destruction_sink_account_id] = updated_sink
    return _validated_state(state, {
        "entities": entities,
        "resources": resources,
        "scheduled_events": schedules,
    })
