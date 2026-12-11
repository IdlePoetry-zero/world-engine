from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.adapters.models import RoleTask
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import (
    RulesActionDispatcher, _remove_unverified_navigation_clauses, _validate_dialogue_navigation,
)
from world_engine.domain.components import KnowledgeRecord, PlaceRoute, VisibilityScope
from world_engine.domain.models import AccessScope, NewWorld, WorldEntity, WorldState
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def _navigation(kind="none", *, route_id=None, to_place_id=None, person_id=None, rumor_record_id=None):
    return {
        "kind": kind,
        "route_id": route_id,
        "to_place_id": to_place_id,
        "person_id": person_id,
        "rumor_record_id": rumor_record_id,
    }


class _DialogueModel:
    def __init__(self, target_id, navigation_intent, reply):
        self.target_id = str(target_id)
        self.navigation_intent = navigation_intent
        self.reply = reply
        self.requests = []

    async def generate(self, _scope, request):
        self.requests.append(request)
        if request.role_task is RoleTask.INTENT:
            return SimpleNamespace(normalized_output={
                "target_id": self.target_id,
                "purpose": "dialogue",
                "navigation_intent": self.navigation_intent,
                "clarification": "",
            })
        if "sentences" in request.output_schema.get("properties", {}):
            audit_input = json.loads(request.messages[-1].content)
            spans = audit_input.get("candidate_risk_sentence_spans")
            if spans is None:
                spans = audit_input.get("candidate_sentence_spans", [])
            return SimpleNamespace(normalized_output={
                "sentences": [
                    {
                        "index": span["index"], "action": "replace",
                        "safe_intent": "neutral", "evidence_refs": [],
                    }
                    for span in spans
                ],
            })
        return SimpleNamespace(normalized_output=self.reply)


