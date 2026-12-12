"""Versioned personal-pressure declarations for modern world packs."""

from __future__ import annotations

from hashlib import sha256
from uuid import UUID, uuid5

from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    PlaceComponent,
    RoutineMobilityCadence,
    RoutineMobilityComponent,
    NeedPressureComponent,
    NeedsComponent,
    PopulationComponent,
    SkillsComponent,
)
from world_engine.domain.models import WorldEntity, WorldState

NPC_CROSS_PACK_AUTONOMY_POLICY = "npc_cross_pack_autonomy_v1"
STRATEGY_FEEDBACK_GENERIC_PACK_VERSION = "2.19.0"
STRATEGY_FEEDBACK_GENSOKYO_PACK_VERSION = "1.11.0"

_PERSONAL_PRESSURE_VERSION = (2, 16, 0)
_HOUR_RATIO_STARTS = (8, 9, 10, 12, 13, 14, 0)
_PROFILE_RATES = (
    ({"food": 18, "water": 30, "rest": 24}, 36),
    ({"food": 15, "water": 27, "rest": 21}, 39),
    ({"food": 20, "water": 34, "rest": 29}, 33),
    ({"food": 16, "water": 36, "rest": 24}, 42),
    ({"food": 22, "water": 26, "rest": 19}, 30),
    ({"food": 13, "water": 31, "rest": 28}, 45),
)
_ORGANIZATION_SKILL_FLOOR = "60"
_ORGANIZATION_SKILL_PRACTICE_TICKS = 3_600
_ORGANIZATION_SKILL_COOLDOWN_DAYS = 30


