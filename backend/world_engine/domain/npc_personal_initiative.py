"""Bounded, evidence-grounded self-directed NPC opportunities.

The planner uses these short-lived goals when an active person has no
recent personal pursuit. Every candidate names a real person, observation, skill,
live local market listing, or applicable paid work posting. The model chooses
a candidate or defers; this module never schedules or performs the action.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, ROUND_CEILING, localcontext
from hashlib import sha256
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from .components import (
    DailyRoutineComponent,
    GoalCondition,
    GoalRecord,
    InventoryComponent,
    KnowledgeRecord,
    MarketComponent,
    NeedPressureComponent,
    NeedsComponent,
    PlaceComponent,
    ProductionComponent,
    SkillsComponent,
    TreasuryComponent,
)
from .investigation import entity_visible_to_actor
from .needs import need_rates_per_day, resource_matches_need
from .npc_plans import NPC_SHARED_PRODUCTION_POLICY, NPC_SHARED_TRADE_POLICY
from .npc_plan_review import NPC_GOAL_MILESTONE_POLICY
from .occupations import (
    OccupationActorContext,
    OccupationError,
    OccupationSource,
    WorkPosting,
    appoint_to_posting,
)
from .remote_contact import remote_contacts
from .training_tools import training_tool_deadlines
from .work_shift import (
    WorkShiftError,
    WorkShiftTerms,
    registered_work_shift_terms,
    select_wage_holder_account,
)

if TYPE_CHECKING:
    from .models import WorldState


NPC_PERSONAL_INITIATIVE_POLICY = "npc_goal_choice_ignition_v1"
NPC_NEED_SUPPLY_CHOICE_POLICY = "npc_need_supply_choice_v1"
NPC_NEED_SUPPLY_PRIORITY_POLICY = "npc_need_supply_priority_v1"
NPC_PERSONAL_INITIATIVE_NAMESPACE = "npc.personal_initiative.v1"
NPC_PERSONAL_INITIATIVE_LIMIT = 3
NPC_PERSONAL_INITIATIVE_MAX_LIMIT = 8
NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS = 30
_MAX_TICK = 2**63 - 1
_MAX_SOURCE_RECORDS = 512
_MAX_KNOWN_PEOPLE = 128
_MAX_SKILLS = 64
_MAX_MARKET_OFFERS = 128
_CandidateBuilder = Callable[..., None]


@dataclass(frozen=True, slots=True)
class NpcNeedSupplyForecast:
    """A resident's own-stock shortfall before their next registered allotment."""

    need: str
    resource_id: str
    available: Decimal
    required: Decimal
    replenishment_tick: int
    replenishment_quantity: Decimal
    period_ticks: int


