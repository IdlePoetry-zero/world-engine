"""Background."""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, localcontext
from uuid import UUID, uuid5
from ..errors import InvalidEvent
from ..npc_plans import occupied_npc_ids
from ..gameplay_events import (
    BackgroundDeprivationResolvedEvent,
    BackgroundConsumptionLot,
    BackgroundNeedsAdvancedEvent,
    BackgroundRoutineAdvancedEvent,
    BackgroundRoutineNeedExpectation,
)
from ..components import (
    HealthComponent,
    LifeComponent,
    InventoryComponent,
    InjuryRecord,
    PlaceComponent,
    PopulationComponent,
    DailyRoutineComponent,
    NeedsComponent,
    NeedPressureComponent,
    LifeComponent,
)
from ..needs import advance_passive_needs, next_deprivation_damage_tick, resource_matches_need
from ..deprivation import resolve_due_deprivation
from ..inventory import FifoLotAllocation, allocate_fifo_lots, reduce_fifo_inventory
from ..background_routine import advance_background_routine, background_consumption_sinks
from ..models import ResourceAccount, WorldEntity, WorldState
from . import _validated_state

def _apply_background_needs_advanced(state: WorldState, event: BackgroundNeedsAdvancedEvent) -> WorldState:
    if event.to_tick != state.current_tick:
        raise InvalidEvent("Background needs must advance through the exact current world tick.")
    actor = state.entities.get(event.actor_id)
    if not event.include_actor and (actor is None or actor.kind not in {"character", "person"}):
        raise InvalidEvent("Background needs event must identify an existing acting character.")

    background_agents = [
        entity for entity in state.entities.values()
        if (event.include_actor or entity.id != event.actor_id)
        and entity.kind in {"character", "person"}
        and entity.status not in {"dead", "retired"}
        and entity.components.get("needs") is not None
    ]
    background_agents.sort(key=lambda entity: str(entity.id))
    expected_ids = [item.entity_id for item in event.expected_agents]
    if expected_ids != [entity.id for entity in background_agents]:
        raise InvalidEvent(
            "Background needs manifest must include every active nonacting character with needs, "
            "or the included focal character when requested."
        )

    entities = dict(state.entities)
    resources = dict(state.resources)
    account_deltas: dict[UUID, Decimal] = {}
    required_accounts: dict[UUID, ResourceAccount] = {}
    account_expectations = {item.account_id: item.expected_balance for item in event.expected_accounts}
    for entity, action in zip(background_agents, event.expected_agents, strict=True):
        try:
            needs = NeedsComponent.model_validate(entity.components.get("needs"))
            pressure_raw = entity.components.get("need_pressure")
            pressure = NeedPressureComponent.model_validate(pressure_raw) if pressure_raw is not None else None
        except Exception as exc:
            raise InvalidEvent("Background character has an invalid registered needs component.") from exc
        if needs.revision != action.expected_revision:
            raise InvalidEvent("Background needs expected_revision does not match stored state.")
        if (action.expected_need_pressure_version != (pressure.version if pressure is not None else None)
                or action.expected_need_pressure_revision != (pressure.revision if pressure is not None else None)):
            raise InvalidEvent("Background need pressure profile compare-and-swap data is stale.")
        boundary = next_deprivation_damage_tick(
            needs,
            from_tick=event.from_tick,
            day_seconds=state.calendar.day_seconds,
            pressure=pressure,
        )
        if boundary is not None and (boundary <= event.from_tick or boundary < event.to_tick):
            raise InvalidEvent("Background needs event cannot cross an unresolved NPC deprivation boundary.")
        restore: tuple[str, int] | None = None
        inventory: InventoryComponent | None = None
        allocations: list[FifoLotAllocation] = []
        if action.action in {"eat", "drink"}:
            need_name = "food" if action.action == "eat" else "water"
            if action.resource_id is None or action.consumed_quantity is None:
                raise InvalidEvent("Background consumption has no registered resource or quantity.")
            if not resource_matches_need(state.metadata, action.resource_id, need_name):
                raise InvalidEvent(f"The selected resource cannot restore background {need_name}.")
            need_value = getattr(needs, need_name)
            if need_value is None or need_value.value >= 100:
                raise InvalidEvent(f"Background character has no deficit for {need_name}.")
            with localcontext() as decimal_context:
                decimal_context.prec = 80
                points_decimal = action.consumed_quantity * Decimal("10")
                points = int(points_decimal.to_integral_value(rounding=ROUND_FLOOR))
            if points <= 0 or points > 100 - need_value.value:
                raise InvalidEvent("Background food or water quantity must restore a positive amount without waste.")
            try:
                inventory = InventoryComponent.model_validate(entity.components.get("inventory"))
                if inventory.revision != action.expected_inventory_revision:
                    raise InvalidEvent("Background inventory expected_revision does not match stored state.")
                allocations = allocate_fifo_lots(
                    inventory,
                    resource_id=action.resource_id,
                    quantity=action.consumed_quantity,
                    at_tick=event.from_tick,
                    account_id=action.consumption_account_id,
                )
            except InvalidEvent:
                raise
            except Exception as exc:
                raise InvalidEvent("Background resource is not backed by valid FIFO inventory lots.") from exc
            actual_lots = [
                (lot.lot_id, lot.account_id, lot.quantity)
                for lot in allocations
            ]
            recorded_lots = [
                (lot.lot_id, lot.account_id, lot.quantity)
                for lot in action.consumption_lots
            ]
            if actual_lots != recorded_lots:
                raise InvalidEvent("Background consumption lots must match the exact FIFO allocation.")
            sink_account_id = action.consumption_sink_account_id
            if sink_account_id is None:
                raise InvalidEvent("Background consumption has no sink account id.")
            sink = state.resources.get(sink_account_id)
            if (
                sink is None
                or sink.account_type != "consumption_sink"
                or sink.resource_id != action.resource_id
            ):
                raise InvalidEvent("Background consumption sink does not match the selected resource.")
            required_accounts[sink_account_id] = sink
            for allocation in allocations:
                account = state.resources.get(allocation.account_id)
                if (
                    account is None
                    or account.account_type != "holder"
                    or account.owner_id != entity.id
                    or account.resource_id != action.resource_id
                ):
                    raise InvalidEvent("Background FIFO lot account must be a matching holder account owned by its agent.")
                required_accounts[allocation.account_id] = account
                account_deltas[allocation.account_id] = account_deltas.get(allocation.account_id, Decimal("0")) - allocation.quantity
                account_deltas[sink_account_id] = (
                    account_deltas.get(sink_account_id, Decimal("0")) + allocation.quantity
                )
            restore = (need_name, points)
        advance = advance_passive_needs(
            needs,
            from_tick=event.from_tick,
            to_tick=event.to_tick,
            day_seconds=state.calendar.day_seconds,
            action=action.action,
            restore=restore,
            pressure=pressure,
        )
        components = {**entity.components}
        if advance.changed:
            components["needs"] = advance.needs.model_dump(mode="json")
        if inventory is not None:
            try:
                reduced_inventory = reduce_fifo_inventory(inventory, allocations)
            except Exception as exc:
                raise InvalidEvent("Background FIFO inventory reduction is invalid.") from exc
            components["inventory"] = reduced_inventory.model_dump(mode="json")
        if components != entity.components:
            entities[entity.id] = entity.model_copy(update={"components": components})

    expected_account_ids = sorted(required_accounts, key=str)
    if list(account_expectations) != expected_account_ids:
        raise InvalidEvent("Background resource account manifest must include each affected holder and sink exactly once.")
    with localcontext() as decimal_context:
        decimal_context.prec = 80
        for account_id in expected_account_ids:
            account = required_accounts[account_id]
            if account.balance != account_expectations[account_id]:
                raise InvalidEvent("Background resource account expected balance does not match stored state.")
            next_balance = account.balance + account_deltas[account_id]
            if account.account_type == "holder" and next_balance < 0:
                raise InvalidEvent("Background consumption cannot overdraw a holder account.")
            resources[account_id] = account.model_copy(update={"balance": next_balance})
    return _validated_state(state, {"entities": entities, "resources": resources})