def install_versioned_organization_practices(
    state: WorldState,
    *,
    pack_version: str,
    pack_id: str | None = None,
) -> WorldState:
    """Declare distinct need and daily-work pressures for opted-in packs.

    The policy never creates a ``needs`` component or adds food/water fields.
    Existing content determines which needs are tracked; this version only
    varies the rates and the strain from a character's ordinary work window.
    Future population-seat promotions use the same authored finite profile set.
    """

    if not isinstance(state, WorldState):
        raise TypeError("versioned personal practices require a WorldState")
    content_pack_id = pack_id or state.metadata.get("pack_id")
    cross_pack_autonomy = state.metadata.get(NPC_CROSS_PACK_AUTONOMY_POLICY) is True
    is_gensokyo_19 = content_pack_id == "author.gensokyo-world" and pack_version == "1.9.0"
    is_gensokyo_110 = content_pack_id == "author.gensokyo-world" and pack_version == "1.10.0"
    is_gensokyo_111 = content_pack_id == "author.gensokyo-world" and pack_version == STRATEGY_FEEDBACK_GENSOKYO_PACK_VERSION
    is_modern_216 = (
        content_pack_id in {None, "modern_city"}
        and _parse_pack_version(pack_version) >= _PERSONAL_PRESSURE_VERSION
    )
    if not (is_gensokyo_19 or is_gensokyo_110 or is_modern_216 or cross_pack_autonomy):
        return state

    day_seconds = state.calendar.day_seconds
    hour = max(1, day_seconds // 24)
    activity_duration = max(1, min(6 * hour, day_seconds // 3))
    pressure_profiles = _pressure_profiles()
    entities = dict(state.entities)

    for entity_id, entity in state.entities.items():
        if entity.kind not in {"character", "person"}:
            continue
        if cross_pack_autonomy and entity_id == state.player_id:
            continue
        components = dict(entity.components)
        profile_index = _profile_index(entity_id, len(pressure_profiles))

        raw_needs = components.get("needs")
        if raw_needs is not None and components.get("need_pressure") is None:
            needs = NeedsComponent.model_validate(raw_needs)
            rates, recovery = _PROFILE_RATES[profile_index]
            available_rates = {key: value for key, value in rates.items() if getattr(needs, key) is not None}
            if available_rates:
                components["need_pressure"] = NeedPressureComponent(
                    rates_per_day=available_rates,
                    rest_recovery_per_day=recovery,
                ).model_dump(mode="json")

        raw_routine = components.get("daily_routine")
        routine = DailyRoutineComponent.model_validate(raw_routine) if raw_routine is not None else None
        windows = list(routine.windows) if routine is not None else []
        raw_windows = raw_routine.get("windows", []) if isinstance(raw_routine, dict) else []
        authored_strain = {
            str(raw.get("window_id"))
            for raw in raw_windows
            if isinstance(raw, dict) and "rest_strain_per_day" in raw
        }
        role = str(components.get("public_role", "")).casefold()
        strain = 12 + profile_index * 3
        for index, window in enumerate(windows):
            if (
                window.activity != "rest"
                and str(window.window_id) not in authored_strain
                and window.rest_strain_per_day == 0
            ):
                windows[index] = window.model_copy(update={"rest_strain_per_day": strain})

        if not any(window.activity != "rest" for window in windows):
            place = state.entities.get(entity.location_id) if entity.location_id is not None else None
            if place is not None and place.kind in {"place", "location"} and place.status == "active":
                night_profile = components.get("decision_availability") is not None
                candidate_starts = (
                    (18,) if night_profile else _HOUR_RATIO_STARTS
                )
                chosen_start = _first_free_start(
                    windows, candidate_starts, hour, activity_duration, day_seconds,
                )
                if chosen_start is not None:
                    activity = (
                        "study"
                        if any(token in role for token in ("student", "teacher", "research", "scholar", "学徒", "研究"))
                        else "work"
                    )
                    windows.append(DailyRoutineWindow(
                        window_id=uuid5(entity_id, "world-engine:daily-routine:need-pressure.v1"),
                        start_second=chosen_start,
                        duration_seconds=activity_duration,
                        activity=activity,
                        place_id=place.id,
                        rest_strain_per_day=strain,
                    ))
        if windows and (routine is None or tuple(windows) != tuple(routine.windows)):
            components["daily_routine"] = DailyRoutineComponent(windows=windows).model_dump(mode="json")

        if components != entity.components:
            entities[entity_id] = entity.model_copy(update={"components": components})

    for entity_id, entity in tuple(entities.items()):
        raw_population = entity.components.get("population")
        if raw_population is None:
            continue
        population = PopulationComponent.model_validate(raw_population)
        policy = population.seat_policy
        if policy is None or policy.need_pressure_profiles:
            continue
        updated_policy = policy.model_copy(update={"need_pressure_profiles": pressure_profiles})
        updated_population = population.model_copy(update={"seat_policy": updated_policy})
        entities[entity_id] = entity.model_copy(update={
            "components": {
                **entity.components,
                "population": updated_population.model_dump(mode="json"),
            },
        })

    if cross_pack_autonomy:
        entities = _install_cross_pack_lifestyles(state, entities)

    metadata = dict(state.metadata)
    metadata["personal_pressure_policy"] = "personal_pressure.v1"
    return WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": entities,
        "metadata": metadata,
    })


def install_versioned_organization_strategies(
    state: WorldState,
    *,
    pack_version: str,
    pack_id: str | None = None,
) -> WorldState:
    """Install content-appropriate, authority-bounded organization actions.

    Modern 2.17 profiles may change an existing registered posting, provision
    existing food or water stock for a live local need, or fill an already-
    authored role-matched vacant office. Version 3 adds optional, mission-mapped
    skill practice for a registered member shortfall. No vacancy, need, skill,
    or public service is invented.
    """

    if not isinstance(state, WorldState):
        raise TypeError("versioned organization strategies require a WorldState")
    content_pack_id = pack_id or state.metadata.get("pack_id")
    is_gensokyo_19 = content_pack_id == "author.gensokyo-world" and pack_version == "1.9.0"
    is_gensokyo_110 = content_pack_id == "author.gensokyo-world" and pack_version == "1.10.0"
    is_gensokyo_111 = content_pack_id == "author.gensokyo-world" and pack_version == STRATEGY_FEEDBACK_GENSOKYO_PACK_VERSION
    is_modern_217 = (
        content_pack_id in {None, "modern_city"}
        and _parse_pack_version(pack_version) >= (2, 17, 0)
    )
    society_pack_ids = {"modern_city", "low_magic_feudal", "long_life_cultivation"}
    is_society_218 = (
        content_pack_id in society_pack_ids
        and _parse_pack_version(pack_version) >= (2, 18, 0)
    )
    is_society_219 = content_pack_id in society_pack_ids and pack_version == STRATEGY_FEEDBACK_GENERIC_PACK_VERSION
    is_strategy_v3 = is_gensokyo_110 or is_society_218
    is_strategy_v4 = is_gensokyo_111 or is_society_219
    if not (is_gensokyo_19 or is_gensokyo_110 or is_gensokyo_111 or is_modern_217 or is_society_218):
        return state
    if state.current_tick != 0:
        raise ValueError("versioned organization strategies can only be installed at world genesis")

    if is_gensokyo_19 or is_gensokyo_110 or is_gensokyo_111:
        state = _install_gensokyo_member_strategy_coverage(state)

    from decimal import Decimal

    from world_engine.domain.components import GovernanceComponent, InventoryComponent, InventoryLot
    from world_engine.domain.organization_strategy import (
        OrganizationalStrategyGoal,
        StrategyCondition,
        StrategyOfficeAppointmentAction,
        StrategyWorkApplicationOfferAction,
        StrategyServiceProvisionAction,
        StrategySkillDevelopmentAction,
        StrategyTransferAction,
        StrategyWorkPostingStatusAction,
        _registered_public_service_site_id,
        _strategy_authorized_actor,
        validate_strategy_profile_state,
    )

    entities = dict(state.entities)
    strategies = dict(state.organizational_strategies)
    for organization_id, strategy in sorted(strategies.items(), key=lambda row: str(row[0])):
        if strategy.rules_version in {"organization_strategy.v2", "organization_strategy.v3", "organization_strategy.v4"}:
            continue
        organization = entities.get(organization_id)
        if organization is None:
            continue
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
        except Exception:
            continue
        if (
            strategy.charter_clause_id not in governance.charter_clause_ids
            or strategy.authority_tag not in governance.authority_tags
        ):
            continue
        authorized_actor_id = _strategy_authorized_actor(state, strategy, governance)
        if authorized_actor_id is None:
            continue
        reserve_goal = next(
            (goal for goal in strategy.goals if isinstance(goal.action, StrategyTransferAction)),
            None,
        )
        if reserve_goal is None:
            continue

        reserve_account_id = reserve_goal.action.from_account_id
        authorizer_office = next((
            row for row in governance.offices
            if row.holder_id == authorized_actor_id and strategy.authority_tag in row.authority
        ), None)
        active_member_ids = sorted((
            member_id for member_id in governance.members
            if (member := entities.get(member_id)) is not None
            and member.kind in {"character", "person"}
            and member.status == "active"
        ), key=str)
        action_goals = []
        posting = None
        if (is_modern_217 or is_society_218 or is_gensokyo_110 or is_gensokyo_111) and authorizer_office is not None:
            last_review_tick = strategy.first_review_tick + (strategy.max_reviews - 1) * strategy.review_interval_ticks
            posting = next((
                row for row in sorted(state.work_postings, key=lambda row: str(row.posting_id))
                if row.employer_id == organization_id
                and row.valid_from_tick <= last_review_tick
                and (row.valid_until_tick is None or row.valid_until_tick > strategy.first_review_tick)
            ), None)
        if posting is not None:
            action_goals.extend([
                OrganizationalStrategyGoal(
                    goal_id="institution.posting_open",
                    title="Keep the registered job opportunity available",
                    description=(
                        "Open this employer-owned posting while the registered reserve meets its minimum and "
                        "the organization has an active member to administer it."
                    ),
                    priority=100,
                    conditions=[
                        StrategyCondition(
                            condition_id="posting_is_closed",
                            kind="work_posting_status_is",
                            posting_id=posting.posting_id,
                            expected_status="closed",
                        ),
                        StrategyCondition(
                            condition_id="active_member_available",
                            kind="active_member_count_at_least",
                            threshold=1,
                        ),
                        StrategyCondition(
                            condition_id="reserve_meets_hiring_minimum",
                            kind="account_balance_at_least",
                            account_id=reserve_account_id,
                            threshold=Decimal("1"),
                        ),
                    ],
                    action=StrategyWorkPostingStatusAction(
                        posting_id=posting.posting_id,
                        status="open",
                        required_reserve_account_id=reserve_account_id,
                        minimum_reserve=Decimal("1"),
                    ),
                ),
                OrganizationalStrategyGoal(
                    goal_id="institution.posting_close",
                    title="Close the posting if its reserve falls below the hiring minimum",
                    description=(
                        "Close this employer-owned posting when its registered reserve falls below the minimum. "
                        "The recorded change removes it from the local application board."
                    ),
                    priority=95,
                    conditions=[
                        StrategyCondition(
                            condition_id="posting_is_open",
                            kind="work_posting_status_is",
                            posting_id=posting.posting_id,
                            expected_status="open",
                        ),
                        StrategyCondition(
                            condition_id="reserve_below_hiring_minimum",
                            kind="account_balance_below",
                            account_id=reserve_account_id,
                            threshold=Decimal("1"),
                        ),
                    ],
                    action=StrategyWorkPostingStatusAction(
                        posting_id=posting.posting_id,
                        status="closed",
                        required_reserve_account_id=reserve_account_id,
                        minimum_reserve=Decimal("0"),
                    ),
                ),
            ])

        if is_modern_217 and authorizer_office is not None:
            from .strategy_examples import _reserve_intent

            mission_intent = _reserve_intent(
                str(organization.components.get("public_role", "")),
                strategy.mission,
                "",
            ).intent_id
            focus_account = state.resources.get(reserve_account_id)
            need_name = _service_need_for_resource(state, focus_account.resource_id) if focus_account is not None else None
            region_id = _region_for_location(state, organization.location_id)
            service_site_id = (
                _registered_public_service_site_id(
                    state,
                    organization,
                    region_id,
                    need_name=need_name,
                    allow_semantic_registration=True,
                )
                if need_name is not None and region_id is not None else None
            )
            if (mission_intent == "service" and need_name is not None and region_id is not None
                    and service_site_id is not None):
                inventory = InventoryComponent.model_validate(organization.components.get("inventory", {}))
                tracked_stock = sum(
                    (lot.quantity for lot in inventory.lots
                     if lot.account_id == reserve_account_id
                     and lot.resource_id == focus_account.resource_id),
                    Decimal("0"),
                )
                untracked_stock = focus_account.balance - tracked_stock
                if untracked_stock > 0:
                    stock_lot = InventoryLot(
                        lot_id=uuid5(organization_id, f"mission-service-stock.v1:{reserve_account_id}"),
                        account_id=reserve_account_id,
                        resource_id=focus_account.resource_id,
                        quantity=untracked_stock,
                    )
                    inventory = inventory.model_copy(update={
                        "lots": [*inventory.lots, stock_lot],
                        "revision": inventory.revision + 1,
                    })
                    organization = organization.model_copy(update={
                        "components": {
                            **organization.components,
                            "inventory": inventory.model_dump(mode="json"),
                        },
                    })
                    entities[organization_id] = organization
                action_goals.append(OrganizationalStrategyGoal(
                    goal_id=f"institution.critical_local_{need_name}",
                    title=f"Provide existing {need_name} stock for a local critical need",
                    description=(
                        "Use the organization's already held matching stock only when a current local person's "
                        "matching need is below its registered critical threshold and both their account and "
                        "inventory show less than five units. The recipient is selected from live state at each review."
                    ),
                    priority=100,
                    conditions=[
                        StrategyCondition(
                            condition_id="local_need_and_stock_short",
                            kind="local_service_demand_exists",
                            region_id=region_id,
                            service_site_id=service_site_id,
                            resource_id=focus_account.resource_id,
                            need_name=need_name,
                            maximum_recipient_stock=Decimal("5"),
                        ),
                    ],
                    action=StrategyServiceProvisionAction(
                        from_account_id=reserve_account_id,
                        resource_id=focus_account.resource_id,
                        quantity=Decimal("5"),
                        source_reserve_floor=reserve_goal.action.source_reserve_floor,
                        region_id=region_id,
                        service_site_id=service_site_id,
                        need_name=need_name,
                        maximum_recipient_stock=Decimal("5"),
                    ),
                ))

        if (is_strategy_v3 or is_strategy_v4) and authorizer_office is not None and posting is not None:
            action_goals.append(OrganizationalStrategyGoal(
                goal_id="institution.offer_work_application",
                title="Tell one eligible local person about the open job",
                description=(
                    "Share one optional application goal only for this employer-owned, currently open posting. "
                    "A qualified person must be present locally, have compatible registered work time and skills, "
                    "and pass the current wage and appointment checks."
                ),
                priority=88,
                conditions=[StrategyCondition(
                    condition_id="posting_is_open_for_applications",
                    kind="work_posting_status_is",
                    posting_id=posting.posting_id,
                    expected_status="open",
                )],
                action=StrategyWorkApplicationOfferAction(posting_id=posting.posting_id),
            ))
            if is_strategy_v4:
                action_goals.append(OrganizationalStrategyGoal(
                    goal_id="institution.followup_work_application",
                    title="Recheck the open job after the last completed review action",
                    description=(
                        "After the organization records a prior action, reassess the live opening and current "
                        "local candidate pool. A prior notice did not reserve a slot; a new notice is sent only "
                        "if another currently eligible person can choose to apply."
                    ),
                    priority=89,
                    conditions=[
                        StrategyCondition(
                            condition_id="posting_is_open_after_prior_action",
                            kind="work_posting_status_is", posting_id=posting.posting_id,
                            expected_status="open",
                        ),
                        StrategyCondition(
                            condition_id="previous_review_completed_an_action",
                            kind="previous_review_action_feedback_is", expected_feedback="action_executed",
                        ),
                    ],
                    action=StrategyWorkApplicationOfferAction(posting_id=posting.posting_id),
                ))

        if (is_strategy_v3 or is_strategy_v4) and authorizer_office is not None:
            registered_skill_ids = {
                skill_id
                for member_id in active_member_ids
                if (member_skills := _member_skills(entities[member_id])) is not None
                for skill_id in member_skills.skills
            }
            skill_id = _mission_skill_development_skill(
                str(organization.components.get("public_role", "")), strategy.mission,
                registered_skill_ids,
            )
            if skill_id is not None:
                action_goals.append(OrganizationalStrategyGoal(
                    goal_id=f"institution.skill_development.{skill_id.rsplit('.', 1)[-1]}",
                    title=f"Offer one voluntary practice session for {skill_id}",
                    description=(
                        "Offer a member one optional practice session only when no active member meets the "
                        f"registered {skill_id} mission floor. The recipient chooses whether to add it to a plan."
                    ),
                    priority=85,
                    conditions=[StrategyCondition(
                        condition_id="active_members_can_receive_an_offer",
                        kind="active_member_count_at_least",
                        threshold=1,
                    )],
                    action=StrategySkillDevelopmentAction(
                        skill_id=skill_id,
                        mission_skill_floor=Decimal(_ORGANIZATION_SKILL_FLOOR),
                        practice_ticks=_ORGANIZATION_SKILL_PRACTICE_TICKS,
                        cooldown_ticks=state.calendar.day_seconds * _ORGANIZATION_SKILL_COOLDOWN_DAYS,
                        title=f"Consider one practice session for {skill_id}",
                        description=(
                            "The organization has a charter-registered development duty for this skill and "
                            "currently lacks a qualified active member. A session records practice progress only; "
                            "it does not appoint you or promise wages."
                        ),
                    ),
                ))

        if posting is None and active_member_ids:
            from .strategy_examples import _reserve_intent

            intent_id = _reserve_intent(
                str(organization.components.get("public_role", "")), strategy.mission, "",
            ).intent_id
            intent_office_terms = {
                "readiness": {"safety", "emergency", "rescue", "watch", "warden"},
                "records": {"record", "research", "archive", "scribe", "monitor"},
                "access": {"access", "rights", "legal", "tenant", "appeal"},
                "stewardship": {"steward", "trail", "forest", "ecology", "garden"},
                "maintenance": {"repair", "maintenance", "utility", "route", "equipment"},
                "supply": {"supply", "freight", "cargo", "market", "delivery"},
                "practice": {"training", "education", "practice", "culture", "scholar"},
                "service": {"care", "health", "clinic", "food", "aid", "service"},
                "community": set(),
            }[intent_id]
            offices_by_id = sorted(governance.offices, key=lambda row: row.office_id)
            vacancy = next((
                office for office in offices_by_id
                if office.holder_id is None
                and (authority_tag := next((tag for tag in office.authority if tag in governance.authority_tags), None))
                and any(term in f"{office.office_id} {office.title} {authority_tag}".casefold()
                        for term in intent_office_terms)
            ), None)
            if vacancy is not None:
                office_authority_tag = next(
                    tag for tag in vacancy.authority if tag in governance.authority_tags
                )
                office_text = f"{vacancy.office_id} {vacancy.title} {office_authority_tag}".casefold()
                candidate_id = next((
                    member_id for member_id in active_member_ids
                    if member_id != authorized_actor_id
                    and any(
                        word in office_text
                        for word in str(entities[member_id].components.get("public_role", "")).casefold().split()
                        if len(word) >= 4 and word not in {"staff", "member", "officer", "worker"}
                    )
                ), None)
                if candidate_id is not None:
                    action_goals.append(OrganizationalStrategyGoal(
                        goal_id=f"governance.fill_{vacancy.office_id.replace('.', '_')}",
                        title=f"Fill the authored vacant {vacancy.title} office",
                        description=(
                            "Fill only this already registered, authority-bearing vacancy, using a current active "
                            "member whose public role fits the office, while the organization retains its current reserve."
                        ),
                        priority=90,
                        conditions=[
                            StrategyCondition(
                                condition_id="authored_office_is_vacant",
                                kind="office_is_vacant",
                                office_id=vacancy.office_id,
                            ),
                            StrategyCondition(
                                condition_id="authorized_members_available",
                                kind="active_member_count_at_least",
                                threshold=2,
                            ),
                            StrategyCondition(
                                condition_id="mission_reserve_available",
                                kind="account_balance_at_least",
                                account_id=reserve_account_id,
                                threshold=(reserve_goal.action.quantity + reserve_goal.action.source_reserve_floor),
                            ),
                        ],
                        action=StrategyOfficeAppointmentAction(
                            office_id=vacancy.office_id,
                            member_id=candidate_id,
                            required_office_authority_tag=office_authority_tag,
                            required_reserve_account_id=reserve_account_id,
                            minimum_reserve=(reserve_goal.action.quantity + reserve_goal.action.source_reserve_floor),
                        ),
                    ))

        charter_clause_id = strategy.charter_clause_id
        authority_tag = strategy.authority_tag
        if action_goals and authorizer_office is not None:
            charter_clause_id = "charter.mission_bounded_operations"
            authority_tag = "authority.mission_bounded_operations"
            action_scope = []
            if posting is not None:
                action_scope.append(
                    "change status only on this employer's registered posting, opening it while its reserve meets "
                    "the minimum and closing it below that threshold"
                )
            if any(goal.action.kind == "provide_existing_supply" for goal in action_goals):
                service_goal = next(
                    goal for goal in action_goals
                    if isinstance(goal.action, StrategyServiceProvisionAction)
                )
                service_site = state.entities.get(
                    service_goal.action.service_site_id or organization.location_id
                )
                action_scope.append(
                    "provide only existing matching food or water stock at the registered open service window "
                    f"{service_site.name if service_site is not None else 'for this organization'} to a co-present "
                    "active person whose same need is below its critical threshold and whose account and inventory are both short"
                )
            if any(goal.action.kind == "appoint_office_holder" for goal in action_goals):
                action_scope.append(
                    "fill only an already registered, authority-bearing vacancy with a current member whose role fits it"
                )
            if any(goal.action.kind == "offer_skill_development" for goal in action_goals):
                action_scope.append(
                    "offer one optional practice goal to a current member only for an already registered mission skill "
                    "below its authored competency floor; the offer creates no appointment or work obligation and reserves no resources"
                )
            if any(goal.action.kind == "offer_work_application" for goal in action_goals):
                action_scope.append(
                    "deliver one optional application goal for this employer's currently open registered posting to a locally present, "
                    "qualified person; the person decides whether to apply and the notice does not reserve a slot, appoint a worker, or pay wages"
                )
            if is_gensokyo_19:
                charter_clause_text = (
                    "charter.mission_bounded_operations: 现有储备只按组织已核准的范围调配；只能填补已有且有权限的空缺，"
                    "不得据此宣称服务、招聘或交付已经发生。"
                )
            elif is_gensokyo_110:
                gensokyo_scopes = []
                if posting is not None:
                    gensokyo_scopes.append("只调整本组织现有登记职位的开放或关闭状态，并遵守其既有储备门槛")
                if any(goal.action.kind == "appoint_office_holder" for goal in action_goals):
                    gensokyo_scopes.append("只按现行权限填补已有空缺，不能据此宣称服务或交付已经发生")
                if any(goal.action.kind == "offer_skill_development" for goal in action_goals):
                    gensokyo_scopes.append(
                        "可向现任成员提供一次与章程职责相符、且技能低于登记能力线的自愿练习建议；"
                        "成员自行选择，建议不构成任职或劳动承诺，也不拨付资源"
                    )
                if any(goal.action.kind == "offer_work_application" for goal in action_goals):
                    gensokyo_scopes.append(
                        "可向一位经当前岗位条件核验、在现场且具备资格的人提供可选应聘目标；是否应聘由本人决定，通知不占用名额、不自动任职或发薪"
                    )
                charter_clause_text = (
                    "charter.mission_bounded_operations: 组织只能开展其章程和现行权限明确允许的操作；"
                    + "；".join(gensokyo_scopes)
                    + "。"
                )
            else:
                charter_clause_text = (
                    "charter.mission_bounded_operations: The current authorized reserve officer may "
                    + "; ".join(action_scope)
                    + ". No posting, appointment, or public service is implied without its recorded state change."
                )
            if len(governance.charter) + len(charter_clause_text) + 1 > 8_000:
                action_goals = []
                charter_clause_id = strategy.charter_clause_id
                authority_tag = strategy.authority_tag
            else:
                offices = list(governance.offices)
                authorizer_index = next(
                    index for index, row in enumerate(offices)
                    if row.office_id == authorizer_office.office_id
                )
                offices[authorizer_index] = offices[authorizer_index].model_copy(update={
                    "authority": list(dict.fromkeys([
                        *offices[authorizer_index].authority, authority_tag,
                    ])),
                    "revision": offices[authorizer_index].revision + 1,
                })
                revised_governance = governance.model_copy(update={
                    "charter": (governance.charter + " " + charter_clause_text).strip(),
                    "charter_clause_ids": list(dict.fromkeys([
                        *governance.charter_clause_ids, charter_clause_id,
                    ])),
                    "authority_tags": list(dict.fromkeys([
                        *governance.authority_tags, authority_tag,
                    ])),
                    "offices": offices,
                    "revision": governance.revision + 1,
                })
                entities[organization_id] = organization.model_copy(update={
                    "components": {
                        **organization.components,
                        "governance": revised_governance.model_dump(mode="json"),
                    },
                })

        gated_goals = tuple(
            goal.model_copy(update={
                "conditions": (*goal.conditions, StrategyCondition(
                    condition_id="current_nonreserve_action_need",
                    kind="strategy_action_need_exists",
                resource_id=goal.action.resource_id,
                )),
            }) if isinstance(goal.action, StrategyTransferAction) else goal
            for goal in strategy.goals
        )
        revised_strategy = strategy.model_copy(update={
            "rules_version": "organization_strategy.v4" if is_strategy_v4 else (
                "organization_strategy.v3" if is_strategy_v3 else "organization_strategy.v2"
            ),
            "charter_clause_id": charter_clause_id,
            "authority_tag": authority_tag,
            "goals": (*gated_goals, *action_goals),
        })
        strategies[organization_id] = revised_strategy

    metadata = dict(state.metadata)
    if any(strategy.rules_version == "organization_strategy.v4" for strategy in strategies.values()):
        metadata["organization_strategy_rules"] = "organization_strategy.v4"
    elif any(strategy.rules_version == "organization_strategy.v3" for strategy in strategies.values()):
        metadata["organization_strategy_rules"] = "organization_strategy.v3"
    elif any(strategy.rules_version == "organization_strategy.v2" for strategy in strategies.values()):
        metadata["organization_strategy_rules"] = "organization_strategy.v2"
    result = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": entities,
        "organizational_strategies": strategies,
        "metadata": metadata,
    })
    for strategy in result.organizational_strategies.values():
        if strategy.rules_version in {"organization_strategy.v2", "organization_strategy.v3", "organization_strategy.v4"}:
            validate_strategy_profile_state(result, strategy)
    return result


