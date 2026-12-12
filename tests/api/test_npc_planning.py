from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4, uuid5

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel

from world_engine.adapters.models import RoleTask, SpeedProfile, DepthProfile
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode
from world_engine.api.contracts import MessageRequest, QualityProfile
from world_engine.content import ContentCatalog
from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.content.npc_autonomy_opening import (
    NPC_AUTONOMY_PROFILE_KEY,
    NPC_AUTONOMY_LIMITED_PROFILE,
    enable_diverse_npc_autonomy,
    enable_limited_npc_autonomy,
)
from world_engine.domain.components import (
    GoalCondition, GoalRecord, GovernanceComponent, OfficeRecord, InventoryComponent, KnowledgeRecord,
    PlaceComponent, PlaceRoute, RelationObligation, RelationRecord, VisibilityScope, SkillsComponent,
)
from world_engine.domain.async_letters import AsyncLetterRecord, metadata_with_async_letters
from world_engine.domain.models import AccessScope, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_plan_review import NPC_PLAN_REVIEW_HANDLER_ID
from world_engine.domain.npc_plans import NPC_SHARED_EXPLORATION_POLICY, NpcPlan, NpcPlanStep
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.application.visibility import project_player_state
from world_engine.application.npc_continuation_context import build_npc_continuation_context
import world_engine.application.npc_planning as npc_planning_module
from world_engine.application.npc_planning import (
    NpcPlanningApplication,
    _output_schema,
    _planning_market_view,
    _rewrite_refs,
    _validate_schema_refs,
)
from world_engine.rules.contracts import IntentModel, RuleContext
from world_engine.rules.engine import RuleEngine
from world_engine.simulation.npc_capabilities import capability_id_for_action
from world_engine.simulation.npc_capabilities import NpcCapabilityRegistry, build_default_npc_capability_registry


@pytest.fixture(scope="module")
def full_state() -> WorldState:
    return ContentCatalog().build_world("modern_city", "NPC planning tests", "Test Player").state


@pytest.fixture(scope="module")
def feudal_autonomy_states():
    draft = ContentCatalog().build_world(
        "low_magic_feudal",
        "NPC planning autonomy tests",
        "Test Player",
        seed=20261121,
        population_mode="sustained",
        pack_version="2.9.0",
    )
    return (
        draft,
        enable_diverse_npc_autonomy(draft.state, world_id=draft.world_id),
        enable_limited_npc_autonomy(draft.state, world_id=draft.world_id),
    )


def _scheduled_reserve_actor(state: WorldState) -> tuple[WorldEntity, GoalRecord]:
    schedules = sorted(
        (
            schedule for schedule in state.scheduled_events
            if schedule.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
        ),
        key=lambda schedule: (schedule.due_tick, str(schedule.id)),
    )
    for schedule in schedules:
        actor_id = UUID(schedule.payload["actor_id"])
        actor = state.entities[actor_id]
        goal = next((
            goal for goal in state.goals
            if goal.owner_id == actor_id
            and goal.status == "active"
            and len(goal.conditions) == 1
            and goal.conditions[0].kind == "resource_balance_minimum"
        ), None)
        if goal is not None:
            return actor, goal
    raise AssertionError("the opt-in feudal seed must schedule a reserve-goal resident")


def _world_request(draft, actor: WorldEntity) -> MessageRequest:
    return _request(actor.id, expected_state_version="0").model_copy(update={
        "world_id": draft.world_id,
        "branch_id": draft.branch_id,
    })


def _active_actor_with_skill(state: WorldState) -> tuple[WorldEntity, str]:
    for entity in state.entities.values():
        if entity.kind not in {"character", "person"} or entity.status != "active" or entity.id == state.player_id:
            continue
        skills = SkillsComponent.model_validate(entity.components.get("skills", {}))
        if skills.skills:
            return entity, next(iter(sorted(skills.skills)))
    raise AssertionError("full catalog must include an active non-player person with a registered skill")


def _request(actor_id: UUID, *, expected_state_version: str = "7") -> MessageRequest:
    return MessageRequest(
        request_id=uuid4(),
        world_id=UUID("10000000-0000-0000-0000-000000000001"),
        branch_id=UUID("20000000-0000-0000-0000-000000000002"),
        session_id=uuid4(),
        actor_id=actor_id,
        expected_state_version=expected_state_version,
        text="GM_QUERY_MUST_NOT_ENTER_NPC_PROMPT",
        profile=QualityProfile(speed="fast", depth="standard"),
    )


def _scope() -> AccessScope:
    return AccessScope(tenant_id=uuid4(), user_id=uuid4())


def _with_goal(state: WorldState, actor_id: UUID, *, title: str = "OWN_ACTIVE_GOAL") -> tuple[WorldState, UUID]:
    goal_id = uuid4()
    raw = state.model_dump(mode="json")
    raw["goals"].append({
        "id": str(goal_id),
        "owner_id": str(actor_id),
        "title": title,
        "description": "A current personal objective.",
        "status": "active",
        "priority": 90,
        "created_tick": state.current_tick,
        "updated_tick": state.current_tick,
    })
    return WorldState.model_validate(raw), goal_id


def _profile_candidate_state(state: WorldState, actor_id: UUID):
    other_id = next(
        entity.id for entity in state.entities.values()
        if entity.kind in {"character", "person"} and entity.id not in {actor_id, state.player_id}
    )
    current = state.current_tick
    eligible = [
        GoalRecord(
            id=UUID(int=1000 + index), owner_id=actor_id,
            title=f"PROFILE_ELIGIBLE_GOAL_{index}", description="Independent synthetic objective.",
            status="active", priority=priority, created_tick=current, updated_tick=current,
        )
        for index, priority in enumerate((100, 90, 90, 80, 70, 60, 50, 40), start=1)
    ]
    hidden_place_id = UUID(int=9000)
    hidden_place = WorldEntity(
        id=hidden_place_id, kind="place", name="PROFILE_HIDDEN_PLACE_SENTINEL",
        components={"place": PlaceComponent(place_type="site").model_dump(mode="json"), "hidden": True},
    )
    excluded = [
        GoalRecord(
            id=UUID(int=1), owner_id=actor_id, title="PROFILE_HIDDEN_GOAL_SENTINEL",
            status="active", priority=100, created_tick=current, updated_tick=current,
            conditions=[GoalCondition(kind="reach_location", subject_id=actor_id, target_id=hidden_place_id)],
        ),
        GoalRecord(
            id=UUID(int=2), owner_id=actor_id, title="PROFILE_EXPIRED_GOAL_SENTINEL",
            status="active", priority=100, created_tick=current, updated_tick=current,
            deadline=current - 1,
        ),
        GoalRecord(
            id=UUID(int=3), owner_id=actor_id, title="PROFILE_PAUSED_GOAL_SENTINEL",
            status="paused", priority=100, created_tick=current, updated_tick=current,
        ),
        GoalRecord(
            id=UUID(int=4), owner_id=other_id, title="PROFILE_FOREIGN_GOAL_SENTINEL",
            status="active", priority=100, created_tick=current, updated_tick=current,
        ),
    ]
    obligation_text = "PROFILE_ACTIVE_OBLIGATION_MUST_REMAIN_VISIBLE"
    relation = RelationRecord(
        id=UUID(int=9100), from_id=actor_id, to_id=other_id, updated_tick=current,
        visibility=VisibilityScope(policy="public"),
        obligations=[RelationObligation(
            obligation_id=UUID(int=9101), kind="visit", description=obligation_text,
            beneficiary_id=other_id, due_tick=current + 10, status="active",
        )],
    )
    raw = state.model_dump(mode="json")
    raw["goals"] = [goal.model_dump(mode="json") for goal in [*eligible, *excluded]]
    raw["entities"][str(hidden_place_id)] = hidden_place.model_dump(mode="json")
    raw["relations"] = [*raw.get("relations", []), relation.model_dump(mode="json")]
    return WorldState.model_validate(raw), [goal.id for goal in eligible], [goal.id for goal in excluded], obligation_text


def _goal_prerequisite_graph(state: WorldState, actor_id: UUID):
    other_id = next(
        entity.id for entity in state.entities.values()
        if entity.kind in {"character", "person"} and entity.id not in {actor_id, state.player_id}
    )
    tick = state.current_tick
    root_a, root_b, shared, middle, future, foreign, missing = (uuid4() for _ in range(7))
    goals = [
        GoalRecord(
            id=root_a, owner_id=actor_id, title="ROOT_A", status="active", priority=100,
            created_tick=tick, updated_tick=tick,
            conditions=[GoalCondition(kind="goal_completed", target_id=shared)],
        ),
        GoalRecord(
            id=root_b, owner_id=actor_id, title="ROOT_B", status="active", priority=90,
            created_tick=tick, updated_tick=tick,
            conditions=[GoalCondition(kind="goal_completed", target_id=shared)],
        ),
        GoalRecord(
            id=shared, owner_id=actor_id, title="SHARED_PAUSED", status="paused",
            created_tick=tick, updated_tick=tick,
            conditions=[
                GoalCondition(kind="goal_completed", target_id=middle),
                GoalCondition(kind="goal_completed", target_id=future),
                GoalCondition(kind="goal_completed", target_id=foreign),
                GoalCondition(kind="goal_completed", target_id=missing),
                GoalCondition(kind="entity_status", subject_id=actor_id, status="SECRET_CONDITION_SENTINEL"),
            ],
        ),
        GoalRecord(
            id=middle, owner_id=actor_id, title="MIDDLE_PAUSED", status="paused",
            created_tick=tick, updated_tick=tick,
            conditions=[GoalCondition(kind="goal_completed", target_id=shared)],
        ),
        GoalRecord(
            id=future, owner_id=actor_id, title="FUTURE_GOAL_SENTINEL", status="active",
            created_tick=tick + 1, updated_tick=tick + 1,
        ),
        GoalRecord(
            id=foreign, owner_id=other_id, title="FOREIGN_GOAL_SENTINEL", status="paused",
            created_tick=tick, updated_tick=tick,
        ),
    ]
    # Deliberately retain one dangling prerequisite to exercise fail-closed
    # handling of a malformed/unknown edge that strict WorldState validation
    # would normally reject.
    return state.model_copy(update={"goals": goals}), (root_a, root_b, shared, middle, future, foreign, missing)


def _goal_prerequisite_fanout_state(state: WorldState, actor_id: UUID):
    tick = state.current_tick
    middle_ids = [uuid4() for _ in range(8)]
    leaf_ids = [[uuid4() for _ in range(8)] for _ in middle_ids]
    root = GoalRecord(
        id=uuid4(), owner_id=actor_id, title="FANOUT_ROOT", status="active", priority=100,
        created_tick=tick, updated_tick=tick,
        conditions=[GoalCondition(kind="goal_completed", target_id=goal_id) for goal_id in middle_ids],
    )
    middle = [
        GoalRecord(
            id=goal_id, owner_id=actor_id, title=f"FANOUT_MIDDLE_{index}", status="paused",
            created_tick=tick, updated_tick=tick,
            conditions=[GoalCondition(kind="goal_completed", target_id=target_id) for target_id in leaf_ids[index]],
        )
        for index, goal_id in enumerate(middle_ids)
    ]
    leaves = [
        GoalRecord(
            id=goal_id, owner_id=actor_id, title=f"FANOUT_LEAF_{index}", status="paused",
            created_tick=tick, updated_tick=tick,
        )
        for index, goals in enumerate(leaf_ids)
        for goal_id in goals
    ]
    raw = state.model_dump(mode="json")
    raw["goals"] = [goal.model_dump(mode="json") for goal in [root, *middle, *leaves]]
    return WorldState.model_validate(raw), set(middle_ids), {goal_id for row in leaf_ids for goal_id in row}


def _with_sentinel_knowledge(state: WorldState, actor_id: UUID, other_id: UUID) -> WorldState:
    raw = state.model_dump(mode="json")
    raw["knowledge"].extend([
        KnowledgeRecord(
            id=uuid4(), owner_id=actor_id, claim="OWN_KNOWN_FACT_SENTINEL", received_tick=state.current_tick,
            visibility=VisibilityScope(policy="private"), kind="memory",
        ).model_dump(mode="json"),
        KnowledgeRecord(
            id=uuid4(), owner_id=actor_id, claim="FUTURE_FACT_SENTINEL", received_tick=state.current_tick,
            valid_from_tick=state.current_tick + 1,
            visibility=VisibilityScope(policy="private"), kind="memory",
        ).model_dump(mode="json"),
        KnowledgeRecord(
            id=uuid4(), owner_id=actor_id, claim="AUTHOR_ONLY_FACT_SENTINEL", received_tick=state.current_tick,
            visibility=VisibilityScope(policy="author_only"), kind="memory",
        ).model_dump(mode="json"),
        KnowledgeRecord(
            id=uuid4(), owner_id=other_id, claim="OTHER_PERSON_PRIVATE_FACT_SENTINEL", received_tick=state.current_tick,
            visibility=VisibilityScope(policy="private"), kind="memory",
        ).model_dump(mode="json"),
    ])
    return WorldState.model_validate(raw)


