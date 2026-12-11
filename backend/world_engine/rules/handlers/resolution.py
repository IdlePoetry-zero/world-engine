"""Resolution."""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, localcontext
from hashlib import sha256
from typing import Iterable
from uuid import UUID, uuid5
from world_engine.domain.components import (
    AttributesComponent,
    CapabilitiesComponent,
    DailyRoutineComponent,
    HealthComponent,
    InventoryComponent,
    InventoryLot,
    LifeComponent,
    NeedValue,
    NeedsComponent,
    NeedPressureComponent,
    PopulationComponent,
    SkillsComponent,
)
from world_engine.domain.gameplay_events import (
    BackgroundAccountExpectation,
    BackgroundConsumptionLot,
    BackgroundNeedRevisionExpectation,
    BackgroundNeedsAdvancedEvent,
    BackgroundRoutineAdvancedEvent,
    BackgroundRoutineAgentExpectation,
    BackgroundRoutineNeedExpectation,
    ComponentReplacedEvent,
    DamageAppliedEvent,
    HealthRestoredEvent,
    LifeEndedEvent,
    ProvenanceReference,
)
from world_engine.domain.models import (
    DomainEvent,
    EntityFieldChangedEvent,
    ResourceAccount,
    TimeAdvancedEvent,
    WorldEntity,
    WorldState,
)
from world_engine.domain.inventory import allocate_fifo_lots
from world_engine.domain.background_routine import advance_background_routine
from world_engine.domain.npc_plans import NpcTimedExecution, occupied_npc_ids
from world_engine.domain.needs import resource_matches_need
from world_engine.domain.reducers import apply_event
from ..contracts import (
    BackgroundAgentChoice,
    RuleContext,
    RuleInterruption,
    RuleOutcome,
    RuleResolution,
    RuleRoll,
)
from .shared import RuleInvariantError, _CAPTURE_VALIDATED_PROJECTION, _trunc_div

