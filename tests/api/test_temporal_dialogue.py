from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.adapters.models import RoleTask
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.temporal_context import (
    build_temporal_context,
    conservative_temporal_rewrite,
    current_temporal_evidence,
    knowledge_temporal_source_type,
    pair_dialogue_temporal_evidence,
    shared_public_temporal_projection,
    temporal_risk_sentence_spans,
    validated_temporal_review,
)
from world_engine.domain.async_letters import AsyncLetterRecord
from world_engine.domain.components import KnowledgeRecord, NarrativeArtifactComponent, ProvenanceReference
from world_engine.domain.models import AccessScope, NewWorld, WorldEntity, WorldState
from world_engine.application.scene_followups import project_scene_followups
from world_engine.application.visibility import project_player_state
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


_C_RED_MIST_HISTORY = "红雾出现后，凭直觉向湖的方向调查。"
_C_RED_MIST_REPLY = (
    "规矩说白了就那几样：先各自把符卡名称和招式说清楚，再定个三轮限额，确认双方都没异议才开打——"
    "不计伤害，按有效轮数算，同分就算和局。"
    "至于我嘛……红雾那股怪味还没消停，眼下真没心思陪你打。"
    "愿不愿意，得看我把湖边那趟跑完回来心情怎么样，你先别把我算成答应了。"
)
_NO_NAVIGATION = {
    "kind": "none", "route_id": None, "to_place_id": None,
    "person_id": None, "rumor_record_id": None,
}


