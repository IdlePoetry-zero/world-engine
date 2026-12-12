from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid5

from world_engine.application.npc_planning import NpcPlanningApplication
from world_engine.domain.components import (
    GoalRecord,
    InventoryComponent,
    InventoryLot,
    KnowledgeRecord,
    NeedPressureComponent,
    NeedsComponent,
    NeedValue,
    PlaceComponent,
    RenewableHarvestPolicy,
    RenewableHarvestRecipient,
    ScheduledEventRecord,
    SkillValue,
    SkillsComponent,
    NpcInnerStateComponent,
)
from world_engine.domain.models import AccessScope, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_goal_completion import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    build_npc_goal_ignition_candidates,
)
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_MILESTONE_POLICY,
    NPC_PLAN_REVIEW_HANDLER_ID,
    build_npc_plan_review_schedule,
)
from world_engine.domain.npc_personal_initiative import (
    NPC_NEED_SUPPLY_CHOICE_POLICY,
    NPC_NEED_SUPPLY_PRIORITY_POLICY,
    NPC_PERSONAL_INITIATIVE_POLICY,
    npc_need_supply_goals,
    npc_personal_initiative_goals,
)
from world_engine.domain.npc_plans import NPC_SHARED_TRAINING_POLICY
from world_engine.domain.occupations import (
    OccupationSource,
    WorkAssignment,
    WorkPosting,
    occupation_assignment_id,
)


_DAY = 86_400
_NAMESPACE = UUID("7313b3c8-4d09-5e65-9f91-bb0409d734d2")
_WORLD_ID = uuid5(_NAMESPACE, "world")
_BRANCH_ID = uuid5(_NAMESPACE, "branch")


def _id(name: str) -> UUID:
    return uuid5(_NAMESPACE, name)


@dataclass
class _FixedResponseModel:
    output: dict
    calls: list = None

    def __post_init__(self):
        if self.calls is None:
            self.calls = []

    async def generate(self, scope, request):
        self.calls.append(request)
        return SimpleNamespace(normalized_output=self.output, call_id="counterfactual-fixed-response")