def npc_need_supply_review_interval(state: WorldState, actor_id: UUID) -> int | None:
    """Return a bounded decision cadence when an exact personal ration is short.

    The interval only applies to a named active NPC whose registered need
    pressure exceeds the allotment in its next live renewable-harvest policy.
    It is used by the existing plan-review scheduler; it does not add a poll or
    create a plan by itself.
    """
    actor = state.entities.get(actor_id)
    if (actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or actor_id == state.player_id
            or state.metadata.get(NPC_NEED_SUPPLY_CHOICE_POLICY) is not True):
        return None
    needs = _actor_needs(actor)
    pressure = _actor_need_pressure(actor)
    rates = need_rates_per_day(pressure)
    deliveries = _upcoming_personal_rations(state, actor_id)
    if not deliveries:
        return None
    day_seconds = state.calendar.day_seconds
    periods = []
    for need_name in ("food", "water"):
        need = getattr(needs, need_name)
        rate = rates[need_name]
        if need is None or rate <= 0:
            continue
        match = next((row for resource_id, row in deliveries.items()
                      if resource_matches_need(state.metadata, resource_id, need_name)), None)
        if match is None:
            continue
        _due_tick, grant, period_ticks = match
        # Compare exact fixed-point pressure against the exact registered
        # per-period grant. A deficit in steady use needs a review before the
        # finite stock can run down; no pack name or assumed market is used.
        with localcontext() as context:
            context.prec = 80
            if Decimal(rate) * period_ticks > grant * 10 * day_seconds:
                periods.append(period_ticks)
    if not periods:
        return None
    interval_ticks = min(periods) // 2
    whole_days = max(1, min(14, interval_ticks // max(1, day_seconds)))
    return whole_days * day_seconds


def npc_need_supply_goals(
    state: WorldState,
    actor_id: UUID,
) -> tuple[GoalRecord, ...]:
    """Offer one real, optional way to cover a forecast food/water gap.

    The goal condition is a balance threshold, so asking a person is only a
    question and cannot satisfy it. A verified purchase or an accepted gift
    can; the exact ledger remains authoritative.
    """
    actor = state.entities.get(actor_id)
    if (
        actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
        or actor_id == state.player_id
        or state.metadata.get(NPC_NEED_SUPPLY_CHOICE_POLICY) is not True
    ):
        return ()
    forecasts = npc_need_supply_forecasts(state, actor_id)
    for forecast in forecasts:
        market_listing = _affordable_need_listing(state, actor_id, forecast.resource_id)
        contacts = _accessible_known_people(state, actor_id)
        if market_listing is None and not contacts:
            continue
        identity = f"{forecast.resource_id}:before:{forecast.replenishment_tick}"
        goal_id = uuid5(actor_id, f"{NPC_PERSONAL_INITIATIVE_NAMESPACE}:need_supply:{identity}")
        if any(goal.id == goal_id for goal in state.goals):
            continue
        label = _resource_label(state, forecast.resource_id)
        shortage = max(Decimal(0), forecast.required - forecast.available)
        methods = []
        if market_listing is not None:
            offer, seller = market_listing
            methods.append(
                f"a currently affordable live listing from {_person_name(state, seller.id)} "
                f"({offer.listing_id})"
            )
        if contacts:
            names = ", ".join(_person_name(state, person_id) for person_id in contacts[:3])
            methods.append(
                f"one private question to a known contact ({names}) about whether they are willing "
                f"and able to share {label}"
            )
        description = (
            f"Your current usable {label} stock is {forecast.available}; your registered need and "
            f"consumption profile project about {forecast.required} units before the next scheduled "
            f"personal allotment at tick {forecast.replenishment_tick}, which currently lists "
            f"{forecast.replenishment_quantity} units for you. The projected gap is {shortage}. "
            f"If this matters to you, you may consider { ' or '.join(methods) }. A question does not "
            "create a task, debt, or obligation, and does not complete this goal; only actual stock "
            "received or purchased counts. A contact may have none, may decline, or may not answer. "
            "You may choose another activity or defer."
        )
        deadline = min(forecast.replenishment_tick, _MAX_TICK)
        if deadline <= state.current_tick:
            continue
        return (GoalRecord(
            id=goal_id,
            owner_id=actor_id,
            title=f"Consider securing {label} before the next allotment",
            description=description,
            priority=_need_supply_goal_priority(state, shortage, forecast.required),
            deadline=deadline,
            auto_complete=True,
            conditions=[GoalCondition(
                kind="resource_balance_minimum",
                subject_id=actor_id,
                resource_id=forecast.resource_id,
                quantity=forecast.required,
            )],
            created_tick=state.current_tick,
            updated_tick=state.current_tick,
        ),)
    return ()


def _need_supply_goal_priority(state: WorldState, shortage: Decimal, required: Decimal) -> int:
    """Scale a projected supply goal by the share of its forecast it cannot cover."""
    if state.metadata.get(NPC_NEED_SUPPLY_PRIORITY_POLICY) is not True:
        return 64
    if shortage <= 0 or required <= 0:
        return 1
    with localcontext() as context:
        context.prec = 80
        gap_fraction = min(Decimal("1"), shortage / required)
        scaled = (gap_fraction * Decimal("64")).to_integral_value(rounding=ROUND_CEILING)
    return min(64, max(1, int(scaled)))


def npc_need_supply_forecasts(state: WorldState, actor_id: UUID) -> tuple[NpcNeedSupplyForecast, ...]:
    """Return only shortfalls backed by current personal stock and a live ration."""
    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in {"character", "person"} or actor.status != "active":
        return ()
    needs = _actor_needs(actor)
    rates = need_rates_per_day(_actor_need_pressure(actor))
    deliveries = _upcoming_personal_rations(state, actor_id)
    forecasts = []
    for need_name in ("water", "food"):
        need = getattr(needs, need_name)
        rate = rates[need_name]
        if need is None or rate <= 0:
            continue
        choices = [
            (resource_id, delivery)
            for resource_id, delivery in deliveries.items()
            if resource_matches_need(state.metadata, resource_id, need_name)
        ]
        if not choices:
            continue
        resource_id, (due_tick, grant, period_ticks) = min(choices, key=lambda row: (row[1][0], row[0]))
        duration = due_tick - state.current_tick
        if duration <= 0:
            continue
        required_units = _projected_background_care_units(
            need, rate_per_day=rate, duration_ticks=duration,
            day_seconds=state.calendar.day_seconds,
        )
        if required_units <= 0:
            continue
        available = _usable_inventory_quantity(state, actor_id, resource_id)
        if available >= required_units:
            continue
        forecasts.append(NpcNeedSupplyForecast(
            need=need_name,
            resource_id=resource_id,
            available=available,
            required=Decimal(required_units),
            replenishment_tick=due_tick,
            replenishment_quantity=grant,
            period_ticks=period_ticks,
        ))
    forecasts.sort(key=lambda row: (
        row.available / row.required if row.required else Decimal("1"),
        row.replenishment_tick,
        row.need,
    ))
    return tuple(forecasts)


def _actor_needs(actor) -> NeedsComponent:
    raw = actor.components.get("needs")
    return NeedsComponent.model_validate(raw) if raw is not None else NeedsComponent()


def _actor_need_pressure(actor) -> NeedPressureComponent | None:
    raw = actor.components.get("need_pressure")
    return NeedPressureComponent.model_validate(raw) if raw is not None else None


def _projected_background_care_units(
    need,
    *,
    rate_per_day: int,
    duration_ticks: int,
    day_seconds: int,
) -> int:
    """Count routine ten-point food/water restorations before an allotment tick.

    The calculation follows the same care threshold and integer decay
    remainder used by ``advance_background_routine``. An equal-tick harvest is
    processed before the resolution-phase care event and is excluded here.
    """
    if rate_per_day <= 0 or duration_ticks <= 0 or day_seconds <= 0:
        return 0
    threshold = min(25, max(0, need.critical_below - 10))
    value = need.value
    remainder = need.decay_remainder
    units = 0
    if value <= threshold:
        units = (threshold - value) // 10 + 1
        value += units * 10
        remainder = 0
    first_numerator = (value - threshold) * day_seconds - remainder
    first_offset = max(1, (first_numerator + rate_per_day - 1) // rate_per_day)
    if first_offset >= duration_ticks:
        return units
    units += 1
    # After the first threshold crossing the routine restores exactly ten
    # points and resets the remainder. Every later interval is therefore the
    # same ceil(10 * day / rate), which can be counted without a per-meal loop.
    repeat_offset = max(1, (10 * day_seconds + rate_per_day - 1) // rate_per_day)
    remaining = duration_ticks - first_offset
    if remaining > 1:
        units += (remaining - 1) // repeat_offset
    return units


def _upcoming_personal_rations(
    state: WorldState, actor_id: UUID,
) -> dict[str, tuple[int, Decimal, int]]:
    schedules = [
        row for row in state.scheduled_events
        if row.handler_id == "environmental.harvest" and row.status == "queued"
        and row.due_tick >= state.current_tick and row.repeat_ticks is not None
        and row.completed_runs < row.max_runs
        and all(
            (dependency := next((item for item in state.scheduled_events if item.id == dependency_id), None))
            is not None and dependency.status == "completed"
            for dependency_id in row.dependencies
        )
    ]
    if not schedules:
        return {}
    schedule = min(schedules, key=lambda row: (row.due_tick, str(row.id)))
    result: dict[str, tuple[int, Decimal, int]] = {}
    for region in sorted(state.entities.values(), key=lambda entity: str(entity.id)):
        raw_place = region.components.get("place")
        if not isinstance(raw_place, dict):
            continue
        try:
            place = PlaceComponent.model_validate(raw_place)
        except (TypeError, ValueError):
            continue
        for policy in place.renewable_harvests:
            if (policy.period_ticks != schedule.repeat_ticks
                    or policy.last_issued_period != schedule.completed_runs
                    or policy.issued_total >= policy.maximum_total):
                continue
            recipient = next((row for row in policy.recipients if row.entity_id == actor_id), None)
            if recipient is None:
                continue
            account = state.resources.get(recipient.account_id)
            if (account is None or account.account_type != "holder" or account.owner_id != actor_id
                    or account.resource_id != policy.resource_id):
                continue
            remaining = policy.maximum_total - policy.issued_total
            allocation = Decimal("0")
            active_recipients = sorted(
                (row for row in policy.recipients
                 if (target := state.entities.get(row.entity_id)) is not None
                 and target.kind in {"character", "person"}
                 and target.status not in {"dead", "retired"}),
                key=lambda row: str(row.entity_id),
            )
            for row in active_recipients:
                quantity = min(row.per_period, remaining)
                remaining -= quantity
                if row.entity_id == actor_id:
                    allocation = quantity
                    break
            if allocation <= 0:
                continue
            previous = result.get(policy.resource_id)
            if previous is None or schedule.due_tick < previous[0]:
                result[policy.resource_id] = (schedule.due_tick, allocation, policy.period_ticks)
            elif schedule.due_tick == previous[0]:
                with localcontext() as context:
                    context.prec = 80
                    result[policy.resource_id] = (
                        schedule.due_tick, previous[1] + allocation,
                        min(previous[2], policy.period_ticks),
                    )
    return result


def _usable_inventory_quantity(state: WorldState, actor_id: UUID, resource_id: str) -> Decimal:
    actor = state.entities[actor_id]
    try:
        inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
    except (TypeError, ValueError):
        return Decimal("0")
    selected = next((
        (account_id, row) for account_id, row in state.resources.items()
        if row.account_type == "holder" and row.owner_id == actor_id and row.resource_id == resource_id
    ), None)
    if selected is None:
        return Decimal("0")
    account_id, account = selected
    lot_quantity = sum((
        lot.quantity for lot in inventory.lots
        if lot.account_id == account_id and lot.resource_id == resource_id
        and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)
    ), Decimal("0"))
    return min(account.balance, lot_quantity)


def _affordable_need_listing(state: WorldState, actor_id: UUID, resource_id: str):
    actor = state.entities[actor_id]
    place = state.entities.get(actor.location_id) if actor.location_id is not None else None
    if (state.metadata.get(NPC_SHARED_TRADE_POLICY) is not True
            or any(row.actor_id == actor_id and row.status == "in_transit" for row in state.travel_journeys)
            or place is None or place.kind not in {"place", "location"} or place.status != "active"
            or not entity_visible_to_actor(state, actor_id, place.id)):
        return None
    try:
        market = MarketComponent.model_validate(place.components.get("market"))
    except (TypeError, ValueError):
        return None
    cash = sum((
        account.balance for account in state.resources.values()
        if account.owner_id == actor_id and account.account_type == "holder"
        and account.resource_id == market.currency_resource_id
    ), Decimal("0"))
    contacts = set(_accessible_known_people(state, actor_id))
    for offer in sorted(market.offers, key=lambda row: str(row.listing_id)):
        seller = state.entities.get(offer.seller_id)
        stock = state.resources.get(offer.stock_account_id)
        if (not offer.active or offer.resource_id != resource_id or seller is None
                or seller.status != "active" or seller.id not in contacts or seller.location_id != place.id
                or not entity_visible_to_actor(state, seller.id, actor_id)
                or seller.id == actor_id
                or (state.metadata.get("npc_choice_context_v2") is not True
                    and (stock is None or stock.resource_id != resource_id
                         or stock.balance < offer.minimum_quantity))
                or offer.minimum_quantity * offer.unit_price_minor > cash):
            continue
        return offer, seller
    return None


def _resource_label(state: WorldState, resource_id: str) -> str:
    catalog = state.metadata.get("resource_catalog")
    if isinstance(catalog, dict):
        label = catalog.get(resource_id)
        if isinstance(label, str) and label.strip():
            return label.strip()
    return resource_id.rsplit(".", 1)[-1].replace("_", " ")


def _initiative_relevance(state: WorldState, actor_id: UUID, candidate: GoalRecord) -> int:
    """Tie-break optional ideas with concrete, owned experience.

    This only sorts ideas within the invitation window. No changes to
    entitlement, payment, completion, expiry or mandatory duties.
    """
    from .relationship_policy import relationship_observation_for_viewer

    condition = candidate.conditions[0]
    partner = candidate.counterpart_id
    score = 0
    if partner is not None:
        for relation in state.relations:
            if relation.from_id != actor_id or relation.to_id != partner:
                continue
            seen = relationship_observation_for_viewer(state, relation, actor_id)
            if seen and any(seen.perceived_dimensions.values()):
                # A strained connection may deserve attention too. Only the
                # actor chooses whether to approach, avoid or seek help.
                score += 1
                break
    for own in state.goals:
        if own.owner_id != actor_id or own.created_tick > state.current_tick:
            continue
        if own.status != "active" or (own.deadline is not None and own.deadline < state.current_tick):
            continue
        if any((condition.skill_id and condition.skill_id == c.skill_id)
               or (condition.evidence_id and condition.evidence_id == c.evidence_id)
               or (partner and partner == c.target_id) for c in own.conditions):
            score += 2
            break
    if condition.kind == "report_topic_inspection":
        score += 1
    return score


def npc_personal_initiative_goals(
    state: WorldState,
    actor_id: UUID,
    *,
    limit: int = NPC_PERSONAL_INITIATIVE_LIMIT,
) -> tuple[GoalRecord, ...]:
    """Return a small, deterministic set of current opportunities for a person.

    Older worlds pause suggestions while an owned goal is recent. Candidate
    IDs are stable for the evidence or cooldown period that grounds them, so a
    completed, failed, or previously persisted opportunity is never silently
    recreated. The caller must still ask the planner to choose or defer.
    """
    if type(limit) is not int or not 1 <= limit <= NPC_PERSONAL_INITIATIVE_MAX_LIMIT:
        raise ValueError("personal initiative limit must be between one and eight")
    actor = state.entities.get(actor_id)
    if (
        actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
        or actor_id == state.player_id
        or state.metadata.get(NPC_PERSONAL_INITIATIVE_POLICY) is not True
        or (state.metadata.get("npc_choice_context_v2") is not True and _has_current_goal(state, actor_id))
    ):
        return ()

    candidates: dict[UUID, GoalRecord] = {}

    def add(
        *,
        opportunity: str,
        identity: str,
        title: str,
        description: str,
        condition: GoalCondition,
        counterpart_id: UUID | None = None,
        deadline_days: int = 30,
        deadline_tick: int | None = None,
    ) -> None:
        deadline = deadline_tick if deadline_tick is not None else _future_deadline(state, deadline_days)
        if deadline is None:
            return
        goal_id = uuid5(actor_id, f"{NPC_PERSONAL_INITIATIVE_NAMESPACE}:{opportunity}:{identity}")
        if goal_id in candidates or any(goal.id == goal_id for goal in state.goals):
            return
        candidates[goal_id] = GoalRecord(
            id=goal_id,
            owner_id=actor_id,
            title=title,
            description=description,
            counterpart_id=counterpart_id,
            priority=42,
            deadline=deadline,
            auto_complete=True,
            conditions=[condition],
            created_tick=state.current_tick,
            updated_tick=state.current_tick,
        )

    accessible_people = _accessible_known_people(state, actor_id)
    shared_topics = _shared_topic_opportunities(state, actor_id, accessible_people)
    discussed_sources = _discussed_source_pairs(state, actor_id, accessible_people)
    inspected_sources = _inspected_source_events(state, actor_id)
    reported_pairs: set[tuple[UUID, UUID]] = set()

    # A prior inspection can become a concrete, cooperative report to someone
    # who already knows the source topic.
    for topic, counterpart_id, inspection in _report_opportunities(
        state, actor_id, accessible_people, shared_topics,
    ):
        reported_pairs.add((topic.source_event_id, counterpart_id))
        add(
            opportunity="report_inspection",
            identity=f"{topic.source_event_id}:{counterpart_id}",
            title="Report a completed inspection",
            description=(
                f"A completed inspection of known topic {topic.id} can be reported privately to "
                f"{_person_name(state, counterpart_id)}. Decide whether to share the recorded result."
            ),
            condition=GoalCondition(
                kind="report_topic_inspection", subject_id=actor_id,
                target_id=counterpart_id, evidence_id=topic.id,
            ),
            counterpart_id=counterpart_id,
        )

    # Shared observations support either an ordinary discussion or a fresh
    # check followed by a report. Do not offer a duplicate discussion when a
    # report on that same pair/topic is the more specific next step.
    for topic, counterpart_id in shared_topics:
        if ((topic.source_event_id, counterpart_id) in reported_pairs
                or (topic.source_event_id, counterpart_id) in discussed_sources):
            continue
        add(
            opportunity="discuss_topic",
            identity=f"{topic.source_event_id}:{counterpart_id}",
            title="Discuss a shared observation",
            description=(
                f"You and {_person_name(state, counterpart_id)} know observation {topic.id}. "
                "If it still matters to you, discuss what it means; ordinary conversation is optional."
            ),
            condition=GoalCondition(
                kind="discuss_known_topic", subject_id=actor_id,
                target_id=counterpart_id, evidence_id=topic.id,
            ),
            counterpart_id=counterpart_id,
        )

    # A known observation at the actor's current place gives a specific,
    # repeatable only after new evidence inspection opportunity.
    actor = state.entities[actor_id]
    for topic in _known_observations(state, actor_id):
        place = state.entities.get(topic.subject_id)
        if (
            place is None or place.kind not in {"place", "location"}
            or place.status != "active" or actor.location_id != place.id
            or not entity_visible_to_actor(state, actor_id, place.id)
            or topic.source_event_id in inspected_sources
        ):
            continue
        add(
            opportunity="inspect_topic",
            identity=f"{topic.source_event_id}:{place.id}",
            title="Check a known observation at this place",
            description=(
                f"Observation {topic.id} concerns your current place, {place.name or place.id}. "
                "You may inspect it for new evidence or choose another activity."
            ),
            condition=GoalCondition(
                kind="inspect_known_topic", subject_id=actor_id,
                target_id=place.id, evidence_id=topic.id,
            ),
            deadline_days=14,
        )

    _add_skill_opportunities(state, actor_id, add)
    _add_market_opportunities(state, actor_id, add)
    _add_workshop_opportunities(state, actor_id, add)
    _add_work_application_opportunities(state, actor_id, add)

    # Many actors may share one observation. Twenty possible recipients for
    # the same report should not evict every other kind of personal pursuit.
    # Only the invitation set is balanced; choosing, repeating or declining
    # an activity remains the actor's decision.
    alternatives = {}
    for goal in candidates.values():
        condition = goal.conditions[0]
        family = condition.capability_id or condition.kind
        alternatives.setdefault(family, []).append(goal)
    contextual = state.metadata.get("npc_choice_context_v2") is True
    relevance = {goal.id: _initiative_relevance(state, actor_id, goal) if contextual else 0
                 for goal in candidates.values()}
    for group in alternatives.values():
        group.sort(key=lambda goal: (-relevance[goal.id], sha256(f"{actor_id}:{goal.id}".encode("ascii")).digest()))
    period = state.current_tick // (NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    order = sorted(alternatives, key=lambda family: (
        -relevance[alternatives[family][0].id], sha256(f"{actor_id}:{period}:{family}".encode()).digest(),
    ))
    ordered = [
        alternatives[family][index]
        for index in range(max(map(len, alternatives.values()), default=0))
        for family in order if index < len(alternatives[family])
    ]
    return tuple(ordered[:limit])


def build_npc_personal_initiative_goals(
    state: WorldState,
    actor_id: UUID,
    *,
    limit: int = NPC_PERSONAL_INITIATIVE_LIMIT,
) -> tuple[GoalRecord, ...]:
    """Descriptive alias for integrations that prefer a builder name."""
    return npc_personal_initiative_goals(state, actor_id, limit=limit)


def npc_personal_initiative_goal(
    state: WorldState,
    actor_id: UUID,
    goal_id: UUID,
    *,
    limit: int = NPC_PERSONAL_INITIATIVE_LIMIT,
) -> GoalRecord | None:
    """Recompute and return one current candidate for commit-time validation."""
    return next((goal for goal in npc_personal_initiative_goals(state, actor_id, limit=limit)
                 if goal.id == goal_id), None)


def npc_work_application_goal(state: WorldState, actor_id: UUID) -> GoalRecord | None:
    """Return the one locally assigned, optional job application choice, if any.

    This narrow entry is also used at opted-in standing reviews for a person
    who already owns another goal. Selection remains one applicant per live
    posting. Existing applications are retained and the job rules check eligibility.
    """
    actor = state.entities.get(actor_id)
    if (
        actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
        or actor_id == state.player_id
        or state.metadata.get(NPC_PERSONAL_INITIATIVE_POLICY) is not True
        or _has_open_work_application_goal(state, actor_id)
    ):
        return None
    selected = _selected_work_application(state, actor_id)
    if selected is None:
        return None
    posting, terms, employer = selected
    return _build_work_application_goal(state, actor_id, posting, terms, employer)


def own_work_application_outcomes(
    state: WorldState, actor_id: UUID, *, limit: int = 16,
) -> tuple[dict[str, object], ...]:
    """Summarize only this actor's posting-bound notices and current evidence.

    A completed take-job condition is an explicit application receipt. A live
    notice with no action remains unanswered; present-day eligibility failures
    are reported as blockers, never as inferred refusal. Expiry is derived from
    the registered deadline and the current world tick.
    """
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("work application outcome limit must be between 1 and 64")
    notices = []
    for goal in state.goals:
        if goal.owner_id != actor_id or goal.created_tick > state.current_tick:
            continue
        posting_id = work_application_posting_id(goal)
        if posting_id is None:
            continue
        posting = next((row for row in state.work_postings if row.posting_id == posting_id), None)
        blockers: tuple[str, ...] = ()
        related_plans = [
            plan for plan in state.npc_plans
            if plan.actor_id == actor_id and goal.id in plan.goal_ids and plan.created_tick <= state.current_tick
        ]
        related_plans.sort(key=lambda row: (row.updated_tick, row.revision, str(row.plan_id)), reverse=True)
        latest_plan = related_plans[0] if related_plans else None
        appointment_rows = sorted(
            (row for row in state.work_assignments
             if row.actor_id == actor_id and row.posting_id == posting_id and row.started_tick <= state.current_tick),
            key=lambda row: (row.started_tick, str(row.assignment_id)),
        )
        appointment = appointment_rows[-1] if appointment_rows else None
        appointment_summary = None if appointment is None else {
            "assignment_id": str(appointment.assignment_id),
            "status": appointment.status,
            "appointment_tick": appointment.started_tick,
            "ended_tick": appointment.ended_tick,
            "title": appointment.title,
        }
        attendance_summary = None
        if appointment is not None:
            attendance = next((
                row for row in state.npc_attendance if row.assignment_id == appointment.assignment_id
            ), None)
            if attendance is not None:
                attendance_status = (
                    "scheduled" if state.current_tick < attendance.starts_at_tick else
                    "in_progress" if state.current_tick < attendance.ends_at_tick else
                    "awaiting_settlement"
                )
                attendance_summary = {
                    "status": attendance_status,
                    "starts_at_tick": attendance.starts_at_tick,
                    "ends_at_tick": attendance.ends_at_tick,
                    "worked_through_tick": attendance.worked_through_tick,
                }

        decision_state = "awaiting_choice"
        if goal.status == "abandoned" and goal.private_closure_kind == "work_application_declined":
            outcome = "declined"
            choice = "decline"
            decision_state = "explicit_decline"
        elif appointment is not None:
            outcome = "accepted"
            choice = "apply"
            decision_state = "appointed"
        elif goal.status == "succeeded":
            outcome = "accepted"
            choice = "apply"
            decision_state = "appointment_record_missing"
        elif goal.status == "abandoned":
            outcome = "abandoned"
            choice = "abandon_goal"
            decision_state = "withdrawn"
        elif goal.status == "paused":
            outcome = "no_record"
            choice = None
            decision_state = "deferred"
        elif goal.status == "failed":
            outcome = "failed"
            choice = None
            decision_state = "goal_failed"
        elif goal.deadline is not None and state.current_tick > goal.deadline:
            outcome = "expired"
            choice = None
            decision_state = "deadline_elapsed"
        elif posting is None:
            outcome = "blocked"
            choice = None
            decision_state = "posting_missing"
            blockers = ("posting_missing",)
        elif goal.id != _work_application_goal_id(
            actor_id, posting.posting_id, posting.revision,
            goal.created_tick // max(1, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds),
        ):
            outcome = "no_record"
            choice = None
            decision_state = "posting_revision_changed"
        else:
            blockers = _work_application_blockers(state, actor_id, posting_id)
            if latest_plan is not None and latest_plan.status == "blocked":
                outcome = "blocked"
                choice = None
                decision_state = "request_failed" if latest_plan.last_failure else "blocked_plan"
            elif blockers:
                outcome = "blocked"
                choice = None
                decision_state = "live_blocker"
            elif latest_plan is not None and latest_plan.status in {"ready", "running"}:
                outcome = "no_record"
                choice = None
                decision_state = "plan_in_progress"
            elif latest_plan is not None and latest_plan.status in {"cancelled", "abandoned"}:
                outcome = "abandoned"
                choice = None
                decision_state = "deferred_or_other_goal"
            elif any(
                plan.actor_id == actor_id and goal.id not in plan.goal_ids
                and plan.status in {"ready", "running", "blocked"}
                and plan.created_tick <= state.current_tick
                for plan in state.npc_plans
            ):
                outcome = "no_record"
                choice = None
                decision_state = "other_goal_selected"
            else:
                outcome = "no_record"
                choice = None
        notices.append((goal.created_tick, {
            "goal_id": str(goal.id),
            "posting_id": str(posting_id),
            "posting_title": posting.title if posting is not None else goal.title,
            "outcome": outcome,
            "decision_state": decision_state,
            "recorded_goal_status": goal.status,
            "recorded_choice": choice,
            "deadline_tick": goal.deadline,
            "evidence_refs": [str(reference) for reference in goal.evidence_refs],
            "current_blockers": list(blockers),
            **({"latest_plan_status": latest_plan.status} if latest_plan is not None else {}),
            **({"latest_plan_failure": latest_plan.last_failure}
               if latest_plan is not None and latest_plan.status == "blocked" and latest_plan.last_failure else {}),
            **({"appointment": appointment_summary} if appointment_summary is not None else {}),
            **({"attendance": attendance_summary} if attendance_summary is not None else {}),
            **({"decline_reason": goal.private_closure_note}
               if goal.private_closure_kind == "work_application_declined"
               and goal.private_closure_note is not None else {}),
        }))
    notices.sort(key=lambda row: (-row[0], row[1]["posting_id"]))
    return tuple(row for _created_tick, row in notices[:limit])


def work_application_posting_id(goal: GoalRecord) -> UUID | None:
    """Return the exact registered posting bound to this actor-owned application goal."""
    condition = next((row for row in goal.conditions if (
        row.kind == "npc_action_completed"
        and row.subject_id == goal.owner_id
        and row.capability_id == "world.action.take_job.v1"
        and row.argument_key == "posting_id"
    )), None)
    if condition is None or condition.argument_value is None:
        return None
    try:
        return UUID(condition.argument_value)
    except (TypeError, ValueError):
        return None


def _work_application_blockers(state: WorldState, actor_id: UUID, posting_id: UUID) -> tuple[str, ...]:
    posting = next((row for row in state.work_postings if row.posting_id == posting_id), None)
    if posting is None:
        return ("posting_missing",)
    blockers: list[str] = []
    if posting.status != "open":
        blockers.append("posting_closed")
    if posting.valid_from_tick > state.current_tick:
        blockers.append("posting_not_open_yet")
    if posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick:
        blockers.append("posting_expired")
    employer = state.entities.get(posting.employer_id)
    workplace = state.entities.get(posting.location_id)
    if employer is not None and entity_visible_to_actor(state, actor_id, employer.id) and (
        employer.status != "active"
        or employer.kind not in {"organization", "polity", "government", "faction", "company"}
    ):
        blockers.append("employer_unavailable")
    if workplace is not None and entity_visible_to_actor(state, actor_id, workplace.id) and (
        workplace.kind not in {"place", "location"} or workplace.status != "active"
    ):
        blockers.append("workplace_unavailable")
    filled = sum(
        row.posting_id == posting_id and row.ended_tick is None for row in state.work_assignments
    )
    if filled >= posting.slots:
        blockers.append("posting_full")

    terms = None
    try:
        terms = registered_work_shift_terms(state).get(posting_id)
    except (WorkShiftError, TypeError, ValueError):
        pass

    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in {"character", "person"} or actor.status != "active":
        blockers.append("actor_unavailable")
        return tuple(blockers)
    if actor.location_id != posting.location_id:
        blockers.append("actor_not_at_workplace")
    if any(row.actor_id == actor_id and row.status == "in_transit" for row in state.travel_journeys):
        blockers.append("actor_in_transit")
    if any(row.actor_id == actor_id and row.ended_tick is None for row in state.work_assignments):
        blockers.append("already_employed")
    if any(row.actor_id == actor_id and row.starts_at_tick <= state.current_tick < row.ends_at_tick
           for row in state.npc_attendance):
        blockers.append("scheduled_activity_conflict")
    if workplace is not None and not entity_visible_to_actor(state, actor_id, workplace.id):
        blockers.append("workplace_not_visible")

    try:
        wage_account_id = select_wage_holder_account(state, actor_id, terms.resource_id) if terms is not None else None
    except (TypeError, ValueError):
        wage_account_id = None
    if wage_account_id is None or state.resources.get(wage_account_id) is None:
        blockers.append("actor_wage_account_unavailable")
    try:
        routine = DailyRoutineComponent.model_validate(actor.components.get("daily_routine", {}))
        skills = SkillsComponent.model_validate(actor.components.get("skills", {}))
    except (TypeError, ValueError):
        blockers.append("actor_work_profile_unavailable")
    else:
        if terms is not None:
            compatible_window = any(
                window.activity == "work" and window.place_id == posting.location_id
                and window.duration_seconds >= terms.duration_seconds
                and window.start_second + window.duration_seconds <= state.calendar.day_seconds
                for window in routine.windows
            )
            if not compatible_window:
                blockers.append("schedule_conflict")
        if posting.required_skill is not None:
            skill = skills.skills.get(posting.required_skill.skill_id)
            if skill is None or skill.level < posting.required_skill.minimum_level:
                blockers.append("required_skill_missing")
    return tuple(blockers)


def work_application_opportunity_for_posting(
    state: WorldState,
    posting_id: UUID,
) -> tuple[UUID, GoalRecord] | None:
    """Select one currently qualified local applicant and build their posting-bound goal.

    Organization strategy uses this for a separately recorded notice. It shares
    eligibility, identity, and unresolved-application checks with personal
    opportunity discovery, so the notice can never add a second goal for the
    same person and posting period.
    """
    posting = next((row for row in state.work_postings if row.posting_id == posting_id), None)
    if posting is None:
        return None
    try:
        terms = registered_work_shift_terms(state).get(posting_id)
    except (WorkShiftError, TypeError, ValueError):
        return None
    if terms is None:
        return None
    applicants = _eligible_posting_applicants(state, posting, terms)
    for person, _skill_fit, _relative_wage_balance, _stable_rank in applicants:
        goal = _build_work_application_goal(
            state, person.id, posting, terms, state.entities[posting.employer_id],
        )
        if goal is not None:
            return person.id, goal
    return None


def _build_work_application_goal(
    state: WorldState,
    actor_id: UUID,
    posting: WorkPosting,
    terms: WorkShiftTerms,
    employer,
) -> GoalRecord | None:
    period = state.current_tick // max(1, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    deadline = _work_application_deadline(state, posting)
    identity = f"{posting.posting_id}:revision:{posting.revision}:period:{period}"
    goal_id = uuid5(actor_id, f"{NPC_PERSONAL_INITIATIVE_NAMESPACE}:apply_to_local_job:{identity}")
    if deadline is None or any(goal.id == goal_id for goal in state.goals):
        return None
    return GoalRecord(
        id=goal_id,
        owner_id=actor_id,
        title=f"Consider applying for {posting.title}",
        description=(
            f"At your current workplace, {employer.name or employer.id} has an open {posting.title} posting. "
            f"Its registered shift pays {terms.wage} {terms.resource_id} for {terms.duration_seconds} seconds, "
            "and your current routine includes a compatible work window here. You may choose to apply, or ignore "
            "this opening and pursue another goal. Applying does not reserve the slot; the rules check the live "
            "posting, your qualifications, presence, and capacity again. An appointment would make later shifts "
            "schedulable, but this application alone records no work or payment."
        ),
        priority=42,
        deadline=deadline,
        auto_complete=True,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id="world.action.take_job.v1",
            argument_key="posting_id", argument_value=str(posting.posting_id),
        )],
        created_tick=state.current_tick,
        updated_tick=state.current_tick,
    )


