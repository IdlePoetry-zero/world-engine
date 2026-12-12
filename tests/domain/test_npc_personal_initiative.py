from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    GoalCondition,
    GoalRecord,
    HealthComponent,
    InjuryRecord,
    InventoryComponent,
    InventoryLot,
    KnowledgeRecord,
    MarketComponent,
    MarketOffer,
    NeedPressureComponent,
    NeedsComponent,
    NeedValue,
    PlaceComponent,
    RenewableHarvestPolicy,
    RenewableHarvestRecipient,
    ScheduledEventRecord,
    SkillValue,
    SkillsComponent,
    TreasuryComponent,
)
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import ResourceAccount, TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.npc_attendance import plan_npc_attendance_start
from world_engine.domain.npc_attendance_events import (
    NpcAttendanceSettledEvent, NpcAttendanceStartedEvent, npc_attendance_event_id,
)
from world_engine.domain.npc_work_shift import plan_npc_work_shift
from world_engine.domain.npc_goal_completion import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    build_npc_goal_ignition_candidates,
    npc_goal_conditions_met,
)
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.application.npc_planning import _semantic_review_steps
from world_engine.domain.occupation_events import OccupationAppointedEvent
from world_engine.domain.occupations import OccupationSkillRequirement, WorkPosting
from world_engine.domain.reducers import apply_event, ledger_postings
from world_engine.domain.work_shift import WorkShiftTerms
from world_engine.domain.npc_personal_initiative import (
    NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS,
    NPC_PERSONAL_INITIATIVE_POLICY,
    NPC_NEED_SUPPLY_CHOICE_POLICY,
    NPC_NEED_SUPPLY_PRIORITY_POLICY,
    _projected_background_care_units,
    npc_need_supply_goals,
    npc_need_supply_review_interval,
    npc_personal_initiative_goal,
    npc_personal_initiative_goals,
    npc_work_application_goal,
    own_work_application_outcomes,
    work_application_opportunity_for_posting,
)
from world_engine.rules.contracts import RuleContext
from world_engine.simulation.npc_capabilities import capability_id_for_action, preflight_npc_plan_step


def _state(*, with_market: bool = True, with_topics: bool = True) -> tuple[WorldState, dict[str, UUID]]:
    place_id, actor_id, counterpart_id = uuid4(), uuid4(), uuid4()
    cash_id, stock_id, listing_id = uuid4(), uuid4(), uuid4()
    source_id = uuid4()
    place_components = {"place": PlaceComponent(place_type="building").model_dump(mode="json")}
    resources = {}
    if with_market:
        offer = MarketOffer(
            listing_id=listing_id,
            resource_id="item.bread",
            stock_account_id=stock_id,
            seller_id=counterpart_id,
            unit_price_minor=10,
            minimum_quantity="1",
        )
        place_components["market"] = MarketComponent(
            currency_resource_id="currency.coin", offers=[offer],
        ).model_dump(mode="json")
        resources = {
            cash_id: ResourceAccount(
                resource_id="currency.coin", owner_id=actor_id, balance="1000",
            ),
            stock_id: ResourceAccount(
                resource_id="item.bread", owner_id=counterpart_id, balance="5",
            ),
        }
    entities = {
        place_id: WorldEntity(
            id=place_id, kind="place", name="Workshop Market", components=place_components,
        ),
        actor_id: WorldEntity(
            id=actor_id, kind="character", name="Rin", location_id=place_id,
            components={"skills": SkillsComponent(
                skills={"skill.craft": SkillValue()},
            ).model_dump(mode="json")},
        ),
        counterpart_id: WorldEntity(
            id=counterpart_id, kind="character", name="Mika", location_id=place_id,
        ),
    }
    knowledge = []
    if with_topics:
        knowledge = [
            KnowledgeRecord(
                id=uuid4(), holder_id=person_id, subject_id=place_id,
                claim="The workshop shutters were found open after the storm.",
                received_tick=0, kind="observation", source_event_id=source_id,
                visibility={"policy": "subject_ids", "subject_ids": [str(person_id)]},
            )
            for person_id in (actor_id, counterpart_id)
        ]
    state = WorldState(
        current_tick=100,
        entities=entities,
        resources=resources,
        knowledge=knowledge,
        metadata={
            NPC_PERSONAL_INITIATIVE_POLICY: True,
            "npc_shared_trade_v1": with_market,
        },
    )
    return state, {
        "place": place_id, "actor": actor_id, "counterpart": counterpart_id,
        "listing": listing_id, "source": source_id,
    }