class ResolutionHandlers:
    def _time_need_effects(
        self,
        state: WorldState,
        actor: WorldEntity,
        duration: int,
        context: RuleContext,
        *,
        rest_delta: int = 0,
        restore: dict[str, int] | None = None,
    ) -> tuple[ComponentReplacedEvent | None, DamageAppliedEvent | None]:
        """Apply fixed per-world-day need rates and retain sub-point progress."""
        needs = self._needs(actor)
        if needs is None or duration <= 0:
            return None, None
        day_seconds = state.calendar.day_seconds
        end_tick = state.current_tick + duration
        rates = {"food": 18, "water": 30, "rest": -36 if rest_delta < 0 else 24}
        updated: dict[str, NeedValue | None] = {}
        total_deprivation_damage = 0
        with localcontext() as decimal_context:
            decimal_context.prec = 50
            for name, per_day in rates.items():
                value = getattr(needs, name)
                if value is None:
                    continue
                numerator = per_day * duration + value.decay_remainder
                change = _trunc_div(numerator, day_seconds)
                remainder = numerator - change * day_seconds
                amount = max(0, min(100, value.value - change))
                restoration = (restore or {}).get(name, 0)
                if restoration:
                    amount = min(100, amount + restoration)
                    remainder = 0
                penalty_tick = value.last_critical_damage_tick
                if name in {"food", "water"} and amount < value.critical_below:
                    penalty_tick = penalty_tick if penalty_tick is not None else state.current_tick
                    critical_seconds = end_tick - penalty_tick
                    if critical_seconds >= day_seconds:
                        days = critical_seconds // day_seconds
                        total_deprivation_damage += days
                        penalty_tick += days * day_seconds
                else:
                    penalty_tick = None
                updated[name] = value.model_copy(
                    update={
                        "value": amount,
                        "decay_remainder": remainder,
                        "last_satisfied_tick": end_tick if restoration else value.last_satisfied_tick,
                        "last_critical_damage_tick": penalty_tick,
                    }
                )

        needs_updates = {name: value for name, value in updated.items() if value is not None}
        changed = any(getattr(needs, name) != value for name, value in needs_updates.items())
        component_event = None
        if changed:
            replacement = needs.model_copy(update={**needs_updates, "revision": needs.revision + 1})
            component_event = ComponentReplacedEvent(
                event_id=self._event_id(context, "needs.time"),
                entity_id=actor.id,
                component_name="needs",
                expected_revision=needs.revision,
                replacement=replacement.model_dump(mode="json"),
            )
        health = self._health(actor)
        damage = None
        if total_deprivation_damage and health is not None and health.current > 0:
            damage = DamageAppliedEvent(
                event_id=self._event_id(context, "needs.deprivation_damage"),
                target_id=actor.id,
                damage=min(1_000_000, total_deprivation_damage),
                injury_type="core.injury.deprivation",
                description="Repeated critical hunger or thirst caused injury.",
                expected_health_revision=health.revision,
                expected_population_revision=self._population_revision(state, actor),
            )
        return component_event, damage

    def _duration_issue(
        self,
        state: WorldState,
        actor: WorldEntity | None,
        duration: int,
        *,
        include_actor_background: bool = False,
        check_background_boundary: bool = True,
    ) -> tuple[str, str] | None:
        if duration < 0 or state.current_tick + duration > 2**63 - 1:
            return "tick_overflow", "The action duration exceeds the world clock range."
        if duration == 0:
            return None
        end_tick = state.current_tick + duration
        if any(
            item.status == "queued" and item.due_tick <= state.current_tick
            for item in state.scheduled_events
        ):
            return "scheduled_event_due", "A scheduled world event must resolve before this action can advance time."
        boundaries: list[tuple[int, str, str]] = [
            (item.due_tick, "scheduled_boundary_required", "The action must stop at the next scheduled world event boundary.")
            for item in state.scheduled_events
            if item.status == "queued" and state.current_tick < item.due_tick < end_tick
        ]
        for plan in state.npc_plans:
            active = plan.active_execution
            if isinstance(active, NpcTimedExecution):
                if active.due_tick <= state.current_tick:
                    return "npc_action_due", "An NPC action is due at the current world time."
                if active.due_tick < end_tick:
                    boundaries.append((active.due_tick, "npc_action_boundary", "An NPC action must settle before advancing past its end."))
        for subject in state.entities.values():
            if subject.kind not in {"character", "person"} or subject.status in {"dead", "retired"}:
                continue
            life = self._life(subject)
            if life is None or life.is_immortal or life.lifespan_ticks is None:
                continue
            expiry = life.birth_tick + life.lifespan_ticks
            if expiry <= state.current_tick:
                return "lifespan_expiry_pending", "A character's lifespan expiry must resolve before another action."
            if state.current_tick < expiry < end_tick:
                boundaries.append((expiry, "lifespan_boundary_required", "The action must stop at the next character lifespan boundary."))
        background_boundary = (
            self.next_background_boundary(
                state,
                actor_id=actor.id if actor is not None else None,
                include_actor=include_actor_background,
            )
            if check_background_boundary
            else None
        )
        if background_boundary is not None:
            if background_boundary <= state.current_tick:
                return "background_deprivation_pending", "A nonacting character reached a deprivation boundary; resolve it before advancing time."
            if background_boundary < end_tick:
                boundaries.append((
                    background_boundary,
                    "background_boundary_required",
                    "The action must stop at the next nonacting character deprivation boundary.",
                ))
        if boundaries:
            _tick, code, message = min(boundaries, key=lambda item: (item[0], item[1]))
            return code, message
        return None

    def _inventory_reduction(
        self,
        state: WorldState,
        owner: WorldEntity,
        requirements: list[tuple[UUID, str, Decimal]],
        context: RuleContext,
        label: str,
    ) -> tuple[ComponentReplacedEvent | None, list[UUID]]:
        if not requirements:
            return None, []
        raw_inventory = owner.components.get("inventory")
        if raw_inventory is None:
            raise ValueError("The holder has no registered inventory lots for that resource.")
        try:
            inventory = InventoryComponent.model_validate(raw_inventory)
        except Exception as exc:
            raise ValueError("The holder's inventory component is invalid.") from exc
        needed: dict[tuple[UUID, str], Decimal] = {}
        with localcontext() as decimal_context:
            decimal_context.prec = 50
            for account_id, resource_id, quantity in requirements:
                key = (account_id, resource_id)
                needed[key] = needed.get(key, Decimal("0")) + quantity
            remaining = dict(needed)
            lots: list[InventoryLot] = []
            selected_ids: list[UUID] = []
            for lot in inventory.lots:
                key = (lot.account_id, lot.resource_id)
                amount = remaining.get(key, Decimal("0"))
                if amount <= 0 or lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick:
                    lots.append(lot)
                    continue
                taken = min(amount, lot.quantity)
                selected_ids.append(lot.lot_id)
                remaining[key] = amount - taken
                if taken < lot.quantity:
                    lots.append(
                        lot.model_copy(update={"quantity": lot.quantity - taken})
                    )
        shortages = {key: amount for key, amount in remaining.items() if amount > 0}
        if shortages:
            _, resource = next(iter(shortages))
            raise ValueError(f"Unexpired inventory lots do not cover the required {resource} quantity.")
        replacement = inventory.model_copy(update={"revision": inventory.revision + 1, "lots": lots})
        event = ComponentReplacedEvent(
            event_id=self._event_id(context, label),
            entity_id=owner.id,
            component_name="inventory",
            expected_revision=inventory.revision,
            replacement=replacement.model_dump(mode="json"),
        )
        return event, selected_ids

    def _lifespan_event(
        self,
        state: WorldState,
        actor: WorldEntity,
        duration: int,
        context: RuleContext,
        events: list[DomainEvent],
    ) -> LifeEndedEvent | None:
        life = self._life(actor)
        if life is None or life.is_immortal or life.lifespan_ticks is None:
            return None
        expiry = life.birth_tick + life.lifespan_ticks
        if expiry != state.current_tick + duration:
            return None
        health = self._health(actor)
        if health is not None:
            remaining = health.current
            for event in events:
                if isinstance(event, HealthRestoredEvent) and event.target_id == actor.id:
                    remaining += event.amount
                elif isinstance(event, DamageAppliedEvent) and event.target_id == actor.id:
                    remaining -= event.damage
            if remaining <= 0:
                return None
        return LifeEndedEvent(
            event_id=self._event_id(context, "life.expired"),
            entity_id=actor.id,
            expected_life_revision=life.revision,
            expected_population_revision=self._population_revision(state, actor),
        )

    @staticmethod
    def _damage_is_lethal(actor: WorldEntity, amount: int) -> bool:
        health = ResolutionHandlers._health(actor)
        return health is not None and amount >= health.current

    def _resolution(
        self,
        state: WorldState,
        context: RuleContext,
        *,
        status: str,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
        elapsed_ticks: int = 0,
        events: Iterable[DomainEvent] = (),
        rolls: Iterable[RuleRoll] = (),
        interruptions: Iterable[RuleInterruption] = (),
    ) -> RuleResolution:
        from ..engine import apply_event

        batch = list(events)
        if any(isinstance(event, TimeAdvancedEvent) for event in batch):
            raise RuleInvariantError("TimeAdvancedEvent is owned by RuleEngine._resolution.")
        result_events: list[DomainEvent] = []
        routine_event: BackgroundRoutineAdvancedEvent | None = None
        routine_boundary_tick: int | None = None
        if elapsed_ticks:
            if state.current_tick + elapsed_ticks > 2**63 - 1:
                return self._rejected(context, "tick_overflow", "The action duration exceeds the world clock range.")
            end_tick = state.current_tick + elapsed_ticks
            if context.background_routine_mode:
                routine_event, deprivation_boundary = self._background_routine_event(
                    state, elapsed_ticks, context
                )
                routine_boundary_tick = deprivation_boundary
                if deprivation_boundary is not None and deprivation_boundary < end_tick:
                    return self._rejected(
                        context,
                        "background_deprivation_pending",
                        "Routine care stock is exhausted before the next deprivation boundary; stop there and resolve it.",
                        details={"boundary_tick": deprivation_boundary},
                    )
            time_event = TimeAdvancedEvent(
                event_id=self._event_id(context, "time.advanced"),
                to_tick=end_tick,
            )
            try:
                projected = apply_event(state, time_event)
            except MemoryError:
                raise
            except Exception as exc:
                raise RuleInvariantError(f"Rule-generated time event failed validation: {exc}") from exc
            result_events.append(time_event)
            background_event = (
                routine_event
                if context.background_routine_mode
                else self._background_needs_event(state, elapsed_ticks, context)
            )
            if background_event is not None:
                try:
                    projected = apply_event(projected, background_event)
                except MemoryError:
                    raise
                except Exception as exc:
                    raise RuleInvariantError(f"Rule-generated background-needs batch failed validation: {exc}") from exc
                result_events.append(background_event)
        else:
            end_tick = state.current_tick
            projected = state
        normalized_batch: list[DomainEvent] = []
        for event in batch:
            target_id: UUID | None = None
            terminal_transition = isinstance(event, LifeEndedEvent)
            if isinstance(event, LifeEndedEvent):
                target_id = event.entity_id
            elif isinstance(event, DamageAppliedEvent):
                target_id = event.target_id
                target = projected.entities.get(target_id)
                health = self._health(target) if target is not None else None
                terminal_transition = health is not None and event.damage >= health.current
            elif isinstance(event, EntityFieldChangedEvent) and event.field_name == "status" and event.value in {"dead", "retired"}:
                target_id = event.entity_id
                terminal_transition = True
            if terminal_transition and target_id is not None:
                target = projected.entities.get(target_id)
                if target is not None:
                    population_revision = self._population_revision(projected, target)
                    if population_revision is not None:
                        event = event.model_copy(update={"expected_population_revision": population_revision})
            try:
                projected = apply_event(projected, event)
            except MemoryError:
                raise
            except Exception as exc:
                raise RuleInvariantError(f"Rule-generated event batch failed validation at {event.type}: {exc}") from exc
            normalized_batch.append(event)
        result_events.extend(normalized_batch)
        if elapsed_ticks:
            due_lives, projected = self._lifespans_at(projected, end_tick, context)
            result_events.extend(due_lives)
        batch = result_events
        outcome_details = dict(details or {})
        if elapsed_ticks and routine_boundary_tick == end_tick:
            outcome_details["boundary_tick"] = routine_boundary_tick
        if elapsed_ticks:
            expired_ids = [str(event.entity_id) for event in batch if isinstance(event, LifeEndedEvent)]
            if expired_ids:
                outcome_details["expired_entity_ids"] = expired_ids
                if status not in {"rejected", "failed"} and code != "lifespan_expired":
                    status = "partial"
                    code = "lifespan_expired"
                    message = "The action resolved as one or more characters reached the end of their lifespan."
        outcome = RuleOutcome(status=status, code=code, message=message, details=outcome_details)
        result = RuleResolution(
            events=batch,
            outcome=outcome,
            elapsed_ticks=elapsed_ticks,
            interruptions=list(interruptions),
            rolls=list(rolls),
            ruleset_version=context.ruleset_version,
        )
        # Retain this state only when an exact trusted in-process caller asks
        # for its validated projection. PrivateAttr keeps it out of contracts.
        if (getattr(self, "_capture_itinerary_care_projection", False)
            or _CAPTURE_VALIDATED_PROJECTION.get()):
            result._validated_projection = projected
        return result

    def _background_needs_event(
        self,
        state: WorldState,
        duration_ticks: int,
        context: RuleContext,
    ) -> BackgroundNeedsAdvancedEvent | None:
        expected_agents: list[BackgroundNeedRevisionExpectation] = []
        expected_accounts: dict[UUID, BackgroundAccountExpectation] = {}
        valid_agents = {
            entity.id: entity
            for entity in state.entities.values()
            if (context.include_actor_in_background or entity.id != context.actor_id)
            and entity.kind in {"character", "person"}
            and entity.status not in {"dead", "retired"}
            and entity.components.get("needs") is not None
        }
        choices = {choice.entity_id: choice for choice in context.background_choices}
        if set(choices) - set(valid_agents):
            raise RuleInvariantError("Background self-care choice targets a nonactive or protected character.")
        for entity in sorted(valid_agents.values(), key=lambda item: str(item.id)):
            try:
                needs = self._needs(entity)
            except Exception as exc:
                raise RuleInvariantError("An active character has an invalid registered needs component.") from exc
            if needs is None:
                continue
            pressure = (NeedPressureComponent.model_validate(entity.components["need_pressure"])
                        if entity.components.get("need_pressure") is not None else None)
            choice = choices.get(entity.id, BackgroundAgentChoice(entity_id=entity.id, action="continue"))
            fields: dict[str, object] = {
                "entity_id": entity.id,
                "expected_revision": needs.revision,
                "action": choice.action,
            }
            if pressure is not None:
                fields.update({
                    "expected_need_pressure_version": pressure.version,
                    "expected_need_pressure_revision": pressure.revision,
                })
            if choice.action in {"eat", "drink"}:
                need_name = "food" if choice.action == "eat" else "water"
                if choice.resource_id is None or choice.quantity is None:
                    raise RuleInvariantError("Background consumption choice is missing resource details.")
                need_value = getattr(needs, need_name)
                if not resource_matches_need(state.metadata, choice.resource_id, need_name) or need_value is None or need_value.value >= 100:
                    raise RuleInvariantError("Background consumption choice does not match an active food/water need.")
                with localcontext() as decimal_context:
                    decimal_context.prec = 80
                    points = int((choice.quantity * Decimal("10")).to_integral_value(rounding=ROUND_FLOOR))
                if points <= 0 or points > 100 - need_value.value:
                    raise RuleInvariantError("Background consumption quantity must restore need without waste.")
                try:
                    inventory = InventoryComponent.model_validate(entity.components.get("inventory"))
                    allocations = allocate_fifo_lots(
                        inventory,
                        resource_id=choice.resource_id,
                        quantity=choice.quantity,
                        at_tick=state.current_tick,
                        account_id=choice.account_id,
                    )
                except Exception as exc:
                    raise RuleInvariantError("Background consumption is not covered by valid FIFO inventory lots.") from exc
                sink_candidates = sorted(
                    (
                        (account_id, account)
                        for account_id, account in state.resources.items()
                        if account.resource_id == choice.resource_id and account.account_type == "consumption_sink"
                    ),
                    key=lambda item: str(item[0]),
                )
                if not sink_candidates:
                    raise RuleInvariantError("Background consumption has no registered sink for its resource.")
                sink_id, _sink = sink_candidates[0]
                account_ids: set[UUID] = {sink_id}
                lots: list[BackgroundConsumptionLot] = []
                for allocation in allocations:
                    account = state.resources.get(allocation.account_id)
                    if (
                        account is None
                        or account.account_type != "holder"
                        or account.owner_id != entity.id
                        or account.resource_id != choice.resource_id
                    ):
                        raise RuleInvariantError("Background FIFO lot is not backed by the agent's holder account.")
                    if account.balance < allocation.quantity:
                        raise RuleInvariantError("Background holder account cannot cover its FIFO lot quantity.")
                    account_ids.add(allocation.account_id)
                    lots.append(BackgroundConsumptionLot(
                        lot_id=allocation.lot_id,
                        account_id=allocation.account_id,
                        quantity=allocation.quantity,
                    ))
                for account_id in account_ids:
                    expected_accounts[account_id] = BackgroundAccountExpectation(
                        account_id=account_id,
                        expected_balance=state.resources[account_id].balance,
                    )
                fields.update({
                    "resource_id": choice.resource_id,
                    "consumed_quantity": choice.quantity,
                    "consumption_account_id": choice.account_id,
                    "expected_inventory_revision": inventory.revision,
                    "consumption_sink_account_id": sink_id,
                    "consumption_lots": lots,
                })
            expected_agents.append(BackgroundNeedRevisionExpectation(**fields))
        if not expected_agents:
            return None
        expected_agents.sort(key=lambda item: str(item.entity_id))
        return BackgroundNeedsAdvancedEvent(
            event_id=self._event_id(context, f"background.needs:{state.current_tick}:{duration_ticks}"),
            actor_id=context.actor_id,
            include_actor=context.include_actor_in_background,
            from_tick=state.current_tick,
            to_tick=state.current_tick + duration_ticks,
            expected_agents=expected_agents,
            expected_accounts=sorted(expected_accounts.values(), key=lambda item: str(item.account_id)),
            provenance=[ProvenanceReference(kind="rule", reference_id="needs.passive.v1")],
        )

    def _background_routine_event(
        self,
        state: WorldState,
        duration_ticks: int,
        context: RuleContext,
    ) -> tuple[BackgroundRoutineAdvancedEvent | None, int | None]:
        """Plan one all-agent routine batch and report any unsafe damage boundary."""
        end_tick = state.current_tick + duration_ticks
        agents: list[BackgroundRoutineAgentExpectation] = []
        expected_accounts: dict[UUID, BackgroundAccountExpectation] = {}
        boundary_at_end: int | None = None
        planning_end_tick = end_tick
        earliest_interior_boundary: int | None = None
        candidates = [
            entity for entity in state.entities.values()
            if (context.include_actor_in_background or entity.id != context.actor_id)
            and entity.kind in {"character", "person"}
            and entity.status not in {"dead", "retired"}
            and entity.components.get("needs") is not None
        ]
        candidates.sort(key=lambda entity: str(entity.id))
        occupied = occupied_npc_ids(state, state.current_tick)
        for entity in candidates:
            try:
                needs = NeedsComponent.model_validate(entity.components.get("needs"))
                raw_inventory = entity.components.get("inventory")
                inventory = InventoryComponent.model_validate(raw_inventory) if raw_inventory is not None else None
                raw_routine = entity.components.get("daily_routine")
                routine = DailyRoutineComponent.model_validate(raw_routine) if raw_routine is not None else None
                pressure_raw = entity.components.get("need_pressure")
                pressure = NeedPressureComponent.model_validate(pressure_raw) if pressure_raw is not None else None
            except Exception as exc:
                raise RuleInvariantError("An active character has an invalid needs, inventory or daily_routine component.") from exc
            advanced = advance_background_routine(
                needs,
                inventory=inventory,
                resources=state.resources,
                metadata=state.metadata,
                routine=None if entity.id in occupied else routine,
                pressure=pressure,
                location_id=entity.location_id,
                from_tick=state.current_tick,
                to_tick=planning_end_tick,
                day_seconds=state.calendar.day_seconds,
            )
            if (
                advanced.deprivation_boundary is not None
                and advanced.deprivation_boundary < planning_end_tick
            ):
                earliest_interior_boundary = advanced.deprivation_boundary
                planning_end_tick = advanced.deprivation_boundary
            if earliest_interior_boundary is not None:
                # The event will be rejected at this unsafe tick. Continue only
                # to find an earlier boundary; later manifests are discarded.
                continue
            if advanced.deprivation_boundary == end_tick:
                boundary_at_end = end_tick

            care = {item.need: item for item in advanced.care}

            def care_expectation(need: str) -> BackgroundRoutineNeedExpectation | None:
                item = care.get(need)
                if item is None:
                    return None
                lots = [
                    BackgroundConsumptionLot(
                        lot_id=lot.lot_id,
                        account_id=lot.account_id,
                        quantity=lot.quantity,
                    )
                    for lot in item.lots
                ]
                return BackgroundRoutineNeedExpectation(
                    resource_id=item.resource_id,
                    threshold=item.threshold,
                    action_count=item.action_count,
                    sink_account_id=item.sink_account_id,
                    consumption_lots=lots,
                )

            agents.append(
                BackgroundRoutineAgentExpectation(
                    entity_id=entity.id,
                    expected_needs_revision=needs.revision,
                    expected_need_pressure_version=pressure.version if pressure is not None else None,
                    expected_need_pressure_revision=pressure.revision if pressure is not None else None,
                    expected_inventory_revision=inventory.revision if inventory is not None else None,
                    expected_routine_revision=routine.revision if routine is not None else None,
                    expected_location_id=entity.location_id,
                    food=care_expectation("food"),
                    water=care_expectation("water"),
                )
            )
            for account_id, account in advanced.expected_accounts.items():
                expected_accounts.setdefault(
                    account_id,
                    BackgroundAccountExpectation(account_id=account_id, expected_balance=account.balance),
                )

        if earliest_interior_boundary is not None:
            return None, earliest_interior_boundary
        if not agents:
            return None, None
        event = BackgroundRoutineAdvancedEvent(
            event_id=self._event_id(context, f"background.routine:{state.current_tick}:{duration_ticks}"),
            actor_id=context.actor_id,
            include_actor=context.include_actor_in_background,
            from_tick=state.current_tick,
            to_tick=end_tick,
            expected_agents=agents,
            expected_accounts=sorted(expected_accounts.values(), key=lambda item: str(item.account_id)),
            provenance=[ProvenanceReference(kind="rule", reference_id="needs.background_routine.v1")],
        )
        return event, boundary_at_end

    def _lifespans_at(
        self,
        projected: WorldState,
        end_tick: int,
        context: RuleContext,
    ) -> tuple[list[LifeEndedEvent], WorldState]:
        results: list[LifeEndedEvent] = []
        for entity in sorted(projected.entities.values(), key=lambda item: str(item.id)):
            if entity.kind not in {"character", "person"} or entity.status in {"dead", "retired"}:
                continue
            life = self._life(entity)
            if life is None or life.is_immortal or life.lifespan_ticks is None:
                continue
            if life.birth_tick + life.lifespan_ticks != end_tick:
                continue
            event = LifeEndedEvent(
                event_id=self._event_id(context, f"life.expired:{entity.id}"),
                entity_id=entity.id,
                expected_life_revision=life.revision,
                expected_population_revision=self._population_revision(projected, entity),
            )
            projected = apply_event(projected, event)
            results.append(event)
        return results, projected

    def _rejected(
        self,
        context: RuleContext,
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
    ) -> RuleResolution:
        return self._resolution(
            WorldState(),
            context,
            status="rejected",
            code=code,
            message=message,
            details=details,
        )

    @staticmethod
    def _event_id(context: RuleContext, label: str) -> UUID:
        return uuid5(context.command_id, f"{context.ruleset_version}:{label}")

    @staticmethod
    def _roll(context: RuleContext, label: str, maximum: int) -> RuleRoll:
        material = ":".join(
            (str(context.world_id), str(context.branch_id), str(context.command_id), context.ruleset_version, label)
        ).encode("utf-8")
        digest = sha256(material).hexdigest()
        value = int(digest, 16) % maximum + 1
        return RuleRoll(label=label, value=value, maximum=maximum, outcome="drawn", digest=digest)

    @staticmethod
    def _capabilities(entity: WorldEntity) -> CapabilitiesComponent:
        return CapabilitiesComponent.model_validate(entity.components.get("capabilities", {}))

    @staticmethod
    def _health(entity: WorldEntity) -> HealthComponent | None:
        raw = entity.components.get("health")
        return HealthComponent.model_validate(raw) if raw is not None else None

    @staticmethod
    def _life(entity: WorldEntity) -> LifeComponent | None:
        raw = entity.components.get("life")
        return LifeComponent.model_validate(raw) if raw is not None else None

    @staticmethod
    def _population_revision(state: WorldState, entity: WorldEntity) -> int | None:
        life = ResolutionHandlers._life(entity)
        if life is None or life.population_group_id is None:
            return None
        cohort = state.entities.get(life.population_group_id)
        if cohort is None:
            return None
        raw_population = cohort.components.get("population")
        if raw_population is None:
            return None
        return PopulationComponent.model_validate(raw_population).revision

    @staticmethod
    def _needs(entity: WorldEntity) -> NeedsComponent | None:
        raw = entity.components.get("needs")
        return NeedsComponent.model_validate(raw) if raw is not None else None

    @staticmethod
    def _skill_level(entity: WorldEntity, skill_id: str) -> Decimal:
        raw = entity.components.get("skills")
        if raw is None:
            return Decimal("0")
        try:
            skills = SkillsComponent.model_validate(raw)
        except Exception:
            return Decimal("0")
        value = skills.skills.get(skill_id)
        return value.level if value is not None else Decimal("0")

    @staticmethod
    def _attribute_int(entity: WorldEntity, attribute_id: str, default: int) -> int:
        raw = entity.components.get("attributes")
        if raw is None:
            return default
        try:
            attributes = AttributesComponent.model_validate(raw)
        except Exception:
            return default
        value = attributes.values.get(attribute_id, default)
        if isinstance(value, bool):
            return default
        try:
            number = Decimal(str(value))
        except Exception:
            return default
        if not number.is_finite():
            return default
        return max(-100, min(100, int(number)))

    @staticmethod
    def _is_local_to(entity: WorldEntity, place_id: UUID) -> bool:
        if entity.location_id == place_id:
            return True
        raw_parent = entity.components.get("parent_id")
        nested_place = entity.components.get("place")
        nested_parent = nested_place.get("parent_id") if isinstance(nested_place, dict) else None
        return str(raw_parent or nested_parent) == str(place_id)

    @staticmethod
    def _focus_matches(entity: WorldEntity, focus: str) -> bool:
        if focus == "people":
            return entity.kind in {"character", "person"}
        if focus == "routes":
            return entity.kind in {"place", "location"} and bool(
                entity.components.get("place", {}).get("routes", [])
                if isinstance(entity.components.get("place"), dict)
                else False
            )
        if focus == "supplies":
            return entity.kind == "item" or bool(
                entity.components.get("inventory", {}).get("lots", [])
                if isinstance(entity.components.get("inventory"), dict)
                else False
            )
        if focus == "history":
            place = entity.components.get("place")
            is_site = (
                entity.kind in {"place", "location"}
                and isinstance(place, dict)
                and place.get("place_type") == "site"
            )
            return (
                entity.kind in {"archive", "record", "monument"}
                or "historical_record" in entity.components
                or is_site
            )
        return True

    @staticmethod
    def _holder_account(state: WorldState, owner_id: UUID, resource_id: str) -> ResourceAccount | None:
        return next(
            (
                account for account in state.resources.values()
                if account.account_type == "holder" and account.owner_id == owner_id and account.resource_id == resource_id
            ),
            None,
        )

    @staticmethod
    def _system_account(state: WorldState, resource_id: str, roles: set[str]) -> ResourceAccount | None:
        return next(
            (
                account for account in state.resources.values()
                if account.account_type in roles and account.owner_id is None and account.resource_id == resource_id
            ),
            None,
        )

    @staticmethod
    def _account_id(state: WorldState, account: ResourceAccount) -> UUID:
        for account_id, candidate in state.resources.items():
            if candidate is account:
                return account_id
        for account_id, candidate in state.resources.items():
            if candidate == account:
                return account_id
        raise RuleInvariantError("A selected resource account is not part of the state.")