def _has_open_work_application_goal(
    state: WorldState, actor_id: UUID, posting_id: UUID | None = None,
) -> bool:
    cooldown_ticks = max(1, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    postings = {row.posting_id: row for row in state.work_postings}
    for goal in state.goals:
        if (
            goal.owner_id != actor_id or goal.status != "active"
            or goal.created_tick > state.current_tick
            or goal.deadline is not None and goal.deadline < state.current_tick
        ):
            continue
        goal_posting_id = work_application_posting_id(goal)
        if goal_posting_id is None or (posting_id is not None and goal_posting_id != posting_id):
            continue
        posting = postings.get(goal_posting_id)
        if (
            posting is None or posting.status != "open"
            or posting.valid_from_tick > state.current_tick
            or posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick
        ):
            continue
        period = goal.created_tick // cooldown_ticks
        expected_id = _work_application_goal_id(actor_id, goal_posting_id, posting.revision, period)
        if goal.id == expected_id:
            return True
    return False


def _work_application_goal_id(actor_id: UUID, posting_id: UUID, revision: int, period: int) -> UUID:
    identity = f"{posting_id}:revision:{revision}:period:{period}"
    return uuid5(actor_id, f"{NPC_PERSONAL_INITIATIVE_NAMESPACE}:apply_to_local_job:{identity}")


def _work_application_deadline(state: WorldState, posting: WorkPosting) -> int | None:
    if posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick:
        return None
    deadline = _future_deadline(state, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS)
    if deadline is None:
        return None
    if posting.valid_until_tick is not None:
        deadline = min(deadline, posting.valid_until_tick - 1)
    return deadline if deadline >= state.current_tick else None


def _has_current_goal(state: WorldState, actor_id: UUID) -> bool:
    cooldown = NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds
    recent_cutoff = state.current_tick - cooldown
    return any(
        goal.owner_id == actor_id and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= state.current_tick)
        and not (state.metadata.get(NPC_GOAL_MILESTONE_POLICY) is True and not goal.conditions)
        and not (goal.conditions and all(c.kind == "injury_resolved" for c in goal.conditions))
        and max(goal.created_tick, goal.updated_tick) >= recent_cutoff
        for goal in state.goals
    )


