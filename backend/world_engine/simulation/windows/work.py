"""Work."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID
from world_engine.domain import WorldState
from world_engine.domain.components import InventoryComponent, NeedPressureComponent, NeedsComponent
from world_engine.domain.needs import need_rates_per_day, next_need_threshold_tick
from world_engine.domain.work_shift import (
    WorkShiftError,
    WorkShiftTerms,
    registered_work_shift_terms,
    select_wage_holder_account,
)
from world_engine.rules.engine import _observed_entities
from ..contracts import LongActionPlan, WorkPurchaseTarget
from ..work_purchase import observe_work_purchase_quote


class WorkHandlers:
    @staticmethod
    def _routine_work_details(
        state: WorldState, plan: LongActionPlan,
    ) -> tuple[WorkShiftTerms, UUID, UUID] | str:
        """Resolve registered shift terms and the worker's canonical wage account."""

        schedule = plan.work_schedule
        if schedule is None:
            return "work_schedule_missing"
        assignments = [
            item for item in state.work_assignments
            if item.assignment_id == schedule.assignment_id
            and item.actor_id == plan.actor_id
            and item.ended_tick is None
        ]
        if len(assignments) != 1:
            return "work_assignment_unavailable"
        assignment = assignments[0]
        try:
            terms = registered_work_shift_terms(state).get(assignment.posting_id)
        except WorkShiftError:
            return "work_shift_terms_invalid"
        if terms is None:
            return "work_shift_terms_unavailable"
        account_id = select_wage_holder_account(state, plan.actor_id, terms.resource_id)
        if account_id is None:
            return "work_wage_account_unavailable"
        return terms, account_id, assignment.location_id

    @staticmethod
    def _work_purchase_quote(
        state: WorldState,
        target: WorkPurchaseTarget,
        *,
        actor_id: UUID,
        workplace_id: UUID | None,
        wage_resource_id: str,
    ) -> Decimal:
        """Validate the target against the assignment and wage currency."""

        if workplace_id is None or target.market_id != workplace_id:
            raise ValueError("purchase target market is not at the job workplace")
        if target.currency_resource_id != wage_resource_id:
            raise ValueError("purchase target currency does not match the wage account")
        actor = state.entities.get(actor_id)
        market = state.entities.get(target.market_id)
        if actor is None or market is None:
            raise ValueError("purchase target actor or market is unavailable")
        observed = _observed_entities(state, actor_id)
        if market.components.get("hidden") is True and market.id not in observed:
            raise ValueError("purchase target market is not known to the worker")
        seller = state.entities.get(target.seller_id)
        if (
            seller is not None and seller.id != actor.id
            and seller.components.get("hidden") is True and seller.id not in observed
        ):
            raise ValueError("purchase target seller is not known to the worker")
        return observe_work_purchase_quote(state, target)

    @staticmethod
    def _next_routine_work_tick(
        current_tick: int,
        *,
        first_shift_tick: int,
        cadence_ticks: int,
        shift_duration: int,
    ) -> tuple[int | None, str | None]:
        """Find the next scheduled start and detect a missed atomic shift.

        A clock position inside a scheduled shift means the start was missed;
        the engine has no persisted work-in-progress contract to resume it.
        Clock positions at or beyond a scheduled completion are treated as
        completed only because this runner commits the shift's time and wage
        events atomically, or stops before moving past its start.
        """

        if current_tick < first_shift_tick:
            return first_shift_tick, None
        elapsed = current_tick - first_shift_tick
        if elapsed == 0:
            return first_shift_tick, None
        if elapsed < shift_duration:
            return None, "work_shift_start_missed"
        latest_completed_index = (elapsed - shift_duration) // cadence_ticks
        next_index = latest_completed_index + 1
        next_tick = first_shift_tick + next_index * cadence_ticks
        if next_tick > 2**63 - 1:
            return None, None
        if next_tick < current_tick:
            return next_tick, "work_shift_start_missed"
        return next_tick, None

    @staticmethod
    def _next_routine_study_tick(
        current_tick: int,
        *,
        first_study_tick: int,
        cadence_ticks: int,
    ) -> int | None:
        """Find the next exact study start, skipping any window already missed."""

        if cadence_ticks <= 0 or current_tick > 2**63 - 1:
            return None
        if current_tick < first_study_tick:
            return first_study_tick
        elapsed = current_tick - first_study_tick
        index, offset = divmod(elapsed, cadence_ticks)
        if offset == 0:
            return first_study_tick + index * cadence_ticks
        next_tick = first_study_tick + (index + 1) * cadence_ticks
        return next_tick if next_tick <= 2**63 - 1 else None

    def _routine_work_rest_plan(
        self, state: WorldState, actor_id: UUID, shift_start_tick: int,
    ) -> tuple[int, int] | None:
        """Schedule rest with a policy-level buffer before the next shift.

        The prediction uses the same integer rates and retained remainder as
        the registered rules. The selected interval is later executed through
        RestIntent; this helper never changes needs or advances world time. A
        due stocked meal or drink is treated as a competing care window, so
        rest starts early enough to leave a buffer after that care.
        """

        actor = state.entities.get(actor_id)
        raw_needs = actor.components.get("needs") if actor is not None else None
        if not isinstance(raw_needs, dict) or shift_start_tick <= state.current_tick:
            return None
        needs = NeedsComponent.model_validate(raw_needs)
        raw_pressure = actor.components.get("need_pressure") if actor is not None else None
        pressure = NeedPressureComponent.model_validate(raw_pressure) if raw_pressure is not None else None
        rates = need_rates_per_day(pressure)
        need = needs.rest
        if need is None:
            return None
        interval = shift_start_tick - state.current_tick
        day_seconds = state.calendar.day_seconds

        care_windows = self._routine_work_care_windows(state, actor_id, shift_start_tick)
        care_ticks = sum(duration for _tick, duration in care_windows)
        policy_threshold = int(getattr(self.agent_policy, "rest_when_below", 30))
        care_reserve = (
            (rates["rest"] * care_ticks + day_seconds - 1) // day_seconds
            if care_ticks else 0
        )
        threshold = min(99, policy_threshold + care_reserve)

        def advance(value: int, remainder: int, duration: int, rate_per_day: int) -> tuple[int, int]:
            numerator = rate_per_day * duration + remainder
            change = self._truncate_division(numerator, day_seconds)
            next_remainder = numerator - change * day_seconds
            next_value = max(0, min(100, value - change))
            return next_value, next_remainder

        waited_value, _ = advance(need.value, need.decay_remainder, interval, rates["rest"])
        if waited_value > threshold or interval < 60:
            return None

        # If stocked food or water will be used before the shift, rest before
        # that one-shot action so the meal's passive time cannot consume the
        # final rest buffer at the scheduled start.
        rest_first = need.value <= threshold or bool(care_windows)
        rest_recovery_rate = pressure.rest_recovery_per_day if pressure is not None else 36

        def value_after_rest(rest_ticks: int) -> int:
            wait_ticks = interval - rest_ticks
            if rest_first:
                value, remainder = advance(need.value, need.decay_remainder, rest_ticks, -rest_recovery_rate)
                value, _ = advance(value, remainder, wait_ticks, rates["rest"])
            else:
                value, remainder = advance(need.value, need.decay_remainder, wait_ticks, rates["rest"])
                value, _ = advance(value, remainder, rest_ticks, -rest_recovery_rate)
            return value

        if value_after_rest(interval) > threshold:
            low, high = 60, interval
            while low < high:
                middle = (low + high) // 2
                if value_after_rest(middle) > threshold:
                    high = middle
                else:
                    low = middle + 1
            duration = low
        else:
            # The longest registered rest still leaves the actor below the
            # threshold. Rest for all available time, then let the due-shift
            # gate request player input if the need remains critical.
            duration = interval

        rest_start_tick = state.current_tick if rest_first else shift_start_tick - duration
        return rest_start_tick, duration

    def _routine_work_care_windows(
        self, state: WorldState, actor_id: UUID, shift_start_tick: int,
    ) -> tuple[tuple[int, int], ...]:
        """List stocked food and water actions expected before a work start."""

        actor = state.entities.get(actor_id)
        raw_needs = actor.components.get("needs") if actor is not None else None
        if not isinstance(raw_needs, dict):
            return ()
        needs = NeedsComponent.model_validate(raw_needs)
        raw_pressure = actor.components.get("need_pressure")
        pressure = NeedPressureComponent.model_validate(raw_pressure) if raw_pressure is not None else None
        rates = need_rates_per_day(pressure)
        roles = state.metadata.get("resource_roles")
        if not isinstance(roles, dict):
            return ()
        candidates: list[tuple[int, int]] = []
        for name, rate_per_day, duration in (
            ("water", rates["water"], 60),
            ("food", rates["food"], 300),
        ):
            need = getattr(needs, name)
            resource_id = roles.get(f"{name}_resource_id")
            if need is None or not isinstance(resource_id, str):
                continue
            threshold = min(
                int(getattr(self.agent_policy, "eat_when_below", 25)),
                need.critical_below,
            )
            care_tick = next_need_threshold_tick(
                need,
                threshold=threshold,
                rate_per_day=rate_per_day,
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
            )
            if care_tick <= shift_start_tick and self._owned_inventory_quantity(
                state, actor_id, resource_id, at_tick=care_tick,
            ) >= 1:
                candidates.append((care_tick, duration))
        return tuple(candidates)

    @staticmethod
    def _owned_inventory_quantity(
        state: WorldState, actor_id: UUID, resource_id: str, *, at_tick: int,
    ):
        """Return stock the canonical consume rule can draw from the actor."""

        actor = state.entities.get(actor_id)
        raw_inventory = actor.components.get("inventory") if actor is not None else None
        if raw_inventory is None:
            return 0
        inventory = InventoryComponent.model_validate(raw_inventory)
        # RuleEngine._holder_account selects the first matching account in
        # state order, so the forecast must require inventory on that account.
        selected = next((
            (account_id, account)
            for account_id, account in state.resources.items()
            if account.account_type == "holder"
            and account.owner_id == actor_id
            and account.resource_id == resource_id
        ), None)
        if selected is None:
            return 0
        account_id, account = selected
        lot_quantity = sum((
            lot.quantity for lot in inventory.lots
            if lot.account_id == account_id
            and lot.resource_id == resource_id
            and lot.quantity > 0
            and (lot.expiry_tick is None or lot.expiry_tick > at_tick)
        ), start=0)
        return min(account.balance, lot_quantity)

    @staticmethod
    def _truncate_division(value: int, divisor: int) -> int:
        """Match the rule engine's signed, toward-zero rate integration."""

        return value // divisor if value >= 0 else -((-value) // divisor)

    @staticmethod
    def _with_duration(intent, duration: int):
        raw = intent.model_dump(mode="python")
        raw["duration_ticks"] = duration
        return type(intent).model_validate(raw)