def _with_hidden_routed_place(state: WorldState, actor_id: UUID) -> tuple[WorldState, UUID]:
    actor = state.entities[actor_id]
    origin = state.entities[actor.location_id]
    place = PlaceComponent.model_validate(origin.components["place"])
    hidden_id = uuid4()
    hidden_place = WorldEntity(
        id=hidden_id,
        kind="place",
        name="UNOBSERVED_AUTHOR_ONLY_PLACE_SENTINEL",
        components={"place": PlaceComponent(place_type="site").model_dump(mode="json"), "hidden": True},
    )
    route = PlaceRoute(
        route_id=uuid4(),
        from_place_id=origin.id,
        to_place_id=hidden_id,
        travel_ticks=600,
    )
    raw = state.model_dump(mode="json")
    raw["entities"][str(origin.id)] = origin.model_copy(update={
        "components": {
            **origin.components,
            "place": place.model_copy(update={"routes": [*place.routes, route]}).model_dump(mode="json"),
        },
    }).model_dump(mode="json")
    raw["entities"][str(hidden_id)] = hidden_place.model_dump(mode="json")
    return WorldState.model_validate(raw), hidden_id


def _plan(goal_id: UUID, skill_id: str) -> dict[str, object]:
    return {
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [{
            "capability_id": capability_id_for_action("train"),
            "arguments": {"skill_id": skill_id, "duration_ticks": 600},
        }],
        "reason": "Practice a skill relevant to the selected goal.",
    }


class FakeModels:
    def __init__(self, output: object = None, error: Exception | None = None):
        self.output = output
        self.error = error
        self.calls: list[tuple[AccessScope, object]] = []

    async def generate(self, scope: AccessScope, request):
        self.calls.append((scope, request))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(normalized_output=self.output)


class ContextualFakeModels(FakeModels):
    def __init__(self, output_factory):
        super().__init__()
        self.output_factory = output_factory

    async def generate(self, scope: AccessScope, request):
        self.calls.append((scope, request))
        self.output = self.output_factory(request)
        return SimpleNamespace(normalized_output=self.output)


@pytest.mark.asyncio
async def test_ready_plan_uses_only_the_npc_knowledge_and_returns_snapshot_bound_preflight(full_state: WorldState):
    actor, skill_id = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id)
    other = next(entity for entity in state.entities.values() if entity.kind in {"character", "person"} and entity.id not in {actor.id, state.player_id})
    state, other_goal_id = _with_goal(state, other.id, title="OTHER_NPC_GOAL_SENTINEL")
    state = _with_sentinel_knowledge(state, actor.id, other.id)
    state = state.model_copy(update={"metadata": state.metadata | {NPC_SHARED_EXPLORATION_POLICY: True}})
    request = _request(actor.id)
    models = FakeModels(_plan(goal_id, skill_id))
    original_hash = state_hash(state)
    original_tick = state.current_tick

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), request, state, actor.id,
        state_version=7,
        ruleset_version="2.6.0",
    )

    assert proposal.status == "ready"
    assert proposal.plan is not None
    assert proposal.plan.status == "ready"
    assert proposal.plan.current_step == 0
    assert proposal.plan.next_review_tick == state.current_tick
    assert proposal.plan.created_tick == proposal.plan.updated_tick == state.current_tick
    assert proposal.plan.goal_ids == [goal_id]
    assert proposal.plan.plan_id == uuid5(request.request_id, f"npc.plan.v1:{actor.id}:7")
    assert proposal.state_version == 7
    assert proposal.ruleset_version == "2.6.0"
    assert proposal.current_tick == original_tick
    assert proposal.state_hash == original_hash
    assert proposal.first_step_preflight is not None
    assert proposal.first_step_preflight.status == "interval_required"
    assert proposal.first_step_preflight.required_ticks == 600
    assert len(models.calls) == 1
    _, model_request = models.calls[0]
    assert model_request.role_task is RoleTask.NPC_DECISION
    assert model_request.profile.speed is SpeedProfile.FAST
    assert model_request.profile.depth is DepthProfile.STANDARD
    user_context = model_request.messages[1].content
    context = json.loads(user_context)
    assert context["shared_exploration_available"] is True
    assert context["shared_trade_available"] is False
    assert "OWN_ACTIVE_GOAL" in user_context
    assert "OWN_KNOWN_FACT_SENTINEL" in user_context
    assert "OTHER_NPC_GOAL_SENTINEL" not in user_context
    assert "OTHER_PERSON_PRIVATE_FACT_SENTINEL" not in user_context
    assert "FUTURE_FACT_SENTINEL" not in user_context
    assert "AUTHOR_ONLY_FACT_SENTINEL" not in user_context
    assert "GM_QUERY_MUST_NOT_ENTER_NPC_PROMPT" not in user_context
    temporal = context["known_view"]["temporal_context"]
    assert temporal["world_clock"]["tick"] == state.current_tick
    assert "world_start_description" in temporal["temporal_context"]
    own_memory = next(row for row in context["known_records"]
                      if row["claim"] == "OWN_KNOWN_FACT_SENTINEL")
    assert isinstance(context["replyable_private_messages"], list)
    assert isinstance(context["own_observations"], list)
    assert all(row["not_a_private_reply_target"] for row in context["own_observations"])
    assert own_memory["source_type"] == "prior_dialogue_or_memory"
    assert "world_start_description 是起始背景" in model_request.messages[0].content
    continuity = context["continuation_context"]["goals"]
    continuity_goal_ids = {row["goal_id"] for row in continuity}
    assert str(goal_id) in continuity_goal_ids
    assert str(other_goal_id) not in continuity_goal_ids
    assert "continuation_context.own_relationships" in model_request.messages[0].content
    allowed_goal_ids = model_request.output_schema["oneOf"][0]["properties"]["goal_ids"]["items"]["enum"]
    assert str(goal_id) in allowed_goal_ids
    assert str(other_goal_id) not in allowed_goal_ids
    own_active_ids = {
        str(goal.id) for goal in state.goals
        if goal.owner_id == actor.id and goal.status == "active" and goal.created_tick <= state.current_tick
    }
    assert set(allowed_goal_ids).issubset(own_active_ids)
    assert len(allowed_goal_ids) <= 8
    assert state.current_tick == original_tick
    assert state_hash(state) == original_hash


@pytest.mark.asyncio
async def test_semantic_review_receives_actual_prior_steps_and_condition_progress(full_state: WorldState):
    actor, skill_id = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id)
    prior_move = NpcPlanStep(
        capability_id=capability_id_for_action("move"),
        arguments={"destination_id": str(actor.location_id)},
    )
    prior_plan = NpcPlan(
        plan_id=uuid4(), actor_id=actor.id, goal_ids=[goal_id], revision=1, status="completed",
        created_tick=state.current_tick, updated_tick=state.current_tick, next_review_tick=None,
        steps=[prior_move], current_step=1, evidence_refs=[uuid4()], reason="A prior completed trip.",
    )
    state = state.model_copy(update={"npc_plans": [prior_plan]})

    def output_for(request):
        if request.role_task is RoleTask.NPC_PLAN_REVIEW:
            return {"verdict": "approve"}
        return _plan(goal_id, skill_id)

    models = ContextualFakeModels(output_for)
    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
        semantic_review_rounds=1, semantic_review_deadline=monotonic() + 5,
    )

    assert proposal.status == "ready"
    review_call = next(request for _, request in models.calls if request.role_task is RoleTask.NPC_PLAN_REVIEW)
    review_data = json.loads(review_call.messages[1].content)
    prior_goal, = review_data["prior_progress"]
    attempt, = prior_goal["prior_plan_attempts"]
    assert attempt["steps_already_taken"][0]["capability_id"] == capability_id_for_action("move")
    assert "next_step_not_yet_taken" not in attempt
    assert prior_goal["typed_conditions_available"] is False


