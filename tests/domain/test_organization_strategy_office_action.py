from __future__ import annotations

from uuid import uuid4

from world_engine.application.visibility import project_player_state
from world_engine.content import ContentCatalog
from world_engine.content.organization_practices import install_versioned_organization_strategies
from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    GovernanceComponent,
    InventoryComponent,
    InventoryLot,
    NeedValue,
    NeedsComponent,
    OfficeRecord,
    PlaceComponent,
)
from world_engine.domain.models import ResourceAccount, WorkPosting, WorldEntity, WorldState
from world_engine.domain.occupations import OccupationSource, WorkAssignment, occupation_assignment_id
from world_engine.domain.organization_strategy import (
    OrganizationalStrategy,
    OrganizationalStrategyGoal,
    ORGANIZATION_ACTION_NEED_POLICY,
    OrganizationalStrategyGoal,
    StrategyCondition,
    StrategyTransferAction,
    StrategyWorkPostingStatusAction,
    _evaluate_strategy_condition,
    build_organization_strategy_schedule,
    evaluate_organizational_strategy_review,
    organization_strategy_schedule_id,
)
from world_engine.domain.reducers import apply_event, ledger_postings, state_hash
from world_engine.rules import RuleContext, RuleEngine


def _strategy_world():
    organization_id, officer_id, member_id, source_id, operations_id, project_id = (uuid4() for _ in range(6))
    authority = "authority.strategy_execute"
    vacancy_authority = "authority.maintenance"
    clause = "charter.strategy_review"
    governance = GovernanceComponent(
        members=[officer_id, member_id],
        authority_tags=[authority, vacancy_authority],
        charter_clause_ids=[clause],
        charter="Repair equipment is within the organization's stated work.",
        offices=[OfficeRecord(
            office_id="office.reserve_steward",
            title="Reserve steward",
            holder_id=officer_id,
            authority=[authority],
        ), OfficeRecord(
            office_id="office.repair_steward",
            title="Repair steward",
            holder_id=None,
            authority=[vacancy_authority],
        )],
    )
    state = WorldState(
        entities={
            organization_id: WorldEntity(
                id=organization_id,
                kind="company",
                name="Harbor Works",
                components={
                    "governance": governance.model_dump(mode="json"),
                    "public_role": "repair cooperative",
                },
            ),
            officer_id: WorldEntity(
                id=officer_id, kind="person", name="Reserve steward",
                components={"public_role": "repair supervisor"},
            ),
            member_id: WorldEntity(
                id=member_id, kind="person", name="Operations candidate",
                components={"public_role": "repair technician"},
            ),
        },
        resources={
            source_id: ResourceAccount(resource_id="core.credit", balance="20", owner_id=organization_id),
            operations_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
            project_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
        },
    )
    strategy = OrganizationalStrategy(
        strategy_id="internal_reserves",
        organization_id=organization_id,
        mission="Repair harbor equipment and keep repair operations staffed.",
        charter_clause_id=clause,
        authority_tag=authority,
        first_review_tick=0,
        review_interval_ticks=10,
        max_reviews=3,
        goals=[
            OrganizationalStrategyGoal(
                goal_id="reserve.operations",
                title="Maintain operations reserve",
                priority=80,
                conditions=[StrategyCondition(
                    condition_id="operations_low",
                    kind="account_balance_below",
                    account_id=operations_id,
                    threshold=5,
                )],
                action=StrategyTransferAction(
                    from_account_id=source_id,
                    to_account_id=operations_id,
                    resource_id="core.credit",
                    quantity=3,
                ),
            ),
            OrganizationalStrategyGoal(
                goal_id="reserve.projects",
                title="Maintain project reserve",
                priority=40,
                conditions=[StrategyCondition(
                    condition_id="projects_low",
                    kind="account_balance_below",
                    account_id=project_id,
                    threshold=2,
                )],
                action=StrategyTransferAction(
                    from_account_id=source_id,
                    to_account_id=project_id,
                    resource_id="core.credit",
                    quantity=2,
                ),
            ),
        ],
    )
    state = state.model_copy(update={
        "organizational_strategies": {organization_id: strategy},
        "scheduled_events": [build_organization_strategy_schedule(strategy)],
    })
    # A full WorldState validation registers the typed strategy profile.
    return WorldState.model_validate(state.model_dump(mode="python")), organization_id, member_id