def _opening_state(*, actor_stock: int = 120, water_rate: int = 36) -> tuple[WorldState, dict[str, UUID]]:
    """One deterministic genesis; scenario builders change only stock or need pressure."""
    player_id = _id("player")
    actor_id = _id("actor-a")
    peer_id = _id("actor-b")
    employer_id = _id("employer")
    place_id = _id("workshop")
    source_id = _id("water-source")
    actor_account_id = _id("actor-a-water")
    peer_account_id = _id("actor-b-water")
    source = OccupationSource(kind="pack", reference_id="round31-counterfactuals:shared-workshop")
    posting_id = _id("workshop-carpenter-posting")
    period = 30 * _DAY

    recipients = sorted((
        RenewableHarvestRecipient(entity_id=actor_id, account_id=actor_account_id, per_period=Decimal("90")),
        RenewableHarvestRecipient(entity_id=peer_id, account_id=peer_account_id, per_period=Decimal("90")),
    ), key=lambda row: str(row.entity_id))
    water_harvest = RenewableHarvestPolicy(
        policy_id="harvest.workshop.water",
        resource_id="item.water",
        source_account_id=source_id,
        period_ticks=period,
        per_period=Decimal("180"),
        maximum_total=Decimal("900"),
        recipients=recipients,
    )
    place = WorldEntity(
        id=place_id,
        kind="place",
        name="Shared Workshop",
        components={"place": PlaceComponent(
            place_type="region", renewable_harvests=[water_harvest],
        ).model_dump(mode="json")},
    )
    player = WorldEntity(id=player_id, kind="character", name="Player", location_id=place_id)
    common_skill = SkillsComponent(skills={"skill.craft": SkillValue(level=5)})
    common_needs = NeedsComponent(water=NeedValue(value=100, critical_below=20))
    pressure = NeedPressureComponent(rates_per_day={"water": water_rate})

    def worker(person_id: UUID, name: str, stock: int, *, recent_tags: list[str]) -> WorldEntity:
        return WorldEntity(
            id=person_id,
            kind="character",
            name=name,
            location_id=place_id,
            components={
                "public_role": "workshop carpenter",
                "skills": common_skill.model_dump(mode="json"),
                "needs": common_needs.model_dump(mode="json"),
                "need_pressure": pressure.model_dump(mode="json"),
                "inventory": InventoryComponent(lots=[InventoryLot(
                    lot_id=_id(f"{person_id}:water-lot"),
                    account_id=actor_account_id if person_id == actor_id else peer_account_id,
                    resource_id="item.water",
                    quantity=stock,
                )]).model_dump(mode="json"),
                "inner_state": NpcInnerStateComponent(
                    life_pursuit="keep useful craft knowledge alive",
                    recent_action_tags=recent_tags,
                ).model_dump(mode="json"),
            },
        )

    actor = worker(actor_id, "Rin", actor_stock, recent_tags=["repaired_the_bench"])
    peer_stock = 120
    peer = worker(peer_id, "Mika", peer_stock, recent_tags=["taught_a_neighbor"])
    employer = WorldEntity(id=employer_id, kind="organization", name="Workshop Cooperative", location_id=place_id)
    posting = WorkPosting(
        posting_id=posting_id,
        employer_id=employer_id,
        location_id=place_id,
        title="Workshop carpenter",
        slots=2,
        valid_from_tick=0,
    )
    assignments = [
        WorkAssignment(
            assignment_id=occupation_assignment_id(source, person.id, posting_id),
            actor_id=person.id,
            posting_id=posting_id,
            employer_id=employer_id,
            location_id=place_id,
            title="Workshop carpenter",
            started_tick=0,
            source=source,
        )
        for person in (actor, peer)
    ]
    harvest_schedule = ScheduledEventRecord(
        id=_id("water-harvest-schedule"),
        due_tick=period,
        phase="environment",
        handler_id="environmental.harvest",
        handler_version="1.0.0",
        repeat_ticks=period,
        max_runs=10,
    )
    metadata = {
        NPC_PERSONAL_INITIATIVE_POLICY: True,
        NPC_NEED_SUPPLY_CHOICE_POLICY: True,
        NPC_NEED_SUPPLY_PRIORITY_POLICY: True,
        NPC_GOAL_CHOICE_IGNITION_POLICY: True,
        NPC_GOAL_MILESTONE_POLICY: True,
        NPC_SHARED_TRAINING_POLICY: True,
        "npc_choice_context_v2": True,
        "resource_roles": {"water_resource_id": "item.water", "food_resource_id": "item.food"},
        "resource_catalog": {"item.water": "drinking water", "item.food": "food"},
    }
    state = WorldState(
        current_tick=0,
        player_id=player_id,
        entities={
            player_id: player,
            actor_id: actor,
            peer_id: peer,
            employer_id: employer,
            place_id: place,
        },
        resources={
            actor_account_id: ResourceAccount(resource_id="item.water", owner_id=actor_id, balance=actor_stock),
            peer_account_id: ResourceAccount(resource_id="item.water", owner_id=peer_id, balance=peer_stock),
            source_id: ResourceAccount(
                resource_id="item.water", owner_id=place_id, account_type="environmental_source", balance=0,
                credit_limit=0,
            ),
        },
        scheduled_events=[harvest_schedule],
        work_postings=[posting],
        work_assignments=assignments,
        metadata=metadata,
    )
    return state, {
        "actor": actor_id,
        "peer": peer_id,
        "player": player_id,
        "place": place_id,
        "water_account": actor_account_id,
    }


def _scenario_state(name: str) -> tuple[WorldState, dict[str, UUID]]:
    if name == "sufficient_stock":
        return _opening_state(actor_stock=120)
    if name == "minor_forecast_gap":
        return _opening_state(actor_stock=90)
    if name == "severe_shortage":
        return _opening_state(actor_stock=1)
    if name == "no_dietary_need":
        return _opening_state(actor_stock=120, water_rate=0)
    raise AssertionError(f"unknown scenario: {name}")