@pytest.mark.asyncio
async def test_profile_candidate_windows_follow_depth_after_eligibility_and_stable_priority(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, eligible_ids, excluded_ids, obligation_text = _profile_candidate_state(full_state, actor.id)
    priorities = dict(zip(eligible_ids, (100, 90, 90, 80, 70, 60, 50, 40), strict=True))
    ordered_eligible_ids = sorted(
        eligible_ids,
        key=lambda goal_id: (-priorities[goal_id], True, 0, state.current_tick, str(goal_id)),
    )
    windows = {"standard": 2, "deep": 4, "exhaustive": 6}
    observed_orders = {depth: [] for depth in windows}

    for speed in ("fast", "balanced", "patient"):
        for depth, expected_count in windows.items():
            models = FakeModels({"kind": "defer", "reason": "Wait before choosing a goal."})
            request = _request(actor.id).model_copy(update={
                "profile": QualityProfile(speed=speed, depth=depth),
            })
            proposal = await NpcPlanningApplication(models).propose(
                _scope(), request, state, actor.id, state_version=7,
            )
            assert proposal.status == "defer"
            model_request = models.calls[0][1]
            context = json.loads(model_request.messages[1].content)
            active_goal_ids = [UUID(row["id"]) for row in context["active_goals"]]
            expected_ids = ordered_eligible_ids[:expected_count]

            assert active_goal_ids == expected_ids
            observed_orders[depth].append(active_goal_ids)
            assert not set(active_goal_ids).intersection(excluded_ids)
            assert str(excluded_ids[0]) not in json.dumps(context)
            assert str(excluded_ids[1]) not in json.dumps(context)
            assert str(excluded_ids[2]) not in json.dumps(context)
            assert str(excluded_ids[3]) not in json.dumps(context)
            goal_schema = model_request.output_schema["oneOf"][0]["properties"]["goal_ids"]
            assert set(goal_schema["items"]["enum"]) == {str(goal_id) for goal_id in expected_ids}
            assert goal_schema["maxItems"] == expected_count
            assert f"一至{expected_count}个" in model_request.messages[0].content
            obligations = context["own_commitments"]["known_relation_obligations"]
            assert any(row["description"] == obligation_text and row["status"] == "active" for row in obligations)

    for orders in observed_orders.values():
        assert orders[0] == orders[1] == orders[2]


@pytest.mark.asyncio
async def test_profile_causal_expansion_adds_only_bounded_actor_owned_prerequisite_edges(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, ids = _goal_prerequisite_graph(full_state, actor.id)
    root_a, root_b, shared, middle, future, foreign, missing = ids
    scope = _scope()
    observed: dict[str, tuple[dict[str, object], str, set[str]]] = {}

    for depth in ("standard", "deep", "exhaustive"):
        models = FakeModels({"kind": "defer", "reason": "Wait before choosing a goal."})
        request = _request(actor.id).model_copy(update={
            "profile": QualityProfile(speed="balanced", depth=depth),
        })
        proposal = await NpcPlanningApplication(models).propose(
            scope, request, state, actor.id, state_version=7,
        )
        assert proposal.status == "defer"
        model_request = models.calls[0][1]
        context = json.loads(model_request.messages[1].content)
        allowed = set(model_request.output_schema["oneOf"][0]["properties"]["goal_ids"]["items"]["enum"])
        observed[depth] = (context, model_request.messages[0].content, allowed)

    standard, standard_system, standard_allowed = observed["standard"]
    deep, deep_system, deep_allowed = observed["deep"]
    exhaustive, exhaustive_system, exhaustive_allowed = observed["exhaustive"]
    expected_roots = [str(root_a), str(root_b)]
    assert [row["id"] for row in standard["active_goals"]] == expected_roots
    assert standard["active_goals"] == deep["active_goals"] == exhaustive["active_goals"]
    assert standard_allowed == deep_allowed == exhaustive_allowed == set(expected_roots)
    assert "goal_prerequisite_edges" not in standard
    assert "goal_prerequisite_edges" not in standard_system

    expected_shared_edge = {
        "layer": 2,
        "dependent_goal_id": str(shared),
        "prerequisite_goal_id": str(middle),
        "prerequisite_title": "MIDDLE_PAUSED",
        "prerequisite_status": "paused",
        "prerequisite_updated_tick": state.current_tick,
    }
    assert deep["goal_prerequisite_edges"] == [expected_shared_edge]
    assert expected_shared_edge in exhaustive["goal_prerequisite_edges"]
    assert exhaustive["goal_prerequisite_edges"] == [
        expected_shared_edge,
        {
            "layer": 3,
            "dependent_goal_id": str(middle),
            "prerequisite_goal_id": str(shared),
            "prerequisite_title": "SHARED_PAUSED",
            "prerequisite_status": "paused",
            "prerequisite_updated_tick": state.current_tick,
        },
    ]
    for system in (deep_system, exhaustive_system):
        assert "goal_prerequisite_edges" in system
        assert "未列出的边不能证明不存在其他前置条件" in system
        assert "不会授权选择更多 goal_id" in system

    # Direct conditions on eligible roots remain the only candidates and are
    # byte-for-byte identical at every depth. No other condition on a deeper
    # prerequisite is copied into the explanatory edge list.
    direct_condition = standard["active_goals"][0]["conditions"][0]
    assert direct_condition["target_id"] == str(shared)
    assert direct_condition["prerequisite_status"] == "paused"
    serialized = json.dumps(exhaustive, ensure_ascii=False)
    for excluded_id in (future, foreign, missing):
        assert str(excluded_id) not in serialized
    assert "FUTURE_GOAL_SENTINEL" not in serialized
    assert "FOREIGN_GOAL_SENTINEL" not in serialized
    assert "SECRET_CONDITION_SENTINEL" not in serialized
    assert all(
        row["dependent_goal_id"] not in {str(root_a), str(root_b)}
        for row in exhaustive["goal_prerequisite_edges"]
    )


@pytest.mark.asyncio
async def test_profile_causal_expansion_stops_at_global_edge_cap_and_is_deterministic(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, middle_ids, leaf_ids = _goal_prerequisite_fanout_state(full_state, actor.id)
    profile = QualityProfile(speed="patient", depth="exhaustive")
    scope = _scope()
    contexts = []

    for _ in range(2):
        models = FakeModels({"kind": "defer", "reason": "Wait before choosing a goal."})
        request = _request(actor.id).model_copy(update={"profile": profile})
        proposal = await NpcPlanningApplication(models).propose(
            scope, request, state, actor.id, state_version=7,
        )
        assert proposal.status == "defer"
        contexts.append(json.loads(models.calls[0][1].messages[1].content))

    edges = contexts[0]["goal_prerequisite_edges"]
    assert len(edges) == 24
    assert edges == contexts[1]["goal_prerequisite_edges"]
    assert len({(row["dependent_goal_id"], row["prerequisite_goal_id"]) for row in edges}) == 24
    assert {UUID(row["dependent_goal_id"]) for row in edges}.issubset(middle_ids)
    assert {UUID(row["prerequisite_goal_id"]) for row in edges}.issubset(leaf_ids)
    assert all(row["layer"] == 2 for row in edges)


@pytest.mark.asyncio
async def test_absent_or_incomplete_profile_keeps_legacy_goal_context(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, ids = _goal_prerequisite_graph(full_state, actor.id)
    template = _request(actor.id)
    scope = _scope()

    for profile in (None, SimpleNamespace(speed="balanced")):
        request_fields = {
            "request_id": template.request_id,
            "world_id": template.world_id,
            "branch_id": template.branch_id,
            "actor_id": actor.id,
            "expected_state_version": template.expected_state_version,
        }
        if profile is not None:
            request_fields["profile"] = profile
        request = SimpleNamespace(**request_fields)
        models = FakeModels({"kind": "defer", "reason": "Wait before choosing a goal."})
        proposal = await NpcPlanningApplication(models).propose(
            scope, request, state, actor.id, state_version=7,
        )
        assert proposal.status == "defer"
        model_request = models.calls[0][1]
        context = json.loads(model_request.messages[1].content)
        assert "goal_prerequisite_edges" not in context
        assert {row["id"] for row in context["active_goals"]} == {str(ids[0]), str(ids[1])}


@pytest.mark.asyncio
async def test_profiled_planner_rejects_model_goal_excluded_from_candidate_window(full_state: WorldState):
    actor, skill_id = _active_actor_with_skill(full_state)
    state, eligible_ids, _, _ = _profile_candidate_state(full_state, actor.id)
    excluded_from_standard_window = eligible_ids[2]
    models = FakeModels(_plan(excluded_from_standard_window, skill_id))
    request = _request(actor.id).model_copy(update={
        "profile": QualityProfile(speed="fast", depth="standard"),
    })

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), request, state, actor.id, state_version=7,
    )

    assert proposal.status == "invalid"
    assert proposal.error_code == "npc_plan_goal_not_available"
    model_request = models.calls[0][1]
    context = json.loads(model_request.messages[1].content)
    assert str(excluded_from_standard_window) not in {row["id"] for row in context["active_goals"]}
    assert str(excluded_from_standard_window) not in model_request.output_schema["oneOf"][0]["properties"]["goal_ids"]["items"]["enum"]


@pytest.mark.asyncio
async def test_legacy_npc_planner_request_without_profile_keeps_eight_goal_window(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, eligible_ids, excluded_ids, obligation_text = _profile_candidate_state(full_state, actor.id)
    models = FakeModels({"kind": "defer", "reason": "Wait before choosing a goal."})
    template = _request(actor.id)
    legacy_request = SimpleNamespace(
        request_id=template.request_id,
        world_id=template.world_id,
        branch_id=template.branch_id,
        actor_id=actor.id,
        expected_state_version="7",
    )

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), legacy_request, state, actor.id, state_version=7,
    )

    assert proposal.status == "defer"
    model_request = models.calls[0][1]
    context = json.loads(model_request.messages[1].content)
    active_goal_ids = {UUID(row["id"]) for row in context["active_goals"]}
    goal_schema = model_request.output_schema["oneOf"][0]["properties"]["goal_ids"]
    assert active_goal_ids == set(eligible_ids)
    assert not active_goal_ids.intersection(excluded_ids)
    assert goal_schema["maxItems"] == 8
    assert set(goal_schema["items"]["enum"]) == {str(goal_id) for goal_id in eligible_ids}
    assert model_request.profile.speed is SpeedProfile.BALANCED
    assert model_request.profile.depth is DepthProfile.DEEP
    assert any(
        row["description"] == obligation_text and row["status"] == "active"
        for row in context["own_commitments"]["known_relation_obligations"]
    )


@pytest.mark.asyncio
async def test_replanning_prompt_contains_only_own_safe_recent_failures(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    other = next(entity for entity in full_state.entities.values()
                 if entity.kind == "character" and entity.id not in {actor.id, full_state.player_id})
    state, goal_id = _with_goal(full_state, actor.id)
    state, other_goal = _with_goal(state, other.id)
    now = state.current_tick

    def blocked(owner, goal, message, tick=now):
        return NpcPlan(
            plan_id=uuid4(), actor_id=owner, goal_ids=[goal], revision=2, status="blocked",
            created_tick=tick, updated_tick=tick, current_step=0, next_review_tick=tick + 120,
            steps=[NpcPlanStep(capability_id=capability_id_for_action("trade"),
                               arguments={"listing_id": str(uuid4()), "quantity": "1", "raw": "PRIVATE_STEP_SENTINEL"})],
            attempts=1, last_failure=message, reason="AUTHOR_PLAN_SENTINEL",
        )

    own = blocked(actor.id, goal_id, "npc_trade_insufficient_stock: PRIVATE_RULE_DETAIL")
    state = state.model_copy(update={"npc_plans": sorted([
        own,
        blocked(other.id, other_goal, "npc_trade_market_quote_changed"),
        blocked(actor.id, goal_id, "npc_trade_seller_unavailable", now - 8 * state.calendar.day_seconds),
    ], key=lambda plan: str(plan.plan_id))})
    models = FakeModels({"kind": "defer", "reason": "Wait for a delivery."})
    proposal = await NpcPlanningApplication(models).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)
    assert proposal.status == "defer"
    prompt = models.calls[0][1].messages[1].content
    assert json.loads(prompt)["own_recent_blocked_steps"] == [{
        "goal_ids": [str(goal_id)], "capability_id": "world.action.trade.v1",
        "at_tick": now, "attempts": 1, "outcome": "成交前存货已不足。",
        "failure_code": "npc_trade_insufficient_stock",
    }]
    for private in ("PRIVATE_STEP_SENTINEL", "PRIVATE_RULE_DETAIL", "AUTHOR_PLAN_SENTINEL",
                    "npc_trade_market_quote_changed", str(own.plan_id)):
        assert private not in prompt


def _repeated_search_state(full_state: WorldState, actor_id: UUID, *, count: int = 2):
    actor = full_state.entities[actor_id]
    state, goal_id = _with_goal(full_state, actor_id, title="Find and report what is happening here")
    goal = next(item for item in state.goals if item.id == goal_id)
    goal = goal.model_copy(update={
        "priority": 100,
        "conditions": [GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id=capability_id_for_action("speak"),
        )],
    })
    day = state.calendar.day_seconds
    now = state.current_tick + (94 * day if count == 7 else 100_000)
    step = NpcPlanStep(
        capability_id=capability_id_for_action("explore"),
        arguments={"place_id": str(actor.location_id), "focus": "supplies"},
    )
    plans = []
    for index in range(count):
        tick = (
            state.current_tick + index * 14 * day
            if count == 7 else now - (count - index) * 10_000
        )
        plans.append(NpcPlan(
            plan_id=uuid4(), actor_id=actor_id, goal_ids=[goal_id], revision=2,
            status="completed", created_tick=tick, updated_tick=tick, next_review_tick=None,
            steps=[step], current_step=1, attempts=0, last_failure=None,
            reason=f"Attempt {index}.", evidence_refs=[uuid4()],
        ))
    return state.model_copy(update={
        "current_tick": now,
        "goals": [goal if item.id == goal_id else item for item in state.goals],
        "npc_plans": plans,
        "metadata": state.metadata | {NPC_SHARED_EXPLORATION_POLICY: True},
    }), goal_id, step


@pytest.mark.asyncio
async def test_repeated_unproductive_search_is_visible_and_same_single_step_is_rejected(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    # Mirrors the captured seven-search, fortnightly pattern without coupling
    # this generic regression to a character or archive ID.
    state, goal_id, step = _repeated_search_state(full_state, actor.id, count=7)
    models = FakeModels({
        "kind": "plan", "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": step.capability_id, "arguments": step.arguments}],
        "reason": "Try the same place and focus again with different wording.",
    })

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )

    assert proposal.status == "invalid"
    assert proposal.error_code == "npc_plan_repeated_unproductive_step"
    system_prompt = models.calls[0][1].messages[0].content
    assert "own_recent_goal_attempts" in system_prompt
    assert "one_step_repeat_blocked=true" in system_prompt
    assert "等待新线索" in system_prompt and "加入计划" in system_prompt
    assert "换 route_id 不算新办法" in system_prompt
    context = json.loads(models.calls[0][1].messages[1].content)
    history = [row for row in context["own_recent_goal_attempts"] if row["goal_id"] == str(goal_id)]
    assert len(history) == 7
    assert all(row["completed_steps"][0]["capability_id"] == capability_id_for_action("explore") for row in history)
    assert all(row["completed_steps"][0]["arguments"]["focus"] == "supplies" for row in history)
    repetition, = [row for row in context["own_unproductive_repetitions"] if row["goal_id"] == str(goal_id)]
    assert repetition["completed_single_step_attempts"] == 7
    assert repetition["recorded_observation_result"] == "no_matching_observation_recorded"
    assert repetition["one_step_repeat_blocked"] is True


@pytest.mark.asyncio
async def test_repeated_search_can_use_new_local_evidence_or_a_different_focus(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, goal_id, original_step = _repeated_search_state(full_state, actor.id, count=2)
    place_id = actor.location_id
    new_observation = KnowledgeRecord(
        id=uuid4(), owner_id=actor.id, subject_id=place_id,
        kind="observation", claim="A newly noticed sign near the supplies.",
        received_tick=state.current_tick - 1,
    )
    with_new_evidence = state.model_copy(update={"knowledge": [*state.knowledge, new_observation]})
    same_step_models = FakeModels({
        "kind": "plan", "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": original_step.capability_id, "arguments": original_step.arguments}],
        "reason": "Recheck in light of the new observation.",
    })

    new_evidence_proposal = await NpcPlanningApplication(same_step_models).propose(
        _scope(), _request(actor.id), with_new_evidence, actor.id, state_version=7,
    )

    assert new_evidence_proposal.status == "ready"
    assert not json.loads(same_step_models.calls[0][1].messages[1].content)["own_unproductive_repetitions"]

    different_focus_models = FakeModels({
        "kind": "plan", "goal_ids": [str(goal_id)],
        "steps": [{
            "capability_id": original_step.capability_id,
            "arguments": {"place_id": str(place_id), "focus": "history"},
        }],
        "reason": "Check a distinct, registered focus.",
    })
    different_focus_proposal = await NpcPlanningApplication(different_focus_models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )
    assert different_focus_proposal.status == "ready"