def _future_deadline(state: WorldState, days: int) -> int | None:
    if type(days) is not int or days < 1 or state.current_tick >= _MAX_TICK:
        return None
    return min(_MAX_TICK, state.current_tick + days * state.calendar.day_seconds)


def _visible_known_record(state: WorldState, actor_id: UUID, record: KnowledgeRecord) -> bool:
    if record.holder_id != actor_id or record.received_tick > state.current_tick:
        return False
    if record.valid_from_tick is not None and record.valid_from_tick > state.current_tick:
        return False
    visibility = record.visibility
    if visibility.policy == "author_only":
        return False
    if visibility.policy == "subject_ids" and actor_id not in visibility.subject_ids:
        return False
    return True


def _known_observations(state: WorldState, actor_id: UUID) -> tuple[KnowledgeRecord, ...]:
    rows = sorted(
        (record for record in state.knowledge
         if record.kind == "observation" and record.subject_id is not None
         and record.source_event_id is not None and _visible_known_record(state, actor_id, record)),
        key=lambda record: (record.received_tick, str(record.id)),
    )
    return tuple(rows[-_MAX_SOURCE_RECORDS:])


def _accessible_known_people(state: WorldState, actor_id: UUID) -> tuple[UUID, ...]:
    actor = state.entities.get(actor_id)
    if actor is None:
        return ()
    remote = remote_contacts(state, actor_id)
    in_transit = {row.actor_id for row in state.travel_journeys if row.status == "in_transit"}
    people = []
    for person in sorted(state.entities.values(), key=lambda entity: str(entity.id)):
        if (
            person.id == actor_id or person.kind not in {"character", "person"}
            or person.status != "active" or not person.name
        ):
            continue
        colocated = (
            actor.location_id is not None and person.location_id == actor.location_id
            and actor_id not in in_transit and person.id not in in_transit
            and entity_visible_to_actor(state, actor_id, person.id)
            and entity_visible_to_actor(state, person.id, actor_id)
        )
        if colocated or person.id in remote:
            people.append(person.id)
        if len(people) >= _MAX_KNOWN_PEOPLE:
            break
    return tuple(people)