def _with_review(state: WorldState, actor_id: UUID):
    schedule = build_npc_plan_review_schedule(
        state, _WORLD_ID, actor_id, state.current_tick, allow_goal_less=True,
    )
    return state.model_copy(update={"scheduled_events": [*state.scheduled_events, schedule]}), schedule


def _request(actor_id: UUID, schedule_id: UUID):
    return SimpleNamespace(
        request_id=_id(f"request:{actor_id}"),
        world_id=_WORLD_ID,
        branch_id=_BRANCH_ID,
        actor_id=actor_id,
        expected_state_version=0,
        causal_subject_id=schedule_id,
        profile=SimpleNamespace(speed="balanced", depth="standard"),
    )


def _run_fixed_proposal(state: WorldState, actor_id: UUID, output: dict):
    from world_engine.domain.reducers import state_hash

    state, schedule = _with_review(state, actor_id)
    before_hash = state_hash(state)
    models = _FixedResponseModel(output)
    proposal = asyncio.run(NpcPlanningApplication(models).propose(
        AccessScope(tenant_id=_id("tenant"), user_id=_id("user")),
        _request(actor_id, schedule.id),
        state,
        actor_id,
        state_version=0,
        ruleset_version="round31-counterfactual-test",
    ))
    assert len(models.calls) == 1
    assert state_hash(state) == before_hash
    context = json.loads(models.calls[0].messages[1].content)
    return proposal, context, state


def _goal_signature(goals):
    return tuple(sorted((
        goal.title,
        tuple(sorted((
            condition.kind,
            condition.capability_id,
            condition.skill_id,
            condition.resource_id,
            str(condition.quantity) if condition.quantity is not None else None,
        ) for condition in goal.conditions)),
    ) for goal in goals))


def test_four_need_scenarios_expose_supply_only_when_the_registered_forecast_needs_it():
    observed = {}
    for name in ("sufficient_stock", "minor_forecast_gap", "severe_shortage", "no_dietary_need"):
        state, ids = _scenario_state(name)
        goals = build_npc_goal_ignition_candidates(state, ids["actor"], allow_goal_less=True)
        supply = npc_need_supply_goals(state, ids["actor"])
        training = [goal for goal in goals if goal.conditions[0].kind == "skill_practice_minimum"]
        assert len(training) == 1
        assert all(assignment.title == "Workshop carpenter" for assignment in state.work_assignments)
        assert {state.entities[row.actor_id].components["public_role"] for row in state.work_assignments} == {
            "workshop carpenter",
        }

        if name in {"minor_forecast_gap", "severe_shortage"}:
            assert len(supply) == 1
            assert supply[0].id in {goal.id for goal in goals}
            forecast = supply[0].conditions[0].quantity
            assert forecast == Decimal("99")
            observed[name] = supply[0].priority
        else:
            assert supply == ()
            assert not any(goal.conditions[0].kind == "resource_balance_minimum" for goal in goals)
            observed[name] = None

    assert observed == {
        "sufficient_stock": None,
        "minor_forecast_gap": 6,
        "severe_shortage": 64,
        "no_dietary_need": None,
    }


def test_one_fixed_model_plan_remains_selectable_across_all_four_need_scenarios():
    fixed_state, ids = _scenario_state("sufficient_stock")
    skill_goal, = [goal for goal in npc_personal_initiative_goals(fixed_state, ids["actor"])
                   if goal.conditions[0].kind == "skill_practice_minimum"]
    output = {
        "kind": "plan",
        "goal_ids": [str(skill_goal.id)],
        "steps": [{
            "capability_id": "world.action.train.v1",
            "arguments": {"skill_id": "skill.craft", "duration_ticks": 3600},
        }],
        "reason": "A short practice session fits this review.",
    }
    decisions = {}
    for name in ("sufficient_stock", "minor_forecast_gap", "severe_shortage", "no_dietary_need"):
        state, ids = _scenario_state(name)
        proposal, context, _ = _run_fixed_proposal(state, ids["actor"], output)
        assert proposal.status == "ready", proposal.message
        assert proposal.plan is not None
        assert proposal.plan.goal_ids == [skill_goal.id]
        assert proposal.plan.steps[0].capability_id == "world.action.train.v1"
        presented = {row["id"] for row in context["active_goals"]}
        assert str(skill_goal.id) in presented
        offered = next(row for row in context["active_goals"] if row["id"] == str(skill_goal.id))
        assert offered["selection_state"] == "unselected_option"
        assert not any(goal.id == skill_goal.id for goal in state.goals)
        decisions[name] = proposal.status
    assert decisions == {name: "ready" for name in (
        "sufficient_stock", "minor_forecast_gap", "severe_shortage", "no_dietary_need",
    )}