def test_repeated_trip_guard_allows_a_goal_matching_followup_and_does_not_apply_to_training(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id, title="Reach the person and ask about the matter")
    goal = next(item for item in state.goals if item.id == goal_id)
    goal = goal.model_copy(update={
        "priority": 100,
        "conditions": [
            GoalCondition(kind="reach_location", subject_id=actor.id, target_id=actor.location_id),
            GoalCondition(kind="npc_action_completed", subject_id=actor.id,
                          capability_id=capability_id_for_action("speak")),
        ],
    })
    now = state.current_tick + 100_000
    destination = str(actor.location_id)
    move = NpcPlanStep(capability_id=capability_id_for_action("move"), arguments={"destination_id": destination})
    attempts = [NpcPlan(
        plan_id=uuid4(), actor_id=actor.id, goal_ids=[goal_id], revision=2, status="completed",
        created_tick=now - (index + 1) * 10_000, updated_tick=now - (index + 1) * 10_000,
        next_review_tick=None, steps=[move], current_step=1, evidence_refs=[uuid4()],
        reason="Travel step only.",
    ) for index in range(2)]
    state = state.model_copy(update={
        "current_tick": now,
        "goals": [goal if item.id == goal_id else item for item in state.goals],
        "npc_plans": attempts,
    })

    rejected = npc_planning_module._repeated_unproductive_step_rejection(
        state, actor.id, {goal_id}, [move],
    )
    speak = NpcPlanStep(
        capability_id=capability_id_for_action("speak"),
        arguments={"target_ids": [str(actor.id)]},
    )
    completed_trip = npc_planning_module._repeated_unproductive_step_rejection(
        state, actor.id, {goal_id}, [move, speak],
    )
    training = NpcPlanStep(
        capability_id=capability_id_for_action("train"),
        arguments={"skill_id": "skill.example", "duration_ticks": 600},
    )
    routine_training = npc_planning_module._repeated_unproductive_step_rejection(
        state, actor.id, {goal_id}, [training],
    )

    assert rejected is not None and rejected["prior_attempt_count"] == 2
    assert completed_trip is None
    assert routine_training is None


@pytest.mark.asyncio
async def test_conditionless_goal_reports_a_trip_as_unverified_without_inventing_a_rejection(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id, title="Identify the old object")
    goal = next(item for item in state.goals if item.id == goal_id).model_copy(update={"priority": 100})
    moved = NpcPlanStep(
        capability_id=capability_id_for_action("move"),
        arguments={"destination_id": str(actor.location_id)},
    )
    plan = NpcPlan(
        plan_id=uuid4(), actor_id=actor.id, goal_ids=[goal_id], revision=2, status="completed",
        created_tick=state.current_tick, updated_tick=state.current_tick, next_review_tick=None,
        steps=[moved], current_step=1, evidence_refs=[uuid4()], reason="Reached a place.",
    )
    state = state.model_copy(update={
        "goals": [goal if item.id == goal_id else item for item in state.goals],
        "npc_plans": [plan],
    })
    models = FakeModels({"kind": "defer", "reason": "No identifying evidence is known yet."})

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )

    assert proposal.status == "defer"
    context = json.loads(models.calls[0][1].messages[1].content)
    row, = [item for item in context["own_recent_goal_attempts"] if item["goal_id"] == str(goal_id)]
    assert row["goal_still_active"] is True
    assert row["goal_has_typed_conditions"] is False
    assert row["completed_only_movement"] is True
    assert row["goal_progress_unverified"] is True
    assert "标题和描述只是叙事目标" in models.calls[0][1].messages[0].content


def test_continuation_context_separates_taken_steps_from_verified_goal_progress(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    current = full_state.current_tick
    location_id, contact_id, hidden_contact_id, organization_id, hidden_organization_id = (
        uuid4(), uuid4(), uuid4(), uuid4(), uuid4(),
    )
    actor = actor.model_copy(update={"location_id": location_id})
    location = WorldEntity(
        id=location_id, kind="place", name="Continuation Test Place",
        components={"place": PlaceComponent(place_type="site").model_dump(mode="json")},
    )
    contact = WorldEntity(id=contact_id, kind="person", name="Known Work Contact", location_id=location_id)
    hidden_contact = WorldEntity(
        id=hidden_contact_id, kind="person", name="AUTHOR_ONLY_RELATION_SENTINEL", location_id=location_id,
    )
    governance = GovernanceComponent(
        charter="ORG_PRIVATE_CHARTER_SENTINEL",
        members=[actor.id],
        leader_id=actor.id,
        offices=[OfficeRecord(
            office_id="office.leader", title="Workshop Keeper", holder_id=actor.id,
            authority=["organization.lead"],
        )],
    )
    organization = WorldEntity(
        id=organization_id, kind="organization", name="Visible Workshop Guild", location_id=location_id,
        components={"governance": governance.model_dump(mode="json")},
    )
    hidden_organization = WorldEntity(
        id=hidden_organization_id, kind="organization", name="HIDDEN_ORG_SENTINEL", location_id=location_id,
        components={
            "hidden": True,
            "governance": GovernanceComponent(members=[actor.id]).model_dump(mode="json"),
        },
    )
    goal = GoalRecord(
        id=uuid4(), owner_id=actor.id, title="Visit and discuss the workshop",
        status="active", priority=90, created_tick=current, updated_tick=current,
        conditions=[
            GoalCondition(kind="reach_location", subject_id=actor.id, target_id=location_id),
            GoalCondition(
                kind="npc_action_completed", subject_id=actor.id, target_id=contact_id,
                capability_id=capability_id_for_action("speak"),
            ),
        ],
    )
    move = NpcPlanStep(
        capability_id=capability_id_for_action("move"),
        arguments={"destination_id": str(location_id)},
    )
    speak = NpcPlanStep(
        capability_id=capability_id_for_action("speak"),
        arguments={"target_ids": [str(contact_id)], "dialogue_action": "ordinary_speech"},
    )
    plan = NpcPlan(
        plan_id=uuid4(), actor_id=actor.id, goal_ids=[goal.id], revision=1, status="running",
        created_tick=current, updated_tick=current, next_review_tick=current + 1,
        steps=[move, speak], current_step=1, reason="UNTRUSTED_PLAN_REASON_SENTINEL",
    )
    relation = RelationRecord(
        id=uuid4(), from_id=actor.id, to_id=contact_id, label="colleague",
        dimensions={"trust": 64}, updated_tick=current,
        visibility=VisibilityScope(policy="subject_ids", subject_ids=[actor.id]),
        obligations=[RelationObligation(
            obligation_id=uuid4(), kind="deliver_material", description="A known delivery remains due.",
            beneficiary_id=contact_id, due_tick=current + 100, status="active",
        )],
    )
    hidden_relation = RelationRecord(
        id=uuid4(), from_id=actor.id, to_id=hidden_contact_id, label="AUTHOR_ONLY_RELATION_SENTINEL",
        updated_tick=current, visibility=VisibilityScope(policy="author_only"),
    )
    state = full_state.model_copy(update={
        "entities": {
            **full_state.entities,
            actor.id: actor,
            location.id: location,
            contact.id: contact,
            hidden_contact.id: hidden_contact,
            organization.id: organization,
            hidden_organization.id: hidden_organization,
        },
        "goals": [*full_state.goals, goal],
        "npc_plans": [plan],
        "relations": [*full_state.relations, relation, hidden_relation],
    })

    context = build_npc_continuation_context(state, actor.id, goal_ids={goal.id})
    goal_context, = context["goals"]
    attempt, = goal_context["prior_plan_attempts"]
    conditions = goal_context["current_conditions"]
    assert conditions[0]["satisfied_now"] is True
    assert conditions[1]["satisfied_now"] is False
    assert goal_context["verified_substantive_conditions_satisfied"] == 0
    assert [row["capability_id"] for row in attempt["steps_already_taken"]] == [capability_id_for_action("move")]
    assert attempt["next_step_not_yet_taken"]["capability_id"] == capability_id_for_action("speak")
    known_contact = next(row for row in context["own_relationships"] if row["person_id"] == str(contact_id))
    assert known_contact["active_obligations"][0]["description"] == "A known delivery remains due."
    own_guild = next(row for row in context["own_organizations"] if row["organization_id"] == str(organization_id))
    assert own_guild["is_leader"] is True
    assert own_guild["own_offices"][0]["title"] == "Workshop Keeper"
    serialized = json.dumps(context, ensure_ascii=False)
    assert "UNTRUSTED_PLAN_REASON_SENTINEL" not in serialized
    assert "AUTHOR_ONLY_RELATION_SENTINEL" not in serialized
    assert "ORG_PRIVATE_CHARTER_SENTINEL" not in serialized
    assert "HIDDEN_ORG_SENTINEL" not in serialized


@pytest.mark.asyncio
async def test_controlled_or_player_actor_is_rejected_without_model_call(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, _ = _with_goal(full_state, actor.id)
    models = FakeModels({"kind": "defer", "reason": "later"})
    app = NpcPlanningApplication(models)

    controlled = await app.propose(
        _scope(), _request(actor.id), state, actor.id,
        state_version=7, externally_controlled_actor_ids={actor.id},
    )
    assert controlled.status == "invalid"
    assert controlled.error_code == "npc_actor_externally_controlled"
    assert not models.calls

    if state.player_id is not None:
        player_request = _request(state.player_id)
        player = await app.propose(_scope(), player_request, state, state.player_id, state_version=7)
        assert player.status == "invalid"
        assert player.error_code == "npc_actor_is_player"
        assert not models.calls


@pytest.mark.asyncio
async def test_invalid_model_output_unknown_goal_capability_reference_and_extra_fields_fail_closed(full_state: WorldState):
    actor, skill_id = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id)
    request = _request(actor.id)
    invalid_outputs = [
        {**_plan(goal_id, skill_id), "surprise": True},
        {**_plan(uuid4(), skill_id)},
        {
            "kind": "plan",
            "goal_ids": [str(goal_id)],
            "steps": [{"capability_id": "world.action.hack.v1", "arguments": {}}],
            "reason": "Try an unknown action.",
        },
        {
            "kind": "plan",
            "goal_ids": [str(goal_id)],
            "steps": [{
                "capability_id": capability_id_for_action("move"),
                "arguments": {"destination_id": str(uuid4())},
            }],
            "reason": "Try an unknown target.",
        },
    ]
    for output in invalid_outputs:
        models = FakeModels(output)
        before = state_hash(state)
        proposal = await NpcPlanningApplication(models).propose(_scope(), request, state, actor.id, state_version=7)
        assert proposal.status == "invalid"
        assert proposal.plan is None
        assert proposal.error_code in {"invalid_npc_plan_output", "npc_plan_goal_not_available", "invalid_npc_plan_steps"}
        assert len(models.calls) == 1
        assert state_hash(state) == before


@pytest.mark.asyncio
async def test_rule_rejected_first_step_is_an_invalid_proposal(full_state: WorldState):
    actor, destination_id = next(
        (entity, route.to_place_id)
        for entity in full_state.entities.values()
        if entity.kind in {"character", "person"}
        and entity.status == "active"
        and entity.id != full_state.player_id
        and entity.location_id is not None
        for place in [PlaceComponent.model_validate(full_state.entities[entity.location_id].components.get("place"))]
        for route in place.routes
    )
    goal_state, goal_id = _with_goal(full_state, actor.id)
    origin = goal_state.entities[actor.location_id]
    place = PlaceComponent.model_validate(origin.components["place"])
    routes = [
        route.model_copy(update={"is_open": False}) if route.to_place_id == destination_id else route
        for route in place.routes
    ]
    raw = goal_state.model_dump(mode="json")
    raw["entities"][str(origin.id)] = origin.model_copy(update={
        "components": {
            **origin.components,
            "place": place.model_copy(update={"routes": routes}).model_dump(mode="json"),
        },
    }).model_dump(mode="json")
    state = WorldState.model_validate(raw)
    models = FakeModels({
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": capability_id_for_action("move"), "arguments": {"destination_id": str(destination_id)}}],
        "reason": "Try to travel.",
    })
    before, tick = state_hash(state), state.current_tick

    proposal = await NpcPlanningApplication(models).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)

    assert proposal.status == "invalid"
    assert proposal.error_code == "npc_plan_first_step_unavailable"
    assert len(models.calls) == 1
    route_view = json.loads(models.calls[0][1].messages[1].content)["known_routes"]
    matching = [row for row in route_view if row["destination_id"] == str(destination_id)]
    assert matching and all(not row["access_allowed_now"] for row in matching)
    assert proposal.state_hash == before
    assert state.current_tick == tick
    assert state_hash(state) == before

    policy = {"npc_record_preflight_failures_v1": True, "npc_no_same_plan_retry_v1": True}
    attempts_enabled = state.model_copy(update={"metadata": state.metadata | policy})
    planner = NpcPlanningApplication(models)
    aware = attempts_enabled.model_copy(update={
        "metadata": attempts_enabled.metadata | {"npc_choice_context_v2": True},
    })
    known = await planner.propose(_scope(), _request(actor.id), aware, actor.id, state_version=7)
    assert known.status == "invalid" and "known_routes" in known.message
    first = await planner.propose(_scope(), _request(actor.id), attempts_enabled, actor.id, state_version=7)
    assert first.status == "ready", (first.error_code, first.message)
    reason = first.first_step_preflight.resolution.outcome.code
    prior = first.plan.model_copy(update={"status": "blocked", "last_failure": reason, "attempts": 1})
    same_conditions = attempts_enabled.model_copy(update={"npc_plans": [prior]})
    repeat = await planner.propose(_scope(), _request(actor.id), same_conditions, actor.id, state_version=7)
    assert repeat.error_code == "npc_plan_first_step_unavailable"
    reopened = goal_state.model_copy(update={"metadata": goal_state.metadata | policy, "npc_plans": [prior]})
    available = await planner.propose(_scope(), _request(actor.id), reopened, actor.id, state_version=7)
    assert available.status == "ready"


