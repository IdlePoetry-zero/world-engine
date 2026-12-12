from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from world_engine.adapters.models import (
    CallTrace,
    CostRecord,
    DataPolicy,
    DepthProfile,
    FinishReason,
    ModelRequest,
    ModelResult,
    ProviderKind,
    ProviderUsage,
    RoleTask,
    SpeedProfile,
    TraceContext,
)
from world_engine.application.living_world_host import (
    invoke_living_npc_beat,
    invoke_macro_evolution_beat,
)
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.domain.components import GoalRecord, KnowledgeRecord, PlaceComponent, VisibilityScope
from world_engine.domain.models import AccessScope, WorldEntity, WorldState
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER, MacroStateComponent
from world_engine.domain.macro_evolution import RumorNote
from world_engine.domain.components import PlaceRoute
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER


class _StubModels:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.requests: list[ModelRequest] = []

    async def generate(self, scope: AccessScope, request: ModelRequest):
        assert isinstance(request, ModelRequest)
        assert isinstance(request.trace_context, TraceContext)
        self.requests.append(request)
        return SimpleNamespace(
            text=json.dumps(self.payload, ensure_ascii=False),
            normalized_output=self.payload,
        )


def _sample_state():
    place_id, actor_id, npc_id = uuid4(), uuid4(), uuid4()
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "metadata": {"pack_id": "modern_city", "title": "Contract Test City"},
            "entities": {
                str(place_id): {
                    "id": str(place_id),
                    "kind": "place",
                    "name": "老街书店",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "林默",
                    "location_id": str(place_id),
                },
                str(npc_id): {
                    "id": str(npc_id),
                    "kind": "character",
                    "name": "苏青",
                    "location_id": str(place_id),
                },
            },
        }
    )
    return state, actor_id, npc_id


@pytest.mark.asyncio
async def test_open_action_adjudicator_builds_valid_model_request_and_trace_context():
    state, actor_id, npc_id = _sample_state()
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4(), correlation_id=uuid4())
    payload = {
        "decision": "execute",
        "reason": "两人在书店轻松交流并推荐新书。",
        "intent": {
            "kind": "open_action",
            "category": "social_gathering",
            "action_summary": "和苏青在书店一起看书聊天",
            "duration_seconds": 1800,
            "difficulty": "trivial",
            "participant_ids": [str(npc_id)],
            "on_success": {
                "relation_shifts": [{"target_id": str(npc_id), "dimension": "affinity", "delta": 8}],
                "relation_labels": [{"target_id": str(npc_id), "new_label": "friend", "reason": "书友投缘"}],
                "resulting_mood": "轻松愉快",
            },
        },
    }
    models = _StubModels(payload)
    adjudicator = OpenActionAdjudicator(models)
    trace = TraceContext(world_id=str(uuid4()), branch_id=str(uuid4()), parent_trace=str(uuid4()))

    res_player = await adjudicator.adjudicate_player_action(scope, state, actor_id, "我想和苏青一起看书", trace=trace)
    assert res_player.decision == "execute"
    assert res_player.intent is not None
    assert models.requests[-1].role_task is RoleTask.INTENT

    res_npc = await adjudicator.propose_key_npc_action(scope, state, npc_id, trace=trace)
    assert res_npc.decision == "execute"
    assert models.requests[-1].role_task is RoleTask.NPC_DECISION
    assert "不要只换询问对象" in models.requests[-1].messages[0].content

    res_group = await adjudicator.propose_group_scene_action(scope, state, npc_id, trace=trace)
    assert res_group.decision == "execute"
    assert models.requests[-1].role_task is RoleTask.SOCIAL_ADJUDICATION
    assert "co_located_people 不提供他人的私人记忆" in models.requests[-1].messages[0].content


@pytest.mark.asyncio
async def test_key_npc_action_adds_actor_continuity_to_prepared_scene_context():
    from world_engine.application.open_action_adjudicator import build_open_action_context

    state, _player_id, npc_id = _sample_state()
    goal = GoalRecord(
        id=uuid4(), owner_id=npc_id, title="A private personal intention",
        description="Consider a modest workshop repair.", status="active", priority=70,
        created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={"goals": [goal]})
    prepared = build_open_action_context(state, npc_id)
    models = _StubModels({"decision": "defer", "reason": "先等一等。"})

    result = await OpenActionAdjudicator(models).propose_key_npc_action(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()),
        state,
        npc_id,
        prepared_context=prepared,
    )

    assert result.decision == "defer"
    request = models.requests[0]
    data = json.loads(request.messages[1].content)
    context = data["scene_context"]["continuation_context"]
    assert [row["title"] for row in context["goals"]] == ["A private personal intention"]
    assert "continuation_context" in request.messages[0].content
    assert "不是必须推动的剧情或行动" in request.messages[0].content