def _apply_background_routine_advanced(state: WorldState, event: BackgroundRoutineAdvancedEvent) -> WorldState:
    if event.to_tick != state.current_tick or event.to_tick <= event.from_tick:
        raise InvalidEvent("Background routine must cover the exact positive interval ending at current world time.")
    if event.to_tick - event.from_tick > state.calendar.day_seconds * 30:
        raise InvalidEvent("Background routine batches cannot exceed 30 world days.")
    actor = state.entities.get(event.actor_id)
    if not event.include_actor and (actor is None or actor.kind not in {"character", "person"}):
        raise InvalidEvent("Background routine event must identify an existing acting character.")

    agents = [
        entity for entity in state.entities.values()
        if (event.include_actor or entity.id != event.actor_id)
        and entity.kind in {"character", "person"}
        and entity.status not in {"dead", "retired"}
        and entity.components.get("needs") is not None
    ]
    agents.sort(key=lambda entity: str(entity.id))
    if [entity.id for entity in agents] != [item.entity_id for item in event.expected_agents]:
        raise InvalidEvent("Background routine manifest must include every eligible active character with needs.")

    entities = dict(state.entities)
    computed_accounts: dict[UUID, ResourceAccount] = {}
    account_deltas: dict[UUID, Decimal] = {}
    occupied = occupied_npc_ids(state, event.from_tick)
    consumption_sinks = background_consumption_sinks(state.resources)
    for entity, expected in zip(agents, event.expected_agents, strict=True):
        try:
            needs = NeedsComponent.model_validate(entity.components.get("needs"))
            inventory_raw = entity.components.get("inventory")
            inventory = InventoryComponent.model_validate(inventory_raw) if inventory_raw is not None else None
            routine_raw = entity.components.get("daily_routine")
            routine = DailyRoutineComponent.model_validate(routine_raw) if routine_raw is not None else None
            pressure_raw = entity.components.get("need_pressure")
            pressure = NeedPressureComponent.model_validate(pressure_raw) if pressure_raw is not None else None
        except Exception as exc:
            raise InvalidEvent("Background routine character has invalid typed needs, inventory or daily routine.") from exc
        if (
            expected.expected_needs_revision != needs.revision
            or expected.expected_need_pressure_version != (pressure.version if pressure is not None else None)
            or expected.expected_need_pressure_revision != (pressure.revision if pressure is not None else None)
            or expected.expected_inventory_revision != (inventory.revision if inventory is not None else None)
            or expected.expected_routine_revision != (routine.revision if routine is not None else None)
            or expected.expected_location_id != entity.location_id
        ):
            raise InvalidEvent("Background routine component or location compare-and-swap data is stale.")

        try:
            advanced = advance_background_routine(
                needs,
                inventory=inventory,
                resources=state.resources,
                consumption_sinks=consumption_sinks,
                metadata=state.metadata,
                routine=None if entity.id in occupied else routine,
                pressure=pressure,
                location_id=entity.location_id,
                from_tick=event.from_tick,
                to_tick=event.to_tick,
                day_seconds=state.calendar.day_seconds,
            )
        except Exception as exc:
            raise InvalidEvent(f"Background routine policy could not be recomputed: {exc}") from exc
        if advanced.deprivation_boundary is not None and advanced.deprivation_boundary < event.to_tick:
            raise InvalidEvent("Background routine cannot cross a deprivation damage boundary after stock runs out.")

        computed_care = {item.need: item for item in advanced.care}
        for name in ("food", "water"):
            care = computed_care.get(name)
            actual_expectation = getattr(expected, name)
            if care is None:
                if actual_expectation is not None:
                    raise InvalidEvent(f"Background routine cannot include an unregistered {name} care policy.")
                continue
            lots = [
                BackgroundConsumptionLot(
                    lot_id=item.lot_id,
                    account_id=item.account_id,
                    quantity=item.quantity,
                )
                for item in care.lots
            ]
            expected_care = BackgroundRoutineNeedExpectation(
                resource_id=care.resource_id,
                threshold=care.threshold,
                action_count=care.action_count,
                sink_account_id=care.sink_account_id,
                consumption_lots=lots,
            )
            if actual_expectation != expected_care:
                raise InvalidEvent(f"Background {name} care count, resource, sink or FIFO lots differ from the registered policy.")

        for account_id, account in advanced.expected_accounts.items():
            prior = computed_accounts.setdefault(account_id, account)
            if prior.balance != account.balance or prior.resource_id != account.resource_id:
                raise InvalidEvent("Background routine account expectations diverge within the batch.")
        for account_id, delta in advanced.account_deltas.items():
            account_deltas[account_id] = account_deltas.get(account_id, Decimal("0")) + delta

        components = dict(entity.components)
        if advanced.needs != needs:
            components["needs"] = advanced.needs.model_dump(mode="json")
        if advanced.inventory is not None and advanced.inventory != inventory:
            components["inventory"] = advanced.inventory.model_dump(mode="json")
        if components != entity.components:
            entities[entity.id] = entity.model_copy(update={"components": components})

    expected_account_ids = sorted(computed_accounts, key=str)
    if expected_account_ids != [item.account_id for item in event.expected_accounts]:
        raise InvalidEvent("Background routine account manifest must include each affected holder and sink exactly once.")
    expected_balances = {item.account_id: item.expected_balance for item in event.expected_accounts}
    resources = dict(state.resources)
    with localcontext() as context:
        context.prec = 80
        for account_id in expected_account_ids:
            account = computed_accounts[account_id]
            if account.balance != expected_balances[account_id]:
                raise InvalidEvent("Background routine account expected balance does not match stored state.")
            next_balance = account.balance + account_deltas[account_id]
            if account.account_type == "holder" and next_balance < 0:
                raise InvalidEvent("Background routine cannot overdraw a holder account.")
            resources[account_id] = account.model_copy(update={"balance": next_balance})
    return _validated_state(state, {"entities": entities, "resources": resources})


