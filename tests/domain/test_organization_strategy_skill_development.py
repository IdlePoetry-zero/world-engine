from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from world_engine.content import ContentCatalog
from world_engine.content.gensokyo_world import CHAPTERS, build_opening
from world_engine.content.organization_practices import install_versioned_organization_strategies
from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    GovernanceComponent,
    OfficeRecord,
    PlaceComponent,
    SkillValue,
    SkillsComponent,
    TreasuryComponent,
)
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_plan_events import NpcPlanCreatedEvent, npc_plan_event_id
from world_engine.domain.npc_plan_review import npc_plan_review_schedule_id
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.npc_goal_completion import goal_condition_met
from world_engine.domain.npc_personal_initiative import (
    NPC_PERSONAL_INITIATIVE_POLICY,
    npc_personal_initiative_goals,
    work_application_opportunity_for_posting,
)
from world_engine.domain.occupation_events import OccupationAppointedEvent
from world_engine.domain.occupations import OccupationSkillRequirement, WorkAssignment, WorkPosting
from world_engine.domain.organization_strategy import (
    OrganizationalStrategy,
    OrganizationalStrategyGoal,
    StrategyCondition,
    StrategyTransferAction,
    build_organization_strategy_schedule,
    evaluate_organizational_strategy_review,
    organization_strategy_schedule_id,
)
from world_engine.domain.reducers import apply_event, ledger_postings, state_hash
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import TrainIntent
from world_engine.simulation.npc_capabilities import capability_id_for_action, preflight_npc_plan_step


def _strategy_world(*, skill_level: Decimal = Decimal("35")) -> tuple[WorldState, UUID, UUID]:
    organization_id, officer_id, member_id, source_id, target_id = (uuid4() for _ in range(5))
    governance = GovernanceComponent(
        members=[officer_id, member_id],
        authority_tags=["authority.internal_reserves"],
        charter_clause_ids=["charter.internal_reserves"],
        charter="Maintain equipment and teach members the recorded repair standard.",
        offices=[OfficeRecord(
            office_id="office.reserve_keeper",
            title="Reserve keeper",
            holder_id=officer_id,
            authority=["authority.internal_reserves"],
        )],
    )
    state = WorldState(
        entities={
            organization_id: WorldEntity(
                id=organization_id,
                kind="organization",
                name="Harbor Repair Cooperative",
                components={
                    "public_role": "repair cooperative",
                    "governance": governance.model_dump(mode="json"),
                },
            ),
            officer_id: WorldEntity(
                id=officer_id, kind="person", name="Reserve keeper",
                components={"public_role": "coordinator"},
            ),
            member_id: WorldEntity(
                id=member_id, kind="person", name="Repair apprentice",
                components={
                    "public_role": "repair apprentice",
                    "skills": SkillsComponent(skills={
                        "skill.repair": SkillValue(level=skill_level),
                    }).model_dump(mode="json"),
                },
            ),
        },
        resources={
            source_id: ResourceAccount(resource_id="core.credit", balance="10", owner_id=organization_id),
            target_id: ResourceAccount(resource_id="core.credit", balance="5", owner_id=organization_id),
        },
    )
    strategy = OrganizationalStrategy(
        strategy_id="mission_reserves",
        organization_id=organization_id,
        mission="Repair equipment and train apprentices for safer jobs.",
        charter_clause_id="charter.internal_reserves",
        authority_tag="authority.internal_reserves",
        first_review_tick=0,
        review_interval_ticks=10_000,
        max_reviews=2,
        goals=[
            OrganizationalStrategyGoal(
                goal_id="reserve.continuity",
                title="Maintain the registered operating reserve",
                priority=80,
                conditions=[StrategyCondition(
                    condition_id="reserve_is_low",
                    kind="account_balance_below",
                    account_id=target_id,
                    threshold=5,
                )],
                action=StrategyTransferAction(
                    from_account_id=source_id,
                    to_account_id=target_id,
                    resource_id="core.credit",
                    quantity=1,
                ),
            ),
            OrganizationalStrategyGoal(
                goal_id="reserve.development",
                title="Maintain a second registered reserve threshold",
                priority=40,
                conditions=[StrategyCondition(
                    condition_id="development_is_low",
                    kind="account_balance_below",
                    account_id=target_id,
                    threshold=2,
                )],
                action=StrategyTransferAction(
                    from_account_id=source_id,
                    to_account_id=target_id,
                    resource_id="core.credit",
                    quantity=1,
                ),
            ),
        ],
    )
    state = state.model_copy(update={
        "organizational_strategies": {organization_id: strategy},
        "scheduled_events": [build_organization_strategy_schedule(strategy)],
    })
    return WorldState.model_validate(state.model_dump(mode="python")), organization_id, member_id