def _dialogue_fixture(tmp_path, *, with_route=False, rumor=None, bystander=False):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    player_id, npc_id, place_id = uuid4(), uuid4(), uuid4()
    destination_id = route_id = None
    routes = []
    if with_route:
        destination_id, route_id = uuid4(), uuid4()
        route = PlaceRoute(
            route_id=route_id, from_place_id=place_id, to_place_id=destination_id, travel_ticks=60,
        )
        routes.append(route.model_dump(mode="json"))
    entities = {
        place_id: WorldEntity(
            id=place_id,
            kind="place",
            name="Tea House",
            components={"place": {"routes": routes}},
        ),
        player_id: WorldEntity(
            id=player_id,
            kind="character",
            name="Traveler",
            location_id=place_id,
            components={"capabilities": {"grants": ["world.travel"]}},
        ),
        npc_id: WorldEntity(
            id=npc_id, kind="character", name="Host", location_id=place_id,
        ),
    }
    bystander_id = None
    if bystander:
        bystander_id = uuid4()
        entities[bystander_id] = WorldEntity(
            id=bystander_id, kind="person", name="Neighbor", location_id=place_id,
        )
    if destination_id is not None:
        entities[destination_id] = WorldEntity(
            id=destination_id, kind="place", name="Crossroads",
            components={"place": {"access_policy": "open"}},
        )
    knowledge = [
        KnowledgeRecord.model_validate(rumor.model_dump(mode="python") | {"owner_id": player_id})
    ] if rumor else []
    state = WorldState(player_id=player_id, entities=entities, knowledge=knowledge)
    database = Database(f"sqlite:///{(tmp_path / 'navigation.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    created = repository.create_world(scope, NewWorld(title="Navigation dialogue", state=state))
    view = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
    return database, scope, repository, view, player_id, npc_id, bystander_id, route_id, destination_id


async def _send_dialogue(repository, scope, view, actor_id, npc_id, *, text, navigation_intent, reply):
    request = MessageRequest(
        request_id=uuid4(), world_id=view.world.world_id, branch_id=view.branch.branch_id,
        session_id=uuid4(), actor_id=actor_id, expected_state_version=str(view.branch.state_version),
        mode="roleplay", text=text,
    )
    model = _DialogueModel(npc_id, navigation_intent, reply)
    dispatcher = RulesActionDispatcher(repository, model, None, ACTION_INTENT_ADAPTER, RuleContext)
    result = await dispatcher._dialogue(scope, view, request, int(view.branch.state_version))
    return request, result, model


@pytest.mark.asyncio
async def test_navigation_request_does_not_echo_or_remember_unregistered_direction(tmp_path):
    database, scope, repository, view, player_id, npc_id, _, route_id, destination_id = _dialogue_fixture(
        tmp_path, with_route=True,
    )
    try:
        request, result, model = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="我确实想在附近慢慢安顿下来，刚来的人通常会先问哪家店或哪位街坊有没有空房吗？",
            navigation_intent="lodging",
            reply={
                "utterance": "住宿的话，可以去Crossroads，或去甲乙街问掌柜。",
                "navigation": _navigation(
                    "destination", route_id=str(route_id), to_place_id=str(destination_id),
                ),
            },
        )

        assert "Crossroads" not in result["content"]
        assert "甲乙街" not in result["content"]
        assert "住宿这件事，我暂时无法确认哪里能提供" in result["content"]
        assert result["navigation_guidance"] == {"kind": "unknown"}
        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "Crossroads" not in npc_reply.claim and "甲乙街" not in npc_reply.claim
        assert npc_reply.claim in result["content"]
        assert after.state.current_tick == view.state.current_tick
        reply_prompt = model.requests[-1].messages[-1].content
        assert "public_destinations" in reply_prompt and "known_rumors" in reply_prompt
        assert '"navigation_intent": "lodging"' in reply_prompt
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_navigation_destination_must_match_a_currently_accessible_route(tmp_path):
    database, scope, repository, view, player_id, npc_id, _, route_id, destination_id = _dialogue_fixture(
        tmp_path, with_route=True,
    )
    try:
        request, result, _ = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="Where can I go next?", navigation_intent="destination",
            reply={
                "utterance": "Head to Phantom Alley.",
                "navigation": _navigation("destination", route_id=str(uuid4()), to_place_id=str(destination_id)),
            },
        )
        assert "Phantom Alley" not in result["content"]
        assert result["navigation_guidance"] == {"kind": "unknown"}
        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "Phantom Alley" not in npc_reply.claim
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_valid_route_is_rendered_from_its_current_reference_not_free_text(tmp_path):
    database, scope, repository, view, player_id, npc_id, _, route_id, destination_id = _dialogue_fixture(
        tmp_path, with_route=True,
    )
    try:
        request, result, _ = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="我想找个能继续往前走的地方。", navigation_intent="destination",
            reply={
                "utterance": "去幻影小巷吧。",
                "navigation": _navigation(
                    "destination", route_id=str(route_id), to_place_id=str(destination_id),
                ),
            },
        )
        assert "Crossroads" in result["content"]
        assert "幻影小巷" not in result["content"]
        assert result["navigation_guidance"] == {
            "kind": "destination", "route_id": str(route_id), "destination_id": str(destination_id),
            "destination_name": "Crossroads",
        }
        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "Crossroads" in npc_reply.claim and "幻影小巷" not in npc_reply.claim
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_person_guidance_must_reference_a_present_dialogue_target(tmp_path):
    database, scope, repository, view, player_id, npc_id, neighbor_id, _, _ = _dialogue_fixture(
        tmp_path, bystander=True,
    )
    try:
        request, result, _ = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="附近有什么人可以问问吗？", navigation_intent="person",
            reply={
                "utterance": "去找不在场的掌柜。",
                "navigation": _navigation("person", person_id=str(neighbor_id)),
            },
        )
        assert "Neighbor" in result["content"]
        assert "掌柜" not in result["content"]
        assert result["navigation_guidance"] == {
            "kind": "person", "person_id": str(neighbor_id), "person_name": "Neighbor",
        }
        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "Neighbor" in npc_reply.claim and "掌柜" not in npc_reply.claim
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_only_a_shared_registered_non_directive_rumor_can_be_repeated_as_a_clue(tmp_path):
    rumor_id = uuid4()
    rumor = KnowledgeRecord(
        id=rumor_id, owner_id=uuid4(), kind="rumor",
        claim="听说河边有家小客栈，最近是否营业还不清楚。",
        visibility=VisibilityScope(policy="public"),
    )
    database, scope, repository, view, player_id, npc_id, *_ = _dialogue_fixture(tmp_path, rumor=rumor)
    try:
        request, result, model = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="你听过什么可能的去处吗？", navigation_intent="destination",
            reply={
                "utterance": "今晚直接去甲乙街的小店。",
                "navigation": _navigation("rumor", rumor_record_id=str(rumor_id)),
            },
        )
        prompt = json.loads(model.requests[1].messages[-1].content)
        clue, = prompt["known_rumors"]
        assert clue["route_checkability"] == {
            "status": "rumor_only_no_current_public_route", "matched_places": [],
        }
        assert "听说河边有家小客栈" in result["content"]
        assert result["content"].count("听说") == 1
        assert "指不出" in result["content"]
        assert "尚未核实" in result["content"]
        assert "甲乙街" not in result["content"]
        assert result["navigation_guidance"] == {
            "kind": "rumor", "rumor_record_id": str(rumor_id),
            "text": rumor.claim, "status": "unverified",
        }
        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "听说河边有家小客栈" in npc_reply.claim
        assert "甲乙街" not in npc_reply.claim
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_non_navigation_dialogue_keeps_the_free_character_reply(tmp_path):
    database, scope, repository, view, player_id, npc_id, *_ = _dialogue_fixture(tmp_path)
    try:
        _, result, model = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="你刚才去哪儿了？", navigation_intent="none",
            reply={
                "utterance": "今天挺安静，我正好想听你说说近况。",
                "navigation": _navigation(),
            },
        )
        assert "今天挺安静，我正好想听你说说近况。" in result["content"]
        assert "navigation_guidance" not in result
        assert any(
            "询问他人过去/当前位置" in message.content for message in model.requests[0].messages
        )
    finally:
        database.dispose()


