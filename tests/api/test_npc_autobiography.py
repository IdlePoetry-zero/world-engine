import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.adapters.models import RoleTask
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.npc_autobiography import (
    AutobiographySentenceReview,
    autobiography_evidence_sources,
    contains_autobiographical_assertion,
    contains_categorical_self_experience_denial,
    is_npc_autobiographical_question,
    requires_autobiographical_review,
    restore_supported_autobiography_sentences,
    safe_autobiography_fallback,
    validate_autobiography_review,
)
from world_engine.domain.components import KnowledgeRecord, ProvenanceReference
from world_engine.domain.models import AccessScope, NewWorld, WorldEntity, WorldState
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_autobiographical_question_recognizes_actions_intentions_reports_and_artifact_changes():
    for question in (
        "你最近做了什么？",
        "你是亲自试过，还是只打算去？",
        "你后来有改过这件物件吗？",
        "Did you actually try to repair it, or were you only planning to?",
        "What have you been working on lately?",
    ):
        assert is_npc_autobiographical_question(question), question


def test_autobiographical_classifier_leaves_testimony_and_open_world_queries_alone():
    for question in (
        "请分享你对我的状态说法。",
        "你亲眼见过我吗？",
        "这里通常有什么规矩？",
        "What is the road like from here?",
    ):
        assert not is_npc_autobiographical_question(question), question


def test_review_also_catches_volunteered_and_echoed_past_actions_without_magic_query_words():
    assert requires_autobiographical_review(
        "你觉得这是什么？",
        "我昨天去了渡口，也试过冰面。",
    )
    assert requires_autobiographical_review(
        "那件事后来有新情况吗？",
        "我现在还没什么可补充。",
        earlier_own_words=("邻居之前听我说：「我昨天去了渡口并试过冰面。」",),
    )
    assert contains_autobiographical_assertion("I tried to repair it yesterday.")
    assert not requires_autobiographical_review("这里有什么规矩？", "我愿意陪你看看。")


def test_experience_review_keeps_cleared_action_and_voice_when_another_clause_is_unverified():
    experience = {
        "settled_actions": [{
            "evidence_ref": "event:ice-1", "semantic_type": "settled_action", "outcome": "succeeded",
            "text": "我把浅滩冻出一片冰面。",
        }],
        "heard_claims": [], "intentions": [], "artifacts": [],
    }
    candidate = "浅滩那块，是我冻的！青蛙是冰面招来的。"
    reviewed = validate_autobiography_review(candidate, {"sentences": [
        {"index": 0, "action": "keep", "basis": "settled_action", "evidence_refs": ["event:ice-1"]},
        # Bad rows fail closed individually. A stray citation on a replace row
        # must not erase the separately verified first-person action.
        {"index": 1, "action": "replace", "basis": "unsupported", "evidence_refs": ["event:ice-1"]},
    ]}, experience=experience)

    assert reviewed is not None
    assert [row.action for row in reviewed] == ["keep", "replace"]
    assert safe_autobiography_fallback(reviewed, experience, question="后来结果如何？", candidate=candidate) == (
        "浅滩那块，是我冻的！能说准的就这些。"
    )
    assert safe_autobiography_fallback(
        reviewed, experience, question="自己做了什么？后来谁到了？", candidate=candidate, defer_closing=True,
    ) == "浅滩那块，是我冻的！"


def test_only_attributed_declarative_hearsay_is_reported_and_intent_does_not_become_action():
    experience = {
        "settled_actions": [],
        "heard_claims": [{
            "evidence_ref": "memory:road-1", "semantic_type": "reported_claim",
            "text": "我亲自走过西岸，洞穴路线尚未核实。",
        }, {
            "evidence_ref": "memory:question-1", "semantic_type": "reported_claim",
            "text": "你问我洞穴路线是否开放？",
        }],
        "intentions": [{
            "evidence_ref": "goal:1", "semantic_type": "intention", "text": "打算检查西岸的路线。",
        }],
        "artifacts": [],
    }
    sources, evidence_ids = autobiography_evidence_sources(experience)
    assert evidence_ids == {"memory:road-1", "memory:question-1", "goal:1"}

    reported = validate_autobiography_review("我听你说亲自走过西岸。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "reported_claim", "evidence_refs": ["memory:road-1"],
    }]}, experience=experience)
    question_premise_as_fact = validate_autobiography_review("我听说洞穴路线开放。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "reported_claim", "evidence_refs": ["memory:question-1"],
    }]}, experience=experience)
    question_recalled_as_question = validate_autobiography_review("我记得你问过洞穴路线是否开放。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "heard_utterance", "evidence_refs": ["memory:question-1"],
    }]}, experience=experience)
    completed_plan = validate_autobiography_review("我检查了西岸路线。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "intention", "evidence_refs": ["goal:1"],
    }]}, experience=experience)

    assert reported is not None and reported[0].action == "keep"
    assert question_premise_as_fact is not None and question_premise_as_fact[0].action == "replace"
    assert question_recalled_as_question is not None and question_recalled_as_question[0].action == "keep"
    assert completed_plan is not None and completed_plan[0].action == "replace"