@pytest.mark.asyncio
async def test_group_scene_context_includes_only_the_hosts_continuity():
    from world_engine.application.open_action_adjudicator import build_open_action_context

    state, player_id, host_id = _sample_state()
    host_goal = GoalRecord(
        id=uuid4(), owner_id=host_id, title="Host's own unfinished task",
        status="active", created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    participant_goal = GoalRecord(
        id=uuid4(), owner_id=player_id, title="OTHER_PRIVATE_MEMBER_GOAL_SENTINEL",
        status="active", created_tick=state.current_tick, updated_tick=state.current_tick,
    )
    state = state.model_copy(update={"goals": [host_goal, participant_goal]})
    prepared = build_open_action_context(state, host_id)
    models = _StubModels({"decision": "defer", "reason": "发起人暂时不想聚会。"})

    result = await OpenActionAdjudicator(models).propose_group_scene_action(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()),
        state,
        host_id,
        prepared_context=prepared,
    )

    assert result.decision == "defer"
    request = models.requests[0]
    context = json.loads(request.messages[1].content)["scene_context"]["continuation_context"]
    assert [row["title"] for row in context["goals"]] == ["Host's own unfinished task"]
    assert "OTHER_PRIVATE_MEMBER_GOAL_SENTINEL" not in request.messages[1].content
    assert "只属于发起人本人" in request.messages[0].content


class _OfflineModelOperations:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.requests: list[ModelRequest] = []

    async def generate(self, scope: AccessScope, request: ModelRequest) -> ModelResult:
        assert isinstance(request, ModelRequest)
        self.requests.append(request)
        now = datetime.now(timezone.utc)
        usage = ProviderUsage()
        return ModelResult(
            normalized_output=self.payload,
            provider_usage=usage,
            estimated_usage=None,
            cost=CostRecord(),
            finish_reason=FinishReason.STOP,
            provider_request_id="offline-contract-test",
            requested_model="offline-test-model",
            reported_model=None,
            timings={"total_seconds": 0.001},
            validation={"requested": True, "valid": True, "validator": "jsonschema"},
            call_trace=CallTrace(
                request_id=request.trace_context.request_id,
                parent_trace=request.trace_context.parent_trace,
                world_id=request.trace_context.world_id,
                branch_id=request.trace_context.branch_id,
                job_id=request.trace_context.job_id,
                role_task=request.role_task,
                speed_profile=request.profile.speed,
                depth_profile=request.profile.depth,
                data_policy=request.data_policy,
                provider_id="offline-test",
                provider_kind=ProviderKind.OLLAMA,
                requested_model="offline-test-model",
                reported_model=None,
                started_at=now,
                ended_at=now,
                queue_seconds=0.0,
                first_token_seconds=None,
                validation_seconds=0.0,
                attempts=(),
                finish_reason=FinishReason.STOP,
                usage=usage,
            ),
        )