def _context(*, world_id: UUID | None = None, actor_id: UUID | None = None) -> RuleContext:
    return RuleContext(
        world_id=world_id or uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=actor_id or uuid4(),
        ruleset_version="test.v1",
    )


def _strategy_world_with_open_job() -> tuple[WorldState, UUID, UUID, UUID]:
    state, organization_id, member_id = _strategy_world()
    officer_id = GovernanceComponent.model_validate(
        state.entities[organization_id].components["governance"],
    ).offices[0].holder_id
    workplace_id, posting_id, wage_account_id, worker_account_id = (uuid4() for _ in range(4))
    organization = state.entities[organization_id].model_copy(update={
        "location_id": workplace_id,
        "components": {
            **state.entities[organization_id].components,
            "treasury": TreasuryComponent(accounts={"currency.coin": wage_account_id}).model_dump(mode="json"),
        },
    })
    work_routine = DailyRoutineComponent(windows=[DailyRoutineWindow(
        window_id=uuid4(), start_second=8 * 3_600, duration_seconds=3_600,
        activity="work", place_id=workplace_id,
    )]).model_dump(mode="json")
    member = state.entities[member_id].model_copy(update={
        "location_id": workplace_id,
        "components": {**state.entities[member_id].components, "daily_routine": work_routine},
    })
    officer = state.entities[officer_id].model_copy(update={"location_id": workplace_id})
    posting = WorkPosting(
        posting_id=posting_id,
        employer_id=organization_id,
        location_id=workplace_id,
        title="Repair technician",
        required_skill=OccupationSkillRequirement(skill_id="skill.repair", minimum_level=10),
        slots=1,
        valid_from_tick=state.current_tick,
        status="open",
    )
    metadata = {
        **state.metadata,
        NPC_PERSONAL_INITIATIVE_POLICY: True,
        "work_shift_terms": [{
            "posting_id": str(posting_id), "duration_seconds": 3_600,
            "resource_id": "currency.coin", "wage": "10",
        }],
    }
    with_posting = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {
            **state.entities,
            organization_id: organization,
            officer_id: officer,
            member_id: member,
            workplace_id: WorldEntity(
                id=workplace_id, kind="place", name="Harbor Workshop",
                components={"place": PlaceComponent(place_type="building").model_dump(mode="json")},
            ),
        },
        "resources": {
            **state.resources,
            wage_account_id: ResourceAccount(
                resource_id="currency.coin", owner_id=organization_id, balance="100",
            ),
            worker_account_id: ResourceAccount(
                resource_id="currency.coin", owner_id=member_id, balance="2",
            ),
        },
        "work_postings": [posting],
        "metadata": metadata,
    })
    return with_posting, organization_id, member_id, posting_id