def test_artifact_description_supports_visible_appearance_but_not_authorship_or_no_edit_claims():
    experience = {
        "settled_actions": [], "heard_claims": [], "intentions": [],
        "artifacts": [{
            "evidence_ref": "artifact-description:sheet-1", "semantic_type": "artifact_description",
            "artifact_id": "sheet-1", "text": "这张纸上有两条浅淡墨线。", "content_edit_status": "not_tracked",
        }, {
            "evidence_ref": "artifact:sheet-1", "semantic_type": "artifact_custody",
            "artifact_id": "sheet-1", "text": "手绘纸目前由Host保管。", "content_edit_status": "not_tracked",
        }],
    }
    visible_appearance = validate_autobiography_review("图上有两道浅淡的墨线。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "artifact_description",
        "evidence_refs": ["artifact-description:sheet-1"],
    }]}, experience=experience)
    claimed_authorship = validate_autobiography_review("那两道墨线是我画的。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "artifact_description",
        "evidence_refs": ["artifact-description:sheet-1"],
    }]}, experience=experience)
    claimed_no_edit = validate_autobiography_review("我从没改过这张纸。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "artifact_custody", "evidence_refs": ["artifact:sheet-1"],
    }]}, experience=experience)

    assert visible_appearance is not None and visible_appearance[0].action == "keep"
    assert claimed_authorship is not None and claimed_authorship[0].action == "replace"
    assert claimed_no_edit is not None and claimed_no_edit[0].action == "replace"
    static_description = validate_autobiography_review("原图上画着两条浅淡墨线。", {"sentences": [{
        "index": 0, "action": "keep", "basis": "artifact_description",
        "evidence_refs": ["artifact-description:sheet-1"],
    }]}, experience=experience)
    assert static_description is not None and static_description[0].action == "keep"
    assert contains_categorical_self_experience_denial("我没亲手改过图上任何地方。")
    assert contains_categorical_self_experience_denial("我从没改过这张纸。")
    assert contains_categorical_self_experience_denial("别的最近倒没听谁说起什么。")
    assert contains_categorical_self_experience_denial("I haven't heard anything about it.")


def test_temporal_review_correction_is_not_undone_by_restoring_mixed_autobiography():
    historical_report = AutobiographySentenceReview(
        index=0, text="我听过西岸路线封闭的传言，所以今天仍封着", ending="。",
        action="keep", basis="reported_claim", evidence_refs=("memory:road-1",),
    )
    corrected = "这件事我现在说不准。"
    assert restore_supported_autobiography_sentences(corrected, [historical_report]) == corrected

    settled_action = AutobiographySentenceReview(
        index=0, text="浅滩那块，是我冻的", ending="！", action="keep",
        basis="settled_action", evidence_refs=("event:ice-1",),
    )
    assert restore_supported_autobiography_sentences("我现在说不准。", [settled_action]) == (
        "我现在说不准。浅滩那块，是我冻的！"
    )