def _shared_topic_opportunities(
    state: WorldState,
    actor_id: UUID,
    counterpart_ids: tuple[UUID, ...],
) -> tuple[tuple[KnowledgeRecord, UUID], ...]:
    topics = _known_observations(state, actor_id)
    shared_source_ids = {topic.source_event_id for topic in topics}
    by_source_and_person = {
        (record.source_event_id, record.holder_id): record
        for record in state.knowledge
        if record.kind == "observation" and record.source_event_id in shared_source_ids
        and record.holder_id in counterpart_ids and record.received_tick <= state.current_tick
        and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
        and record.visibility.policy != "author_only"
        and (record.visibility.policy != "subject_ids" or record.holder_id in record.visibility.subject_ids)
    }
    rows = [
        (topic, counterpart_id)
        for topic in topics
        for counterpart_id in counterpart_ids
        if (topic.source_event_id, counterpart_id) in by_source_and_person
    ]
    rows.sort(key=lambda pair: (str(pair[0].id), str(pair[1])))
    return tuple(rows[:_MAX_SOURCE_RECORDS])


def _report_opportunities(
    state: WorldState,
    actor_id: UUID,
    counterpart_ids: tuple[UUID, ...],
    shared_topics: tuple[tuple[KnowledgeRecord, UUID], ...],
) -> tuple[tuple[KnowledgeRecord, UUID, KnowledgeRecord], ...]:
    shared_by_source = {(topic.source_event_id, counterpart_id) for topic, counterpart_id in shared_topics}
    records_by_id = {record.id: record for record in state.knowledge}
    reported_sources: set[tuple[UUID, UUID]] = set()
    for memory in state.knowledge:
        if (
            memory.kind != "memory" or memory.owner_id != actor_id or memory.holder_id not in counterpart_ids
            or memory.subject_id != actor_id or len(memory.source_refs) != 2
            or memory.received_tick > state.current_tick or memory.visibility.policy != "subject_ids"
            or set(memory.visibility.subject_ids) != {actor_id, memory.holder_id}
        ):
            continue
        inspection = records_by_id.get(memory.source_refs[0])
        topic = records_by_id.get(memory.source_refs[1])
        if (
            inspection is not None and inspection.owner_id == actor_id
            and inspection.source_refs == [memory.source_refs[1]]
            and inspection.topic_inspection in {"discovered", "nothing_hidden_found"}
            and topic is not None and topic.kind == "observation"
            and topic.holder_id == actor_id and _visible_known_record(state, actor_id, topic)
            and topic.source_event_id is not None
        ):
            reported_sources.add((topic.source_event_id, memory.holder_id))
    reports = []
    inspections = sorted(
        (record for record in state.knowledge
         if record.owner_id == actor_id
         and record.topic_inspection in {"discovered", "nothing_hidden_found"}
         and len(record.source_refs) == 1 and record.received_tick <= state.current_tick
         and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
         and record.visibility.policy != "author_only"
         and (record.visibility.policy != "subject_ids" or actor_id in record.visibility.subject_ids)),
        key=lambda record: (record.received_tick, str(record.id)),
    )[-_MAX_SOURCE_RECORDS:]
    for inspection in inspections:
        topic = records_by_id.get(inspection.source_refs[0])
        if topic is None or topic.kind != "observation" or not _visible_known_record(state, actor_id, topic):
            continue
        for counterpart_id in counterpart_ids:
            if ((topic.source_event_id, counterpart_id) not in shared_by_source
                    or (topic.source_event_id, counterpart_id) in reported_sources):
                continue
            reports.append((topic, counterpart_id, inspection))
    return tuple(reports[:_MAX_SOURCE_RECORDS])