def test_v3_delivers_a_replayable_optional_nonmedical_goal_then_member_selects_and_trains():
    state, organization_id, member_id = _strategy_world()
    state = install_versioned_organization_strategies(
        state, pack_id="modern_city", pack_version="2.18.0",
    )
    strategy = state.organizational_strategies[organization_id]
    skill_goal = next(goal for goal in strategy.goals if goal.action.kind == "offer_skill_development")
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = _context()

    resolution = RuleEngine().resolve_scheduled(state, schedule, context)
    event = resolution.events[0]
    delivered = apply_event(state, event)
    replayed = apply_event(state, event)
    offer = event.review.skill_development_offer
    assert strategy.rules_version == "organization_strategy.v3"
    assert skill_goal.action.skill_id == "skill.repair"
    assert offer is not None and offer.recipient_id == member_id
    assert offer.mission_skill_floor == Decimal("60")
    assert event.world_id == context.world_id
    assert any(goal.id == offer.offered_goal.id for goal in delivered.goals)
    assert delivered.resources == state.resources
    assert ledger_postings(event) == ()
    before_skill = SkillsComponent.model_validate(state.entities[member_id].components["skills"])
    after_delivery_skill = SkillsComponent.model_validate(delivered.entities[member_id].components["skills"])
    assert before_skill == after_delivery_skill
    wake_id = npc_plan_review_schedule_id(context.world_id, member_id)
    assert any(row.id == wake_id and row.status == "queued" for row in delivered.scheduled_events)
    assert state_hash(replayed) == state_hash(delivered)

    # The offer only becomes a participant choice when the member's own plan
    # lists the delivered goal. No plan or training is generated by delivery.
    command_id = uuid4()
    plan_id = uuid4()
    plan = NpcPlan(
        plan_id=plan_id,
        actor_id=member_id,
        goal_ids=[offer.offered_goal.id],
        revision=1,
        status="ready",
        created_tick=delivered.current_tick,
        updated_tick=delivered.current_tick,
        next_review_tick=delivered.current_tick,
        steps=[NpcPlanStep(
            capability_id="world.action.train.v1",
            arguments={"skill_id": offer.skill_id, "duration_ticks": 3_600},
        )],
        current_step=0,
        reason="The member chose the optional practice goal.",
    )
    choice = NpcPlanCreatedEvent(
        event_id=npc_plan_event_id(command_id, "test.v1", "created", plan_id, 1),
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        actor_id=member_id,
        ruleset_version="test.v1",
        plan=plan,
    )
    selected = apply_event(delivered, choice)
    recorded_plan = next(item for item in selected.npc_plans if item.plan_id == plan_id)
    assert recorded_plan.goal_ids == [offer.offered_goal.id]

    # The separately resolved train action is the only stage that advances the
    # registered skill value and can satisfy the offer's practice condition.
    training_state = selected.model_copy(update={
        "scheduled_events": [row for row in selected.scheduled_events if row.id != wake_id],
    })
    training_context = _context(world_id=context.world_id, actor_id=member_id)
    training = RuleEngine().evaluate(
        training_state,
        TrainIntent(skill_id=offer.skill_id, duration_ticks=3_600),
        training_context,
    )
    assert training.outcome.code == "training_completed"
    trained = training_state
    for action_event in training.events:
        trained = apply_event(trained, action_event)
    updated_skill = SkillsComponent.model_validate(trained.entities[member_id].components["skills"])
    assert updated_skill.skills[offer.skill_id].trained_ticks == 3_600
    assert goal_condition_met(trained, member_id, offer.offered_goal.conditions[0])


def test_v3_deduplicates_unchosen_offer_and_abstains_at_or_above_mission_floor():
    state, organization_id, _ = _strategy_world()
    state = install_versioned_organization_strategies(
        state, pack_id="modern_city", pack_version="2.18.0",
    )
    strategy = state.organizational_strategies[organization_id]
    review = evaluate_organizational_strategy_review(state, strategy, 1)
    assert review.skill_development_offer is not None
    delivered = state.model_copy(update={"goals": [*state.goals, review.skill_development_offer.offered_goal]})
    next_review = delivered.model_copy(update={
        "current_tick": strategy.first_review_tick + strategy.review_interval_ticks,
    })
    repeated = evaluate_organizational_strategy_review(next_review, strategy, 2)
    skill_evaluation = next(row for row in repeated.goal_evaluations if row.action_kind == "offer_skill_development")
    assert repeated.reason == "action_unavailable"
    assert skill_evaluation.action_fundable is False
    assert repeated.skill_development_offer is None

    qualified_state, qualified_org, member_id = _strategy_world(skill_level=Decimal("60"))
    qualified_state = install_versioned_organization_strategies(
        qualified_state, pack_id="modern_city", pack_version="2.18.0",
    )
    qualified_strategy = qualified_state.organizational_strategies[qualified_org]
    qualified = evaluate_organizational_strategy_review(qualified_state, qualified_strategy, 1)
    qualified_eval = next(row for row in qualified.goal_evaluations if row.action_kind == "offer_skill_development")
    assert qualified.reason == "action_unavailable"
    assert qualified_eval.observed_opportunity_candidate_id is None
    assert qualified.skill_development_offer is None