@pytest.mark.asyncio
async def test_invalid_private_reply_anchor_is_rejected_even_when_preflight_failures_are_recorded(full_state: WorldState):
    from world_engine.agents.knowledge import build_agent_knowledge

    pair = next(
        (actor, recipient)
        for actor in full_state.entities.values()
        if actor.kind in {"character", "person"}
        and actor.status == "active"
        and actor.id != full_state.player_id
        and actor.location_id is not None
        for visible in build_agent_knowledge(full_state, actor.id).visible_entities
        for recipient in [full_state.entities[visible.id]]
        if recipient.kind in {"character", "person"}
        and recipient.id not in {actor.id, full_state.player_id}
        and recipient.status == "active"
        and recipient.location_id == actor.location_id
    )
    actor, recipient = pair
    state, goal_id = _with_goal(full_state, actor.id)
    observation_id, reply_id = uuid4(), uuid4()
    observation = KnowledgeRecord(
        id=observation_id,
        owner_id=actor.id,
        subject_id=actor.location_id,
        claim="The actor completed a personal inspection.",
        source_refs=[uuid4()],
        received_tick=state.current_tick,
        kind="observation",
        visibility=VisibilityScope(policy="subject_ids", subject_ids=[actor.id]),
        topic_inspection="nothing_hidden_found",
    )
    private_utterance = KnowledgeRecord(
        id=reply_id,
        owner_id=recipient.id,
        holder_id=actor.id,
        subject_id=recipient.id,
        claim="The recipient privately asked the actor to report back.",
        received_tick=state.current_tick,
        kind="memory",
        visibility=VisibilityScope(policy="subject_ids", subject_ids=[actor.id, recipient.id]),
    )
    state = state.model_copy(update={
        "knowledge": [*state.knowledge, observation, private_utterance],
        "metadata": state.metadata | {"npc_record_preflight_failures_v1": True},
    })

    def plan_for(reply_to: UUID | None) -> dict[str, object]:
        arguments: dict[str, object] = {
            "target_ids": [str(recipient.id)],
            "utterance": "I completed the inspection and can report what I found.",
        }
        if reply_to is not None:
            arguments["reply_to_memory_id"] = str(reply_to)
        return {
            "kind": "plan",
            "goal_ids": [str(goal_id)],
            "steps": [{"capability_id": capability_id_for_action("speak"), "arguments": arguments}],
            "reason": "Report the inspection to the person who asked.",
        }

    bad_models = FakeModels(plan_for(observation_id))
    bad_proposal = await NpcPlanningApplication(bad_models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )
    assert bad_proposal.status == "invalid"
    assert bad_proposal.error_code == "npc_plan_first_step_unavailable"
    assert bad_proposal.plan is None
    assert "omit reply_to_memory_id" in bad_proposal.message
    assert "own observation is not an incoming private message" in bad_proposal.message
    assert "reply_to_message_id from replyable_private_messages" in bad_proposal.message
    assert "The recipient privately asked" not in bad_proposal.message
    bad_context = json.loads(bad_models.calls[0][1].messages[1].content)
    observation_row, = [row for row in bad_context["own_observations"]
                        if row["observation_id"] == str(observation_id)]
    assert observation_row["not_a_private_reply_target"] is True
    assert observation_row["reply_to_message_id_allowed"] is False
    reply_row, = [row for row in bad_context["replyable_private_messages"]
                  if row["reply_to_message_id"] == str(reply_id)]
    assert reply_row["sender_id"] == str(recipient.id)
    assert reply_row["sender_name"] == recipient.name

    valid_reply_proposal = await NpcPlanningApplication(FakeModels(plan_for(reply_id))).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )
    assert valid_reply_proposal.status == "ready"
    assert valid_reply_proposal.first_step_preflight is not None
    assert valid_reply_proposal.first_step_preflight.status == "instant"

    new_utterance_proposal = await NpcPlanningApplication(FakeModels(plan_for(None))).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )
    assert new_utterance_proposal.status == "ready"
    assert new_utterance_proposal.first_step_preflight is not None
    assert new_utterance_proposal.first_step_preflight.status == "instant"



def test_npc_market_budget_uses_only_the_actors_cash_and_visible_listings():
    actor, other = uuid4(), uuid4()
    currency = "core.coin"
    view = {
        "market_offers": {"currency_resource_id": currency, "offers": [{
            "listing_id": str(uuid4()), "resource_id": "core.ore",
            "unit_price_minor": "6", "minimum_quantity": "1.5",
        }]},
    }
    state = WorldState(
        entities={person: WorldEntity(id=person, kind="person", name="Resident") for person in (actor, other)},
        resources={
            uuid4(): ResourceAccount(resource_id=currency, balance="8", owner_id=actor),
            uuid4(): ResourceAccount(resource_id=currency, balance="100", owner_id=other),
        },
    )
    actor_market = _planning_market_view(state, actor, view)
    other_market = _planning_market_view(state, other, view)
    assert actor_market["own_currency_balance"] == "8"
    assert not actor_market["offers"][0]["minimum_within_budget"]
    assert other_market["offers"][0]["minimum_within_budget"]
    assert actor_market["offers"] == [view["market_offers"]["offers"][0] | {
        "minimum_within_budget": False, "max_whole_units_by_cash": "1",
    }]
    assert other_market["offers"][0]["max_whole_units_by_cash"] == "16"
    view["market_offers"]["offers"][0]["unit_price_minor"] = "0"
    assert _planning_market_view(state, actor, view)["offers"][0]["max_whole_units_by_cash"] is None
    assert "minimum_within_budget" not in view["market_offers"]["offers"][0]


def test_private_gift_context_is_scoped_to_pending_participant_choices(full_state: WorldState):
    actor_id = UUID(full_state.metadata["content_index"]["other_resident_ids"][0])
    actor = full_state.entities[actor_id]
    owned_stock = npc_planning_module._own_inventory_view(full_state, actor)
    food_id = full_state.metadata["resource_roles"]["food_resource_id"]
    water_id = full_state.metadata["resource_roles"]["water_resource_id"]
    assert food_id in owned_stock and water_id in owned_stock
    assert all(isinstance(quantity, str) for quantity in owned_stock.values())
    assert all(str(account_id) not in json.dumps(owned_stock) for account_id in full_state.resources)

    incoming = {
        "gift_id": str(uuid4()), "giver_id": str(uuid4()), "recipient_id": str(actor_id),
        "place_id": str(actor.location_id), "resource_id": water_id, "quantity": "2",
        "offered_tick": "0", "expires_at_tick": "100", "revision": 1, "status": "pending",
        "expired": False, "can_accept": True, "can_decline": True, "can_withdraw": False,
    }
    terminal = incoming | {
        "gift_id": str(uuid4()), "status": "accepted", "can_accept": False, "can_decline": False,
    }
    unrelated = incoming | {
        "gift_id": str(uuid4()), "recipient_id": str(uuid4()), "can_accept": False,
        "can_decline": False, "can_withdraw": False,
    }
    unrelated_terminal = unrelated | {"status": "accepted", "resolved_tick": "12", "revision": 2}
    pending = npc_planning_module._planning_private_gifts(
        {"own_private_gifts": [terminal, unrelated, incoming]}, actor_id=actor_id, limit=16,
    )
    assert pending == [{key: value for key, value in incoming.items()}]
    outcomes = npc_planning_module._planning_private_gift_outcomes(
        {"own_private_gifts": [terminal, unrelated_terminal, incoming]}, actor_id=actor_id, limit=16,
    )
    assert outcomes == [{
        key: terminal[key]
        for key in (
            "gift_id", "giver_id", "recipient_id", "resource_id", "quantity",
            "offered_tick", "resolved_tick", "revision", "status",
        )
        if key in terminal
    } | {"transfer_confirmed": True, "actual_quantity": terminal["quantity"]}]
    gift_risk = npc_planning_module._planning_gift_risk(full_state, actor)
    assert any(row["resource_id"] == water_id and row["need"] == "water" for row in gift_risk)

    request = npc_planning_module._model_request(
        _request(actor_id),
        uuid4(), uuid4(), uuid4(),
        {
            "actor": {"id": str(actor_id), "name": actor.name},
            "known_view": {
                "own_promises": [], "own_private_gifts": pending,
                "own_recent_private_gift_outcomes": outcomes,
                "own_gift_risk": gift_risk,
                "own_inventory": owned_stock, "entities": {},
            },
            "active_goals": [],
        },
        {uuid4()},
        build_default_npc_capability_registry(),
    )
    system_prompt = request.messages[0].content
    assert "world.action.offer_private_gift.v1" in system_prompt
    assert "world.action.resolve_private_gift.v1" in system_prompt
    assert "can_accept=true" in system_prompt and "FIFO" in system_prompt
    assert "own_recent_private_gift_outcomes" in system_prompt and "transfer_confirmed=true" in system_prompt
    assert "own_gift_risk" in system_prompt and "不是固定储备禁令" in system_prompt
    model_context = json.loads(request.messages[1].content)
    assert model_context["known_view"]["own_private_gifts"] == pending
    assert model_context["known_view"]["own_recent_private_gift_outcomes"] == outcomes
    assert model_context["known_view"]["own_gift_risk"] == gift_risk
    capability_ids = {
        action["properties"]["capability_id"]["const"]
        for action in request.output_schema["oneOf"][0]["properties"]["steps"]["items"]["oneOf"]
    }
    assert {
        "world.action.offer_private_gift.v1", "world.action.resolve_private_gift.v1",
    }.issubset(capability_ids)


@pytest.mark.asyncio
async def test_ordinary_npc_plan_review_gets_sealed_mail_and_optional_known_pickup_route(full_state: WorldState):
    actor, _skill_id = _active_actor_with_skill(full_state)
    assert actor.location_id is not None
    other = next(
        entity for entity in full_state.entities.values()
        if entity.kind in {"character", "person"} and entity.id not in {actor.id, full_state.player_id}
    )
    state, _goal_id = _with_goal(full_state, actor.id)
    incoming = AsyncLetterRecord(
        letter_id=uuid4(), sender_id=other.id, sender_name=other.name,
        recipient_id=actor.id, origin_place_id=actor.location_id,
        delivery_method="registered_contact", delivery_channel="private-mail",
        text="UNREAD_PLAN_REVIEW_BODY_SENTINEL", sent_tick=state.current_tick,
        delivered_tick=state.current_tick, last_event_id=uuid4(),
    )
    outgoing = AsyncLetterRecord(
        letter_id=uuid4(), sender_id=actor.id, sender_name=actor.name,
        recipient_id=other.id, origin_place_id=actor.location_id,
        delivery_method="local_pickup", delivery_place_id=actor.location_id,
        text="OWN_SENT_LETTER_BODY_SENTINEL", sent_tick=state.current_tick,
        last_event_id=uuid4(),
    )
    replied_parent_id, delivered_reply_id = uuid4(), uuid4()
    replied_parent = AsyncLetterRecord(
        letter_id=replied_parent_id, sender_id=actor.id, sender_name=actor.name,
        recipient_id=other.id, origin_place_id=actor.location_id,
        delivery_method="local_pickup", delivery_place_id=actor.location_id,
        text="OWN_REPLIED_LETTER_BODY_SENTINEL", sent_tick=state.current_tick,
        delivered_tick=state.current_tick, read_tick=state.current_tick,
        reply_letter_id=delivered_reply_id, revision=4, last_event_id=uuid4(),
    )
    delivered_reply = AsyncLetterRecord(
        letter_id=delivered_reply_id, sender_id=other.id, sender_name=other.name,
        recipient_id=actor.id, origin_place_id=actor.location_id,
        delivery_method="registered_contact", delivery_channel="private-mail",
        text="DELIVERED_UNREAD_REPLY_BODY_SENTINEL", sent_tick=state.current_tick,
        delivered_tick=state.current_tick, reply_to_letter_id=replied_parent_id,
        last_event_id=uuid4(),
    )
    state = state.model_copy(update={
        "metadata": metadata_with_async_letters(
            state.metadata, [incoming, outgoing, replied_parent, delivered_reply],
        ),
    })
    models = FakeModels({"kind": "defer", "reason": "I will finish what I am doing first."})

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7,
    )

    assert proposal.status == "defer"
    context = json.loads(models.calls[0][1].messages[1].content)
    system_prompt = models.calls[0][1].messages[0].content
    known_view = context["known_view"]
    letter_rows = {row["letter_id"]: row for row in known_view["private_letters"]}
    unread_row = letter_rows[str(incoming.letter_id)]
    own_row = letter_rows[str(outgoing.letter_id)]
    assert unread_row["sealed"] is True and unread_row["can_read"] is True
    assert "text" not in unread_row
    assert own_row["text"] == outgoing.text
    reply_row = letter_rows[str(delivered_reply.letter_id)]
    replied_parent_row = letter_rows[str(replied_parent.letter_id)]
    assert replied_parent_row["reply_received"] is True
    assert "reply_text" not in replied_parent_row
    assert reply_row["sealed"] is True and reply_row["can_read"] is True
    assert "text" not in reply_row
    opportunities = known_view["mail_check_opportunities"]
    opportunity, = [row for row in opportunities if row["letter_id"] == str(outgoing.letter_id)]
    assert opportunity["known_pickup_place_id"] == str(actor.location_id)
    assert opportunity["reply_status"] == "unknown_until_checked"
    assert opportunity["next_step"] == {"already_here": True}
    request_text = json.dumps([message.content for message in models.calls[0][1].messages], ensure_ascii=False)
    assert incoming.text not in request_text
    assert delivered_reply.text not in request_text
    assert "unknown_until_checked" in system_prompt
    assert "next_step 的 to_place_id 和 route_id" in system_prompt
    assert "可继续手头事情、暂不去或不追问" in system_prompt