def test_versioned_strategy_fills_a_chartered_vacant_office_and_replays():
    state, organization_id, member_id = _strategy_world()
    state = install_versioned_organization_strategies(state, pack_version="2.17.0")
    strategy = state.organizational_strategies[organization_id]
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=uuid4(), ruleset_version="test.v2",
    )

    resolution = RuleEngine().resolve_scheduled(state, schedule, context)
    event = resolution.events[0]
    updated = apply_event(state, event)
    governance = GovernanceComponent.model_validate(updated.entities[organization_id].components["governance"])
    office = next(row for row in governance.offices if row.office_id == "office.repair_steward")
    replayed = apply_event(state, event)

    assert strategy.rules_version == "organization_strategy.v2"
    assert event.review.reason == "action_executed"
    assert event.review.office_appointment is not None
    assert event.review.office_appointment.member_id == member_id
    assert office.holder_id == member_id
    assert state_hash(replayed) == state_hash(updated)


def test_office_action_is_opt_in_at_217_and_legacy_profile_stays_v1():
    state, organization_id, _ = _strategy_world()

    legacy = install_versioned_organization_strategies(state, pack_version="2.16.0")
    upgraded = install_versioned_organization_strategies(state, pack_version="2.17.0")

    assert legacy.organizational_strategies[organization_id].rules_version == "organization_strategy.v1"
    assert upgraded.organizational_strategies[organization_id].rules_version == "organization_strategy.v2"


def test_registered_posting_changes_the_local_application_path():
    state, organization_id, member_id = _strategy_world()
    organization = state.entities[organization_id]
    candidate = state.entities[member_id].model_copy(update={"kind": "character"})
    place_id = uuid4()
    candidate = candidate.model_copy(update={
        "location_id": place_id,
        "components": {"known_places": [str(place_id)]},
    })
    posting = WorkPosting(
        posting_id=uuid4(),
        employer_id=organization_id,
        location_id=place_id,
        title="Repair assistant",
        slots=1,
        valid_from_tick=0,
        status="closed",
    )
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {
            **state.entities,
            member_id: candidate,
            place_id: WorldEntity(id=place_id, kind="place", name="Harbor Workshop"),
        },
        "work_postings": [posting],
    })
    state = install_versioned_organization_strategies(
        state, pack_version="2.17.0", pack_id="modern_city",
    )
    strategy = state.organizational_strategies[organization_id]
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=uuid4(), ruleset_version="test.v2",
    )

    resolution = RuleEngine().resolve_scheduled(state, schedule, context)
    updated = apply_event(state, resolution.events[0])
    view = project_player_state(updated.model_dump(mode="json"), str(member_id))

    registered = next(row for row in updated.work_postings if row.posting_id == posting.posting_id)
    assert registered.status == "open"
    assert registered.revision == posting.revision + 1
    assert any(row["posting_id"] == str(posting.posting_id) for row in view["local_work_postings"])


def test_gensokyo_19_uses_internal_governance_action_without_job_board():
    state, organization_id, _ = _strategy_world()

    unchanged = install_versioned_organization_strategies(
        state, pack_version="1.9.0", pack_id="modern_city",
    )
    local = install_versioned_organization_strategies(
        state, pack_version="1.9.0", pack_id="author.gensokyo-world",
    )

    assert unchanged.organizational_strategies[organization_id].rules_version == "organization_strategy.v1"
    upgraded = local.organizational_strategies[organization_id]
    assert upgraded.rules_version == "organization_strategy.v2"
    assert any(goal.action.kind == "appoint_office_holder" for goal in upgraded.goals)
    assert not any(goal.action.kind == "set_work_posting_status" for goal in upgraded.goals)


