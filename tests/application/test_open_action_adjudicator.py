from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from world_engine.adapters.models.contracts import ModelRequest, RoleTask, TraceContext
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.domain.models import AccessScope, WorldState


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

    res_group = await adjudicator.propose_group_scene_action(scope, state, npc_id, trace=trace)
    assert res_group.decision == "execute"
    assert models.requests[-1].role_task is RoleTask.SOCIAL_ADJUDICATION