@pytest.mark.parametrize("pack_id", ["low_magic_feudal", "modern_city", "long_life_cultivation"])
def test_npc_planner_receives_pack_questions_and_its_own_living_intention(pack_id: str):
    state = attach_living_world_v2(
        ContentCatalog().build_world(pack_id, "Planner profile test", "Player").state,
        spotlight_limit=2,
    )
    actor = next(
        entity for entity in sorted(state.entities.values(), key=lambda row: str(row.id))
        if entity.kind in {"character", "person"} and entity.id != state.player_id
        and "inner_state" in entity.components
    )
    profile = npc_planning_module._living_world_profile_context(state)
    inner = npc_planning_module._planning_inner_state(actor)

    assert profile is not None and profile["regional_questions"] and profile["growth_tracks"]
    assert inner is not None and inner["life_pursuit"]
    assert inner["life_pursuit"] in state.metadata["living_world_profile"]["life_pursuits"]
    assert set(profile["special_ability_policy_ids"]) == set(
        state.metadata["living_world_profile"]["special_ability_policy_ids"]
    )


@pytest.mark.asyncio
async def test_pack_profile_and_private_inner_state_reach_npc_planner_prompt():
    state = attach_living_world_v2(
        ContentCatalog().build_world("long_life_cultivation", "Planner prompt test", "Player").state,
        spotlight_limit=2,
    )
    actor = next(
        entity for entity in sorted(state.entities.values(), key=lambda row: str(row.id))
        if entity.kind in {"character", "person"} and entity.id != state.player_id
        and "inner_state" in entity.components
    )
    state, _goal_id = _with_goal(state, actor.id)
    models = FakeModels({"kind": "defer", "reason": "I will decide after more observation."})

    await NpcPlanningApplication(models).propose(
        _scope(), _request(actor.id), state, actor.id, state_version=7, ruleset_version="2.6.0",
    )

    context = json.loads(models.calls[0][1].messages[1].content)
    system_prompt = models.calls[0][1].messages[0].content
    profile = context["known_view"]["living_world_profile"]
    inner = context["known_view"]["own_inner_state"]
    assert profile["regional_questions"] and profile["growth_tracks"]
    assert profile["special_ability_policy_ids"] == state.metadata["living_world_profile"]["special_ability_policy_ids"]
    assert inner["life_pursuit"] == actor.components["inner_state"]["life_pursuit"]
    assert "不是人物已完成的经历、既定剧情或必选任务" in system_prompt
    assert "可因新经历而改变想法" in system_prompt


@pytest.mark.asyncio
async def test_npc_planner_uses_only_own_receipt_grounded_job_application_history(full_state: WorldState):
    actor_id, other_id = map(UUID, full_state.metadata["content_index"]["other_resident_ids"][:2])
    state, _active_goal_id = _with_goal(full_state, actor_id)
    own_posting_id, other_posting_id = uuid4(), uuid4()

    def completed_application(owner_id: UUID, posting_id: UUID) -> GoalRecord:
        return GoalRecord(
            id=uuid4(), owner_id=owner_id, title="Consider a registered work posting",
            status="succeeded", priority=42, created_tick=state.current_tick, updated_tick=state.current_tick,
            evidence_refs=[uuid4()],
            conditions=[GoalCondition(
                kind="npc_action_completed", subject_id=owner_id,
                capability_id="world.action.take_job.v1", argument_key="posting_id",
                argument_value=str(posting_id),
            )],
        )

    own_goal = completed_application(actor_id, own_posting_id)
    other_goal = completed_application(other_id, other_posting_id)
    own_decline = GoalRecord(
        id=uuid4(), owner_id=actor_id, title="Consider another registered posting",
        status="abandoned", priority=42, created_tick=state.current_tick, updated_tick=state.current_tick,
        private_closure_kind="work_application_declined",
        private_closure_note="I am staying near my family this month.",
        evidence_refs=[uuid4()],
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id="world.action.take_job.v1", argument_key="posting_id",
            argument_value=str(uuid4()),
        )],
    )
    other_decline = GoalRecord(
        id=uuid4(), owner_id=other_id, title="Another resident's private refusal",
        status="abandoned", priority=42, created_tick=state.current_tick, updated_tick=state.current_tick,
        private_closure_kind="work_application_declined",
        private_closure_note="OTHER_RESIDENT_PRIVATE_REASON_SENTINEL",
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=other_id,
            capability_id="world.action.take_job.v1", argument_key="posting_id",
            argument_value=str(uuid4()),
        )],
    )
    state = state.model_copy(update={"goals": [*state.goals, own_goal, other_goal, own_decline, other_decline]})
    models = FakeModels({"kind": "defer", "reason": "I have not decided on another task."})

    await NpcPlanningApplication(models).propose(
        _scope(), _request(actor_id), state, actor_id, state_version=7,
    )

    context = json.loads(models.calls[0][1].messages[1].content)
    outcomes = context["known_view"]["own_work_application_outcomes"]
    accepted_row = next(row for row in outcomes if row["goal_id"] == str(own_goal.id))
    assert accepted_row == {
        "goal_id": str(own_goal.id),
        "posting_id": str(own_posting_id),
        "posting_title": own_goal.title,
        "outcome": "accepted",
        "decision_state": "appointment_record_missing",
        "recorded_goal_status": "succeeded",
        "recorded_choice": "apply",
        "deadline_tick": None,
        "evidence_refs": [str(own_goal.evidence_refs[0])],
        "current_blockers": [],
    }
    own_decline_row = next(row for row in outcomes if row["goal_id"] == str(own_decline.id))
    assert own_decline_row["outcome"] == "declined"
    assert own_decline_row["recorded_choice"] == "decline"
    assert own_decline_row["decline_reason"] == "I am staying near my family this month."
    assert all(row["goal_id"] != str(other_decline.id) for row in outcomes)
    system_prompt = models.calls[0][1].messages[0].content
    assert "accepted 表示 take_job 已获规则确认" in system_prompt
    assert "current_blockers 是当前可观察的阻碍，不证明人物拒绝" in system_prompt
    assert str(other_posting_id) not in json.dumps(context)
    assert "OTHER_RESIDENT_PRIVATE_REASON_SENTINEL" not in json.dumps(context)


@pytest.mark.asyncio
async def test_npc_planner_can_explicitly_decline_its_own_work_notice(full_state: WorldState):
    actor_id = UUID(full_state.metadata["content_index"]["other_resident_ids"][0])
    state, _ = _with_goal(full_state, actor_id)
    posting_id = uuid4()
    goal = GoalRecord(
        id=uuid4(), owner_id=actor_id, title="Consider a workshop posting",
        description="A local workshop invitation is available to consider.",
        priority=42, created_tick=state.current_tick, updated_tick=state.current_tick,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id="world.action.take_job.v1", argument_key="posting_id",
            argument_value=str(posting_id),
        )],
    )
    state = state.model_copy(update={"goals": [*state.goals, goal]})
    models = FakeModels({
        "kind": "decline_work_application",
        "goal_id": str(goal.id),
        "reason": "The evening hours conflict with caring for my child.",
    })

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor_id), state, actor_id, state_version=7,
    )

    assert proposal.status == "declined"
    assert proposal.declined_goal_id == goal.id
    assert proposal.decline_reason == "The evening hours conflict with caring for my child."
    output_schema = models.calls[0][1].output_schema
    decline_option = next(option for option in output_schema["oneOf"]
                          if option["properties"]["kind"].get("const") == "decline_work_application")
    assert decline_option["required"] == ["kind", "goal_id"]
    assert str(goal.id) in decline_option["properties"]["goal_id"]["enum"]
    assert "reason 可省略" in models.calls[0][1].messages[0].content


@pytest.mark.asyncio
async def test_npc_planner_cannot_decline_another_persons_work_notice(full_state: WorldState):
    actor_id, other_id = map(UUID, full_state.metadata["content_index"]["other_resident_ids"][:2])
    state, _ = _with_goal(full_state, actor_id)
    other_goal = GoalRecord(
        id=uuid4(), owner_id=other_id, title="Another resident's job notice",
        created_tick=state.current_tick, updated_tick=state.current_tick,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=other_id,
            capability_id="world.action.take_job.v1", argument_key="posting_id",
            argument_value=str(uuid4()),
        )],
    )
    state = state.model_copy(update={"goals": [*state.goals, other_goal]})
    models = FakeModels({"kind": "decline_work_application", "goal_id": str(other_goal.id)})

    proposal = await NpcPlanningApplication(models).propose(
        _scope(), _request(actor_id), state, actor_id, state_version=7,
    )

    assert proposal.status == "invalid"
    assert proposal.error_code == "npc_plan_goal_not_available"
    assert str(other_goal.id) not in json.dumps(models.calls[0][1].output_schema)


@pytest.mark.asyncio
async def test_npc_planner_can_offer_and_accept_a_private_gift_through_registered_actions(full_state: WorldState):
    giver = None
    selected_stock = None
    for resident_text in full_state.metadata["content_index"]["other_resident_ids"]:
        candidate = full_state.entities[UUID(resident_text)]
        if candidate.location_id is None or candidate.status != "active":
            continue
        try:
            inventory = InventoryComponent.model_validate(candidate.components.get("inventory"))
        except (TypeError, ValueError):
            continue
        selected_stock = next((
            (lot, full_state.resources.get(lot.account_id)) for lot in inventory.lots
            if lot.expiry_tick is None or lot.expiry_tick > full_state.current_tick
        ), None)
        if selected_stock is not None:
            lot, account = selected_stock
            if account is not None and account.owner_id == candidate.id and account.balance > 0:
                giver = candidate
                break
    assert giver is not None and selected_stock is not None
    lot, account = selected_stock
    assert account is not None
    quantity = min(Decimal("1"), lot.quantity, account.balance)
    assert quantity > 0

    recipient_id = next(
        entity.id for entity in npc_planning_module.build_agent_knowledge(full_state, giver.id).visible_entities
        if entity.kind in {"character", "person"} and entity.id != full_state.player_id
        and full_state.entities[entity.id].status == "active"
    )
    offer_goal_id = uuid4()
    offer_goal = GoalRecord(
        id=offer_goal_id, owner_id=giver.id, title="Offer a private gift",
        description="Choose whether to offer this item to the person here.",
        status="active", priority=100, created_tick=full_state.current_tick, updated_tick=full_state.current_tick,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=giver.id,
            target_id=recipient_id,
            capability_id="world.action.offer_private_gift.v1",
        )],
    )
    raw = full_state.model_dump(mode="json")
    raw["goals"] = [
        row for row in raw["goals"] if row["owner_id"] != str(giver.id)
    ] + [offer_goal.model_dump(mode="json")]
    state = WorldState.model_validate(raw)
    offer_output = {
        "kind": "plan", "goal_ids": [str(offer_goal_id)],
        "steps": [{
            "capability_id": "world.action.offer_private_gift.v1",
            "arguments": {
                "recipient_id": str(recipient_id),
                "resource_id": lot.resource_id,
                "quantity": format(quantity, "f"),
            },
        }],
        "reason": "Make a voluntary, explicitly sized offer from my own stock.",
    }
    offer_models = FakeModels(offer_output)
    offer_proposal = await NpcPlanningApplication(offer_models).propose(
        _scope(), _request(giver.id), state, giver.id, state_version=7,
    )
    assert offer_proposal.status == "ready", (offer_proposal.error_code, offer_proposal.message)
    assert offer_proposal.first_step_preflight is not None
    assert offer_proposal.first_step_preflight.resolution.outcome.code == "private_gift_offered"
    offer_event, = offer_proposal.first_step_preflight.proposed_events
    assert isinstance(offer_event, PrivateGiftChangedEvent)
    assert offer_event.offer.status == "pending" and offer_event.transfer is None
    assert state_hash(state) == offer_proposal.state_hash

    offered_state = apply_event(state, offer_event)
    gift = offered_state.private_gifts[0]
    response_goal_id = uuid4()
    response_goal = GoalRecord(
        id=response_goal_id, owner_id=recipient_id, title="Decide whether to accept the gift",
        description="You can accept or decline the current private gift.",
        status="active", priority=100, created_tick=offered_state.current_tick,
        updated_tick=offered_state.current_tick,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=recipient_id,
            capability_id="world.action.resolve_private_gift.v1",
            argument_key="gift_id", argument_value=str(gift.gift_id),
        )],
    )
    offered_raw = offered_state.model_dump(mode="json")
    offered_raw["goals"] = [
        row for row in offered_raw["goals"] if row["owner_id"] != str(recipient_id)
    ] + [response_goal.model_dump(mode="json")]
    offered_state = WorldState.model_validate(offered_raw)
    accept_output = {
        "kind": "plan", "goal_ids": [str(response_goal_id)],
        "steps": [{
            "capability_id": "world.action.resolve_private_gift.v1",
            "arguments": {
                "gift_id": str(gift.gift_id), "expected_revision": gift.revision,
                "operation": "accept",
            },
        }],
        "reason": "I choose to accept the live offer at our current place.",
    }
    accept_models = FakeModels(accept_output)
    accept_proposal = await NpcPlanningApplication(accept_models).propose(
        _scope(), _request(recipient_id, expected_state_version="8"), offered_state, recipient_id, state_version=8,
    )
    assert accept_proposal.status == "ready", (accept_proposal.error_code, accept_proposal.message)
    assert accept_proposal.first_step_preflight is not None
    assert accept_proposal.first_step_preflight.resolution.outcome.code == "private_gift_accepted"
    context = json.loads(accept_models.calls[0][1].messages[1].content)
    visible_gift, = context["known_view"]["own_private_gifts"]
    assert visible_gift["gift_id"] == str(gift.gift_id) and visible_gift["can_accept"] is True
    assert "source_account_id" not in json.dumps(visible_gift)
    accepted_event, = accept_proposal.first_step_preflight.proposed_events
    assert isinstance(accepted_event, PrivateGiftChangedEvent)
    assert accepted_event.transfer is not None
    assert accepted_event.transfer.quantity == quantity
    settled = apply_event(offered_state, accepted_event)
    source_account_id = gift.source_account_id
    assert settled.resources[source_account_id].balance == offered_state.resources[source_account_id].balance - quantity
    assert settled.private_gifts[0].status == "accepted"
    giver_projection = project_player_state(settled.model_dump(mode="json"), str(giver.id))
    recipient_projection = project_player_state(settled.model_dump(mode="json"), str(recipient_id))
    outsider_projection = project_player_state(settled.model_dump(mode="json"), str(state.player_id))
    for actor_id, projection in ((giver.id, giver_projection), (recipient_id, recipient_projection)):
        outcome, = npc_planning_module._planning_private_gift_outcomes(
            projection, actor_id=actor_id, limit=16,
        )
        assert outcome["gift_id"] == str(gift.gift_id)
        assert outcome["status"] == "accepted" and outcome["transfer_confirmed"] is True
        assert outcome["actual_quantity"] == format(quantity, "f")
    assert not npc_planning_module._planning_private_gift_outcomes(
        outsider_projection, actor_id=state.player_id, limit=16,
    )