@pytest.mark.asyncio
async def test_spontaneous_navigation_sentence_is_removed_without_losing_other_dialogue_or_temporal_review(
    tmp_path,
):
    rumor = KnowledgeRecord(
        id=uuid4(), owner_id=uuid4(), kind="rumor",
        claim="红雾这几日仍没有散去。",
        visibility=VisibilityScope(policy="public"),
    )
    database, scope, repository, view, player_id, npc_id, *_ = _dialogue_fixture(tmp_path, rumor=rumor)
    try:
        request, result, model = await _send_dialogue(
            repository, scope, view, player_id, npc_id,
            text="红雾的事你怎么看？", navigation_intent="none",
            reply={
                "utterance": (
                    "我愿意帮你调查。红雾还罩着天，我也还没查清。"
                    "你要是愿意搭把手，可以先去博丽神社登记这条线索。"
                ),
                "navigation": _navigation(),
            },
        )

        assert "我愿意帮你调查。" in result["content"]
        assert "博丽神社" not in result["content"]
        assert len(model.requests) == 3
        audit_input = json.loads(model.requests[-1].messages[-1].content)
        assert "博丽神社" not in json.dumps(audit_input, ensure_ascii=False)
        reviewed_spans = audit_input.get("candidate_risk_sentence_spans")
        if reviewed_spans is None:
            reviewed_spans = audit_input["candidate_sentence_spans"]
        assert reviewed_spans and all("博丽神社" not in span["text"] for span in reviewed_spans)

        after = repository.read_world(scope, request.world_id, request.branch_id)
        npc_reply = next(record for record in after.state.knowledge
                         if record.holder_id == player_id and record.subject_id == npc_id)
        assert "博丽神社" not in npc_reply.claim
        assert "我愿意帮你调查。" in npc_reply.claim
    finally:
        database.dispose()


def test_registered_rumors_are_referenced_and_actionable_rumor_text_is_rejected():
    rumor_id = str(uuid4())
    destinations = []
    askable_people = []
    safe_rumors = [{"rumor_id": rumor_id, "claim": "听说河边有家小客栈，最近是否营业还不清楚。"}]

    accepted = _validate_dialogue_navigation(
        _navigation("rumor", rumor_record_id=rumor_id), destinations, askable_people, safe_rumors,
    )
    assert accepted == {
        "kind": "rumor", "rumor_record_id": rumor_id,
        "text": safe_rumors[0]["claim"], "status": "unverified",
    }

    actionable_rumors = [{"rumor_id": rumor_id, "claim": "你可以去河边那家客栈问问。"}]
    rejected = _validate_dialogue_navigation(
        _navigation("rumor", rumor_record_id=rumor_id), destinations, askable_people, actionable_rumors,
    )
    assert rejected == {"kind": "unknown"}


@pytest.mark.parametrize("intent", ["lodging", "service", "resource"])
def test_a_reachable_destination_does_not_prove_a_service_matches_the_request(intent):
    destination_id = str(uuid4())
    route_id = str(uuid4())
    destination = [{
        "route_id": route_id, "to_place_id": destination_id, "destination_name": "Crossroads",
    }]
    candidate = _navigation("destination", route_id=route_id, to_place_id=destination_id)

    assert _validate_dialogue_navigation(
        candidate, destination, [], [], navigation_intent=intent,
    ) == {"kind": "unknown"}


def test_free_form_filter_preserves_observations_and_first_person_intentions():
    observation = "说实在的，红雾把日光一遮，我这边也没弄清楚到底是怎么回事——只知道得往雾里去看。"
    first_person_intention = "我想去雾里看看，再查清红雾的来由。"
    suggestion = "红雾把日光一遮，你要是愿意搭把手，可以先去博丽神社登记这条线索。"

    assert _remove_unverified_navigation_clauses(observation) == observation
    assert _remove_unverified_navigation_clauses(first_person_intention) == first_person_intention
    assert _remove_unverified_navigation_clauses(suggestion) == "红雾把日光一遮。"