def test_reserve_gate_needs_an_actual_staffed_paid_shift_not_an_empty_open_posting():
    state, organization_id, member_id = _strategy_world()
    organization = state.entities[organization_id]
    governance = GovernanceComponent.model_validate(organization.components["governance"])
    governance = governance.model_copy(update={
        "offices": [office for office in governance.offices if office.holder_id is not None],
    })
    organization = organization.model_copy(update={
        "components": {**organization.components, "governance": governance.model_dump(mode="json")},
    })
    workplace_id, posting_id = uuid4(), uuid4()
    posting = WorkPosting(
        posting_id=posting_id,
        employer_id=organization_id,
        location_id=workplace_id,
        title="Repair technician",
        slots=1,
        valid_from_tick=0,
        status="open",
    )
    member = state.entities[member_id].model_copy(update={
        "location_id": workplace_id,
        "components": {
            **state.entities[member_id].components,
            "daily_routine": DailyRoutineComponent(windows=[DailyRoutineWindow(
                window_id=uuid4(), start_second=0, duration_seconds=3_600,
                activity="work", place_id=workplace_id,
            )]).model_dump(mode="json"),
        },
    })
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {
            **state.entities,
            organization_id: organization,
            member_id: member,
            workplace_id: WorldEntity(id=workplace_id, kind="place", name="Harbor Workshop"),
        },
        "work_postings": [posting],
        "metadata": {
            **state.metadata,
            "work_shift_terms": [{
                "posting_id": str(posting_id), "duration_seconds": 3_600,
                "resource_id": "core.credit", "wage": "3",
            }],
        },
    })
    state = install_versioned_organization_strategies(state, pack_version="2.17.0")
    strategy = state.organizational_strategies[organization_id]
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=uuid4(), ruleset_version="test.v2",
    )

    empty_posting_review = RuleEngine().resolve_scheduled(state, schedule, context).events[0]
    assert empty_posting_review.review.reason == "no_conditions_met"
    assert all(
        condition.observed_active_paid_assignment_count == 0
        for goal in empty_posting_review.review.goal_evaluations
        for condition in goal.conditions
        if condition.kind == "strategy_action_need_exists"
    )

    assignment_source = OccupationSource(kind="genesis", reference_id="registered-test-payroll")
    assignment = WorkAssignment(
        assignment_id=occupation_assignment_id(assignment_source, member_id, posting_id),
        actor_id=member_id,
        posting_id=posting_id,
        employer_id=organization_id,
        location_id=workplace_id,
        title=posting.title,
        started_tick=0,
        source=assignment_source,
    )
    staffed = WorldState.model_validate(state.model_dump(mode="python") | {
        "work_assignments": [assignment],
    })
    payroll_review = RuleEngine().resolve_scheduled(staffed, schedule, context).events[0]
    updated = apply_event(staffed, payroll_review)
    evidence = next(
        condition
        for goal in payroll_review.review.goal_evaluations
        for condition in goal.conditions
        if condition.kind == "strategy_action_need_exists"
    )

    assert payroll_review.review.reason == "action_executed"
    assert payroll_review.review.transfer is not None
    assert evidence.observed_active_paid_assignment_count == 1
    assert evidence.observed_next_shift_wage_total == 3
    assert state_hash(apply_event(staffed, payroll_review)) == state_hash(updated)


def test_218_strategy_action_need_recognizes_only_executable_funding_gaps():
    state, organization_id, _ = _strategy_world()
    strategy = state.organizational_strategies[organization_id]
    source_id = next(account_id for account_id, account in state.resources.items() if account.balance == 20)
    reserve_id = next(account_id for account_id, account in state.resources.items() if account.balance == 0)
    posting = WorkPosting(
        posting_id=uuid4(), employer_id=organization_id, location_id=uuid4(),
        title="Repair mechanic", slots=1, valid_from_tick=0, status="closed",
    )
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "metadata": {ORGANIZATION_ACTION_NEED_POLICY: True},
        "work_postings": [posting],
        "entities": {
            **state.entities,
            posting.location_id: WorldEntity(id=posting.location_id, kind="place", name="Harbor Workshop"),
        },
    })
    strategy = state.organizational_strategies[organization_id]
    # Reuse the registered transfer to this reserve as the concrete top-up path.
    transfer = next(
        goal for goal in strategy.goals
        if isinstance(goal.action, StrategyTransferAction) and goal.action.to_account_id == reserve_id
    )
    action_goal = OrganizationalStrategyGoal(
        goal_id="institution.posting_open",
        title="Open the registered posting",
        priority=90,
        conditions=[
            StrategyCondition(condition_id="closed", kind="work_posting_status_is",
                              posting_id=posting.posting_id, expected_status="closed"),
            StrategyCondition(condition_id="staffed", kind="active_member_count_at_least", threshold=1),
            StrategyCondition(condition_id="reserve", kind="account_balance_at_least",
                              account_id=reserve_id, threshold=1),
        ],
        action=StrategyWorkPostingStatusAction(
            posting_id=posting.posting_id, status="open",
            required_reserve_account_id=reserve_id, minimum_reserve=1,
        ),
    )
    strategy = strategy.model_copy(update={"goals": (*strategy.goals, action_goal)})
    need = StrategyCondition(condition_id="need", kind="strategy_action_need_exists", resource_id="core.credit")

    assert _evaluate_strategy_condition(state, strategy, need).satisfied

    source_empty = state.resources[source_id].model_copy(update={"balance": 0})
    no_funds = state.model_copy(update={"resources": state.resources | {source_id: source_empty}})
    assert not _evaluate_strategy_condition(no_funds, strategy, need).satisfied

    funded_reserve = state.resources[reserve_id].model_copy(update={"balance": 1})
    no_gap = state.model_copy(update={"resources": state.resources | {reserve_id: funded_reserve}})
    assert not _evaluate_strategy_condition(no_gap, strategy, need).satisfied