def _pressure_profiles() -> list[NeedPressureComponent]:
    return [
        NeedPressureComponent(rates_per_day=rates, rest_recovery_per_day=recovery)
        for rates, recovery in _PROFILE_RATES
    ]


def _install_gensokyo_member_strategy_coverage(state: WorldState) -> WorldState:
    """Give eligible Gensokyo institutions a local reserve strategy at genesis."""

    from world_engine.domain.components import GovernanceComponent
    from .strategy_examples import mission_reserve_strategy

    eligible_kinds = {"organization", "polity", "government", "faction", "company"}
    for index, organization in enumerate(sorted(state.entities.values(), key=lambda row: str(row.id))):
        if (
            organization.kind not in eligible_kinds
            or organization.status != "active"
            or organization.id in state.organizational_strategies
        ):
            continue
        raw_governance = organization.components.get("governance")
        if raw_governance is None:
            continue
        try:
            governance = GovernanceComponent.model_validate(raw_governance)
        except Exception:
            continue
        active_members = {
            member_id for member_id in governance.members
            if (member := state.entities.get(member_id)) is not None
            and member.kind in {"character", "person"}
            and member.status == "active"
        }
        authorized_officers = sorted(
            (
                office.holder_id for office in governance.offices
                if office.holder_id in active_members
                and any(tag in governance.authority_tags for tag in office.authority)
            ),
            key=str,
        )
        officer_id = authorized_officers[0] if authorized_officers else None
        if officer_id is None and governance.leader_id in active_members:
            officer_id = governance.leader_id
        if officer_id is None:
            continue
        funded_accounts = [
            (account_id, account)
            for account_id, account in state.resources.items()
            if account.owner_id == organization.id
            and account.account_type == "holder"
            and account.balance > 0
        ]
        if not funded_accounts:
            continue
        source_id, source = max(
            funded_accounts,
            key=lambda row: (
                row[1].resource_id == "gensokyo.care_supply",
                row[1].balance,
                str(row[0]),
            ),
        )
        mission = governance.charter or organization.components.get("public_role") or organization.name or "local affairs"
        role = organization.components.get("public_role", organization.kind)
        try:
            state = mission_reserve_strategy(
                state,
                organization.id,
                source_id,
                mission=str(mission),
                role=str(role),
                focus_account_id=source_id,
                officer_id=officer_id,
                first_review_days=2 + index % 21,
                allow_current_leader=True,
            )
        except (KeyError, TypeError, ValueError):
            continue
    return state