def test_a_fixed_supply_choice_is_valid_only_in_the_two_forecast_gap_scenarios():
    mild, ids = _scenario_state("minor_forecast_gap")
    supply_goal, = npc_need_supply_goals(mild, ids["actor"])
    output = {
        "kind": "plan",
        "goal_ids": [str(supply_goal.id)],
        "steps": [{
            "capability_id": "world.action.speak.v1",
            "arguments": {
                "target_ids": [str(ids["peer"])],
                "utterance": "Would you be willing to share drinking water if you can spare it?",
                "dialogue_action": "question",
            },
        }],
        "reason": "Ask a nearby coworker about voluntary help.",
    }
    results = {}
    for name in ("sufficient_stock", "minor_forecast_gap", "severe_shortage", "no_dietary_need"):
        state, ids = _scenario_state(name)
        proposal, context, _ = _run_fixed_proposal(state, ids["actor"], output)
        if name in {"minor_forecast_gap", "severe_shortage"}:
            assert proposal.status == "ready", proposal.message
            assert proposal.plan is not None and proposal.plan.goal_ids == [supply_goal.id]
            assert any(row["id"] == str(supply_goal.id) for row in context["active_goals"])
        else:
            assert proposal.status == "invalid"
            assert proposal.error_code == "npc_plan_goal_not_available"
            assert all(row["id"] != str(supply_goal.id) for row in context["active_goals"])
        results[name] = proposal.status
    assert results == {
        "sufficient_stock": "invalid",
        "minor_forecast_gap": "ready",
        "severe_shortage": "ready",
        "no_dietary_need": "invalid",
    }


def test_same_opportunity_set_with_one_changed_owned_experience_reaches_the_model():
    state, ids = _scenario_state("sufficient_stock")
    actor = state.entities[ids["actor"]]
    before_goals = npc_personal_initiative_goals(state, ids["actor"], limit=8)
    before = actor.components["inner_state"]
    changed_inner_state = NpcInnerStateComponent.model_validate(before).model_copy(update={
        "recent_action_tags": ["helped_a_neighbor_repair_a_tool"],
    })
    changed_actor = actor.model_copy(update={
        "components": {**actor.components, "inner_state": changed_inner_state.model_dump(mode="json")},
    })
    changed = state.model_copy(update={"entities": {**state.entities, actor.id: changed_actor}})
    after_goals = npc_personal_initiative_goals(changed, ids["actor"], limit=8)
    assert _goal_signature(before_goals) == _goal_signature(after_goals)

    fixed_output = {"kind": "defer", "reason": "Wait for a better moment."}
    before_proposal, before_context, _ = _run_fixed_proposal(state, ids["actor"], fixed_output)
    after_proposal, after_context, _ = _run_fixed_proposal(changed, ids["actor"], fixed_output)
    assert before_proposal.status == after_proposal.status == "defer"
    assert before_context["known_view"]["own_inner_state"]["recent_action_tags"] == ["repaired_the_bench"]
    assert after_context["known_view"]["own_inner_state"]["recent_action_tags"] == [
        "helped_a_neighbor_repair_a_tool",
    ]
    assert _goal_signature(before_goals) == _goal_signature(after_goals)
    assert state.work_assignments[0].title == state.work_assignments[1].title == "Workshop carpenter"