def _living_npc_beat_state():
    prior_action_event = uuid4()
    place_id, player_id, npc_id, local_person_id = (uuid4() for _ in range(4))
    schedule_id = uuid4()
    tick = 120
    state = WorldState.model_validate(
        {
            "current_tick": tick,
            "player_id": str(player_id),
            "metadata": {"pack_id": "modern_city", "title": "Opening NPC Test"},
            "entities": {
                str(place_id): {
                    "id": str(place_id),
                    "kind": "place",
                    "name": "老街书店",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(player_id): {
                    "id": str(player_id),
                    "kind": "character",
                    "name": "玩家",
                },
                str(npc_id): {
                    "id": str(npc_id),
                    "kind": "character",
                    "name": "林默",
                    "location_id": str(place_id),
                    "components": {"attributes": {"values": {"focus": "1.25"}}},
                },
                str(local_person_id): {
                    "id": str(local_person_id),
                    "kind": "character",
                    "name": "苏青",
                    "location_id": str(place_id),
                },
            },
            "relations": [
                {
                    "id": str(uuid4()),
                    "from_id": str(npc_id),
                    "to_id": str(local_person_id),
                    "label": "friend",
                    "dimensions": {"affinity": 71},
                },
                {
                    "id": str(uuid4()),
                    "from_id": str(local_person_id),
                    "to_id": str(npc_id),
                    "label": "enemy",
                    "dimensions": {"affinity": -60},
                },
            ],
            "goals": [
                {
                    "id": str(uuid4()),
                    "owner_id": str(npc_id),
                    "title": "整理一份值得分享的书单",
                    "priority": 73,
                    "deadline": tick + 3600,
                    "status": "active",
                },
            ],
            "knowledge": [
                {
                    "id": str(uuid4()),
                    "holder_id": str(npc_id),
                    "claim": "NPC knows this current fact.",
                    "summary": "Current known memory",
                    "received_tick": tick,
                    "valid_from_tick": tick,
                    "kind": "memory",
                    "visibility": {"policy": "subject_ids", "subject_ids": [str(npc_id)]},
                },
                {
                    "id": str(uuid4()),
                    "owner_id": str(npc_id),
                    "subject_id": str(npc_id),
                    "claim": "安宁当时说编号对应旧修理铺的外墙标记，位置已被拆迁后的路口遮住。",
                    "summary": "邵文向安宁询问街景底片边缘的编号",
                    "action_outcome": "succeeded",
                    "source_event_id": str(prior_action_event),
                    "source_refs": [str(prior_action_event)],
                    "received_tick": tick - 1,
                    "kind": "observation",
                    "visibility": {"policy": "private"},
                },
                {
                    "id": str(uuid4()),
                    "holder_id": str(npc_id),
                    "claim": "AUTHOR ONLY MEMORY SENTINEL",
                    "received_tick": tick,
                    "kind": "memory",
                    "visibility": {"policy": "author_only"},
                },
                {
                    "id": str(uuid4()),
                    "holder_id": str(npc_id),
                    "claim": "FUTURE VALIDITY MEMORY SENTINEL",
                    "received_tick": tick,
                    "valid_from_tick": tick + 1,
                    "kind": "memory",
                    "visibility": {"policy": "private"},
                },
                {
                    "id": str(uuid4()),
                    "owner_id": str(local_person_id),
                    "subject_id": str(local_person_id),
                    "claim": "OTHER ACTOR PRIVATE MEMORY SENTINEL",
                    "summary": "另一个角色的私人记忆",
                    "received_tick": tick,
                    "kind": "observation",
                    "visibility": {"policy": "private"},
                },
                {
                    "id": str(uuid4()),
                    "owner_id": str(npc_id),
                    "holder_id": str(local_person_id),
                    "claim": "OTHER PERSON KNOWS THIS SENTINEL",
                    "received_tick": tick,
                    "kind": "memory",
                    "visibility": {"policy": "private"},
                },
            ],
            "scheduled_events": [
                {
                    "id": str(schedule_id),
                    "due_tick": tick,
                    "phase": "decision",
                    "handler_id": LIVING_NPC_BEAT_HANDLER,
                    "handler_version": "1",
                    "payload": {"actor_id": str(npc_id), "allow_group_scene": False},
                },
            ],
        }
    )
    # Normal WorldState validation rejects future receipts. Keep a forged
    # snapshot here to verify the context builder also defends this boundary.
    future_receipt = KnowledgeRecord(
        id=uuid4(),
        holder_id=npc_id,
        claim="FUTURE RECEIPT MEMORY SENTINEL",
        received_tick=tick + 1,
        kind="memory",
        visibility=VisibilityScope(policy="private"),
    )
    state = state.model_copy(update={"knowledge": [*state.knowledge, future_receipt]})
    return state, npc_id, local_person_id, schedule_id


@pytest.mark.asyncio
async def test_living_npc_host_sends_json_safe_actor_context_and_consumes_model_result_contract():
    state, npc_id, local_person_id, schedule_id = _living_npc_beat_state()
    user_id, tenant_id, world_id, branch_id, job_id = (uuid4() for _ in range(5))
    scope = AccessScope(tenant_id=tenant_id, user_id=user_id, correlation_id=uuid4())
    intent = {
        "kind": "open_action",
        "category": "social_gathering",
        "action_summary": "和苏青交流最近读到的书",
        "duration_seconds": 1800,
        "difficulty": "trivial",
        "participant_ids": [str(local_person_id)],
        "on_success": {"resulting_mood": "轻松愉快"},
    }
    operations = _OfflineModelOperations(
        {"decision": "execute", "reason": "林默想分享书单。", "intent": intent},
    )
    view = SimpleNamespace(
        world=SimpleNamespace(owner_id=user_id),
        branch=SimpleNamespace(state_version=4),
        state=state,
        state_hash="a" * 64,
    )

    class Repository:
        def read_world(self, scope, requested_world_id, requested_branch_id):
            assert (requested_world_id, requested_branch_id) == (world_id, branch_id)
            return view

        def world_actor_control_ids(self, scope, requested_world_id):
            assert requested_world_id == world_id
            return frozenset()

    lease = SimpleNamespace(world_id=world_id, branch_id=branch_id, job_id=job_id)
    job = SimpleNamespace(job_id=job_id)
    decision = SimpleNamespace(
        request_id=uuid4(),
        kind=LIVING_NPC_BEAT_HANDLER,
        causal_subject_id=schedule_id,
        state_version=4,
        at_tick=state.current_tick,
    )

    response = await invoke_living_npc_beat(
        operations, Repository(), scope, lease, job, decision,
    )

    assert response.source == "model"
    assert response.living_npc_decision == "execute"
    assert response.living_npc_intent is not None
    assert len(operations.requests) == 1
    request = operations.requests[0]
    assert request.role_task is RoleTask.NPC_DECISION
    assert "settled_echo_id" in request.messages[0].content
    assert "这是可选项" in request.messages[0].content
    model_input = json.loads(request.messages[-1].content)
    context = model_input["scene_context"]
    local_person = next(person for person in context["co_located_people"] if person["id"] == str(local_person_id))
    assert local_person["relation_label"] == "friend"
    assert local_person["relation_towards_other"] == {"affinity": "71"}
    assert "relation_towards_actor" not in local_person
    assert context["actor"]["goals"][0]["title"] == "整理一份值得分享的书单"
    assert context["actor"]["goals"][0]["deadline_tick"] == state.current_tick + 3600
    assert context["actor"]["attributes"]["focus"] == "1.25"
    prior_action = next(
        memory for memory in context["recent_memories"]
        if memory["claim"].startswith("安宁当时说编号")
    )
    assert prior_action["summary"] == "邵文向安宁询问街景底片边缘的编号"
    assert prior_action["action_outcome"] == "succeeded"
    assert prior_action["memory_origin"] == "own_action"
    assert prior_action["source_action_id"] == str(next(
        row.source_event_id for row in state.knowledge if row.claim == prior_action["claim"]
    ))
    assert prior_action["tick"] == state.current_tick - 1
    claims = {memory["claim"] for memory in context["recent_memories"]}
    assert "NPC knows this current fact." in claims
    assert not any("SENTINEL" in claim for claim in claims)
    assert "OTHER PERSON KNOWS THIS SENTINEL" not in claims


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reported_text", "should_carry"),
    [
        ("听说北码头昨晚停了一艘挂蓝灯的怪船。", True),
        ("听说北码头昨晚停了一艘装满金子的怪船。", False),
    ],
)
async def test_living_npc_host_requires_exact_current_public_rumor_source(reported_text, should_carry):
    state, npc_id, _, schedule_id = _living_npc_beat_state()
    origin_id = state.entities[npc_id].location_id
    destination_id, route_id, source_id = uuid4(), uuid4(), uuid4()
    origin = state.entities[origin_id]
    route = PlaceRoute(
        route_id=route_id,
        from_place_id=origin_id,
        to_place_id=destination_id,
        travel_ticks=600,
    )
    place = PlaceComponent.model_validate(origin.components["place"]).model_copy(update={"routes": [route]})
    macro = MacroStateComponent(
        local_rumors=(RumorNote(
            rumor_id=source_id,
            text="听说北码头昨晚停了一艘挂蓝灯的怪船。",
            source_event_id=uuid4(),
            updated_tick=state.current_tick,
        ),),
        public_rumor_ids=(source_id,),
    )
    origin_components = dict(origin.components) | {
        "place": place.model_dump(mode="json"),
        "macro_state": macro.model_dump(mode="json"),
    }
    entities = dict(state.entities)
    entities[origin_id] = origin.model_copy(update={"components": origin_components})
    entities[destination_id] = WorldEntity(
        id=destination_id,
        kind="place",
        name="北码头",
        components={"place": {"place_type": "site", "routes": []}},
    )
    state = state.model_copy(update={"entities": entities})
    user_id, world_id, branch_id, job_id = (uuid4() for _ in range(4))
    scope = AccessScope(tenant_id=uuid4(), user_id=user_id, correlation_id=uuid4())
    operations = _OfflineModelOperations({
        "decision": "travel",
        "reason": "去码头看看，并把听来的话带过去。",
        "travel_destination_id": str(destination_id),
        "carried_rumor": reported_text,
        "carried_rumor_source_id": str(source_id),
    })
    view = SimpleNamespace(
        world=SimpleNamespace(owner_id=user_id),
        branch=SimpleNamespace(state_version=4),
        state=state,
        state_hash="a" * 64,
    )

    class Repository:
        def read_world(self, *_args):
            return view

        def world_actor_control_ids(self, *_args):
            return frozenset()

    decision = SimpleNamespace(
        request_id=uuid4(),
        kind=LIVING_NPC_BEAT_HANDLER,
        causal_subject_id=schedule_id,
        state_version=4,
        at_tick=state.current_tick,
    )
    response = await invoke_living_npc_beat(
        operations,
        Repository(),
        scope,
        SimpleNamespace(world_id=world_id, branch_id=branch_id, job_id=job_id),
        SimpleNamespace(job_id=job_id),
        decision,
    )
    assert response.living_npc_decision == "travel"
    assert (response.living_npc_carried_rumor is not None) is should_carry
    assert (response.living_npc_carried_rumor_source_id is not None) is should_carry
    model_context = json.loads(operations.requests[0].messages[-1].content)["scene_context"]
    assert model_context["location"]["macro_atmosphere"]["carried_rumor_sources"] == [
        {"source_id": str(source_id), "text": "听说北码头昨晚停了一艘挂蓝灯的怪船。"},
    ]