def test_service_provision_requires_a_co_present_distributor_and_balances_inventory():
    state, organization_id, member_id = _strategy_world()
    organization = state.entities[organization_id]
    officer_id = GovernanceComponent.model_validate(organization.components["governance"]).offices[0].holder_id
    region_id, site_id, recipient_id = uuid4(), uuid4(), uuid4()
    source_id = next(account_id for account_id, account in state.resources.items()
                     if account.owner_id == organization_id and account.balance == 20)
    resources = {
        account_id: account.model_copy(update={"resource_id": "core.food"})
        for account_id, account in state.resources.items()
    }
    source_lot = InventoryLot(
        lot_id=uuid4(), account_id=source_id, resource_id="core.food", quantity=20,
    )
    org_governance = GovernanceComponent.model_validate(organization.components["governance"])
    organization = organization.model_copy(update={
        "location_id": site_id,
        "components": {
            **organization.components,
            "public_role": "community clinic",
            "governance": org_governance.model_copy(update={
                "charter": "Operate an open local food clinic.",
            }).model_dump(mode="json"),
            "inventory": InventoryComponent(lots=[source_lot]).model_dump(mode="json"),
        },
    })
    officer = state.entities[officer_id].model_copy(update={"location_id": site_id})
    member = state.entities[member_id].model_copy(update={"location_id": site_id})
    service_site = WorldEntity(
        id=site_id,
        kind="place",
        name="Harbor Community Clinic",
        components={"place": PlaceComponent(
            place_type="building", region_id=region_id, access_policy="open",
        ).model_dump(mode="json")},
    )
    region = WorldEntity(
        id=region_id,
        kind="place",
        name="Harbor District",
        components={"place": PlaceComponent(place_type="region").model_dump(mode="json")},
    )
    recipient = WorldEntity(
        id=recipient_id,
        kind="person",
        name="Local visitor",
        location_id=site_id,
        components={
            "needs": NeedsComponent(food=NeedValue(value=10, critical_below=20)).model_dump(mode="json"),
            "inventory": InventoryComponent().model_dump(mode="json"),
        },
    )
    recipient_account_id = uuid4()
    base_strategy = state.organizational_strategies[organization_id]
    base_strategy = base_strategy.model_copy(update={
        "mission": "Operate a community food clinic and provide care.",
        "goals": tuple(goal.model_copy(update={
            "action": goal.action.model_copy(update={"resource_id": "core.food"}),
        }) for goal in base_strategy.goals),
    })
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {
            **state.entities,
            organization_id: organization,
            officer_id: officer,
            member_id: member,
            region_id: region,
            site_id: service_site,
            recipient_id: recipient,
        },
        "resources": {
            **resources,
            recipient_account_id: ResourceAccount(
                resource_id="core.food", owner_id=recipient_id, balance=0,
            ),
        },
        "organizational_strategies": {organization_id: base_strategy},
        "metadata": {**state.metadata, "resource_roles": {"food_resource_id": "core.food"}},
    })
    state = install_versioned_organization_strategies(
        state, pack_version="2.17.0", pack_id="modern_city",
    )
    strategy = state.organizational_strategies[organization_id]
    assert any(goal.action.kind == "provide_existing_supply" for goal in strategy.goals)
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=uuid4(), ruleset_version="test.v2",
    )

    event = RuleEngine().resolve_scheduled(state, schedule, context).events[0]
    updated = apply_event(state, event)
    recipient_lots = InventoryComponent.model_validate(updated.entities[recipient_id].components["inventory"]).lots
    source_lots = InventoryComponent.model_validate(updated.entities[organization_id].components["inventory"]).lots
    postings = ledger_postings(event)

    assert event.review.reason == "action_executed"
    assert event.review.service_provision is not None
    assert [(row.account_id, row.delta) for row in postings] == [
        (source_id, -5), (recipient_account_id, 5),
    ]
    assert sum((row.delta for row in postings), start=0) == 0
    assert updated.resources[source_id].balance == 15
    assert updated.resources[recipient_account_id].balance == 5
    assert sum((lot.quantity for lot in source_lots), start=0) == 15
    assert sum((lot.quantity for lot in recipient_lots), start=0) == 5
    assert state_hash(apply_event(state, event)) == state_hash(updated)

    elsewhere_id = uuid4()
    elsewhere = WorldEntity(
        id=elsewhere_id,
        kind="place",
        name="Another site in the same district",
        components={"place": PlaceComponent(
            place_type="building", region_id=region_id, access_policy="open",
        ).model_dump(mode="json")},
    )
    hidden_state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {
            **state.entities,
            elsewhere_id: elsewhere,
            recipient_id: recipient.model_copy(update={"location_id": elsewhere_id}),
        },
    })
    hidden_review = RuleEngine().resolve_scheduled(
        hidden_state,
        next(row for row in hidden_state.scheduled_events if row.id == organization_strategy_schedule_id(strategy)),
        context.model_copy(update={"command_id": uuid4()}),
    ).events[0]
    assert hidden_review.review.reason == "no_conditions_met"
    assert hidden_review.review.service_provision is None


