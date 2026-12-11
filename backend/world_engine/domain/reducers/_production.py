"""Production."""

from __future__ import annotations

from decimal import Decimal, localcontext
from uuid import UUID, uuid5
from ..errors import InvalidEvent
from ..gameplay_events import ProductionQuotaRenewedEvent, RenewableResourceHarvestedEvent
from ..components import (
    LifeComponent,
    InventoryComponent,
    InventoryLot,
    PlaceComponent,
    ProductionComponent,
    LifeComponent,
    PopulationOrigin,
)
from ..population_seats import plan_population_seat_promotions
from ..models import ResourceAccount, WorldEntity, WorldState
from ._population import _membership_recruitment_enabled
from . import _validated_state

def _apply_production_quota_renewal(state: WorldState, event: ProductionQuotaRenewedEvent) -> WorldState:
    producer = state.entities.get(event.producer_id)
    if producer is None or producer.status in {"dead", "retired"}:
        raise InvalidEvent("Quota renewal producer must be an active entity.")
    try:
        production = ProductionComponent.model_validate(producer.components.get("production"))
    except Exception as exc:
        raise InvalidEvent("Quota renewal producer has no valid production component.") from exc
    if production.revision != event.expected_production_revision:
        raise InvalidEvent("Quota renewal expected_production_revision does not match stored production.")
    quota_index = next((index for index, quota in enumerate(production.quotas) if quota.quota_id == event.quota_id), None)
    if quota_index is None:
        raise InvalidEvent("Quota renewal policy is not registered for this producer.")
    quota = production.quotas[quota_index]
    if event.period_index != state.current_tick // quota.period_ticks or state.current_tick % quota.period_ticks != 0:
        raise InvalidEvent("Quota renewal must occur at its exact registered period boundary in world seconds.")
    if event.period_index != quota.last_issued_period + 1:
        raise InvalidEvent("Quota renewal periods must be issued once, sequentially.")
    scheduled = next((item for item in state.scheduled_events if item.id == event.scheduled_event_id), None)
    if (
        scheduled is None
        or scheduled.status != "queued"
        or scheduled.due_tick != state.current_tick
        or scheduled.handler_id != "production.quota_renewal"
        or (scheduled.repeat_ticks is not None and scheduled.repeat_ticks != quota.period_ticks)
        or scheduled.payload.get("producer_id") != str(event.producer_id)
        or scheduled.payload.get("quota_id") != event.quota_id
        or any(
            next((item for item in state.scheduled_events if item.id == dependency), None) is None
            or next(item for item in state.scheduled_events if item.id == dependency).status != "completed"
            for dependency in scheduled.dependencies
        )
    ):
        raise InvalidEvent("Quota renewal must match one due registered schedule whose dependencies completed.")
    source = state.resources.get(quota.source_account_id)
    if (
        source is None
        or source.account_type != "production_source"
        or source.owner_id != producer.id
        or source.resource_id != quota.resource_id
        or source.credit_limit is None
    ):
        raise InvalidEvent("Quota renewal policy must match a finite producer-owned source account.")
    with localcontext() as context:
        context.prec = 80
        expected_limit = quota.base_credit_limit + quota.issued_total
        remaining = quota.maximum_renewal - quota.issued_total
        grant = min(quota.per_period, remaining)
        if source.credit_limit != expected_limit or grant <= 0:
            raise InvalidEvent("Quota source limit diverged or its finite renewal allowance is exhausted.")
        new_limit = source.credit_limit + grant
        new_issued = quota.issued_total + grant
    quota_values = list(production.quotas)
    quota_values[quota_index] = quota.model_copy(
        update={
            "issued_total": new_issued,
            "last_issued_period": event.period_index,
            "revision": quota.revision + 1,
        }
    )
    next_production = production.model_copy(
        update={"quotas": quota_values, "revision": production.revision + 1}
    )
    entities = {
        **state.entities,
        producer.id: producer.model_copy(
            update={"components": {**producer.components, "production": next_production.model_dump(mode="json")}}
        ),
    }
    resources = {
        **state.resources,
        quota.source_account_id: source.model_copy(update={"credit_limit": new_limit}),
    }
    return _validated_state(state, {"entities": entities, "resources": resources})