def _macro_beat_state():
    region_id, schedule_id = uuid4(), uuid4()
    tick = 86_400
    state = WorldState.model_validate(
        {
            "current_tick": tick,
            "metadata": {"pack_id": "modern_city", "title": "Macro Host Contract"},
            "entities": {
                str(region_id): {
                    "id": str(region_id),
                    "kind": "place",
                    "name": "North Ward",
                    "components": {
                        "place": {"place_type": "region", "routes": []},
                        "macro_state": MacroStateComponent(prosperity=42, tension=28).model_dump(mode="json"),
                        "public_description": "A district of workshops and crowded markets.",
                    },
                },
            },
            "scheduled_events": [
                {
                    "id": str(schedule_id),
                    "due_tick": tick,
                    "phase": "decision",
                    "handler_id": MACRO_EVOLUTION_BEAT_HANDLER,
                    "handler_version": "1.0.0",
                    "payload": {"region_id": str(region_id)},
                },
            ],
        },
    )
    return state, region_id, schedule_id


def _macro_host_invocation(state, schedule_id):
    user_id, world_id, branch_id, job_id = (uuid4() for _ in range(4))
    scope = AccessScope(tenant_id=uuid4(), user_id=user_id, correlation_id=uuid4())
    view = SimpleNamespace(
        world=SimpleNamespace(owner_id=user_id),
        branch=SimpleNamespace(state_version=4),
        state=state,
        state_hash="b" * 64,
    )

    class Repository:
        def read_world(self, requested_scope, requested_world_id, requested_branch_id):
            assert requested_scope is scope
            assert (requested_world_id, requested_branch_id) == (world_id, branch_id)
            return view

    lease = SimpleNamespace(world_id=world_id, branch_id=branch_id, job_id=job_id)
    job = SimpleNamespace(job_id=job_id)
    decision = SimpleNamespace(
        request_id=uuid4(),
        kind=MACRO_EVOLUTION_BEAT_HANDLER,
        causal_subject_id=schedule_id,
        state_version=4,
        at_tick=state.current_tick,
    )
    return scope, Repository(), lease, job, decision