def _state_with_local_paid_posting() -> tuple[WorldState, dict[str, UUID]]:
    state, ids = _state(with_market=False, with_topics=False)
    actor = state.entities[ids["actor"]]
    counterpart = state.entities[ids["counterpart"]]
    place_id = ids["place"]
    place = state.entities[place_id]
    employer_id, posting_id = uuid4(), uuid4()
    employer_account_id = uuid4()
    actor_account_id, counterpart_account_id = uuid4(), uuid4()
    window = DailyRoutineComponent(windows=[DailyRoutineWindow(
        window_id=uuid4(), start_second=8 * 3600, duration_seconds=4 * 3600,
        activity="work", place_id=place_id,
    )]).model_dump(mode="json")
    skills = SkillsComponent(skills={"skill.craft": SkillValue(level=5)}).model_dump(mode="json")
    actor = actor.model_copy(update={"components": {**actor.components, "daily_routine": window, "skills": skills}})
    counterpart = counterpart.model_copy(update={"components": {**counterpart.components, "daily_routine": window, "skills": skills}})
    employer = WorldEntity(
        id=employer_id, kind="organization", name="Local Workshop Cooperative", location_id=place_id,
        components={"treasury": TreasuryComponent(accounts={"currency.coin": employer_account_id}).model_dump(mode="json")},
    )
    posting = WorkPosting(
        posting_id=posting_id, employer_id=employer_id, location_id=place_id,
        title="Workshop assistant", required_skill=OccupationSkillRequirement(
            skill_id="skill.craft", minimum_level=5,
        ), slots=1, valid_from_tick=state.current_tick,
    )
    resources = {
        employer_account_id: ResourceAccount(
            resource_id="currency.coin", owner_id=employer_id, account_type="holder", balance="100",
        ),
        actor_account_id: ResourceAccount(
            resource_id="currency.coin", owner_id=actor.id, account_type="holder", balance="1",
        ),
        counterpart_account_id: ResourceAccount(
            resource_id="currency.coin", owner_id=counterpart.id, account_type="holder", balance="100",
        ),
    }
    metadata = {
        **state.metadata,
        "work_shift_terms": [WorkShiftTerms(
            posting_id=posting_id, duration_seconds=3600, resource_id="currency.coin", wage="10",
        ).model_dump(mode="json")],
    }
    updated = state.model_copy(update={
        "entities": {**state.entities, actor.id: actor, counterpart.id: counterpart, employer.id: employer,
                     place.id: place},
        "resources": resources,
        "work_postings": [posting],
        "metadata": metadata,
    })
    return WorldState.model_validate(updated.model_dump(mode="python")), {
        **ids, "employer": employer_id, "posting": posting_id,
    }


def _state_with_water_shortage(*, with_contact: bool = True, stock: Decimal = Decimal("90")):
    state, ids = _state(with_market=False, with_topics=False)
    actor = state.entities[ids["actor"]]
    contact = state.entities[ids["counterpart"]]
    place = state.entities[ids["place"]]
    account_id, source_id = uuid4(), uuid4()
    period = 30 * state.calendar.day_seconds
    lot = InventoryLot(
        lot_id=uuid4(), account_id=account_id, resource_id="item.water", quantity=stock,
    )
    actor = actor.model_copy(update={
        "components": {
            **actor.components,
            "needs": NeedsComponent(water=NeedValue(value=100, critical_below=20)).model_dump(mode="json"),
            "need_pressure": NeedPressureComponent(rates_per_day={"water": 36}).model_dump(mode="json"),
            "inventory": InventoryComponent(lots=[lot]).model_dump(mode="json"),
        },
    })
    place_component = PlaceComponent(
        place_type="region",
        renewable_harvests=[RenewableHarvestPolicy(
            policy_id="harvest.region.water",
            resource_id="item.water",
            source_account_id=source_id,
            period_ticks=period,
            per_period=Decimal("90"),
            maximum_total=Decimal("900"),
            recipients=[RenewableHarvestRecipient(
                entity_id=actor.id, account_id=account_id, per_period=Decimal("90"),
            )],
        )],
    )
    place = place.model_copy(update={
        "components": {**place.components, "place": place_component.model_dump(mode="json")},
    })
    resources = {
        **state.resources,
        account_id: ResourceAccount(resource_id="item.water", owner_id=actor.id, balance=stock),
        source_id: ResourceAccount(
            resource_id="item.water", owner_id=place.id, balance=0,
            account_type="environmental_source", credit_limit=0,
        ),
    }
    schedule = ScheduledEventRecord(
        id=uuid4(), due_tick=period, phase="environment", handler_id="environmental.harvest",
        handler_version="1.0.0", repeat_ticks=period, max_runs=10,
    )
    metadata = {
        **state.metadata,
        NPC_PERSONAL_INITIATIVE_POLICY: True,
        NPC_NEED_SUPPLY_CHOICE_POLICY: True,
        "npc_goal_completion_v1": True,
        "npc_shared_trade_v1": True,
        "resource_roles": {"water_resource_id": "item.water", "food_resource_id": "item.food"},
        "resource_catalog": {"item.water": "drinking water", "item.food": "food"},
    }
    entities = {
        **state.entities,
        actor.id: actor,
        place.id: place,
        **({} if with_contact else {contact.id: contact.model_copy(update={"status": "retired"})}),
    }
    state = state.model_copy(update={
        "entities": entities,
        "resources": resources,
        "scheduled_events": [*state.scheduled_events, schedule],
        "metadata": metadata,
    })
    return state, ids


def test_no_goal_actors_get_a_small_deterministic_set_of_real_opportunities():
    state, ids = _state()

    goals = npc_personal_initiative_goals(state, ids["actor"], limit=8)
    repeated = npc_personal_initiative_goals(state, ids["actor"], limit=8)
    default_goals = npc_personal_initiative_goals(state, ids["actor"])

    assert 3 <= len(goals) <= 4
    assert len(default_goals) == 3
    def families(items):
        return {g.conditions[0].capability_id or g.conditions[0].kind for g in items}
    assert len(families(default_goals)) == min(3, len(families(goals)))
    assert goals == repeated
    assert all(goal.auto_complete for goal in goals)
    assert all(goal.created_tick == state.current_tick for goal in goals)
    conditions = [condition for goal in goals for condition in goal.conditions]
    assert {condition.kind for condition in conditions} >= {
        "discuss_known_topic", "inspect_known_topic", "skill_practice_minimum", "npc_action_completed",
    }
    trade, = [condition for condition in conditions if condition.capability_id == "world.action.trade.v1"]
    assert trade.argument_key == "listing_id"
    assert trade.argument_value == str(ids["listing"])

    chosen = goals[0]
    assert npc_personal_initiative_goal(state, ids["actor"], chosen.id) == chosen
    assert npc_personal_initiative_goal(state, ids["actor"], uuid4()) is None