def _apply_background_deprivation(state: WorldState, event: BackgroundDeprivationResolvedEvent) -> WorldState:
    if event.resolved_tick != state.current_tick:
        raise InvalidEvent("Deprivation consequences must resolve at the exact current world tick.")
    actor = state.entities.get(event.actor_id)
    if not event.include_actor and (actor is None or actor.kind not in {"character", "person"}):
        raise InvalidEvent("Deprivation batch must identify an existing acting character.")

    due_agents: list[tuple[WorldEntity, NeedsComponent, NeedPressureComponent | None, int]] = []
    for entity in state.entities.values():
        if (
            not event.include_actor and entity.id == event.actor_id
            or entity.kind not in {"character", "person"}
            or entity.status in {"dead", "retired"}
            or entity.components.get("needs") is None
        ):
            continue
        try:
            needs = NeedsComponent.model_validate(entity.components.get("needs"))
            pressure_raw = entity.components.get("need_pressure")
            pressure = NeedPressureComponent.model_validate(pressure_raw) if pressure_raw is not None else None
        except Exception as exc:
            raise InvalidEvent("Background character has an invalid registered needs component.") from exc
        boundary = next_deprivation_damage_tick(
            needs,
            from_tick=state.current_tick,
            day_seconds=state.calendar.day_seconds,
            pressure=pressure,
        )
        if boundary is not None and boundary <= state.current_tick:
            due_agents.append((entity, needs, pressure, boundary))
    due_agents.sort(key=lambda item: str(item[0].id))
    if [entity.id for entity, _, _, _ in due_agents] != [subject.entity_id for subject in event.subjects]:
        raise InvalidEvent(
            "Deprivation batch must include every due active nonacting subject exactly once, "
            "or the included focal subject when requested."
        )

    entities = dict(state.entities)
    departures: dict[UUID, tuple[PopulationComponent, int]] = {}
    for (entity, needs, pressure, boundary), subject in zip(due_agents, event.subjects, strict=True):
        if (
            subject.boundary_tick != boundary
            or subject.expected_needs_revision != needs.revision
            or subject.expected_need_pressure_version != (pressure.version if pressure is not None else None)
            or subject.expected_need_pressure_revision != (pressure.revision if pressure is not None else None)
        ):
            raise InvalidEvent("Deprivation boundary or needs revision is stale.")
        consequence = resolve_due_deprivation(
            needs,
            at_tick=state.current_tick,
            day_seconds=state.calendar.day_seconds,
        )
        if consequence.damage <= 0 or subject.expected_damage != consequence.damage:
            raise InvalidEvent("Deprivation damage does not match complete accumulated critical days.")

        raw_health = entity.components.get("health")
        health: HealthComponent | None = None
        expected_health_revision: int | None = None
        remaining_health: int | None = None
        terminal_status = "active"
        if raw_health is not None:
            try:
                health = HealthComponent.model_validate(raw_health)
            except Exception as exc:
                raise InvalidEvent("Deprivation subject has an invalid registered health component.") from exc
            expected_health_revision = health.revision
            if health.current <= 0:
                raise InvalidEvent("An active deprivation subject cannot begin with terminal health.")
            remaining_health = max(0, health.current - consequence.damage)
            if remaining_health == 0:
                terminal_status = "dead"
        if subject.expected_health_revision != expected_health_revision:
            raise InvalidEvent("Deprivation expected health revision does not match stored state.")
        if subject.terminal_status != terminal_status:
            raise InvalidEvent("Deprivation terminal status does not match computed health loss.")

        population_revision: int | None = None
        life_raw = entity.components.get("life")
        if terminal_status == "dead" and life_raw is not None:
            try:
                life = LifeComponent.model_validate(life_raw)
            except Exception as exc:
                raise InvalidEvent("Deprivation death subject has an invalid registered life component.") from exc
            if life.population_group_id is not None:
                group = state.entities.get(life.population_group_id)
                if group is None:
                    raise InvalidEvent("Deprivation death population group does not exist.")
                try:
                    population = PopulationComponent.model_validate(group.components.get("population"))
                except Exception as exc:
                    raise InvalidEvent("Deprivation death population group has no valid population component.") from exc
                population_revision = population.revision
                previous = departures.get(group.id)
                if previous is not None and previous[0].revision != population.revision:
                    raise InvalidEvent("Deprivation death population revision changed during batch validation.")
                departures[group.id] = (population, (previous[1] if previous else 0) + 1)
        if subject.expected_population_revision != population_revision:
            raise InvalidEvent("Deprivation expected population revision does not match the deceased subject's cohort.")

        components = {**entity.components, "needs": consequence.needs.model_dump(mode="json")}
        status = terminal_status
        if health is not None and remaining_health is not None:
            incapacitating_injury_id = health.incapacitating_injury_id if remaining_health > 0 else None
            if incapacitating_injury_id is not None:
                status = entity.status
            severity = min(100, max(1, (consequence.damage * 100 + health.maximum - 1) // health.maximum))
            injury = InjuryRecord(
                injury_id=uuid5(event.event_id, f"deprivation:{entity.id}"),
                injury_type="core.injury.deprivation",
                severity=severity,
                started_tick=state.current_tick,
                cause_event_id=event.event_id,
                treated=False,
                description="Repeated critical hunger or thirst caused injury.",
            )
            updated_health = health.model_copy(
                update={
                    "current": remaining_health,
                    "injuries": [*health.injuries, injury],
                    "incapacitating_injury_id": incapacitating_injury_id,
                    "revision": health.revision + 1,
                }
            )
            components["health"] = updated_health.model_dump(mode="json")
        entities[entity.id] = entity.model_copy(
            update={"components": components, "status": status}
        )

    for group_id, (population, departures_count) in departures.items():
        group = entities[group_id]
        remaining = population.headcount - departures_count
        if remaining < 0:
            raise InvalidEvent("Deprivation deaths exceed the linked population count.")
        updated_population = population.model_copy(
            update={"headcount": remaining, "revision": population.revision + 1}
        )
        entities[group_id] = group.model_copy(
            update={"components": {**group.components, "population": updated_population.model_dump(mode="json")}}
        )
    return _validated_state(state, {"entities": entities})


def _place_is_within_group(state: WorldState, place_id: UUID | None, region_id: UUID) -> bool:
    current_id = place_id
    seen: set[UUID] = set()
    while current_id is not None and current_id not in seen:
        if current_id == region_id:
            return True
        seen.add(current_id)
        entity = state.entities.get(current_id)
        if entity is None:
            return False
        raw_place = entity.components.get("place")
        next_id: UUID | None = None
        if raw_place is not None:
            try:
                place = PlaceComponent.model_validate(raw_place)
            except Exception:
                return False
            if place.region_id == region_id:
                return True
            next_id = place.parent_id or place.region_id
        if next_id is None:
            parent = entity.components.get("parent_id")
            try:
                next_id = UUID(str(parent)) if parent is not None else None
            except ValueError:
                return False
        current_id = next_id
    return False