def _discussed_source_pairs(
    state: WorldState,
    actor_id: UUID,
    counterpart_ids: tuple[UUID, ...],
) -> set[tuple[UUID, UUID]]:
    known_sources = {
        record.id: record.source_event_id for record in _known_observations(state, actor_id)
        if record.source_event_id is not None
    }
    result: set[tuple[UUID, UUID]] = set()
    counterpart_set = set(counterpart_ids)
    for record in state.knowledge:
        if (
            record.kind != "memory" or record.owner_id is None or record.holder_id is None
            or record.owner_id == record.holder_id or record.received_tick > state.current_tick
            or record.visibility.policy != "subject_ids"
        ):
            continue
        if set(record.visibility.subject_ids) != {record.owner_id, record.holder_id}:
            continue
        if record.owner_id == actor_id and record.holder_id in counterpart_set:
            counterpart = record.holder_id
        elif record.holder_id == actor_id and record.owner_id in counterpart_set:
            counterpart = record.owner_id
        else:
            continue
        result.update(
            (known_sources[source_id], counterpart)
            for source_id in record.source_refs if source_id in known_sources
        )
    return result


def _inspected_source_events(state: WorldState, actor_id: UUID) -> set[UUID]:
    source_events = {
        record.id: record.source_event_id for record in _known_observations(state, actor_id)
        if record.source_event_id is not None
    }
    return {
        source_events[inspection.source_refs[0]]
        for inspection in state.knowledge
        if inspection.owner_id == actor_id and len(inspection.source_refs) == 1
        and inspection.topic_inspection in {"discovered", "nothing_hidden_found"}
        and inspection.received_tick <= state.current_tick
        and (inspection.valid_from_tick is None or inspection.valid_from_tick <= state.current_tick)
        and inspection.visibility.policy != "author_only"
        and (inspection.visibility.policy != "subject_ids" or actor_id in inspection.visibility.subject_ids)
        and inspection.source_refs[0] in source_events
    }