def _profile_index(entity_id, profile_count: int) -> int:
    digest = sha256(f"personal-pressure.v1:{entity_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % profile_count


def _service_need_for_resource(state: WorldState, resource_id: str) -> str | None:
    from world_engine.domain.needs import resource_matches_need

    matching_needs = [
        need_name for need_name in ("food", "water")
        if resource_matches_need(state.metadata, resource_id, need_name)
    ]
    return matching_needs[0] if len(matching_needs) == 1 else None


_MISSION_SKILL_CANDIDATES = {
    "readiness": ("skill.navigation", "skill.local_knowledge", "gensokyo.observation"),
    "records": ("skill.research", "skill.investigation", "skill.local_knowledge", "gensokyo.observation"),
    "access": ("skill.mediation", "skill.social", "gensokyo.observation"),
    "stewardship": ("skill.agriculture", "skill.local_knowledge", "gensokyo.observation"),
    "maintenance": ("skill.repair", "gensokyo.technology"),
    "supply": ("skill.local_knowledge", "skill.social", "gensokyo.technology"),
    "practice": ("skill.social", "skill.research", "gensokyo.magic", "gensokyo.declaration"),
    "service": ("skill.care", "skill.social", "gensokyo.observation"),
    "community": ("skill.social", "skill.local_knowledge", "gensokyo.observation"),
}


def _mission_skill_development_skill(
    role: str, mission: str, registered_skill_ids: set[str] | frozenset[str],
) -> str | None:
    """Map an authored institutional mission to a skills-register domain.

    The existing reserve-intent classifier supplies a bounded mission family;
    the candidate IDs are explicit content contracts used by the participating
    packs. At genesis the installer adds an action only if an active member
    actually has that exact registered skill.
    """
    from .strategy_examples import _reserve_intent

    text = f"{role} {mission}".casefold().replace("_", " ").replace("-", " ")
    # A compound charter can mention a secondary topic before its practical
    # duty (for example repair work plus shared research). Preserve the direct
    # operational skill named by the role/mission before using the broader
    # reserve-purpose classifier.
    if any(term in text for term in ("repair", "maintenance", "equipment", "tool", "维修", "修理", "工具", "器具", "设备", "矿务")):
        intent_id = "maintenance"
    else:
        intent_id = _reserve_intent(role, mission, "").intent_id
    candidates = _MISSION_SKILL_CANDIDATES.get(intent_id, ())
    return next((skill_id for skill_id in candidates if skill_id in registered_skill_ids), None)


def _member_skills(entity) -> SkillsComponent | None:
    raw = entity.components.get("skills")
    if raw is None:
        return None
    try:
        return SkillsComponent.model_validate(raw)
    except (TypeError, ValueError):
        return None


def _region_for_location(state: WorldState, location_id: UUID | None) -> UUID | None:
    current_id = location_id
    seen = set()
    while current_id is not None and current_id not in seen:
        seen.add(current_id)
        entity = state.entities.get(current_id)
        if entity is None:
            return None
        raw_place = entity.components.get("place")
        if raw_place is None:
            return None
        try:
            place = PlaceComponent.model_validate(raw_place)
        except Exception:
            return None
        if place.place_type == "region":
            return entity.id
        current_id = place.region_id or place.parent_id
    return None


def _first_free_start(
    windows: list[DailyRoutineWindow],
    candidate_hour_ratios: tuple[int, ...],
    hour: int,
    duration: int,
    day_seconds: int,
) -> int | None:
    for ratio in candidate_hour_ratios:
        start = min(ratio * hour, max(0, day_seconds - duration))
        end = start + duration
        if all(
            end <= window.start_second or start >= window.start_second + window.duration_seconds
            for window in windows
        ):
            return start
    return None


def _install_cross_pack_lifestyles(
    state: WorldState,
    entities: dict[UUID, WorldEntity],
) -> dict[UUID, WorldEntity]:
    """Seed distinct optional routines and a small set of legal routine commutes."""
    day_seconds = state.calendar.day_seconds
    hour = max(1, day_seconds // 24)
    shift_duration = max(1, min(hour, day_seconds))
    postings_by_place: dict[UUID, list[object]] = {}
    for posting in state.work_postings:
        if posting.status == "open" and posting.valid_from_tick <= state.current_tick:
            postings_by_place.setdefault(posting.location_id, []).append(posting)

    for actor_id, original in tuple(entities.items()):
        if (original.kind not in {"character", "person"} or original.status != "active"
            or actor_id == state.player_id):
            continue
        home = entities.get(original.location_id) if original.location_id is not None else None
        if home is None or home.kind not in {"place", "location"} or home.status != "active":
            continue
        try:
            home_place = PlaceComponent.model_validate(home.components.get("place", {}))
            routine = DailyRoutineComponent.model_validate(original.components.get("daily_routine", {}))
        except (TypeError, ValueError):
            continue
        components = dict(original.components)
        windows = list(routine.windows)
        profile = uuid5(actor_id, "world-engine:cross-pack-lifestyle.v1").int % 56
        role = str(components.get("public_role", "")).casefold()
        local_postings = sorted(postings_by_place.get(home.id, ()), key=lambda row: str(row.posting_id))

        compatible_index = next((
            index for index, window in enumerate(windows)
            if window.activity == "work" and window.place_id == home.id
            and window.duration_seconds >= shift_duration
            and window.start_second + window.duration_seconds <= day_seconds
        ), None)
        if local_postings and compatible_index is None:
            start = _first_free_start(
                windows,
                tuple(dict.fromkeys((6 + profile % 8, 8 + profile % 7, 12, 14, 16, 18, 20))),
                hour, shift_duration, day_seconds,
            )
            if start is not None:
                work_window = DailyRoutineWindow(
                    window_id=uuid5(actor_id, f"world-engine:cross-pack-work:{local_postings[0].posting_id}"),
                    start_second=start,
                    duration_seconds=shift_duration,
                    activity="work",
                    place_id=home.id,
                    public=profile % 2 == 0,
                    rest_strain_per_day=12 + profile % 20,
                )
                windows.append(work_window)
                compatible_index = len(windows) - 1
            else:
                replace_index = next((
                    index for index, window in enumerate(windows) if window.activity != "rest"
                ), None)
                if replace_index is not None:
                    previous = windows[replace_index]
                    windows[replace_index] = previous.model_copy(update={
                        "activity": "work", "place_id": home.id,
                        "duration_seconds": min(previous.duration_seconds, shift_duration),
                        "rest_strain_per_day": 12 + profile % 20,
                    })
                    compatible_index = replace_index

        if compatible_index is not None and local_postings:
            current = windows[compatible_index]
            other_windows = [window for index, window in enumerate(windows) if index != compatible_index]
            start = _first_free_start(
                other_windows,
                tuple(dict.fromkeys((6 + profile % 8, 8 + profile % 8, 10 + profile % 6, 15, 17))),
                hour, current.duration_seconds, day_seconds,
            )
            if start is not None:
                windows[compatible_index] = current.model_copy(update={"start_second": start})

        if not any(window.activity != "rest" for window in windows):
            study_role = any(token in role for token in ("student", "teacher", "research", "scholar", "apprentice"))
            activity = "study" if study_role or profile % 5 in {1, 4} else (
                "socialize" if profile % 5 in {2, 3} else "work"
            )
            start = _first_free_start(
                windows, tuple(dict.fromkeys((7 + profile % 7, 9, 11, 13, 15, 17, 19))),
                hour, shift_duration, day_seconds,
            )
            if start is not None:
                windows.append(DailyRoutineWindow(
                    window_id=uuid5(actor_id, "world-engine:cross-pack-primary-activity.v1"),
                    start_second=start, duration_seconds=shift_duration, activity=activity,
                    place_id=home.id, public=profile % 2 == 1, rest_strain_per_day=12 + profile % 20,
                ))

        elif profile % 2 == 0 and len(windows) < 64:
            activity = "study" if profile % 4 == 0 else "socialize"
            start = _first_free_start(
                windows, tuple(dict.fromkeys((14 + profile % 4, 16, 18, 20))),
                hour, shift_duration, day_seconds,
            )
            if start is not None:
                windows.append(DailyRoutineWindow(
                    window_id=uuid5(actor_id, "world-engine:cross-pack-personal-activity.v1"),
                    start_second=start, duration_seconds=shift_duration, activity=activity,
                    place_id=home.id, public=True, rest_strain_per_day=12 + profile % 20,
                ))

        mobility: RoutineMobilityComponent | None = None
        if profile % 7 == 0 and len(windows) < 64:
            route_options = []
            for route in home_place.routes:
                destination = entities.get(route.to_place_id)
                if (
                    not route.is_open or route.travel_ticks > day_seconds
                    or destination is None or destination.status != "active"
                    or destination.kind not in {"place", "location"} or destination.id == home.id
                ):
                    continue
                route_options.append((route.travel_ticks, (destination.name or "").casefold(), str(destination.id), destination))
            if route_options:
                route_options.sort(key=lambda item: item[:3])
                destination = route_options[profile % len(route_options)][3]
                start = _first_free_start(
                    windows, tuple(dict.fromkeys((15 + profile % 4, 17, 19, 21))),
                    hour, shift_duration, day_seconds,
                )
                if start is not None:
                    window_id = uuid5(actor_id, "world-engine:cross-pack-mobile-activity.v1")
                    mobile_activity = "socialize" if profile % 2 == 0 else "study"
                    windows.append(DailyRoutineWindow(
                        window_id=window_id, start_second=start, duration_seconds=shift_duration,
                        activity=mobile_activity, place_id=destination.id, public=True,
                        rest_strain_per_day=12 + profile % 20,
                    ))
                    cadence = RoutineMobilityCadence(
                        every_days=7, phase_day=(profile // 7) % 7, priority=(profile % 3) - 1,
                    )
                    existing = components.get("routine_mobility", {})
                    try:
                        mobility = RoutineMobilityComponent.model_validate(existing)
                    except (TypeError, ValueError):
                        mobility = RoutineMobilityComponent()
                    components["routine_mobility"] = mobility.model_copy(update={
                        "cadences": {**mobility.cadences, window_id: cadence},
                    }).model_dump(mode="json")

        if windows and windows != routine.windows:
            components["daily_routine"] = DailyRoutineComponent(windows=windows).model_dump(mode="json")
        if components != original.components:
            entities[actor_id] = original.model_copy(update={"components": components})
    return entities


def _parse_pack_version(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise ValueError("pack version must be a semantic version string")
    try:
        parts = tuple(int(part) for part in value.split("."))
    except (TypeError, ValueError) as exc:
        raise ValueError("pack version must be a semantic version string") from exc
    if len(parts) != 3 or any(part < 0 for part in parts):
        raise ValueError("pack version must be a three-part nonnegative semantic version")
    return parts