def _apply_renewable_resource_harvest(
    state: WorldState, event: RenewableResourceHarvestedEvent
) -> WorldState:
    """Distribute one finite scheduled yield to registered active characters."""
    period_ticks = state.calendar.day_seconds * 30
    if event.period_index != state.current_tick // period_ticks or state.current_tick % period_ticks != 0:
        raise InvalidEvent("Renewable harvest must occur at its exact 30-world-day period boundary.")
    scheduled = next((item for item in state.scheduled_events if item.id == event.scheduled_event_id), None)
    if (
        scheduled is None
        or scheduled.status != "queued"
        or scheduled.due_tick != state.current_tick
        or scheduled.handler_id != "environmental.harvest"
        or scheduled.handler_version != "1.0.0"
        or scheduled.payload
        or scheduled.repeat_ticks != period_ticks
        or scheduled.completed_runs + 1 != event.period_index
        or any(
            (dependency := next((item for item in state.scheduled_events if item.id == dependency_id), None)) is None
            or dependency.status != "completed"
            for dependency_id in scheduled.dependencies
        )
    ):
        raise InvalidEvent("Renewable harvest must match one due 30-day finite world-level schedule.")

    seat_plan = plan_population_seat_promotions(state, event.period_index)
    if list(seat_plan.promotions) != event.promotions:
        raise InvalidEvent("Renewable harvest seat promotions must match the finite regional vacancy and age-bucket policy.")
    state = seat_plan.state

    expected_policy_keys = [(item.region_id, item.policy_id) for item in event.items]
    actual_policies: list[tuple[WorldEntity, PlaceComponent, object]] = []
    for region in state.entities.values():
        raw_place = region.components.get("place")
        if not isinstance(raw_place, dict):
            continue
        try:
            place = PlaceComponent.model_validate(raw_place)
        except Exception as exc:
            raise InvalidEvent("A place has an invalid registered component.") from exc
        for policy in place.renewable_harvests:
            if policy.period_ticks != period_ticks:
                raise InvalidEvent("Renewable harvest policy period must be exactly 30 world days.")
            if policy.issued_total < policy.maximum_total:
                actual_policies.append((region, place, policy))
    actual_policies.sort(key=lambda entry: (str(entry[0].id), entry[2].policy_id))
    if expected_policy_keys != [(region.id, policy.policy_id) for region, _, policy in actual_policies]:
        raise InvalidEvent("Renewable harvest batch must include every nonexhausted policy in stable order.")

    entities = dict(state.entities)
    if _membership_recruitment_enabled(state):
        for promotion in event.promotions:
            promoted = entities.get(promotion.character.id)
            if promoted is None:
                raise InvalidEvent("Harvest promotion output disappeared before lineage recording.")
            try:
                life = LifeComponent.model_validate(promoted.components.get("life"))
            except Exception as exc:
                raise InvalidEvent("Harvest promotion output has an invalid life component.") from exc
            if life.population_origin is not None:
                raise InvalidEvent("Newly promoted residents cannot carry a preexisting population origin.")
            components = dict(promoted.components)
            components["life"] = life.model_copy(
                update={
                    "population_origin": PopulationOrigin(
                        source_event_id=event.event_id,
                        source_event_type=event.type,
                        population_group_id=life.population_group_id,
                    )
                }
            ).model_dump(mode="json")
            entities[promoted.id] = promoted.model_copy(update={"components": components})
    resources = dict(state.resources)
    place_updates: dict[UUID, tuple[PlaceComponent, list[object]]] = {}
    recipient_lots: dict[UUID, list[InventoryLot]] = {}
    recipient_inventories: dict[UUID, InventoryComponent] = {}
    required_accounts: dict[UUID, ResourceAccount] = {}
    account_deltas: dict[UUID, Decimal] = {}

    with localcontext() as context:
        context.prec = 80
        for (region, place, policy), expected in zip(actual_policies, event.items, strict=True):
            if (
                expected.region_id != region.id
                or expected.policy_id != policy.policy_id
                or expected.resource_id != policy.resource_id
                or expected.source_account_id != policy.source_account_id
                or expected.expected_place_revision != place.revision
                or expected.expected_policy_revision != policy.revision
            ):
                raise InvalidEvent("Renewable policy compare-and-swap data does not match stored state.")
            if policy.last_issued_period != event.period_index - 1:
                raise InvalidEvent("Renewable policies must issue each due period once and in sequence.")
            source = state.resources.get(policy.source_account_id)
            if (
                source is None
                or source.account_type != "environmental_source"
                or source.owner_id != region.id
                or source.resource_id != policy.resource_id
                or source.credit_limit is None
                or source.balance != expected.source_expected_balance
                or source.credit_limit != expected.source_expected_credit_limit
                or source.balance.copy_negate() != policy.issued_total
                or source.credit_limit != policy.issued_total
            ):
                raise InvalidEvent("Renewable source is stale or unauthorized for the registered region policy.")

            active_recipients = [
                recipient for recipient in policy.recipients
                if (target := state.entities.get(recipient.entity_id)) is not None
                and target.kind in {"character", "person"}
                and target.status not in {"dead", "retired"}
            ]
            active_recipients.sort(key=lambda item: str(item.entity_id))
            remaining = policy.maximum_total - policy.issued_total
            expected_allocations: list[tuple[object, Decimal]] = []
            for recipient in active_recipients:
                quantity = min(recipient.per_period, remaining)
                remaining -= quantity
                if quantity > 0:
                    expected_allocations.append((recipient, quantity))
            if [item.entity_id for item in expected.recipients] != [item.entity_id for item, _ in expected_allocations]:
                raise InvalidEvent("Renewable event must include every positive active named ration exactly once.")

            grant_total = Decimal("0")
            for (recipient, quantity), recipient_expectation in zip(
                expected_allocations, expected.recipients, strict=True
            ):
                target = state.entities.get(recipient.entity_id)
                account = state.resources.get(recipient.account_id)
                if (
                    target is None
                    or target.kind not in {"character", "person"}
                    or target.status in {"dead", "retired"}
                    or recipient_expectation.account_id != recipient.account_id
                    or recipient_expectation.quantity != quantity
                ):
                    raise InvalidEvent("Renewable recipient differs from the active typed ration policy.")
                if (
                    account is None
                    or account.account_type != "holder"
                    or account.owner_id != target.id
                    or account.resource_id != policy.resource_id
                    or account.balance != recipient_expectation.expected_balance
                ):
                    raise InvalidEvent("Renewable recipient account is stale or has the wrong owner/resource.")
                try:
                    inventory = InventoryComponent.model_validate(target.components.get("inventory"))
                except Exception as exc:
                    raise InvalidEvent("Renewable recipient requires a typed inventory component.") from exc
                if inventory.revision != recipient_expectation.expected_inventory_revision:
                    raise InvalidEvent("Renewable recipient inventory revision is stale.")
                lot_id = uuid5(
                    event.event_id,
                    f"harvest:{region.id}:{policy.policy_id}:{event.period_index}:{target.id}",
                )
                lot = InventoryLot(
                    lot_id=lot_id,
                    account_id=recipient.account_id,
                    resource_id=policy.resource_id,
                    quantity=quantity,
                    origin_event_id=event.event_id,
                )
                recipient_lots.setdefault(target.id, []).append(lot)
                recipient_inventories[target.id] = inventory
                required_accounts[recipient.account_id] = account
                account_deltas[recipient.account_id] = account_deltas.get(recipient.account_id, Decimal("0")) + quantity
                grant_total += quantity

            required_accounts[policy.source_account_id] = source
            account_deltas[policy.source_account_id] = account_deltas.get(policy.source_account_id, Decimal("0")) - grant_total
            issued_total = policy.issued_total + grant_total
            if issued_total > policy.maximum_total:
                raise InvalidEvent("Renewable event exceeds its finite total quota.")
            source_balance = source.balance - grant_total
            source_limit = source.credit_limit + grant_total
            if source_balance.copy_negate() != issued_total or source_limit != issued_total:
                raise InvalidEvent("Renewable issue would violate environmental source balance/limit invariants.")

            policy_index = next(
                index for index, current_policy in enumerate(place.renewable_harvests)
                if current_policy.policy_id == policy.policy_id
            )
            policies = place_updates.setdefault(region.id, (place, list(place.renewable_harvests)))[1]
            policies[policy_index] = policy.model_copy(
                update={
                    "issued_total": issued_total,
                    "last_issued_period": event.period_index,
                    "revision": policy.revision + 1,
                }
            )
            # Balances are applied once after all policies have contributed to
            # the aggregate, keeping a shared regional source CAS deterministic.

    for entity_id, lots in recipient_lots.items():
        inventory = recipient_inventories[entity_id]
        next_inventory = InventoryComponent(lots=[*inventory.lots, *lots], revision=inventory.revision + 1)
        # Promotions were inserted and may have received their reducer-owned
        # population origin above. Read the current working entity so adding
        # its ration lots does not replace that authoritative marker with the
        # pre-origin candidate from the seat planner's projected state.
        entity = entities[entity_id]
        entities[entity_id] = entity.model_copy(
            update={"components": {**entity.components, "inventory": next_inventory.model_dump(mode="json")}}
        )
    for region_id, (place, policies) in place_updates.items():
        region = state.entities[region_id]
        next_place = place.model_copy(update={"renewable_harvests": policies, "revision": place.revision + 1})
        entities[region_id] = region.model_copy(
            update={"components": {**region.components, "place": next_place.model_dump(mode="json")}}
        )
    for account_id, account in required_accounts.items():
        with localcontext() as context:
            context.prec = 80
            delta = account_deltas.get(account_id, Decimal("0"))
            next_balance = account.balance + delta
            account_update: dict[str, object] = {"balance": next_balance}
            if account.account_type == "environmental_source":
                if account.credit_limit is None:
                    raise InvalidEvent("Renewable environmental source is missing its finite credit limit.")
                account_update["credit_limit"] = account.credit_limit - delta
        resources[account_id] = account.model_copy(update=account_update)
    return _validated_state(state, {"entities": entities, "resources": resources})