def _add_skill_opportunities(state: WorldState, actor_id: UUID, add: _CandidateBuilder) -> None:
    actor = state.entities[actor_id]
    try:
        skills = SkillsComponent.model_validate(actor.components.get("skills"))
    except (TypeError, ValueError):
        return
    cooldown = NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds
    if cooldown <= 0:
        return
    period = state.current_tick // cooldown
    options = sorted(skills.skills.items())[:_MAX_SKILLS]
    tools = {s.required_training_tool for _, s in options if s.required_training_tool is not None}
    deadlines = training_tool_deadlines(state, actor, tools)
    for skill_id, skill in options:
        tool = skill.required_training_tool
        if tool is not None and deadlines.get(tool, state.current_tick) < state.current_tick + 300:
            continue
        if (
            skill.last_practiced_tick is not None
            and (skill.last_practiced_tick > state.current_tick
                 or state.current_tick - skill.last_practiced_tick < cooldown)
        ):
            continue
        add(
            opportunity="practice_skill",
            identity=f"{skill_id}:period:{period}",
            title=f"Practice {skill_id}",
            description=(
                f"Your registered skill {skill_id} is available for another practice session. "
                "A completed five minute session advances this optional goal; choose another opportunity or defer if it does not fit."
            ),
            condition=GoalCondition(
                kind="skill_practice_minimum", subject_id=actor_id, skill_id=skill_id,
                quantity=skill.trained_ticks + 300,
            ),
        )


def _add_workshop_opportunities(state: WorldState, actor_id: UUID, add: _CandidateBuilder) -> None:
    """Offer an actual registered project at the person's or their current place's workshop."""
    if state.metadata.get(NPC_SHARED_PRODUCTION_POLICY) is not True:
        return
    actor = state.entities[actor_id]
    skills = SkillsComponent.model_validate(actor.components.get("skills", {}))
    period = state.current_tick // (NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    for producer_id in (actor.id, actor.location_id):
        producer = state.entities.get(producer_id)
        if producer is None or producer.status != "active" or "production" not in producer.components:
            continue
        if producer.id != actor.id and not entity_visible_to_actor(state, actor.id, producer.id):
            continue
        production = ProductionComponent.model_validate(producer.components["production"])
        for recipe in production.recipes:
            if recipe.required_skill:
                skill = skills.skills.get(recipe.required_skill)
                if (skill.level if skill else Decimal(0)) < recipe.required_skill_level:
                    continue
            output = ", ".join(flow.resource_id for flow in recipe.outputs)
            add(
                opportunity="workshop_project",
                identity=f"{producer.id}:{recipe.recipe_id}:{period}",
                title=f"Make {output} at {producer.name}",
                description=(
                    f"The registered method {recipe.recipe_id} at {producer.name} can make {output}. "
                    "Decide whether making it serves a personal interest or an existing undertaking. "
                    "Work consumes real inputs and must be completed before it counts."
                ),
                condition=GoalCondition(
                    kind="npc_action_completed", subject_id=actor.id, target_id=producer.id,
                    capability_id="world.action.produce.v1", argument_key="recipe_id",
                    argument_value=recipe.recipe_id,
                ),
            )


def _add_market_opportunities(state: WorldState, actor_id: UUID, add: _CandidateBuilder) -> None:
    actor = state.entities[actor_id]
    place = state.entities.get(actor.location_id) if actor.location_id is not None else None
    in_transit = any(row.actor_id == actor_id and row.status == "in_transit" for row in state.travel_journeys)
    if (
        state.metadata.get(NPC_SHARED_TRADE_POLICY) is not True
        or in_transit
        or place is None or place.kind not in {"place", "location"} or place.status != "active"
        or not entity_visible_to_actor(state, actor_id, place.id)
    ):
        return
    try:
        market = MarketComponent.model_validate(place.components.get("market"))
    except (TypeError, ValueError):
        return
    currency_accounts = [
        account.balance for account in state.resources.values()
        if account.owner_id == actor_id and account.account_type == "holder"
        and account.resource_id == market.currency_resource_id
    ]
    cash = sum(currency_accounts)
    sellers = set(_accessible_known_people(state, actor_id))
    period = state.current_tick // (NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    for offer in sorted(market.offers, key=lambda row: str(row.listing_id))[:_MAX_MARKET_OFFERS]:
        seller = state.entities.get(offer.seller_id)
        stock = state.resources.get(offer.stock_account_id)
        if (
            not offer.active or seller is None or seller.status != "active"
            or seller.id not in sellers or seller.location_id != place.id
            or not entity_visible_to_actor(state, seller.id, actor_id)
            or seller.id == actor_id
            or (state.metadata.get("npc_choice_context_v2") is not True
                and (stock is None or stock.resource_id != offer.resource_id
                     or stock.balance < offer.minimum_quantity))
            or offer.minimum_quantity * offer.unit_price_minor > cash
        ):
            continue
        add(
            opportunity="market_listing",
            identity=f"{place.id}:{offer.listing_id}:period:{period}",
            title=f"Consider a trade at {place.name or place.id}",
            description=(
                f"A live listing by {_person_name(state, seller.id)} is available at your current market. "
                "Decide whether a purchase fits your needs; no purchase is required."
            ),
            condition=GoalCondition(
                kind="npc_action_completed", subject_id=actor_id,
                capability_id="world.action.trade.v1",
                argument_key="listing_id", argument_value=str(offer.listing_id),
            ),
            deadline_days=7,
        )