@pytest.mark.asyncio
async def test_null_subject_personal_question_uses_grounded_dialogue_and_one_retry(tmp_path):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    player_id, npc_id, place_id, event_id = uuid4(), uuid4(), uuid4(), uuid4()
    action = KnowledgeRecord(
        id=uuid4(), owner_id=npc_id, subject_id=npc_id, kind="observation",
        claim="我把浅滩冻出一片冰面。", summary="冻出冰面", action_outcome="succeeded",
        source_event_id=event_id, source_refs=[event_id], received_tick=0,
        visibility={"policy": "private"},
    )
    old_false_speech = KnowledgeRecord(
        id=uuid4(), owner_id=npc_id, holder_id=player_id, subject_id=npc_id, kind="memory",
        claim="Host privately said to Traveler: 「青蛙后来来报恩。」", received_tick=0,
        provenance=[ProvenanceReference(kind="observation", reference_id=str(uuid4()))],
        visibility={"policy": "subject_ids", "subject_ids": sorted([player_id, npc_id], key=str)},
    )
    state = WorldState(
        player_id=player_id,
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Shore"),
            player_id: WorldEntity(id=player_id, kind="character", name="Traveler", location_id=place_id),
            npc_id: WorldEntity(id=npc_id, kind="character", name="Host", location_id=place_id),
        },
        knowledge=[action, old_false_speech],
    )
    database = Database(f"sqlite:///{(tmp_path / 'npc-autobiography.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    created = repository.create_world(scope, NewWorld(title="NPC autobiography", state=state))
    view = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
    request = MessageRequest(
        request_id=uuid4(), world_id=created.world.world_id, branch_id=created.branch.branch_id,
        session_id=uuid4(), actor_id=player_id, expected_state_version=str(view.branch.state_version),
        mode="roleplay", text="你最近做了什么？",
    )

    class ModelFixture:
        def __init__(self):
            self.requests = []
            self.reply_count = 0

        async def generate(self, _scope, model_request):
            self.requests.append(model_request)
            schema = model_request.output_schema or {}
            if model_request.role_task is RoleTask.INTENT:
                return SimpleNamespace(normalized_output={
                    "target_id": str(npc_id), "purpose": "ask_npc_claim", "subject_id": None,
                    "navigation_intent": "none", "testimony_focus": "self_experience", "clarification": "",
                })
            if "utterance" in schema.get("properties", {}):
                self.reply_count += 1
                utterance = (
                    "浅滩那块，是我冻的！青蛙是冰面招来的。"
                    if self.reply_count == 1 else "浅滩那块，是我冻的。我还想再试一次。"
                )
                return SimpleNamespace(normalized_output={
                    "utterance": utterance, "testimony_focus": "self_experience",
                    "navigation": {"kind": "none", "route_id": None, "to_place_id": None,
                                   "person_id": None, "rumor_record_id": None},
                })
            audit_text = json.loads(model_request.messages[-1].content)
            refs = next(row for row in audit_text["npc_experience"]["settled_actions"])["evidence_ref"]
            if self.reply_count == 1:
                rows = [
                    {"index": 0, "action": "keep", "basis": "settled_action", "evidence_refs": [refs]},
                    {"index": 1, "action": "replace", "basis": "unsupported", "evidence_refs": [refs]},
                ]
            else:
                rows = [
                    {"index": 0, "action": "keep", "basis": "settled_action", "evidence_refs": [refs]},
                    {"index": 1, "action": "keep", "basis": "non_factual", "evidence_refs": []},
                ]
            return SimpleNamespace(normalized_output={"sentences": rows})

    model = ModelFixture()
    dispatcher = RulesActionDispatcher(repository, model, None, ACTION_INTENT_ADAPTER, RuleContext)
    try:
        result = await dispatcher._dialogue(scope, view, request, view.branch.state_version)
        assert "浅滩那块，是我冻的" in result["content"]
        assert "我还想再试一次" in result["content"]
        assert "青蛙" not in result["content"]
        assert [row.role_task for row in model.requests].count(RoleTask.INTENT) == 1
        assert model.reply_count == 2
        retry_context = json.loads(model.requests[-1].messages[-1].content)
        assert "previous_candidate" not in retry_context
        assert "earlier_own_words" not in retry_context
        after = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert after.state.current_tick == view.state.current_tick
    finally:
        database.dispose()


def test_judging_a_later_check_did_not_occur_needs_evidence():
    experience = {"settled_actions": [{"evidence_ref": "event:maintenance",
                  "semantic_type": "settled_action", "basis": "actor_action_receipt",
                  "text": "我测过轴承的温度。"}]}
    for basis in ("non_factual", "settled_action"):
        candidate = "我自己也没再去量过轴承。"
        reviewed = validate_autobiography_review(candidate, {"sentences": [{
            "index": 0, "action": "keep", "basis": basis,
            "evidence_refs": ["event:maintenance"] if basis == "settled_action" else [],
        }]}, experience=experience)
        assert reviewed and reviewed[0].action == "replace"

def test_unverified_event_absence_is_not_conversational_uncertainty():
    experience = {"settled_actions": [{"evidence_ref": "event:maintenance",
                  "semantic_type": "settled_action", "basis": "actor_action_receipt",
                  "text": "我测过轴承的温度。"}]}
    for text in ("后来有没有请我复检，我这边没有这回事。", "That never happened."):
        for basis in ("non_factual", "settled_action"):
            judgment = {"sentences": [{"index": 0, "action": "keep", "basis": basis,
                        "evidence_refs": ["event:maintenance"] if basis == "settled_action" else []}]}
            reviewed = validate_autobiography_review(text, judgment, experience=experience)
            assert reviewed and reviewed[0].action == "replace"
    for text in ("有没有新消息，我说不准。", "我不能说没有这回事。", "如果没有这回事，我就放心了。"):
        reviewed = validate_autobiography_review(text, {"sentences": [{
            "index": 0, "action": "keep", "basis": "non_factual", "evidence_refs": [],
        }]}, experience=experience)
        assert reviewed and reviewed[0].action == "keep"