@pytest.mark.asyncio
async def test_macro_host_sends_model_request_contract_and_returns_valid_record_proposal():
    state, region_id, schedule_id = _macro_beat_state()
    operations = _OfflineModelOperations(
        {"decision": "record", "reason": "A new workshop cooperative raises local prosperity.", "prosperity_delta": 2},
    )
    scope, repository, lease, job, decision = _macro_host_invocation(state, schedule_id)

    response = await invoke_macro_evolution_beat(operations, repository, scope, lease, job, decision)

    assert response.source == "model"
    assert response.macro_evolution_decision == "record"
    assert response.macro_evolution_event is not None
    assert response.macro_evolution_event.region_id == region_id
    assert response.macro_evolution_event.prosperity_delta == 2
    assert response.macro_evolution_state_hash == "b" * 64
    assert len(operations.requests) == 1
    request = operations.requests[0]
    assert request.role_task is RoleTask.SOCIAL_ADJUDICATION
    assert isinstance(request.trace_context, TraceContext)
    assert request.trace_context.request_id == str(decision.request_id)
    assert request.trace_context.world_id == str(lease.world_id)
    assert request.trace_context.branch_id == str(lease.branch_id)
    assert request.trace_context.job_id == str(lease.job_id)
    prompt = json.loads(request.messages[-1].content)
    assert prompt["region"]["id"] == str(region_id)
    assert prompt["region"]["macro_state"]["prosperity"] == 42