def _make_dialogue_world(tmp_path):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    player_id, npc_id, place_id = uuid4(), uuid4(), uuid4()
    entities = {
        place_id: WorldEntity(id=place_id, kind="place", name="Shrine"),
        player_id: WorldEntity(id=player_id, kind="character", name="Traveler", location_id=place_id),
        npc_id: WorldEntity(
            id=npc_id, kind="character", name="Host", location_id=place_id,
            components={"personality": {"traits": [_C_RED_MIST_HISTORY], "locked_fields": ["traits"]}},
        ),
    }
    from world_engine.domain.story_nodes import STORY_OPENING_METADATA
    state = WorldState(player_id=player_id, entities=entities, metadata={STORY_OPENING_METADATA: "winter"})
    database = Database(f"sqlite:///{(tmp_path / 'temporal-dialogue.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    created = repository.create_world(scope, NewWorld(title="Temporal dialogue", state=state))
    view = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
    request = MessageRequest(
        request_id=uuid4(), world_id=created.world.world_id, branch_id=created.branch.branch_id,
        session_id=uuid4(), actor_id=player_id, expected_state_version=str(created.branch.state_version),
        mode="roleplay", text="这里通常怎样约定规则？你愿意切磋吗？",
    )
    return database, scope, repository, view, request, player_id, npc_id


class _TemporalDialogueModel:
    def __init__(self, npc_id, reply, review):
        self.npc_id = str(npc_id)
        self.reply = reply
        self.review = review
        self.requests = []

    async def generate(self, _scope, request):
        self.requests.append(request)
        if request.role_task is RoleTask.INTENT:
            result = {
                "target_id": self.npc_id, "clarification": "", "purpose": "dialogue",
                "navigation_intent": "none",
            }
        elif len([row for row in self.requests if row.role_task is RoleTask.SOCIAL_ADJUDICATION]) == 1:
            result = self.reply
        else:
            result = self.review
        return SimpleNamespace(normalized_output=result)


@pytest.mark.asyncio
async def test_c_red_mist_history_is_removed_without_losing_rule_or_invitation_reply(tmp_path):
    database, scope, repository, view, request, player_id, npc_id = _make_dialogue_world(tmp_path)
    model = _TemporalDialogueModel(
        npc_id,
        {"utterance": _C_RED_MIST_REPLY, "navigation": _NO_NAVIGATION},
        {"sentences": [{
            "index": 1, "action": "replace", "safe_intent": "defer", "evidence_refs": [],
        }]},
    )
    dispatcher = RulesActionDispatcher(repository, model, None, ACTION_INTENT_ADAPTER, RuleContext)
    try:
        result = await dispatcher._dialogue(scope, view, request, int(view.branch.state_version))
        content = result["content"]
        dialogue = json.loads(model.requests[1].messages[-1].content)
        opening = dialogue["temporal_context"]["temporal_context"]["current_chapter_incident"]
        assert opening["opening_id"] == "winter"
        assert "红雾" not in str(opening["current_public_evidence"])
        assert "同分就算和局" in content
        assert "眼下" not in content and "红雾" not in content and "没消停" not in content
        assert "别把我算成答应了" in content
        assert [row.role_task for row in model.requests] == [
            RoleTask.INTENT, RoleTask.SOCIAL_ADJUDICATION, RoleTask.SOCIAL_ADJUDICATION,
        ]
        audit_context = json.loads(model.requests[2].messages[-1].content)
        assert audit_context["candidate_sentence_spans"] == [{
            "index": 1, "text": "至于我嘛……红雾那股怪味还没消停，眼下真没心思陪你打。",
        }]
        after = repository.read_world(scope, request.world_id, request.branch_id)
        stored_reply = next(
            row for row in after.state.knowledge
            if row.holder_id == player_id and row.subject_id == npc_id and row.kind == "memory"
        )
        assert stored_reply.claim == content.split("：「", 1)[1].rsplit("」", 1)[0]
        assert "红雾" not in stored_reply.claim
        assert after.state.current_tick == view.state.current_tick
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_scene_followup_uses_named_npc_dialogue_and_current_tracked_holder_evidence(tmp_path):
    database, scope, repository, initial, request, player_id, npc_id = _make_dialogue_world(tmp_path)
    try:
        place_id = initial.state.entities[npc_id].location_id
        exchange_id = uuid4()
        artifact_id = uuid4()
        entities = dict(initial.state.entities)
        entities[artifact_id] = WorldEntity(
            id=artifact_id,
            kind="item",
            name="手绘近道草图",
            location_id=place_id,
            components={
                "narrative_artifact": NarrativeArtifactComponent(
                    holder_id=npc_id,
                    created_tick=0,
                    last_transfer_event_id=uuid4(),
                    updated_tick=100,
                    tracking_version="held_item_location.v1",
                ).model_dump(mode="json"),
            },
        )
        shared_exchange_memory = [
            KnowledgeRecord(
                id=uuid4(), holder_id=player_id, subject_id=npc_id, kind="memory",
                claim="那张手绘近道草图，我替你收着。", received_tick=50,
                provenance=[ProvenanceReference(kind="observation", reference_id=str(exchange_id))],
            ),
            KnowledgeRecord(
                id=uuid4(), holder_id=npc_id, subject_id=player_id, kind="memory",
                claim="谢谢你把草图交给我。", received_tick=50,
                provenance=[ProvenanceReference(kind="observation", reference_id=str(exchange_id))],
            ),
        ]
        state = initial.state.model_copy(update={
            "current_tick": 100,
            "entities": entities,
            "knowledge": shared_exchange_memory,
        })
        created = repository.create_world(scope, NewWorld(title="Tracked artifact followup", state=state))
        view = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        player_scene = project_player_state(view.state.model_dump(mode="json"), str(player_id))
        followup = next(
            row for row in project_scene_followups(
                view.state.model_dump(mode="json"), str(player_id), player_scene["entities"],
            )
            if row["id"] == f"artifact:{artifact_id}"
        )
        current_ref = f"artifact:{artifact_id}"
        calls = []

        class ModelFixture:
            async def generate(self, _scope, model_request):
                calls.append(model_request)
                assert model_request.role_task is RoleTask.SOCIAL_ADJUDICATION
                if len(calls) == 1:
                    return SimpleNamespace(normalized_output={
                        "utterance": "那张手绘近道草图还在我这儿收着。", "navigation": _NO_NAVIGATION,
                    })
                audit_input = json.loads(model_request.messages[-1].content)
                assert audit_input["current_evidence"] == [{
                    "evidence_ref": current_ref,
                    "source_type": "tracked_artifact_custody",
                    "artifact_id": str(artifact_id),
                    "summary": "「手绘近道草图」目前由Host保管。",
                    "holder_id": str(npc_id),
                    "tick": "100",
                }]
                assert any(
                    row["id"] == current_ref
                    for row in audit_input["historical_context"]["shared_followup_topics"]
                )
                return SimpleNamespace(normalized_output={"sentences": [{
                    "index": 0, "action": "keep", "safe_intent": "neutral", "evidence_refs": [current_ref],
                }]})

        dispatcher = RulesActionDispatcher(repository, ModelFixture(), None, ACTION_INTENT_ADAPTER, RuleContext)
        exact_followup_request = request.model_copy(update={
            "request_id": uuid4(),
            "world_id": created.world.world_id,
            "branch_id": created.branch.branch_id,
            "expected_state_version": str(view.branch.state_version),
            "mode": "roleplay",
            "text": followup["question"],
        })

        result = await dispatcher._dialogue(scope, view, exact_followup_request, view.branch.state_version)

        assert [row.role_task for row in calls] == [RoleTask.SOCIAL_ADJUDICATION, RoleTask.SOCIAL_ADJUDICATION]
        assert result["kind"] == "dialogue" and result["elapsed_ticks"] == "0"
        assert result["references"] == [str(npc_id)]
        assert "还在我这儿收着" in result["content"]
        after = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert after.state.current_tick == 100
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_free_visible_item_custody_question_is_dialogue_when_classifier_calls_it_entity_status(tmp_path):
    database, scope, repository, initial, request, player_id, npc_id = _make_dialogue_world(tmp_path)
    try:
        place_id = initial.state.entities[npc_id].location_id
        artifact_id = uuid4()
        entities = dict(initial.state.entities)
        entities[artifact_id] = WorldEntity(
            id=artifact_id,
            kind="item",
            name="手绘近道草图",
            location_id=place_id,
            components={
                "narrative_artifact": NarrativeArtifactComponent(
                    holder_id=npc_id,
                    created_tick=0,
                    last_transfer_event_id=uuid4(),
                    updated_tick=100,
                    tracking_version="held_item_location.v1",
                ).model_dump(mode="json"),
            },
        )
        state = initial.state.model_copy(update={"current_tick": 100, "entities": entities})
        created = repository.create_world(scope, NewWorld(title="Custody question", state=state))
        view = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        calls = []

        class MisclassifyingModel:
            async def generate(self, _scope, model_request):
                calls.append(model_request)
                if model_request.role_task is RoleTask.INTENT:
                    return SimpleNamespace(normalized_output={
                        "target_id": str(npc_id), "purpose": "ask_npc_claim",
                        "subject_id": str(artifact_id), "predicate": "entity_status", "effective_tick": None,
                        "navigation_intent": "none", "clarification": "",
                    })
                assert model_request.role_task is RoleTask.SOCIAL_ADJUDICATION
                return SimpleNamespace(normalized_output={
                    "utterance": "这张图的来历我还记得。", "navigation": _NO_NAVIGATION,
                })

        dispatcher = RulesActionDispatcher(
            repository, MisclassifyingModel(), None, ACTION_INTENT_ADAPTER, RuleContext,
        )
        freeform_request = request.model_copy(update={
            "request_id": uuid4(),
            "world_id": created.world.world_id,
            "branch_id": created.branch.branch_id,
            "expected_state_version": str(view.branch.state_version),
            "mode": "roleplay",
            "text": "我问Host：你还保管着这张手绘近道草图吗？",
        })

        result = await dispatcher._dialogue(scope, view, freeform_request, view.branch.state_version)

        assert [row.role_task for row in calls] == [RoleTask.INTENT, RoleTask.SOCIAL_ADJUDICATION]
        assert result["kind"] == "dialogue" and result["elapsed_ticks"] == "0"
        assert result["references"] == [str(npc_id)]
        after = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert after.state.current_tick == 100
    finally:
        database.dispose()


def test_english_flood_example_rewrites_only_the_stale_current_claim():
    history = ["The flood began last spring, and she inspected the bridge."]
    candidate = "The flood is still rising; I want to check the bridge again."
    assert temporal_risk_sentence_spans(candidate, history) == [
        {"index": 0, "text": "The flood is still rising;"},
    ]
    result = validated_temporal_review(
        candidate,
        {"sentences": [{
            "index": 0, "action": "replace", "safe_intent": "neutral", "evidence_refs": [],
        }]},
        historical_sources=history,
        admissible_evidence_ids=set(),
    )
    assert result is not None
    assert "flood is still rising" not in result
    assert "I want to check the bridge again" in result
    assert ";;" not in result


def test_only_joint_public_current_evidence_is_admissible_and_letters_are_dated():
    observation = {"id": "obs-1", "title": "Current sound", "description": "A bell is ringing.",
                   "start_tick": 95}
    first = {
        "metadata": {"public_description": "Starting description"},
        "local_ambient_observations": [observation],
        "scene_opportunities": [{"id": "player-only-opportunity", "text": "private lead"}],
        "story_milestones": [{"record_id": "old-story", "resolved_tick": 2}],
    }
    second = {
        "metadata": {"public_description": "Starting description"},
        "local_ambient_observations": [observation],
        "scene_opportunities": [{"id": "npc-only-opportunity", "text": "private plan"}],
        "story_milestones": [{"record_id": "old-story", "resolved_tick": 2}],
    }
    projection = shared_public_temporal_projection(first, second)
    assert "scene_opportunities" not in projection
    assert projection["local_ambient_observations"] == [observation]
    context = build_temporal_context(current_tick=100, day_seconds=100, public_projection=projection)
    assert context["temporal_context"]["world_start_description"] == "Starting description"
    assert context["temporal_context"]["active_local_observations"] == [observation]
    assert context["temporal_context"]["settled_public_story_milestones"][0]["resolved_tick"] == 2

    npc_id, player_id = uuid4(), uuid4()
    recent = AsyncLetterRecord(
        letter_id=uuid4(), sender_id=npc_id, sender_name="Host", recipient_id=player_id,
        origin_place_id=uuid4(), delivery_method="registered_contact", delivery_channel="mail",
        text="I can see the bridge is flooded today.", sent_tick=99, delivered_tick=99,
        last_event_id=uuid4(),
    )
    stale = recent.model_copy(update={"letter_id": uuid4(), "sent_tick": 10, "delivered_tick": 10,
                                      "last_event_id": uuid4()})
    letter_history, current_ids = pair_dialogue_temporal_evidence(
        [recent, stale], speaker_id=npc_id, listener_id=player_id,
        current_tick=100, recent_window_ticks=1,
    )
    temporal_context = {"temporal_context": {"active_local_observations": [observation]}}
    evidence, allowed = current_temporal_evidence(temporal_context, letter_history)
    assert {row["evidence_ref"] for row in evidence} == {"observation:obs-1", f"letter:{recent.letter_id}"}
    assert allowed == {"observation:obs-1", f"letter:{recent.letter_id}"}
    assert current_ids == {f"letter:{recent.letter_id}"}
    assert all(row["time_status"] != "recent_pair_report" for row in letter_history if row["sent_tick"] == 10)


def test_current_evidence_reference_is_required_before_preserving_a_risky_sentence():
    candidate = "The flood is still rising."
    history = ["The flood started last year."]
    wrong_reference = {"sentences": [{
        "index": 0, "action": "keep", "safe_intent": "neutral", "evidence_refs": ["old-letter"],
    }]}
    assert validated_temporal_review(
        candidate, wrong_reference, historical_sources=history, admissible_evidence_ids=set(),
    ) is None
    current_reference = {"sentences": [{
        "index": 0, "action": "keep", "safe_intent": "neutral", "evidence_refs": ["observation:current"],
    }]}
    assert validated_temporal_review(
        candidate,
        current_reference,
        historical_sources=history,
        admissible_evidence_ids={"observation:current"},
    ) == candidate
    assert conservative_temporal_rewrite(candidate, history) == "I'm not sure about that."


def test_history_corrections_and_lack_of_evidence_are_preserved_but_current_denials_are_not():
    history = [_C_RED_MIST_HISTORY]
    correction = "红雾那事我可没说是今天见的，别自己加料。"
    lack_of_evidence = "我没有证据说红雾现在还在。"
    assert temporal_risk_sentence_spans(correction, history)
    assert temporal_risk_sentence_spans(lack_of_evidence, history)

    for statement in (correction, lack_of_evidence):
        spans = temporal_risk_sentence_spans(statement, history)
        checked = validated_temporal_review(
            statement,
            {"sentences": [{
                "index": spans[0]["index"], "action": "non_current_evidence",
                "safe_intent": "neutral", "evidence_refs": [],
            }]},
            historical_sources=history,
            admissible_evidence_ids=set(),
        )
        assert checked == statement

    unsupported_now = "红雾今天已经没有了。"
    invalid = {"sentences": [{
        "index": 0, "action": "non_current_evidence", "safe_intent": "neutral", "evidence_refs": [],
    }]}
    assert validated_temporal_review(
        unsupported_now, invalid, historical_sources=history, admissible_evidence_ids=set(),
    ) is None


def test_only_adjacent_generated_fallbacks_are_deduplicated():
    history = [_C_RED_MIST_HISTORY]
    repeated_status = "红雾仍在。红雾仍在。红雾仍在。"
    repeated_fallback = conservative_temporal_rewrite(repeated_status, history)
    assert repeated_fallback == "这件事我现在说不准。"
    assert conservative_temporal_rewrite("Hello. Hello.", ["an unrelated older matter"]) == "Hello. Hello."


def test_pack_fact_and_repeated_memory_have_explicit_non_current_source_types():
    pack_fact = KnowledgeRecord(
        id=uuid4(), owner_id=uuid4(), kind="fact", claim="An older event was reported.", received_tick=0,
        provenance=[ProvenanceReference(kind="pack", reference_id="pack.background.1")],
    )
    repeated_memory = KnowledgeRecord(
        id=uuid4(), owner_id=uuid4(), holder_id=uuid4(), subject_id=uuid4(), kind="memory",
        claim="An earlier speaker said it was happening.", received_tick=0,
        provenance=[ProvenanceReference(kind="observation", reference_id=str(uuid4()))],
    )
    assert knowledge_temporal_source_type(pack_fact) == "pack_background"
    assert knowledge_temporal_source_type(repeated_memory) == "prior_dialogue_or_memory"