def test_need_supply_choice_uses_personal_consumption_real_ration_and_a_known_contact():
    state, ids = _state_with_water_shortage()
    actor_id = ids["actor"]

    forecast_goal, = npc_need_supply_goals(state, actor_id)
    condition, = forecast_goal.conditions
    assert forecast_goal.title == "Consider securing drinking water before the next allotment"
    assert forecast_goal.priority == 64
    assert condition.kind == "resource_balance_minimum"
    assert condition.resource_id == "item.water"
    assert condition.quantity == Decimal("99")
    assert "current usable drinking water stock is 90" in forecast_goal.description
    assert "willing and able to share drinking water" in forecast_goal.description
    assert "does not complete this goal" in forecast_goal.description
    assert npc_need_supply_review_interval(state, actor_id) == 14 * state.calendar.day_seconds

    # A recent active pursuit suppresses ordinary personal-interest choices,
    # but a real forecasted supply gap remains visible at the normal review.
    current_goal = GoalRecord(
        id=uuid4(), owner_id=actor_id, title="Recent personal pursuit", priority=42,
        conditions=[GoalCondition(kind="entity_status", subject_id=actor_id, status="active")],
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={"goals": [current_goal]})
    assert npc_personal_initiative_goals(state, actor_id, limit=8) == ()
    choices = build_npc_goal_ignition_candidates(state, actor_id, allow_goal_less=True)
    assert forecast_goal.id in {goal.id for goal in choices}

    # Sending a question can open a voluntary reply route, but cannot satisfy
    # the actual stock threshold by itself.
    question_plan = NpcPlan(
        plan_id=uuid4(), actor_id=actor_id, goal_ids=[forecast_goal.id], revision=1,
        status="completed", created_tick=state.current_tick, updated_tick=state.current_tick,
        steps=[NpcPlanStep(
            capability_id="world.action.speak.v1",
            arguments={
                "target_ids": [str(ids["counterpart"])],
                "utterance": "Would you be willing to share some drinking water if you have any?",
                "dialogue_action": "question",
            },
        )],
        current_step=1, reason="Ask one known contact about voluntary help.", evidence_refs=[uuid4()],
    )
    review_step, = _semantic_review_steps(
        question_plan.steps,
        {
            "actor": {"id": str(actor_id), "name": "Rin"},
            "active_goals": [forecast_goal.model_dump(mode="json")],
            "known_view": {
                "entities": {str(ids["counterpart"]): {"name": "Mika"}},
                "own_inventory": {"item.water": "90"},
                "own_inventory_labels": {"item.water": "drinking water"},
            },
        },
        selected_goal_ids={forecast_goal.id},
    )
    assert review_step["conversation_semantics"]["verbatim_utterance"] == question_plan.steps[0].arguments["utterance"]
    assert review_step["conversation_semantics"]["recipients"] == [{
        "id": str(ids["counterpart"]), "name": "Mika",
    }]
    review_goal, = review_step["supporting_facts"]["selected_need_supply_goals"]
    assert review_goal["actor_safe_description"] == forecast_goal.description
    assert review_goal["resource"] == {
        "resource_id": "item.water", "readable_label": "drinking water",
        "current_usable_inventory": "90", "required_balance": "99",
    }
    after_question = state.model_copy(update={"npc_plans": [question_plan]})
    assert not npc_goal_conditions_met(after_question, forecast_goal)


def test_fresh_supply_priority_scales_with_projected_gap_and_competes_with_pursuits():
    state, ids = _state_with_water_shortage()
    actor_id = ids["actor"]
    state = state.model_copy(update={
        "metadata": {**state.metadata, NPC_NEED_SUPPLY_PRIORITY_POLICY: True},
    })

    supply_goal, = npc_need_supply_goals(state, actor_id)
    ordinary_goal, = npc_personal_initiative_goals(state, actor_id, limit=8)
    choices = build_npc_goal_ignition_candidates(state, actor_id, allow_goal_less=True)

    assert supply_goal.priority == 6  # 9 of 99 forecast units remain uncovered.
    assert ordinary_goal.priority == 42
    assert choices[0].id == ordinary_goal.id
    assert supply_goal.id in {goal.id for goal in choices}


def test_need_supply_choice_requires_a_real_route_and_new_opt_in_flag():
    state, ids = _state_with_water_shortage(with_contact=False)
    actor_id = ids["actor"]
    assert npc_need_supply_goals(state, actor_id) == ()
    assert npc_need_supply_review_interval(state, actor_id) == 14 * state.calendar.day_seconds

    disabled = state.model_copy(update={
        "metadata": {**state.metadata, NPC_NEED_SUPPLY_CHOICE_POLICY: False},
    })
    assert npc_need_supply_goals(disabled, actor_id) == ()
    assert npc_need_supply_review_interval(disabled, actor_id) is None

    sufficient = _state_with_water_shortage(stock=Decimal("99"))[0]
    assert npc_need_supply_goals(sufficient, ids["actor"]) == ()