@pytest.mark.asyncio
async def test_macro_host_defers_safely_when_structured_model_output_is_invalid():
    state, _region_id, schedule_id = _macro_beat_state()
    operations = _OfflineModelOperations(
        {"decision": "record", "reason": "Invalid strict integer.", "prosperity_delta": "2"},
    )
    scope, repository, lease, job, decision = _macro_host_invocation(state, schedule_id)

    response = await invoke_macro_evolution_beat(operations, repository, scope, lease, job, decision)

    assert response.source == "policy"
    assert response.macro_evolution_decision == "defer"
    assert response.macro_evolution_event is None
    assert response.macro_evolution_state_hash == "b" * 64
    assert len(operations.requests) == 1
    assert operations.requests[0].role_task is RoleTask.SOCIAL_ADJUDICATION


@pytest.mark.asyncio
async def test_live_tuning_rut_hint_fast_group_timeout_and_echo_reputation_guidance():
    from world_engine.application.open_action_adjudicator import build_open_action_context
    from world_engine.domain.components import NpcInnerStateComponent

    state, actor_id, npc_id = _sample_state()
    npc = state.entities[npc_id]
    npc_components = dict(npc.components)
    npc_components["inner_state"] = NpcInnerStateComponent(
        recent_action_tags=[
            "exploration:向安宁询问旧站牌门牌编号",
            "exploration:再次向安宁核对旧站牌门牌编号",
        ],
    ).model_dump(mode="json")
    entities = dict(state.entities)
    entities[npc_id] = npc.model_copy(update={"components": npc_components})
    rut_state = state.model_copy(update={"entities": entities})

    rut_ctx = build_open_action_context(rut_state, npc_id)
    assert "routine_rut_hint" in rut_ctx["actor"]["inner_state"]

    fresh_ctx = build_open_action_context(state, actor_id)
    assert "routine_rut_hint" not in fresh_ctx["actor"]["inner_state"]

    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4(), correlation_id=uuid4())
    models = _StubModels({"decision": "defer", "reason": "暂缓观察。"})
    adjudicator = OpenActionAdjudicator(models)

    await adjudicator.propose_key_npc_action(scope, rut_state, npc_id)
    npc_req = models.requests[-1]
    assert npc_req.timeout_policy.deadline_seconds <= 60.0
    assert "echo_seed" in npc_req.messages[0].content
    assert "routine_rut_hint" in npc_req.messages[0].content
    assert "public_reputation" in npc_req.messages[0].content

    await adjudicator.propose_group_scene_action(scope, rut_state, npc_id)
    group_req = models.requests[-1]
    assert group_req.role_task is RoleTask.SOCIAL_ADJUDICATION
    assert group_req.profile.speed is SpeedProfile.FAST
    assert group_req.timeout_policy.deadline_seconds <= 70.0
    assert "routine_rut_hint" in group_req.messages[0].content
    assert "public_reputation" in group_req.messages[0].content

def test_same_activity_category_with_distinct_steps_is_not_a_rut():
    from world_engine.application.open_action_adjudicator import _detect_recent_rut

    assert _detect_recent_rut(["study:阅读理论", "study:测量样本", "study:与同事对照实验结论"]) is None