def test_legacy_review_event_omits_new_optional_world_id_and_replays():
    state, organization_id, _ = _strategy_world()
    legacy = install_versioned_organization_strategies(
        state, pack_id="modern_city", pack_version="2.17.0",
    )
    strategy = legacy.organizational_strategies[organization_id]
    schedule = next(row for row in legacy.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    event = RuleEngine().resolve_scheduled(legacy, schedule, _context()).events[0]
    assert event.world_id is None
    assert "world_id" not in event.model_dump(mode="json")
    updated = apply_event(legacy, event)
    assert state_hash(apply_event(legacy, event)) == state_hash(updated)
    assert strategy.rules_version == "organization_strategy.v2"


def test_v3_notifies_one_eligible_person_and_reuses_the_personal_posting_goal_binding():
    state, organization_id, member_id, posting_id = _strategy_world_with_open_job()
    privately_discovered = next(
        goal for goal in npc_personal_initiative_goals(state, member_id, limit=8)
        if any(condition.capability_id == "world.action.take_job.v1" for condition in goal.conditions)
    )
    selected = work_application_opportunity_for_posting(state, posting_id)
    assert selected == (member_id, privately_discovered)

    state = install_versioned_organization_strategies(
        state, pack_id="modern_city", pack_version="2.18.0",
    )
    strategy = state.organizational_strategies[organization_id]
    assert any(goal.action.kind == "offer_work_application" for goal in strategy.goals)
    schedule = next(row for row in state.scheduled_events if row.id == organization_strategy_schedule_id(strategy))
    context = _context()
    resolution = RuleEngine().resolve_scheduled(state, schedule, context)
    event = resolution.events[0]
    offer = event.review.work_application_offer
    assert offer is not None
    assert offer.recipient_id == member_id
    assert offer.posting_id == posting_id
    assert offer.offered_goal == privately_discovered
    assert event.world_id == context.world_id

    delivered = apply_event(state, event)
    assert state_hash(apply_event(state, event)) == state_hash(delivered)
    assert any(goal.id == privately_discovered.id for goal in delivered.goals)
    assert delivered.resources == state.resources
    assert delivered.work_assignments == []
    assert work_application_opportunity_for_posting(delivered, posting_id) is None

    take_job = NpcPlanStep(
        capability_id=capability_id_for_action("take_job"),
        arguments={"posting_id": str(posting_id)},
    )
    npc_context = _context(world_id=context.world_id, actor_id=member_id)
    assert preflight_npc_plan_step(state, member_id, take_job, npc_context).status == "rejected"
    command_id, plan_id = uuid4(), uuid4()
    selected_plan = NpcPlan(
        plan_id=plan_id,
        actor_id=member_id,
        goal_ids=[privately_discovered.id],
        revision=1,
        status="ready",
        created_tick=delivered.current_tick,
        updated_tick=delivered.current_tick,
        next_review_tick=delivered.current_tick,
        steps=[take_job],
        current_step=0,
        reason="The member chose whether to apply for this registered opening.",
    )
    selection = NpcPlanCreatedEvent(
        event_id=npc_plan_event_id(command_id, "test.v1", "created", plan_id, 1),
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=command_id,
        actor_id=member_id,
        ruleset_version="test.v1",
        plan=selected_plan,
    )
    chosen = apply_event(delivered, selection)
    assert next(plan for plan in chosen.npc_plans if plan.plan_id == plan_id).goal_ids == [privately_discovered.id]
    proposal = preflight_npc_plan_step(chosen, member_id, take_job, npc_context)
    assert proposal.status == "instant"
    assert len(proposal.proposed_events) == 1
    appointed = apply_event(chosen, proposal.proposed_events[0])
    assert isinstance(proposal.proposed_events[0], OccupationAppointedEvent)
    assert len(appointed.work_assignments) == 1
    assignment = appointed.work_assignments[0]
    assert isinstance(assignment, WorkAssignment)
    assert (assignment.actor_id, assignment.posting_id) == (member_id, posting_id)
    assert appointed.resources == state.resources


@pytest.mark.parametrize("pack_id", ["modern_city", "low_magic_feudal", "long_life_cultivation"])
def test_society_218_profiles_map_existing_nonmedical_capabilities(pack_id: str):
    world = ContentCatalog().build_world(pack_id, "Institution skill map", "Traveler", seed=23, pack_version="2.18.0")
    strategies = list(world.state.organizational_strategies.values())
    skill_actions = [
        goal.action
        for strategy in strategies
        for goal in strategy.goals
        if goal.action.kind == "offer_skill_development"
    ]
    assert len(strategies) == 48
    assert all(strategy.rules_version == "organization_strategy.v3" for strategy in strategies)
    assert skill_actions
    assert any(action.skill_id in {"skill.repair", "skill.research", "skill.navigation", "skill.agriculture"}
               for action in skill_actions)
    assert any(action.skill_id != "skill.care" for action in skill_actions)


@pytest.mark.parametrize("pack_id", ["modern_city", "low_magic_feudal", "long_life_cultivation"])
def test_society_219_enables_v4_review_feedback_for_all_shared_world_packs(pack_id: str):
    state = ContentCatalog().build_world(pack_id, "Institution review feedback", "Traveler", seed=25,
                                         pack_version="2.19.0").state
    assert state.metadata["pack_version"] == "2.19.0"
    assert len(state.organizational_strategies) == 48
    assert all(row.rules_version == "organization_strategy.v4"
               for row in state.organizational_strategies.values())
    feedback_goals = [
        goal for strategy in state.organizational_strategies.values() for goal in strategy.goals
        if goal.goal_id == "institution.followup_work_application"
    ]
    assert feedback_goals
    assert all(any(condition.kind == "previous_review_action_feedback_is"
                   and condition.expected_feedback == "action_executed"
                   for condition in goal.conditions) for goal in feedback_goals)


def test_gensokyo_default_111_enables_v4_while_explicit_110_keeps_v3():
    default = WorldState.model_validate(build_opening(CHAPTERS[0], causal_world=True)["scenario"])
    historic = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version="1.10.0",
    )["scenario"])
    assert default.metadata["pack_version"] == "1.11.0"
    assert any(row.rules_version == "organization_strategy.v4"
               for row in default.organizational_strategies.values())
    assert all(row.rules_version != "organization_strategy.v4"
               for row in historic.organizational_strategies.values())
    assert any(row.rules_version == "organization_strategy.v3"
               for row in historic.organizational_strategies.values())
    for key in ("npc_choice_context_v2", "npc_standing_reviews_v1"):
        assert key not in historic.metadata
        assert default.metadata[key] is True