def test_supply_forecast_matches_routine_threshold_boundaries_and_batches_repeated_units():
    day = 86_400
    critical = NeedValue(value=20, critical_below=20)
    # The routine threshold is critical_below - 10. A care action exactly on
    # the next ration tick is excluded because the environment phase runs first.
    assert _projected_background_care_units(
        critical, rate_per_day=36, duration_ticks=24_000, day_seconds=day,
    ) == 0
    assert _projected_background_care_units(
        critical, rate_per_day=36, duration_ticks=24_001, day_seconds=day,
    ) == 1
    assert _projected_background_care_units(
        critical, rate_per_day=36, duration_ticks=48_001, day_seconds=day,
    ) == 2

    # An already critical need is tended at the current routine boundary;
    # thereafter each ten-point restoration has the same integer interval.
    already_low = NeedValue(value=9, critical_below=20)
    assert _projected_background_care_units(
        already_low, rate_per_day=36, duration_ticks=1, day_seconds=day,
    ) == 1

    # Large custom periods must remain a constant-time division, not a loop
    # over every meal/action. From value 100 the first restoration is at 2.5d,
    # then every 24,000 ticks for this rate.
    duration = 2**50
    first_offset = 216_000
    repeat_offset = 24_000
    expected = 1 + (duration - first_offset - 1) // repeat_offset
    assert _projected_background_care_units(
        NeedValue(value=100, critical_below=20),
        rate_per_day=36, duration_ticks=duration, day_seconds=day,
    ) == expected


def test_local_job_application_is_a_single_eligible_choice_and_uses_the_occupation_rule():
    state, ids = _state_with_local_paid_posting()
    actor, counterpart = ids["actor"], ids["counterpart"]
    posting_id = ids["posting"]

    actor_goals = npc_personal_initiative_goals(state, actor, limit=8)
    actor_application, = [goal for goal in actor_goals if any(
        condition.capability_id == "world.action.take_job.v1" for condition in goal.conditions
    )]
    counterpart_goals = npc_personal_initiative_goals(state, counterpart, limit=8)
    assert not any(any(
        condition.capability_id == "world.action.take_job.v1" for condition in goal.conditions
    ) for goal in counterpart_goals)
    repeated, = [goal for goal in npc_personal_initiative_goals(state, actor, limit=8) if goal.id == actor_application.id]
    assert repeated == actor_application
    condition, = actor_application.conditions
    assert condition.kind == "npc_action_completed"
    assert condition.argument_key == "posting_id"
    assert condition.argument_value == str(posting_id)

    step = NpcPlanStep(
        capability_id=capability_id_for_action("take_job"),
        arguments={"posting_id": str(posting_id)},
    )
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=actor,
        ruleset_version="1.0.0",
    )
    before_selection = preflight_npc_plan_step(state, actor, step, context)
    assert before_selection.status == "rejected"
    assert before_selection.resolution.outcome.code == "npc_reference_not_known"
    assert state.work_assignments == []

    selected_state = state.model_copy(update={"goals": [*state.goals, actor_application]})
    proposal = preflight_npc_plan_step(selected_state, actor, step, context)
    assert proposal.status == "instant"
    assert len(proposal.proposed_events) == 1
    appointment = proposal.proposed_events[0]
    assert isinstance(appointment, OccupationAppointedEvent)
    assert appointment.actor_id == actor
    assert appointment.posting_id == posting_id
    assert state.work_assignments == []

    appointed = apply_event(selected_state, appointment)
    assert len(appointed.work_assignments) == 1
    assert appointed.work_assignments[0].actor_id == actor
    assert appointed.work_assignments[0].posting_id == posting_id


def test_open_application_does_not_reserve_a_slot_and_live_commit_revalidates_before_payroll():
    state, ids = _state_with_local_paid_posting()
    invited_id, second_id, posting_id = ids["actor"], ids["counterpart"], ids["posting"]
    invited_goal = npc_work_application_goal(state, invited_id)
    assert invited_goal is not None
    state = state.model_copy(update={"goals": [invited_goal]})
    selected_second = work_application_opportunity_for_posting(state, posting_id)
    assert selected_second is not None and selected_second[0] == second_id
    second_goal = selected_second[1]
    state = state.model_copy(update={"goals": [invited_goal, second_goal]})

    # Both candidates may prepare against the same snapshot. The first valid
    # appointment commits; the stale concurrent appointment cannot oversubscribe.
    take_job = NpcPlanStep(
        capability_id=capability_id_for_action("take_job"),
        arguments={"posting_id": str(posting_id)},
    )
    invited_context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=invited_id,
        ruleset_version="test.work-application.v1",
    )
    second_context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=second_id,
        ruleset_version="test.work-application.v1",
    )
    invited_proposal = preflight_npc_plan_step(state, invited_id, take_job, invited_context)
    second_proposal = preflight_npc_plan_step(state, second_id, take_job, second_context)
    assert invited_proposal.status == second_proposal.status == "instant"
    stale_invited_appointment = invited_proposal.proposed_events[0]
    second_appointment = second_proposal.proposed_events[0]

    before_resources = state.resources
    appointed = apply_event(state, second_appointment)
    assert len(appointed.work_assignments) == 1
    assignment = appointed.work_assignments[0]
    assert assignment.actor_id == second_id
    assert appointed.resources == before_resources
    with pytest.raises(InvalidEvent):
        apply_event(appointed, stale_invited_appointment)
    assert len(appointed.work_assignments) == 1

    outcomes = {row["goal_id"]: row for row in own_work_application_outcomes(appointed, second_id)}
    accepted = outcomes[str(second_goal.id)]
    assert accepted["outcome"] == "accepted"
    assert accepted["decision_state"] == "appointed"
    assert accepted["appointment"]["assignment_id"] == str(assignment.assignment_id)
    assert accepted["appointment"]["status"] == "active"
    invited_outcome, = own_work_application_outcomes(appointed, invited_id)
    assert invited_outcome["outcome"] == "blocked"
    assert "posting_full" in invited_outcome["current_blockers"]
    invited_account = next(
        account_id for account_id, account in appointed.resources.items() if account.owner_id == invited_id
    )
    invited_balance = appointed.resources[invited_account].balance

    # Appointment alone is unpaid. Only registered attendance and exact-end
    # settlement move the worker/employer balances.
    shift_start = 11 * 3_600
    at_shift = apply_event(appointed, TimeAdvancedEvent(to_tick=shift_start))
    attendance = plan_npc_attendance_start(at_shift, assignment.assignment_id)
    assert attendance is not None
    start_context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=second_id,
        ruleset_version="test.work-attendance.v1",
    )
    started = NpcAttendanceStartedEvent(
        event_id=npc_attendance_event_id(
            start_context.command_id, start_context.ruleset_version, "started", assignment.assignment_id,
        ),
        world_id=start_context.world_id,
        branch_id=start_context.branch_id,
        command_id=start_context.command_id,
        actor_id=second_id,
        ruleset_version=start_context.ruleset_version,
        attendance=attendance,
    )
    attending = apply_event(at_shift, started)
    attendance_outcome, = own_work_application_outcomes(attending, second_id)
    assert attendance_outcome["attendance"]["status"] == "in_progress"
    at_end = apply_event(attending, TimeAdvancedEvent(to_tick=attendance.ends_at_tick))
    payment = plan_npc_work_shift(at_end, assignment.assignment_id)
    assert payment is not None
    settle_context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=second_id,
        ruleset_version="test.work-attendance.v1",
    )
    settled_event = NpcAttendanceSettledEvent(
        event_id=npc_attendance_event_id(
            settle_context.command_id, settle_context.ruleset_version, "settled", assignment.assignment_id,
        ),
        world_id=settle_context.world_id,
        branch_id=settle_context.branch_id,
        command_id=settle_context.command_id,
        actor_id=second_id,
        ruleset_version=settle_context.ruleset_version,
        attendance=attendance,
        effective_tick=attendance.ends_at_tick,
        payment=payment,
    )
    settled = apply_event(at_end, settled_event)
    assert settled.npc_attendance == []
    assert sum((row.delta for row in ledger_postings(settled_event)), Decimal("0")) == 0
    assert settled.resources[invited_account].balance == invited_balance
    worker_entry, employer_entry = payment.ledger_entries
    assert settled.resources[worker_entry.account_id].balance == before_resources[worker_entry.account_id].balance + 10
    assert settled.resources[employer_entry.account_id].balance == before_resources[employer_entry.account_id].balance - 10