@pytest.mark.asyncio
async def test_whole_order_must_fit_known_balance_even_when_blocked_attempts_are_recorded(feudal_autonomy_states):
    draft, initial, _ = feudal_autonomy_states
    actor, goal = _scheduled_reserve_actor(initial)
    state = initial.model_copy(update={"metadata": initial.metadata | {"npc_record_preflight_failures_v1": True}})
    before = state_hash(state)
    models = FakeModels({"kind": "defer", "reason": "Check the current quote."})
    planner = NpcPlanningApplication(models)

    async def consider():
        return await planner.propose(
            _scope(), _world_request(draft, actor), state, actor.id,
            state_version=0, ruleset_version=draft.ruleset_version,
        )

    assert (await consider()).status == "defer"
    known = json.loads(models.calls[-1][1].messages[1].content)["known_view"]
    choice = next(c for c in known["preflighted_reserve_purchase_choices"] if c["goal_id"] == str(goal.id))
    offer = next(o for o in known["market_offers"]["offers"] if o["listing_id"] == choice["arguments"]["listing_id"])
    assert offer["minimum_within_budget"]
    limit = int(offer["max_whole_units_by_cash"])
    assert limit == Decimal(known["market_offers"]["own_currency_balance"]) // int(offer["unit_price_minor"])
    for extra in (1, 3, 6):
        models.output = {
            "kind": "plan", "goal_ids": [str(goal.id)],
            "steps": [{"capability_id": choice["capability_id"],
                       "arguments": choice["arguments"] | {"quantity": str(limit + extra)}}],
            "reason": "Try to cover the entire deficit.",
        }
        result = await consider()
        assert result.status == "invalid" and result.error_code == "npc_plan_first_step_unavailable"
        assert "total price" in result.message
    models.output["steps"][0]["arguments"] = choice["arguments"]
    assert (await consider()).status == "ready"
    assert state_hash(state) == before


@pytest.mark.asyncio
async def test_diverse_profile_offers_current_preflighted_reserve_purchase_and_can_defer(feudal_autonomy_states):
    draft, diverse_state, _ = feudal_autonomy_states
    actor, goal = _scheduled_reserve_actor(diverse_state)
    models = FakeModels({"kind": "defer", "reason": "I will wait."})
    before = state_hash(diverse_state)

    proposal = await NpcPlanningApplication(models).propose(
        _scope(),
        _world_request(draft, actor),
        diverse_state,
        actor.id,
        state_version=0,
        ruleset_version=draft.ruleset_version,
    )

    assert proposal.status == "defer"
    assert len(models.calls) == 1
    context = json.loads(models.calls[0][1].messages[1].content)
    known_view = context["known_view"]
    choices = known_view["preflighted_reserve_purchase_choices"]
    assert 1 <= len(choices) <= 4
    choice = next(row for row in choices if row["goal_id"] == str(goal.id))
    assert choice["capability_id"] == capability_id_for_action("trade")
    assert set(choice) == {"goal_id", "capability_id", "arguments"}
    assert set(choice["arguments"]) == {"listing_id", "quantity"}
    offer = next(
        row for row in known_view["market_offers"]["offers"]
        if row["listing_id"] == choice["arguments"]["listing_id"]
    )
    assert offer["resource_id"] == goal.conditions[0].resource_id
    assert choice["arguments"]["quantity"] == offer["minimum_quantity"]
    assert offer["minimum_within_budget"] is True
    assert "seller_id" not in choice and "stock" not in json.dumps(choice)
    assert "account_id" not in json.dumps(choice)
    system_prompt = models.calls[0][1].messages[0].content
    assert "known_view.preflighted_reserve_purchase_choices" in system_prompt
    assert "不会预留库存" in system_prompt
    assert state_hash(diverse_state) == before

    trade_models = FakeModels({
        "kind": "plan",
        "goal_ids": [choice["goal_id"]],
        "steps": [{
            "capability_id": choice["capability_id"],
            "arguments": choice["arguments"],
        }],
        "reason": "Buy the offered minimum amount for the reserve goal.",
    })
    trade_proposal = await NpcPlanningApplication(trade_models).propose(
        _scope(),
        _world_request(draft, actor),
        diverse_state,
        actor.id,
        state_version=0,
        ruleset_version=draft.ruleset_version,
    )
    assert trade_proposal.status == "ready"
    assert trade_proposal.first_step_preflight is not None
    assert trade_proposal.first_step_preflight.status == "interval_required"
    assert trade_proposal.first_step_preflight.resolution.outcome.code == "trade_completed"
    assert len(trade_models.calls) == 1
    assert state_hash(diverse_state) == before


@pytest.mark.asyncio
async def test_diverse_profile_filters_stale_projected_listing_before_offering_choice(
    feudal_autonomy_states, monkeypatch,
):
    draft, diverse_state, _ = feudal_autonomy_states
    actor, _ = _scheduled_reserve_actor(diverse_state)
    original = npc_planning_module._planning_market_view

    def stale_market_view(state, actor_id, projection):
        view = original(state, actor_id, projection)
        view["offers"] = [
            offer | {"listing_id": str(uuid5(actor.id, f"stale:{offer['listing_id']}"))}
            for offer in view["offers"]
        ]
        return view

    monkeypatch.setattr(npc_planning_module, "_planning_market_view", stale_market_view)
    models = FakeModels({"kind": "defer", "reason": "I will wait."})

    proposal = await NpcPlanningApplication(models).propose(
        _scope(),
        _world_request(draft, actor),
        diverse_state,
        actor.id,
        state_version=0,
        ruleset_version=draft.ruleset_version,
    )

    assert proposal.status == "defer"
    context = json.loads(models.calls[0][1].messages[1].content)
    assert context["known_view"]["preflighted_reserve_purchase_choices"] == []
    system_prompt = models.calls[0][1].messages[0].content
    assert "known_view.preflighted_reserve_purchase_choices" not in system_prompt
    assert "npc_plan_first_step_unavailable" not in system_prompt
    assert "npc_trade_" not in models.calls[0][1].messages[1].content


@pytest.mark.asyncio
async def test_limited_profile_does_not_receive_diverse_purchase_hints(feudal_autonomy_states):
    draft, _, limited_state = feudal_autonomy_states
    assert limited_state.metadata[NPC_AUTONOMY_PROFILE_KEY] == NPC_AUTONOMY_LIMITED_PROFILE
    actor, _ = _scheduled_reserve_actor(limited_state)
    models = FakeModels({"kind": "defer", "reason": "I will wait."})

    proposal = await NpcPlanningApplication(models).propose(
        _scope(),
        _world_request(draft, actor),
        limited_state,
        actor.id,
        state_version=0,
        ruleset_version=draft.ruleset_version,
    )

    assert proposal.status == "defer"
    context = json.loads(models.calls[0][1].messages[1].content)
    assert "preflighted_reserve_purchase_choices" not in context["known_view"]
    assert "preflighted_reserve_purchase_choices" not in models.calls[0][1].messages[0].content


@pytest.mark.asyncio
async def test_diverse_purchase_hint_does_not_force_trade_when_model_selects_valid_route(feudal_autonomy_states):
    draft, diverse_state, _ = feudal_autonomy_states
    actor, goal = _scheduled_reserve_actor(diverse_state)

    def choose_route(request):
        context = json.loads(request.messages[1].content)
        route = next(row for row in context["known_routes"] if row["access_allowed_now"])
        assert context["known_view"]["preflighted_reserve_purchase_choices"]
        return {
            "kind": "plan",
            "goal_ids": [str(goal.id)],
            "steps": [{
                "capability_id": capability_id_for_action("move"),
                "arguments": {
                    "destination_id": route["destination_id"],
                    "route_id": route["route_id"],
                },
            }],
            "reason": "Take an available route before deciding what to do next.",
        }

    models = ContextualFakeModels(choose_route)
    proposal = await NpcPlanningApplication(models).propose(
        _scope(),
        _world_request(draft, actor),
        diverse_state,
        actor.id,
        state_version=0,
        ruleset_version=draft.ruleset_version,
    )

    assert proposal.status == "ready"
    assert proposal.plan is not None
    assert proposal.plan.steps[0].capability_id == capability_id_for_action("move")
    assert proposal.first_step_preflight is not None
    assert proposal.first_step_preflight.status == "journey_start"
    assert len(models.calls) == 1


@pytest.mark.asyncio
async def test_unobserved_private_destination_is_not_prompted_or_accepted(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, goal_id = _with_goal(full_state, actor.id)
    state, hidden_id = _with_hidden_routed_place(state, actor.id)
    models = FakeModels({
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": capability_id_for_action("move"), "arguments": {"destination_id": str(hidden_id)}}],
        "reason": "Try to travel to an unobserved place.",
    })
    before = state_hash(state)
    proposal = await NpcPlanningApplication(models).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)
    prompt = models.calls[0][1].messages[1].content
    assert proposal.status == "invalid"
    assert proposal.error_code == "invalid_npc_plan_steps"
    assert str(hidden_id) not in prompt
    assert "UNOBSERVED_AUTHOR_ONLY_PLACE_SENTINEL" not in prompt
    assert state_hash(state) == before


@pytest.mark.asyncio
async def test_later_step_may_use_known_destination_without_claiming_it_is_currently_executable(full_state: WorldState):
    actor, destination_id = next(
        (entity, route.to_place_id)
        for entity in full_state.entities.values()
        if entity.kind in {"character", "person"}
        and entity.status == "active"
        and entity.id != full_state.player_id
        and entity.location_id is not None
        for place in [PlaceComponent.model_validate(full_state.entities[entity.location_id].components.get("place"))]
        for route in place.routes
        if full_state.entities[route.to_place_id].components.get("hidden") is not True
    )
    state, goal_id = _with_goal(full_state, actor.id)
    output = {
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [
            {"capability_id": capability_id_for_action("move"), "arguments": {"destination_id": str(destination_id)}},
            {"capability_id": capability_id_for_action("explore"), "arguments": {"place_id": str(destination_id), "focus": "general"}},
        ],
        "reason": "Travel to a known neighboring place and explore after arrival.",
    }
    models = FakeModels(output)
    proposal = await NpcPlanningApplication(models).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)
    assert proposal.status == "ready"
    assert proposal.plan is not None and len(proposal.plan.steps) == 2
    assert proposal.first_step_preflight is not None
    assert proposal.first_step_preflight.status == "journey_start"
    # Only step zero was evaluated against the current location; the second is
    # schema/known-reference reviewed for the future post-arrival context.
    assert proposal.first_step_preflight.action_kind == "move"