def test_gensokyo_110_inherits_19_daily_and_night_rules_without_upgrading_19():
    older = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version="1.9.0",
    )["scenario"])
    newer = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version="1.10.0",
    )["scenario"])

    assert older.metadata.get("personal_pressure_policy") == "personal_pressure.v1"
    assert newer.metadata.get("personal_pressure_policy") == "personal_pressure.v1"
    assert older.metadata.get("npc_recurrent_arrival_reviews_v1") is True
    assert newer.metadata.get("npc_recurrent_arrival_reviews_v1") is True
    assert older.metadata.get("npc_shared_training_v1") is True
    assert newer.metadata.get("npc_shared_training_v1") is True
    old_night_windows = {
        entity_id: entity.components["decision_availability"]
        for entity_id, entity in older.entities.items()
        if entity.components.get("decision_availability") is not None
    }
    new_night_windows = {
        entity_id: entity.components["decision_availability"]
        for entity_id, entity in newer.entities.items()
        if entity.components.get("decision_availability") is not None
    }
    assert old_night_windows
    assert new_night_windows == old_night_windows
    assert all(strategy.rules_version != "organization_strategy.v3"
               for strategy in older.organizational_strategies.values())
    assert any(strategy.rules_version == "organization_strategy.v3"
               for strategy in newer.organizational_strategies.values())