def test_old_revision_application_does_not_block_a_revised_posting_and_deadline_is_capped():
    state, ids = _state_with_local_paid_posting()
    invited_id, posting_id = ids["actor"], ids["posting"]
    old_goal = npc_work_application_goal(state, invited_id)
    assert old_goal is not None
    state = state.model_copy(update={"goals": [old_goal]})
    revised_posting = state.work_postings[0].model_copy(update={"revision": 2})
    revised = state.model_copy(update={"work_postings": [revised_posting]})
    selected = work_application_opportunity_for_posting(revised, posting_id)
    assert selected is not None and selected[0] == invited_id
    assert selected[1].id != old_goal.id

    short_posting = state.work_postings[0].model_copy(update={"valid_until_tick": state.current_tick + 10})
    short_window = state.model_copy(update={"work_postings": [short_posting], "goals": []})
    short_goal = npc_work_application_goal(short_window, invited_id)
    assert short_goal is not None
    assert short_goal.deadline == short_posting.valid_until_tick - 1
    personal_goals = npc_personal_initiative_goals(short_window, invited_id, limit=8)
    personal_application = next(
        goal for goal in personal_goals
        if any(condition.capability_id == "world.action.take_job.v1" for condition in goal.conditions)
    )
    assert personal_application.deadline == short_posting.valid_until_tick - 1


def test_job_application_choice_requires_a_real_matching_routine_and_funded_terms():
    state, ids = _state_with_local_paid_posting()
    actor = state.entities[ids["actor"]]
    without_routine = actor.model_copy(update={
        "components": {key: value for key, value in actor.components.items() if key != "daily_routine"},
    })
    entities = {**state.entities, actor.id: without_routine}
    no_routine = state.model_copy(update={"entities": entities})
    assert not any(
        condition.capability_id == "world.action.take_job.v1"
        for goal in npc_personal_initiative_goals(no_routine, actor.id, limit=8)
        for condition in goal.conditions
    )

    no_terms_metadata = {key: value for key, value in state.metadata.items() if key != "work_shift_terms"}
    no_terms = state.model_copy(update={"metadata": no_terms_metadata})
    assert not any(
        condition.capability_id == "world.action.take_job.v1"
        for goal in npc_personal_initiative_goals(no_terms, actor.id, limit=8)
        for condition in goal.conditions
    )