@pytest.mark.asyncio
async def test_public_stance_without_rumor_is_scoped_to_registered_local_org():
    from world_engine.domain.models import WorldEntity
    from world_engine.domain.reducers import apply_event
    from world_engine.domain.macro_evolution import project_public_macro_state

    state, region, schedule = _macro_beat_state()
    organization = WorldEntity(id=uuid4(), kind="organization", name="居民协会", location_id=region)
    state = state.model_copy(update={"entities": {**state.entities, organization.id: organization}})
    operations = _OfflineModelOperations({"decision":"record","reason":"成员讨论新时段",
        "org_stance_organization_id":str(organization.id), "org_stance_name":"误称",
        "org_stance_summary":"公开征求居民对开放时段的意见。"})
    scope, repo, lease, job, req = _macro_host_invocation(state, schedule)
    response = await invoke_macro_evolution_beat(operations,repo,scope,lease,job,req)
    event = response.macro_evolution_event
    assert event.add_org_stance.organization_id == organization.id
    assert event.add_org_stance.org_name == organization.name
    resulting = apply_event(state,event)
    published = project_public_macro_state(resulting.entities[region].components["macro_state"],current_tick=state.current_tick)
    assert published["org_stances"][0]["organization_id"] == str(organization.id)
    from world_engine.application.open_action_adjudicator import build_open_action_context
    actor = next((e for e in state.entities.values() if e.kind=="character" and e.location_id==region), None)
    if actor is None:
        actor = WorldEntity(id=uuid4(),kind="character",name="观察者",location_id=region)
        resulting = resulting.model_copy(update={"entities":{**resulting.entities,actor.id:actor}})
    assert build_open_action_context(resulting,actor.id)["location"]["macro_atmosphere"]["org_stances"]


@pytest.mark.asyncio
async def test_group_scene_schema_keeps_full_effects_and_defer_is_valid_choice():
    from world_engine.application.open_action_adjudicator import GROUP_SCENE_ADJUDICATION_SCHEMA

    state, _player_id, host_id = _sample_state()
    models = _StubModels({"decision": "defer", "reason": "发起人想休息。"})
    result = await OpenActionAdjudicator(models).propose_group_scene_action(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()), state, host_id,
    )

    request = models.requests[0]
    intent_schema = GROUP_SCENE_ADJUDICATION_SCHEMA["$defs"]["GroupSceneIntent"]
    outcome_schema = GROUP_SCENE_ADJUDICATION_SCHEMA["$defs"]["OpenOutcomePrimitives"]
    assert "action_summary" in intent_schema["properties"]
    assert intent_schema["properties"]["category"]["default"] == "social_gathering"
    assert "create_artifact" in outcome_schema["properties"]
    assert "letter_action" in outcome_schema["properties"]
    prompt = request.messages[0].content
    assert "休息" in prompt and "暂缓" in prompt
    assert "own_action" in prompt and "witnessed_action" in prompt and "heard_words" in prompt
    assert "intent.basis_memory_ids" in prompt
    assert "新证据" in prompt and "connected_places" in prompt
    assert "同行者各自决定" in prompt
    assert request.output_schema == GROUP_SCENE_ADJUDICATION_SCHEMA
    assert result.decision == "defer" and result.intent is None


@pytest.mark.asyncio
async def test_group_scene_execute_normalizes_to_domain_intent_with_full_effects():
    state, _player_id, host_id = _sample_state()
    participant_id = next(entity_id for entity_id in state.entities if entity_id != host_id and entity_id != state.entities[host_id].location_id)
    payload = {
        "decision": "execute",
        "reason": "主人愿意与熟人一起读书。",
        "intent": {
            "action_summary": "与熟人一起读书并交换看法",
            "participant_ids": [str(participant_id)],
            "on_success": {
                "relation_shifts": [{"target_id": str(participant_id), "dimension": "familiarity", "delta": 1}],
                "witness_memory": "两人认真交流了读书心得。",
                "create_artifact": {"name": "读书摘记", "description": "双方共同写下的读书摘记。", "holder_id": str(host_id)},
            },
        },
    }
    models = _StubModels(payload)

    result = await OpenActionAdjudicator(models).propose_group_scene_action(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()), state, host_id,
    )

    from world_engine.rules.contracts import OpenActionIntent
    assert result.decision == "execute"
    assert isinstance(result.intent, OpenActionIntent)
    assert result.intent.duration_seconds == 1800
    assert result.intent.category == "social_gathering"
    assert result.intent.on_success.witness_memory == "两人认真交流了读书心得。"
    assert result.intent.on_success.create_artifact.name == "读书摘记"