@pytest.mark.asyncio
async def test_defer_is_typed_and_provider_failure_propagates(full_state: WorldState):
    actor, _ = _active_actor_with_skill(full_state)
    state, _ = _with_goal(full_state, actor.id)
    deferred = FakeModels({"kind": "defer", "reason": "I need more information."})
    proposal = await NpcPlanningApplication(deferred).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)
    assert proposal.status == "defer"
    assert proposal.plan is None
    assert proposal.defer_reason == "I need more information."

    error = ProviderError(ProviderErrorCode.NETWORK, "provider unavailable")
    broken = FakeModels(error=error)
    with pytest.raises(ProviderError) as caught:
        await NpcPlanningApplication(broken).propose(_scope(), _request(actor.id), state, actor.id, state_version=7)
    assert caught.value is error
    assert len(broken.calls) == 1
    assert state_hash(state) == proposal.state_hash


def test_default_npc_output_schema_resolves_deep_capability_refs():
    goal_id = uuid4()
    schema = _output_schema({goal_id}, build_default_npc_capability_registry())
    Draft202012Validator.check_schema(schema)

    # The sample forces the plan branch and its step alternatives to be
    # traversed. A missing nested capability definition raises during ref
    # resolution, even though this deliberately incomplete step is invalid.
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors({
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": "probe.capability.v1", "arguments": {}}],
        "reason": "Exercise schema refs.",
    }))
    assert errors


def test_capability_schema_namespaces_duplicate_nested_definitions():
    class SharedPayload(BaseModel):
        value: str

    class FirstIntent(IntentModel):
        kind: Literal["first"] = "first"
        payload: SharedPayload

    class SecondIntent(IntentModel):
        kind: Literal["second"] = "second"
        payload: SharedPayload

    registry = NpcCapabilityRegistry()
    registry.register("probe.first.v1", FirstIntent)
    registry.register("probe.second.v1", SecondIntent)
    goal_id = uuid4()
    schema = _output_schema({goal_id}, registry)
    Draft202012Validator.check_schema(schema)

    first = schema["$defs"]["Capability0Intent"]
    second = schema["$defs"]["Capability1Intent"]
    assert "SharedPayload" in first["$defs"]
    assert "SharedPayload" in second["$defs"]
    first_ref = first["properties"]["payload"]["$ref"]
    second_ref = second["properties"]["payload"]["$ref"]
    assert first_ref == "#/$defs/Capability0Intent/$defs/SharedPayload"
    assert second_ref == "#/$defs/Capability1Intent/$defs/SharedPayload"

    errors = list(Draft202012Validator(schema).iter_errors({
        "kind": "plan",
        "goal_ids": [str(goal_id)],
        "steps": [{"capability_id": "probe.unknown.v1", "arguments": {"payload": {"value": "ok"}}}],
        "reason": "Exercise namespaced schemas.",
    }))
    assert errors


def test_json_pointer_ref_rewrite_preserves_escaped_nested_defs_and_suffixes():
    raw_schema = {
        "type": "object",
        "$defs": {
            "Slash/and~tilde": {
                "type": "object",
                "properties": {
                    "nested": {
                        "type": "object",
                        "$defs": {
                            "Inner/Key~": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        },
                        "properties": {
                            "value": {
                                "$ref": "#/$defs/Slash~1and~0tilde/properties/nested/$defs/Inner~1Key~0/anyOf/0",
                            },
                        },
                    },
                },
            },
        },
        "properties": {
            "nested_value": {
                "$ref": "#/$defs/Slash~1and~0tilde/properties/nested/properties/value",
            },
        },
    }

    namespaced = _rewrite_refs(raw_schema, "#/$defs/Capability7Intent")
    combined = {"$defs": {"Capability7Intent": namespaced}}
    _validate_schema_refs(combined)
    Draft202012Validator.check_schema(combined)
    assert namespaced["properties"]["nested_value"]["$ref"] == (
        "#/$defs/Capability7Intent/$defs/Slash~1and~0tilde/properties/nested/properties/value"
    )
    assert namespaced["$defs"]["Slash/and~tilde"]["properties"]["nested"]["properties"]["value"]["$ref"] == (
        "#/$defs/Capability7Intent/$defs/Slash~1and~0tilde/properties/nested/$defs/Inner~1Key~0/anyOf/0"
    )
    errors = list(Draft202012Validator(combined).iter_errors({"nested_value": "resolved"}))
    assert not errors


def test_schema_ref_composition_rejects_unresolved_or_external_refs():
    with pytest.raises(ValueError, match="non-local"):
        _rewrite_refs({"$ref": "https://example.invalid/schema.json"}, "#/$defs/Capability0Intent")

    with pytest.raises(ValueError, match="unresolved schema reference"):
        _validate_schema_refs({"$defs": {}, "$ref": "#/$defs/missing"})

    with pytest.raises(ValueError, match="malformed JSON Pointer escape"):
        _validate_schema_refs({"$defs": {"bad~2key": {"type": "string"}}, "$ref": "#/$defs/bad~2key"})


def test_new_opportunities_leave_an_existing_personal_goal_visible(full_state):
    actor, _ = _active_actor_with_skill(full_state)
    state, eligible, _, _ = _profile_candidate_state(full_state, actor.id)
    known = npc_planning_module.build_agent_knowledge(state, actor.id)
    new_ids = set(eligible[-2:])

    def candidates(world):
        return {goal.id for goal in npc_planning_module._pursuable_goals(
            world, actor.id, known, limit=2, generated_goal_ids=new_ids,
        )}

    assert candidates(state) == new_ids
    enabled = state.model_copy(update={"metadata": {**state.metadata, "npc_personal_goal_continuity_v1": True}})
    assert candidates(enabled) == new_ids | {eligible[0]}


def test_failed_method_equivalence_uses_the_constraint_not_wording():
    from world_engine.application.npc_planning import _same_blocked_action
    from world_engine.domain.npc_plans import NpcPlanStep

    def compare(kind, code, args, changed):
        before = NpcPlanStep(capability_id=f"world.action.{kind}.v1", arguments=args)
        after = before.model_copy(update={"arguments": args | changed})
        return _same_blocked_action(before, after, code)

    item = {"listing_id": "a", "quantity": "2"}
    assert compare("trade", "listing_unavailable", item, {"quantity": 1})
    assert compare("trade", "insufficient_stock", item, {"quantity": "2.0", "price_ceiling": 25})
    assert not compare("trade", "insufficient_stock", item, {"quantity": 1})
    assert not compare("trade", "listing_unavailable", item, {"listing_id": "b"})
    move = {"route_id": "north", "destination_id": "home"}
    assert compare("move", "destination_unavailable", move, {"route_id": "south"})
    assert not compare("move", "route_closed", move, {"route_id": "south"})
    training = {"skill_id": "clay", "tool_id": "a"}
    assert compare("train", "required_tool_missing", training, {"duration_ticks": 30})
    assert not compare("train", "required_tool_missing", training, {"tool_id": "b"})
    speech = {"topic_record_id": "a", "target_ids": ["b"]}
    assert compare("speak", "speech_topic_unavailable", speech, {"utterance": "another wording"})
    assert not compare("speak", "speech_topic_unavailable", speech, {"topic_record_id": "reply"})


@pytest.mark.asyncio
async def test_known_route_is_checked_again_after_access_changes_without_disclosing_unseen_places(full_state):
    actor, destination = next(
        (entity, route.to_place_id)
        for entity in full_state.entities.values()
        if entity.kind in {"character", "person"} and entity.status == "active"
        and entity.id != full_state.player_id and entity.location_id
        for place in [PlaceComponent.model_validate(full_state.entities[entity.location_id].components["place"])]
        for route in place.routes if route.is_open
        if full_state.entities[route.to_place_id].components.get("hidden") is not True
    )
    initial, goal = _with_goal(full_state, actor.id)
    initial = initial.model_copy(update={"metadata": initial.metadata | {
        "npc_choice_context_v2": True, "npc_record_preflight_failures_v1": True,
    }})
    origin = initial.entities[actor.location_id]
    place = PlaceComponent.model_validate(origin.components["place"])
    closed = place.model_copy(update={"routes": [
        item.model_copy(update={"is_open": False}) if item.to_place_id == destination else item
        for item in place.routes
    ]})
    restricted = origin.model_copy(update={"components": {
        **origin.components, "place": closed.model_dump(mode="json"),
    }})
    temporary = initial.model_copy(update={"entities": initial.entities | {origin.id: restricted}})
    step = NpcPlanStep(capability_id=capability_id_for_action("move"),
                       arguments={"destination_id": str(destination)})
    request = _request(actor.id)
    models = FakeModels({"kind": "plan", "goal_ids": [str(goal)],
                         "steps": [step.model_dump(mode="json")], "reason": "Check the route."})
    planner = NpcPlanningApplication(models)
    denied = await planner.propose(_scope(), request, temporary, actor.id, state_version=7)
    assert denied.status == "invalid" and denied.error_code == "npc_plan_first_step_unavailable"
    assert npc_planning_module._known_impassable_route(temporary, actor.id, step)
    unseen = step.model_copy(update={"arguments": {"destination_id": str(uuid4())}})
    assert not npc_planning_module._known_impassable_route(temporary, actor.id, unseen)
    again = await planner.propose(_scope(), request, initial, actor.id, state_version=7)
    assert again.status == "ready" and again.first_step_preflight.status == "journey_start"

def test_npc_planning_prompt_bounds_fixed_cost_and_scopes_optional_notes():
    def prompt_for(context):
        request = SimpleNamespace(
            profile=SimpleNamespace(speed="balanced", depth="deep"),
            job_id=None,
            repair_managed_externally=False,
        )
        return npc_planning_module._model_request(
            request, uuid4(), uuid4(), uuid4(), context, set(), NpcCapabilityRegistry(),
        ).messages[0].content

    base = prompt_for({"known_view": {}, "active_goals": []})
    # The empty-view fixed prompt was 11,852 UTF-8 bytes before the reduction.
    assert len(base.encode("utf-8")) <= 8_296
    for required in (
        "本人当前可知视角",
        "world_start_description 是起始背景",
        "received_tick 只记本人收到说法的时间",
        "fixed_personality",
        "按性格、长期兴趣、亲疏",
        "例行训练或照护可以持续",
        "access_allowed_now=true",
        "minimum_within_budget=true",
        "不得输出事件、世界事实、时间变更、完成状态",
        "同一 source_action_id 只计一次",
        "continuation_context.own_relationships",
        "conditions_truncated=true",
        "kind=defer",
    ):
        assert required in base
    for conditional in (
        "living_world_profile 是世界包提供",
        "world.action.offer_private_gift.v1",
        "known_view.private_letters",
        "conversation_history.recent_exchange",
        "one_step_repeat_blocked=true",
    ):
        assert conditional not in base

    actor_id, other_id = str(uuid4()), str(uuid4())
    contextual = {
        "actor": {"id": actor_id},
        "known_view": {
            "entities": {
                actor_id: {"kind": "character"},
                other_id: {"kind": "person"},
            },
            "living_world_profile": {"regional_questions": []},
            "own_inventory": {"water": "2"},
            "own_inventory_labels": {"water": "water"},
            "own_gift_risk": [{"resource_id": "water"}],
            "own_private_gifts": [],
            "own_recent_private_gift_outcomes": [
                {"status": "accepted", "transfer_confirmed": True, "actual_quantity": "1"},
            ],
            "private_letters": [{"letter_id": str(uuid4()), "sealed": True}],
            "mail_check_opportunities": [{"reply_status": "unknown_until_checked"}],
            "remote_contacts": [{"id": str(uuid4())}],
        },
        "active_goals": [],
        "conversation_history": {"recent_exchange": [{"text": "recent exchange"}]},
        "own_observations": [{"observation_id": str(uuid4())}],
        "replyable_private_messages": [{"reply_to_message_id": str(uuid4()), "sender_id": other_id}],
        "own_recent_action_outcomes": [{"outcome": "completed"}],
        "own_recent_blocked_steps": [{"failure_code": "test_blocked"}],
        "own_recent_goal_attempts": [{"consumed": True}],
        "own_methods_last_month": [{"method": "test_method"}],
        "own_unproductive_repetitions": [{"one_step_repeat_blocked": True}],
    }
    contextual_prompt = prompt_for(contextual)
    for expected in (
        "living_world_profile 是世界包提供",
        "world.action.offer_private_gift.v1",
        "known_view.private_letters",
        "remote_contacts 是本人已交换地址的联系人",
        "own_observations 是本人的观察和行动记录",
        "conversation_history.recent_exchange",
        "own_recent_goal_attempts 只把 consumed steps 算作已做",
        "one_step_repeat_blocked=true",
    ):
        assert expected in contextual_prompt