def test_work_application_history_separates_choice_blocker_silence_and_expiry():
    state, ids = _state_with_local_paid_posting()
    actor_id = ids["actor"]
    goal = npc_work_application_goal(state, actor_id)
    assert goal is not None
    assert "private_closure_kind" not in goal.model_dump(mode="json")
    assert "private_closure_note" not in goal.model_dump(mode="json")
    noticed = state.model_copy(update={"goals": [goal]})

    no_record, = own_work_application_outcomes(noticed, actor_id)
    assert no_record["outcome"] == "no_record"
    assert no_record["recorded_choice"] is None
    assert no_record["current_blockers"] == []

    actor = noticed.entities[actor_id].model_copy(update={"location_id": None})
    moved = noticed.model_copy(update={"entities": {**noticed.entities, actor_id: actor}})
    blocked, = own_work_application_outcomes(moved, actor_id)
    assert blocked["outcome"] == "blocked"
    assert "actor_not_at_workplace" in blocked["current_blockers"]
    assert blocked["recorded_choice"] is None

    expired_goal = goal.model_copy(update={"deadline": state.current_tick - 1})
    expired = state.model_copy(update={"goals": [expired_goal]})
    expired_row, = own_work_application_outcomes(expired, actor_id)
    assert expired_row["outcome"] == "expired"

    evidence_id = uuid4()
    accepted_goal = goal.model_copy(update={"status": "succeeded", "evidence_refs": [evidence_id]})
    accepted = state.model_copy(update={"goals": [accepted_goal]})
    accepted_row, = own_work_application_outcomes(accepted, actor_id)
    assert accepted_row["outcome"] == "accepted"
    assert accepted_row["recorded_choice"] == "apply"
    assert accepted_row["evidence_refs"] == [str(evidence_id)]

    abandoned_goal = goal.model_copy(update={"status": "abandoned"})
    abandoned = state.model_copy(update={"goals": [abandoned_goal]})
    abandoned_row, = own_work_application_outcomes(abandoned, actor_id)
    assert abandoned_row["outcome"] == "abandoned"
    assert abandoned_row["recorded_choice"] == "abandon_goal"

    refusal_receipt = uuid4()
    declined_goal = goal.model_copy(update={
        "status": "abandoned",
        "evidence_refs": [refusal_receipt],
        "private_closure_kind": "work_application_declined",
        "private_closure_note": "I need a schedule that leaves time for my family.",
    })
    declined = state.model_copy(update={"goals": [declined_goal]})
    declined_row, = own_work_application_outcomes(declined, actor_id)
    assert declined_row["outcome"] == "declined"
    assert declined_row["recorded_choice"] == "decline"
    assert declined_row["decline_reason"] == "I need a schedule that leaves time for my family."
    assert declined_row["evidence_refs"] == [str(refusal_receipt)]

    declined_without_reason_goal = declined_goal.model_copy(update={"private_closure_note": None})
    declined_without_reason = state.model_copy(update={"goals": [declined_without_reason_goal]})
    declined_without_reason_row, = own_work_application_outcomes(declined_without_reason, actor_id)
    assert declined_without_reason_row["outcome"] == "declined"
    assert "decline_reason" not in declined_without_reason_row


def test_work_application_blockers_do_not_reveal_employer_treasury_state():
    state, ids = _state_with_local_paid_posting()
    goal = npc_work_application_goal(state, ids["actor"])
    assert goal is not None
    employer_account_id = next(
        account_id for account_id, account in state.resources.items()
        if account.owner_id == ids["employer"] and account.resource_id == "currency.coin"
    )
    employer_account = state.resources[employer_account_id].model_copy(update={"balance": Decimal("0")})
    underfunded = state.model_copy(update={
        "goals": [goal],
        "resources": {**state.resources, employer_account_id: employer_account},
    })

    outcome, = own_work_application_outcomes(underfunded, ids["actor"])
    assert outcome["outcome"] == "no_record"
    assert "wage_not_funded" not in outcome["current_blockers"]
    assert "employer_wage_account_unavailable" not in outcome["current_blockers"]

    no_private_terms = state.model_copy(update={
        "goals": [goal],
        "metadata": {key: value for key, value in state.metadata.items() if key != "work_shift_terms"},
    })
    no_terms_outcome, = own_work_application_outcomes(no_private_terms, ids["actor"])
    assert "shift_terms_unavailable" not in no_terms_outcome["current_blockers"]
    assert "schedule_conflict" not in no_terms_outcome["current_blockers"]


def test_opted_in_standing_review_can_offer_one_job_to_selected_person_with_an_existing_goal():
    state, ids = _state_with_local_paid_posting()
    state = state.model_copy(update={
        "metadata": {**state.metadata, NPC_GOAL_CHOICE_IGNITION_POLICY: True},
    })
    actor, peer = ids["actor"], ids["counterpart"]
    existing = GoalRecord(
        id=uuid4(), owner_id=actor, title="An existing personal plan",
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={"goals": [existing]})

    application = npc_work_application_goal(state, actor)
    assert application is not None
    offered = build_npc_goal_ignition_candidates(state, actor, allow_goal_less=True)
    peer_offers = build_npc_goal_ignition_candidates(state, peer, allow_goal_less=True)
    assert offered[0] == application
    assert any(goal.id == existing.id for goal in state.goals)
    assert not any(
        condition.capability_id == "world.action.take_job.v1"
        for goal in peer_offers for condition in goal.conditions
    )
    assert build_npc_goal_ignition_candidates(state, actor, allow_goal_less=False) == ()