def test_chartered_clinic_can_register_its_named_open_service_site_without_remote_delivery():
    state = ContentCatalog().build_world(
        "modern_city", "Clinic service-site registration", "Player", pack_version="2.17.0",
    ).state
    organization = next(
        row for row in state.entities.values() if row.name == "Campus Clinic Cooperative"
    )
    strategy = state.organizational_strategies[organization.id]
    service_goal, = [goal for goal in strategy.goals if goal.action.kind == "provide_existing_supply"]
    site = state.entities[service_goal.action.service_site_id]
    assert site.name == "Clinic of University Quarter"
    assert site.id != organization.location_id
    assert site.components["place"]["access_policy"] == "open"

    authorized_member = next(
        office.holder_id for office in GovernanceComponent.model_validate(
            organization.components["governance"],
        ).offices if office.holder_id is not None and strategy.authority_tag in office.authority
    )
    region_id = service_goal.action.region_id
    recipient_id, recipient_account_id = uuid4(), uuid4()
    recipient = WorldEntity(
        id=recipient_id, kind="person", name="Clinic visitor", location_id=site.id,
        components={
            "needs": NeedsComponent(water=NeedValue(value=10, critical_below=20)).model_dump(mode="json"),
            "inventory": InventoryComponent().model_dump(mode="json"),
        },
    )
    current_tick = strategy.first_review_tick
    remote_staff_state = state.model_copy(update={
        "current_tick": current_tick,
        "entities": {**state.entities, recipient_id: recipient},
        "resources": {**state.resources, recipient_account_id: ResourceAccount(
            resource_id=service_goal.action.resource_id, owner_id=recipient_id, balance=0,
        )},
    })
    remote_staff_review = evaluate_organizational_strategy_review(
        remote_staff_state, strategy, 1,
    )
    assert remote_staff_review.reason == "no_conditions_met"
    assert remote_staff_review.service_provision is None

    vacant_member = remote_staff_state.entities[authorized_member].model_copy(update={"status": "dead"})
    vacant_state = remote_staff_state.model_copy(update={
        "entities": {**remote_staff_state.entities, authorized_member: vacant_member},
    })
    vacant_review = evaluate_organizational_strategy_review(vacant_state, strategy, 1)
    assert vacant_review.reason == "no_current_authority"
    assert vacant_review.authorized_actor_id is None
    assert vacant_review.service_provision is None

    member = remote_staff_state.entities[authorized_member].model_copy(update={"location_id": site.id})
    staffed_state = remote_staff_state.model_copy(update={
        "entities": {**remote_staff_state.entities, authorized_member: member},
    })
    staffed_review = evaluate_organizational_strategy_review(staffed_state, strategy, 1)
    assert staffed_review.reason == "action_executed"
    assert staffed_review.service_provision is not None
    assert staffed_review.service_provision.service_site_id == site.id
    assert staffed_review.service_provision.recipient_id == recipient_id
