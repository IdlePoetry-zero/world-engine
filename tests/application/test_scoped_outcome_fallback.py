from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.testimony_coverage import scoped_actor_outcome_receipts
from world_engine.domain.models import AccessScope


QUESTION = "Caleb 讨到那些誊完的边角料了吗，比阿特丽斯当时怎么回应他的？"
REPLY = "这事我说不准。"
RESPONSE_SCOPE = "比阿特丽斯当时怎么回应他的？"


def _receipt(event_id, at_tick, text, outcome):
    return {
        "evidence_ref": f"event:{event_id}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "event_id": str(event_id),
        "at_tick": at_tick, "days_before_current_date": 3,
        "outcome": outcome, "text": text,
    }


def _request(speaker_id, listener_id):
    return MessageRequest(
        request_id=uuid4(), world_id=uuid4(), branch_id=uuid4(), session_id=uuid4(),
        actor_id=listener_id, expected_state_version="0", text=QUESTION,
        mode="roleplay",
    )


def _primary_selection(reply=REPLY, *, declines=False, refused=False):
    return {
        "declines": declines,
        "requested_facets": [{
            "facet": "recipient_response", "question_excerpt": RESPONSE_SCOPE,
            "answered_excerpt": reply, "evidence_refs": [],
            "answer_kind": "refused" if refused else "uncertain",
        }],
        "refused_facets": ([{"facet": "recipient_response", "question_excerpt": RESPONSE_SCOPE}]
                           if refused else []),
        "retell_event_ref": None, "relevant_action_indexes": [],
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": None, "report_excerpt": None, "witness_ref": None, "witness_excerpt": None,
    }


class _OutcomeModels:
    def __init__(self, receipts, *, choice):
        self.receipts = receipts
        self.choice = choice
        self.calls = []

    async def generate(self, _scope, request):
        self.calls.append(request)
        if len(self.calls) == 1:
            return SimpleNamespace(normalized_output=_primary_selection())
        payload = json.loads(request.messages[-1].content)
        assert payload["question"] == QUESTION
        assert [row["index"] for row in payload["receipts"]] == list(range(len(self.receipts)))
        return SimpleNamespace(normalized_output={"choice": self.choice(payload["receipts"])})


def test_small_outcome_selector_uses_safe_text_choice_and_none_preserves_unknown():
    request_id, outcome_id = uuid4(), uuid4()
    requested = _receipt(
        request_id, 90,
        "Caleb蹲到比阿特丽斯身边，看过她摊开的站务纸页后，开口讨要誊完的边角料，说手头正缺材料。",
        "succeeded",
    )
    refused = _receipt(
        outcome_id, 349_200,
        "比阿特丽斯说这几页还要留着对班次，边角料不能随便给，Caleb 只好收回手。",
        "failed",
    )
    experience = {"settled_actions": [refused, requested], "heard_claims": [], "artifacts": []}
    options = scoped_actor_outcome_receipts(QUESTION, experience, "Caleb Wilson")
    assert len(options) == 2

    speaker_id, listener_id = uuid4(), uuid4()
    target = SimpleNamespace(id=speaker_id, name="Caleb Wilson")
    actor = SimpleNamespace(id=listener_id, name="林禾")
    request = _request(speaker_id, listener_id)
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())

    def choose_recorded_response(rows):
        return next(row["index"] for row in rows if "边角料不能随便给" in row["text"])

    models = _OutcomeModels(options, choice=choose_recorded_response)
    dispatcher = object.__new__(RulesActionDispatcher)
    dispatcher.models = models
    recovered = asyncio.run(dispatcher._answer_from_material_sources(
        scope, request, target, actor, experience, None, REPLY, compound_question=True,
    ))
    assert len(models.calls) == 2
    assert "比阿特丽斯说这几页还要留着对班次" in recovered
    assert "边角料不能随便给" in recovered
    assert "我只好收回手" in recovered
    assert "开口讨要" not in recovered

    unknown_models = _OutcomeModels(options, choice=lambda _rows: "none")
    dispatcher.models = unknown_models
    unknown = asyncio.run(dispatcher._answer_from_material_sources(
        scope, request.model_copy(update={"request_id": uuid4()}), target, actor,
        experience, None, REPLY, compound_question=True,
    ))
    assert len(unknown_models.calls) == 2
    assert unknown == REPLY


def test_small_outcome_selector_is_skipped_for_an_explicit_refusal():
    event_id = uuid4()
    receipt = _receipt(event_id, 10, "比阿特丽斯说边角料不能随便给。", "failed")
    experience = {"settled_actions": [receipt], "heard_claims": [], "artifacts": []}
    speaker_id, listener_id = uuid4(), uuid4()
    target = SimpleNamespace(id=speaker_id, name="Caleb Wilson")
    actor = SimpleNamespace(id=listener_id, name="林禾")
    request = _request(speaker_id, listener_id)
    refusal = "我不想谈这件事。"

    class RefusalModels:
        def __init__(self):
            self.calls = 0

        async def generate(self, _scope, _request):
            self.calls += 1
            return SimpleNamespace(normalized_output=_primary_selection(refusal, declines=True, refused=True))

    models = RefusalModels()
    dispatcher = object.__new__(RulesActionDispatcher)
    dispatcher.models = models
    result = asyncio.run(dispatcher._answer_from_material_sources(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()), request, target, actor,
        experience, None, refusal, compound_question=True,
    ))
    assert models.calls == 1
    assert result == refusal