def _add_work_application_opportunities(state: WorldState, actor_id: UUID, add: _CandidateBuilder) -> None:
    """Offer at most one real, locally applicable paid opening to one person per posting."""
    selected = _selected_work_application(state, actor_id)
    if selected is None:
        return
    posting, terms, employer = selected
    period = state.current_tick // max(1, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    deadline = _work_application_deadline(state, posting)
    if deadline is None:
        return
    add(
        opportunity="apply_to_local_job",
        identity=f"{posting.posting_id}:revision:{posting.revision}:period:{period}",
        title=f"Consider applying for {posting.title}",
        description=(
            f"At your current workplace, {employer.name or employer.id} has an open {posting.title} posting. "
            f"Its registered shift pays {terms.wage} {terms.resource_id} for {terms.duration_seconds} seconds, "
            "and your current routine includes a compatible work window here. You may choose to apply, or ignore "
            "this opening and pursue another goal. Applying does not reserve the slot; the rules check the live "
            "posting, your qualifications, presence, and capacity again. An appointment would make later shifts "
            "schedulable, but this application alone records no work or payment."
        ),
        condition=GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id="world.action.take_job.v1",
            argument_key="posting_id", argument_value=str(posting.posting_id),
        ),
        deadline_tick=deadline,
    )


def _selected_work_application(
    state: WorldState, actor_id: UUID,
) -> tuple[WorkPosting, WorkShiftTerms, object] | None:
    actor = state.entities.get(actor_id)
    if actor is None or actor.location_id is None:
        return None
    try:
        terms_by_posting = registered_work_shift_terms(state)
    except (WorkShiftError, TypeError, ValueError):
        return None

    # Allocate no more than one private application invitation per opening at
    # this place. Shared eligibility is recomputed from the live posting,
    # current workforce, wage account, qualifications, and routine windows.
    choices: list[tuple[WorkPosting, object, object, list[tuple[object, Decimal, Decimal, bytes]]]] = []
    for posting in sorted(state.work_postings, key=lambda row: str(row.posting_id)):
        if posting.location_id != actor.location_id:
            continue
        options = _eligible_posting_applicants(state, posting, terms_by_posting.get(posting.posting_id))
        if options:
            terms = terms_by_posting[posting.posting_id]
            choices.append((posting, terms, state.entities[posting.employer_id], options))

    choices.sort(key=lambda item: (
        len(item[3]),
        item[0].valid_until_tick is None,
        item[0].valid_until_tick if item[0].valid_until_tick is not None else _MAX_TICK,
        str(item[0].posting_id),
    ))
    assigned_applicants: set[UUID] = set()
    selected: tuple[WorkPosting, object, object] | None = None
    for posting, terms, employer, applicants in choices:
        candidate = next(
            (row for row in applicants if row[0].id not in assigned_applicants),
            None,
        )
        if candidate is None:
            continue
        assigned_applicants.add(candidate[0].id)
        if candidate[0].id == actor_id:
            selected = posting, terms, employer
    if selected is None:
        return None
    return selected


def _eligible_posting_applicants(
    state: WorldState,
    posting: WorkPosting,
    terms: WorkShiftTerms | None,
) -> list[tuple[object, Decimal, Decimal, bytes]]:
    """Return eligible co-located NPCs, ordered by fit, need for the wage, and a stable tie break."""
    if (
        terms is None
        or posting.status != "open"
        or posting.valid_from_tick > state.current_tick
        or posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick
    ):
        return []
    employer = state.entities.get(posting.employer_id)
    workplace = state.entities.get(posting.location_id)
    if (
        employer is None
        or employer.status != "active"
        or employer.kind not in {"organization", "polity", "government", "faction", "company"}
        or workplace is None
        or workplace.kind not in {"place", "location"}
        or workplace.status != "active"
    ):
        return []
    filled = sum(row.posting_id == posting.posting_id and row.ended_tick is None for row in state.work_assignments)
    if filled >= posting.slots:
        return []
    try:
        inventory = InventoryComponent.model_validate(employer.components.get("inventory", {}))
        treasury = TreasuryComponent.model_validate(employer.components.get("treasury", {}))
    except (TypeError, ValueError):
        return []
    employer_account_id = treasury.accounts.get(terms.resource_id)
    employer_account = state.resources.get(employer_account_id) if employer_account_id is not None else None
    if (
        employer_account is None
        or employer_account.owner_id != employer.id
        or employer_account.account_type != "holder"
        or employer_account.resource_id != terms.resource_id
        or employer_account.balance < terms.wage
    ):
        return []
    inventory_floor = sum(
        (lot.quantity for lot in inventory.lots if lot.account_id == employer_account_id),
        Decimal("0"),
    )
    if employer_account.balance - terms.wage < inventory_floor:
        return []

    active_assignments = [row for row in state.work_assignments if row.ended_tick is None]
    in_transit = {row.actor_id for row in state.travel_journeys if row.status == "in_transit"}
    applicants = []
    for person in sorted(state.entities.values(), key=lambda row: str(row.id)):
        if (
            person.kind not in {"character", "person"}
            or person.status != "active"
            or person.id == state.player_id
            or person.location_id != posting.location_id
            or person.id in in_transit
            or any(row.actor_id == person.id for row in active_assignments)
            or any(row.actor_id == person.id for row in state.npc_attendance)
            or _has_open_work_application_goal(state, person.id, posting.posting_id)
            or not entity_visible_to_actor(state, person.id, workplace.id)
            or employer.components.get("hidden") is True
            and not entity_visible_to_actor(state, person.id, employer.id)
        ):
            continue
        worker_account_id = select_wage_holder_account(state, person.id, terms.resource_id)
        worker_account = state.resources.get(worker_account_id) if worker_account_id is not None else None
        if worker_account is None:
            continue
        try:
            routine = DailyRoutineComponent.model_validate(person.components.get("daily_routine"))
            skills = SkillsComponent.model_validate(person.components.get("skills", {}))
        except (TypeError, ValueError):
            continue
        if not any(
            window.activity == "work"
            and window.place_id == posting.location_id
            and window.duration_seconds >= terms.duration_seconds
            and window.start_second + window.duration_seconds <= state.calendar.day_seconds
            for window in routine.windows
        ):
            continue
        if posting.required_skill is not None:
            skill = skills.skills.get(posting.required_skill.skill_id)
            if skill is None or skill.level < posting.required_skill.minimum_level:
                continue
            skill_fit = skill.level - posting.required_skill.minimum_level
        else:
            skill_fit = Decimal("0")
        try:
            appoint_to_posting(
                posting,
                active_assignments,
                actor=OccupationActorContext(
                    actor_id=person.id,
                    active=True,
                    co_located=True,
                    skills=skills,
                ),
                expected_posting_revision=posting.revision,
                effective_tick=state.current_tick,
                source=OccupationSource(
                    kind="event",
                    reference_id=str(uuid5(person.id, f"job-eligibility:{posting.posting_id}:{posting.revision}")),
                ),
            )
        except (OccupationError, TypeError, ValueError):
            continue
        relative_wage_balance = worker_account.balance / terms.wage
        stable_rank = sha256(f"{posting.posting_id}:{person.id}".encode("ascii")).digest()
        applicants.append((person, skill_fit, relative_wage_balance, stable_rank))

    applicants.sort(key=lambda row: (-row[1], row[2], row[3]))
    return applicants


def _person_name(state: WorldState, person_id: UUID) -> str:
    person = state.entities.get(person_id)
    return person.name if person is not None and person.name else str(person_id)
