"""Bounded, evidence-grounded self-directed NPC opportunities.

The planner uses these short-lived goals when an active person has no
recent personal pursuit. Every candidate names a real person, observation, skill,
live local market listing, or applicable paid work posting. The model chooses
a candidate or defers; this module never schedules or performs the action.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from .components import (
    DailyRoutineComponent,
    GoalCondition,
    GoalRecord,
    InventoryComponent,
    KnowledgeRecord,
    MarketComponent,
    ProductionComponent,
    SkillsComponent,
    TreasuryComponent,
)
from .investigation import entity_visible_to_actor
from .npc_plans import NPC_SHARED_PRODUCTION_POLICY, NPC_SHARED_TRADE_POLICY
from .occupations import (
    OccupationActorContext,
    OccupationError,
    OccupationSource,
    WorkPosting,
    appoint_to_posting,
)
from .remote_contact import remote_contacts
from .work_shift import (
    WorkShiftError,
    WorkShiftTerms,
    registered_work_shift_terms,
    select_wage_holder_account,
)

if TYPE_CHECKING:
    from .models import WorldState


NPC_PERSONAL_INITIATIVE_POLICY = "npc_goal_choice_ignition_v1"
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


def npc_personal_initiative_goals(
    state: WorldState,
    actor_id: UUID,
    *,
    limit: int = NPC_PERSONAL_INITIATIVE_LIMIT,
) -> tuple[GoalRecord, ...]:
    """Return a small, deterministic set of current opportunities for a person.

    No candidate is generated while the actor has a recent live owned goal. Candidate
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
        or _has_current_goal(state, actor_id)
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
    ) -> None:
        deadline = _future_deadline(state, deadline_days)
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
    for group in alternatives.values():
        group.sort(key=lambda goal: sha256(f"{actor_id}:{goal.id}".encode("ascii")).digest())
    period = state.current_tick // (NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    order = sorted(alternatives, key=lambda family: sha256(f"{actor_id}:{period}:{family}".encode()).digest())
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
    period = state.current_tick // max(1, NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds)
    eligible_days = NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS
    if posting.valid_until_tick is not None:
        eligible_days = min(
            eligible_days,
            max(1, (posting.valid_until_tick - state.current_tick) // max(1, state.calendar.day_seconds)),
        )
    deadline = _future_deadline(state, eligible_days)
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


def _has_open_work_application_goal(state: WorldState, actor_id: UUID) -> bool:
    return any(
        goal.owner_id == actor_id and goal.status == "active"
        and any(condition.capability_id == "world.action.take_job.v1" for condition in goal.conditions)
        for goal in state.goals
    )


def _has_current_goal(state: WorldState, actor_id: UUID) -> bool:
    cooldown = NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds
    recent_cutoff = state.current_tick - cooldown
    return any(
        goal.owner_id == actor_id and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= state.current_tick)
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
    for skill_id, skill in sorted(skills.skills.items())[:_MAX_SKILLS]:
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
            or stock is None or stock.resource_id != offer.resource_id
            or stock.balance < offer.minimum_quantity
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
    eligible_days = NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS
    if posting.valid_until_tick is not None:
        eligible_days = min(
            eligible_days,
            max(1, (posting.valid_until_tick - state.current_tick) // max(1, state.calendar.day_seconds)),
        )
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
        deadline_days=eligible_days,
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
            or _has_open_work_application_goal(state, person.id)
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