def test_current_personal_goal_blocks_duplicate_initiative_but_health_leaves_other_choices():
    state, ids = _state()
    candidates = npc_personal_initiative_goals(state, ids["actor"], limit=8)
    assert candidates

    live_goal = GoalRecord(
        id=uuid4(), owner_id=ids["actor"], title="A current obligation", priority=80,
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    active_state = state.model_copy(update={"goals": [live_goal]})
    assert npc_personal_initiative_goals(active_state, ids["actor"], limit=8) == ()

    stale_tick = state.current_tick + 31 * state.calendar.day_seconds
    stale_goal = live_goal.model_copy(update={
        "deadline": state.current_tick + 100 * state.calendar.day_seconds,
    })
    stale_state = state.model_copy(update={"current_tick": stale_tick, "goals": [stale_goal]})
    assert npc_personal_initiative_goals(stale_state, ids["actor"], limit=8)

    terminal = [goal.model_copy(update={
        "status": "succeeded", "evidence_refs": [uuid4()], "progress": 100,
    }) for goal in candidates]
    completed_state = state.model_copy(update={"goals": terminal})
    assert npc_personal_initiative_goals(completed_state, ids["actor"], limit=8) == ()

    no_policy = state.model_copy(update={"metadata": {}})
    assert npc_personal_initiative_goals(no_policy, ids["actor"], limit=8) == ()

    actor = state.entities[ids["actor"]]
    minor_deficit = actor.model_copy(update={
        "components": {**actor.components, "health": HealthComponent(current=92, maximum=100).model_dump(mode="json")},
    })
    minor_deficit_state = state.model_copy(update={"entities": {**state.entities, minor_deficit.id: minor_deficit}})
    assert npc_personal_initiative_goals(minor_deficit_state, ids["actor"], limit=8)

    severe_deficit = actor.model_copy(update={
        "components": {**actor.components, "health": HealthComponent(current=50, maximum=100).model_dump(mode="json")},
    })
    severe_deficit_state = state.model_copy(update={"entities": {**state.entities, severe_deficit.id: severe_deficit}})
    assert npc_personal_initiative_goals(severe_deficit_state, ids["actor"], limit=8)

    explicit_injury = actor.model_copy(update={
        "components": {**actor.components, "health": HealthComponent(
            current=92, maximum=100, injuries=[InjuryRecord(
                injury_id=uuid4(), injury_type="bruise", severity=2, started_tick=state.current_tick,
            )],
        ).model_dump(mode="json")},
    })
    explicit_injury_state = state.model_copy(update={"entities": {**state.entities, explicit_injury.id: explicit_injury}})
    assert npc_personal_initiative_goals(explicit_injury_state, ids["actor"], limit=8)

    offered = build_npc_goal_ignition_candidates(explicit_injury_state, ids["actor"], allow_goal_less=True)
    assert offered[0].conditions[0].kind == "injury_resolved"
    assert any(all(condition.kind != "injury_resolved" for condition in goal.conditions) for goal in offered)
    with_health_goal = explicit_injury_state.model_copy(update={"goals": [offered[0]]})
    assert npc_personal_initiative_goals(with_health_goal, ids["actor"], limit=8)


def test_report_candidate_is_specific_and_prior_report_suppresses_repeats():
    state, ids = _state(with_market=False)
    topic = next(record for record in state.knowledge if record.holder_id == ids["actor"])
    inspection = KnowledgeRecord(
        id=uuid4(), owner_id=ids["actor"], subject_id=ids["place"],
        claim="The earlier inspection found the shutters open.", source_refs=[topic.id],
        received_tick=state.current_tick, kind="observation", topic_inspection="discovered",
        visibility={"policy": "subject_ids", "subject_ids": [str(ids["actor"])]},
    )
    inspected = state.model_copy(update={"knowledge": [*state.knowledge, inspection]})
    goals = npc_personal_initiative_goals(inspected, ids["actor"], limit=8)
    report, = [goal for goal in goals if goal.conditions[0].kind == "report_topic_inspection"]
    assert report.counterpart_id == ids["counterpart"]
    assert report.conditions == [GoalCondition(
        kind="report_topic_inspection", subject_id=ids["actor"],
        target_id=ids["counterpart"], evidence_id=topic.id,
    )]

    prior_report = KnowledgeRecord(
        id=uuid4(), owner_id=ids["actor"], holder_id=ids["counterpart"],
        subject_id=ids["actor"], claim="I checked the shutters and they were open.",
        source_refs=[inspection.id, topic.id], received_tick=state.current_tick,
        kind="memory", visibility={"policy": "subject_ids", "subject_ids": [
            str(ids["actor"]), str(ids["counterpart"]),
        ]},
    )
    reported = inspected.model_copy(update={"knowledge": [*inspected.knowledge, prior_report]})
    reported_goals = npc_personal_initiative_goals(reported, ids["actor"], limit=8)
    assert not any(goal.conditions[0].kind in {"report_topic_inspection", "discuss_known_topic"}
                   for goal in reported_goals)


def test_skill_practice_requires_cooldown_before_a_new_candidate_period():
    state, ids = _state(with_market=False, with_topics=False)
    current = npc_personal_initiative_goals(state, ids["actor"], limit=8)
    practice, = [goal for goal in current if goal.conditions[0].kind == "skill_practice_minimum"]
    actor = state.entities[ids["actor"]]
    skills = SkillsComponent.model_validate(actor.components["skills"])
    updated_skill = skills.skills["skill.craft"].model_copy(update={"last_practiced_tick": state.current_tick})
    updated_skills = skills.model_copy(update={"skills": {"skill.craft": updated_skill}})
    entities = dict(state.entities)
    entities[actor.id] = actor.model_copy(update={
        "components": {**actor.components, "skills": updated_skills.model_dump(mode="json")},
    })
    recently_practiced = state.model_copy(update={"entities": entities})
    assert not any(goal.conditions[0].kind == "skill_practice_minimum"
                   for goal in npc_personal_initiative_goals(recently_practiced, ids["actor"], limit=8))

    after_cooldown = recently_practiced.model_copy(update={
        "current_tick": state.current_tick + NPC_PERSONAL_INITIATIVE_COOLDOWN_DAYS * state.calendar.day_seconds,
    })
    next_goals = npc_personal_initiative_goals(after_cooldown, ids["actor"], limit=8)
    next_practice, = [goal for goal in next_goals if goal.conditions[0].kind == "skill_practice_minimum"]
    assert next_practice.id != practice.id


def test_listing_opportunity_requires_the_exact_consumed_trade_step():
    state, ids = _state(with_topics=False)
    goal, = [item for item in npc_personal_initiative_goals(state, ids["actor"], limit=8)
             if item.conditions[0].capability_id == "world.action.trade.v1"]
    plan_id = uuid4()
    step = NpcPlanStep(
        capability_id="world.action.trade.v1",
        arguments={"listing_id": str(ids["listing"]), "quantity": "1"},
    )
    plan = NpcPlan(
        plan_id=plan_id, actor_id=ids["actor"], goal_ids=[goal.id], revision=1,
        status="ready", created_tick=state.current_tick, updated_tick=state.current_tick,
        next_review_tick=state.current_tick, steps=[step], current_step=0,
        attempts=0, reason="Consider the current local listing.",
    )
    planned = state.model_copy(update={"npc_plans": [plan]})
    assert not npc_goal_conditions_met(planned, goal)

    wrong_step = step.model_copy(update={"arguments": {
        "listing_id": str(uuid4()), "quantity": "1",
    }})
    wrong_plan = plan.model_copy(update={
        "status": "completed", "next_review_tick": None, "current_step": 1,
        "steps": [wrong_step], "evidence_refs": [uuid4()],
    })
    assert not npc_goal_conditions_met(planned, goal, plan_override=wrong_plan)

    completed = plan.model_copy(update={
        "status": "completed", "next_review_tick": None, "current_step": 1,
        "evidence_refs": [uuid4()],
    })
    assert npc_goal_conditions_met(planned, goal, plan_override=completed)


def test_workshop_project_can_begin_without_a_food_or_water_need():
    from world_engine.domain.components import ProductionComponent
    from world_engine.domain.npc_plans import NPC_SHARED_PRODUCTION_POLICY

    state, ids = _state(with_topics=False, with_market=False)
    actor = state.entities[ids["actor"]]
    place = state.entities[actor.location_id]
    workshop = ProductionComponent.model_validate({"recipes": [{
        "recipe_id": "work.bind_book", "duration_ticks": 240,
        "inputs": [{"resource_id": "item.paper", "quantity": 1}],
        "outputs": [{"resource_id": "item.notebook", "quantity": 1}],
        "required_skill": "skill.craft", "required_skill_level": 0,
    }]}).model_dump(mode="json")
    place = place.model_copy(update={"components": {**place.components, "production": workshop}})
    state = state.model_copy(update={
        "entities": {**state.entities, place.id: place},
        "metadata": {**state.metadata, NPC_SHARED_PRODUCTION_POLICY: True},
    })
    assert "needs" not in actor.components
    offered = npc_personal_initiative_goals(state, actor.id, limit=8)
    project, = [g for g in offered if g.conditions[0].capability_id == "world.action.produce.v1"]
    condition, = project.conditions
    assert (condition.target_id, condition.argument_key, condition.argument_value) == (
        place.id, "recipe_id", "work.bind_book",
    )
    assert state.goals == []  # an opportunity alone has no world effects


def test_interest_and_minor_forecast_can_compete_with_current_obligation():
    state, ids = _state_with_water_shortage()
    who = ids["actor"]
    responsibility = GoalRecord(
        id=uuid4(), owner_id=who, title="a current obligation", priority=80,
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={
        "metadata": state.metadata | {"npc_choice_context_v2": True, NPC_NEED_SUPPLY_PRIORITY_POLICY: True},
        "goals": [responsibility],
    })
    choices = build_npc_goal_ignition_candidates(state, who, allow_goal_less=True)
    assert {g.priority for g in choices} == {6, 42}
    assert state.goals == [responsibility]
    assert choices[0].priority == 42
    # One change to the person's situation, no story event and no forced action.
    poor, ids2 = _state_with_water_shortage(stock=Decimal("1"))
    poor = poor.model_copy(update={"metadata": state.metadata})
    assert npc_need_supply_goals(poor, ids2["actor"])[0].priority == 64
    rich, ids3 = _state_with_water_shortage(stock=Decimal("120"))
    assert not npc_need_supply_goals(rich, ids3["actor"])
    actor = state.entities[who]
    components = actor.components | {
        "need_pressure": NeedPressureComponent(rates_per_day={"water": 0, "food": 0}).model_dump(mode="json"),
    }
    exempt = state.model_copy(update={"entities": state.entities | {who: actor.model_copy(update={"components": components})}})
    assert not npc_need_supply_goals(exempt, who)


@pytest.mark.asyncio
@pytest.mark.parametrize("attempt", ["known", "another_goal", "unknown", "closed"])
async def test_application_reaches_execution_only_for_selected_visible_posting(attempt):
    from types import SimpleNamespace
    from world_engine.application.npc_planning import NpcPlanningApplication
    from world_engine.domain.models import AccessScope

    state, ids = _state_with_local_paid_posting()
    actor = ids["actor"]
    goal = npc_work_application_goal(state, actor)
    assert goal is not None
    other = GoalRecord(
        id=uuid4(), owner_id=actor, title="Speak with a neighbour",
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={"goals": [goal, other]})
    if attempt == "closed":
        state = state.model_copy(update={
            "work_postings": [state.work_postings[0].model_copy(update={"status":"closed"})],
        })

    class Models:
        async def generate(self, scope, request):
            return SimpleNamespace(normalized_output={
                "kind":"plan", "reason":"The posted hours work for me.",
                "goal_ids":[str(other.id if attempt == "another_goal" else goal.id)],
                "steps":[{"capability_id":"world.action.take_job.v1",
                          "arguments":{"posting_id":str(uuid4() if attempt == "unknown" else ids["posting"])}}],
            })

    proposal = await NpcPlanningApplication(Models()).propose(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()),
        SimpleNamespace(request_id=uuid4(), world_id=uuid4(), branch_id=uuid4()),
        state, actor, state_version=1,
    )
    if attempt=="known":
        assert proposal.status == "ready", proposal
        assert proposal.first_step_preflight.status == "instant"
        assert not state.work_assignments
    else:
        assert proposal.status == "invalid"
        assert proposal.error_code in ("invalid_npc_plan_steps", "npc_plan_goal_not_available")
