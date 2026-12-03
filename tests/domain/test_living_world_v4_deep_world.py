from __future__ import annotations

import json
from uuid import uuid4, uuid5

import pytest
from pydantic import ValidationError

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.visibility import project_player_state
from world_engine.domain.async_letters import AsyncLetterChangedEvent
from world_engine.domain.components import KnowledgeRecord, NpcInnerStateComponent, PlaceComponent, PlaceRoute
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.macro_evolution import (
    MacroEvolutionRecordedEvent,
    MacroStateComponent,
    OrgStanceNote,
    RumorNote,
    project_public_macro_state,
)
from world_engine.domain.models import TimeAdvancedEvent, WorldState
from world_engine.domain.open_actions import (
    ArtifactTransferPrimitive,
    AsyncNotePrimitive,
    NarrativeArtifactCreationPrimitive,
    OpenActionResolvedEvent,
    OpenOutcomePrimitives,
    open_action_chance,
    open_action_outcome,
    open_action_roll_digest,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import AsyncLetterIntent, OpenActionIntent, RuleContext
from world_engine.rules.engine import RuleEngine


def test_v4_backward_compatibility_empty_fields_excluded():
    assert "async_letters" not in WorldState.model_fields
    assert WorldState().async_letters == []
    assert "private_letter_store" not in WorldState().model_dump(mode="json")["metadata"]

    inner_dump = NpcInnerStateComponent().model_dump(mode="json")
    assert "chapter_memories" not in inner_dump
    assert "inbox_notes" not in inner_dump

    macro_dump = MacroStateComponent().model_dump(mode="json")
    assert "org_stances" not in macro_dump
    assert "public_org_stance_ids" not in macro_dump


def test_org_stance_and_carried_rumor_provenance_projection():
    region_id, actor_id = uuid4(), uuid4()
    stance_id, private_stance_id, rumor_id, origin_ref = uuid4(), uuid4(), uuid4(), uuid4()
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "current_tick": 5000,
            "entities": {
                str(region_id): {
                    "id": str(region_id),
                    "kind": "place",
                    "name": "老街",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "行者",
                    "location_id": str(region_id),
                },
            },
        }
    )

    pub_event = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=5000,
        add_org_stance=OrgStanceNote(
            stance_id=stance_id,
            org_name="老街互助会",
            summary="贴出告示征集旧站牌改线目击者。",
            updated_tick=5000,
        ),
        add_rumor=RumorNote(
            rumor_id=rumor_id,
            text="北码头停了一艘挂蓝灯的怪船。",
            source_refs=(origin_ref,),
            updated_tick=5000,
        ),
        reason="地区组织对改线传闻作出集体回应。",
    )
    priv_event = MacroEvolutionRecordedEvent(
        region_id=region_id,
        recorded_tick=5000,
        add_org_stance=OrgStanceNote(
            stance_id=private_stance_id,
            org_name="秘密理事会",
            summary="暗中转移了档案箱。",
            updated_tick=5000,
        ),
        reason="非公开组织动向。",
        visibility={"policy": "author_only"},
    )

    after = apply_event(apply_event(state, pub_event), priv_event)
    assert state_hash(after) == state_hash(apply_event(apply_event(state, pub_event), priv_event))

    projected = project_public_macro_state(after.entities[region_id].components["macro_state"], current_tick=5000)
    assert projected is not None
    assert len(projected["org_stances"]) == 1
    assert projected["org_stances"][0]["org_name"] == "老街互助会"
    assert projected["local_rumors"][0]["carried_from_elsewhere"] is True

    ctx = build_open_action_context(after, actor_id)
    assert ctx["location"]["macro_atmosphere"]["org_stances"] == [
        {"org_name": "老街互助会", "summary": "贴出告示征集旧站牌改线目击者。"},
    ]


def test_narrative_artifact_creation_transfer_chapter_memory_and_async_note():
    world_id, branch_id = uuid4(), uuid4()
    place_a, place_b = uuid4(), uuid4()
    actor_id, friend_id, absent_id = uuid4(), uuid4(), uuid4()
    ruleset_version = "0.1.0"
    start_tick = 20_000
    resolved_tick = start_tick + 600

    state = WorldState.model_validate(
        {
            "player_id": str(absent_id),
            "current_tick": resolved_tick,
            "entities": {
                str(place_a): {"id": str(place_a), "kind": "place", "name": "照相馆"},
                str(place_b): {"id": str(place_b), "kind": "place", "name": "修理棚"},
                str(actor_id): {"id": str(actor_id), "kind": "character", "name": "邵文", "location_id": str(place_a)},
                str(friend_id): {"id": str(friend_id), "kind": "character", "name": "唐梨", "location_id": str(place_a)},
                str(absent_id): {"id": str(absent_id), "kind": "character", "name": "安宁", "location_id": str(place_b)},
            },
        }
    )

    # 1. Create a unique narrative artifact, record a chapter memory, and leave an async note for absent An Ning.
    cmd1 = uuid4()
    chance = open_action_chance(state.entities[actor_id], difficulty="standard")
    digest1 = open_action_roll_digest(
        world_id=world_id, branch_id=branch_id, command_id=cmd1, ruleset_version=ruleset_version,
    )
    roll1 = int(digest1, 16) % 100 + 1
    ev1_id = uuid5(cmd1, f"{ruleset_version}:open_action.resolved")
    ev1 = OpenActionResolvedEvent(
        event_id=ev1_id,
        world_id=world_id,
        branch_id=branch_id,
        command_id=cmd1,
        ruleset_version=ruleset_version,
        # Archived v2 events could carry a private note inside the resolved action.
        policy_version="open.action.v2",
        actor_id=actor_id,
        location_id=place_a,
        participant_ids=(friend_id,),
        category="craft_repair",
        action_summary="冲印出缺角旧站牌底片并给不在场的安宁留字条",
        difficulty="standard",
        started_tick=start_tick,
        resolved_tick=resolved_tick,
        chance_percent=chance,
        roll=roll1,
        roll_digest=digest1,
        outcome=open_action_outcome(roll1, chance),
        inscribe_chapter_memory="第1月：与唐梨一起冲印出旧站牌底片，准备交给安宁核对。",
        create_artifact=NarrativeArtifactCreationPrimitive(
            name="缺角旧站牌底片",
            description="边角微卷的黑白底片，隐约可见旧公交站门牌号。",
            holder_id=actor_id,
        ),
        leave_note=AsyncNotePrimitive(
            recipient_id=absent_id,
            text="安宁，底片已经洗出来了，你回老街时来照相馆找我。",
        ),
        visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor_id), str(friend_id)))},
    )
    with pytest.raises(ValidationError):
        OpenActionResolvedEvent.model_validate(ev1.model_dump(mode="python") | {
            "rumor_seed": "这句没有出现在见证行动摘要里。",
        })

    after_create = apply_event(state, ev1)
    assert state_hash(after_create) == state_hash(apply_event(state, ev1))

    artifact_id = uuid5(ev1_id, "open_action.artifact")
    assert artifact_id in after_create.entities
    assert after_create.entities[artifact_id].name == "缺角旧站牌底片"
    assert after_create.entities[artifact_id].components["narrative_artifact"]["holder_id"] == str(actor_id)

    # Actor's chapter memory and item holder show up in context.
    actor_ctx = build_open_action_context(after_create, actor_id)
    assert actor_ctx["actor"]["inner_state"]["chapter_memories"] == [
        "第1月：与唐梨一起冲印出旧站牌底片，准备交给安宁核对。",
    ]
    item_entry = next(i for i in actor_ctx["local_items"] if i["id"] == str(artifact_id))
    assert item_entry["holder_name"] == "邵文"

    # Absent recipient receives the note in their own context and player projection, but others cannot see it.
    absent_ctx = build_open_action_context(after_create, absent_id)
    assert len(absent_ctx["actor"]["inner_state"]["unread_notes"]) == 1
    assert "底片已经洗出来了" in absent_ctx["actor"]["inner_state"]["unread_notes"][0]["text"]

    projected_for_absent = project_player_state(after_create.model_dump(mode="json"), str(absent_id))
    assert len(projected_for_absent["entities"][str(absent_id)]["components"]["inner_state"]["unread_notes"]) == 1

    projected_for_friend = project_player_state(after_create.model_dump(mode="json"), str(friend_id))
    assert "unread_notes" not in projected_for_friend["entities"][str(actor_id)]["components"].get("inner_state", {})

    # 2. Conservatively transfer the unique artifact to Tang Li via RuleEngine + reducer.
    engine = RuleEngine()
    chance = open_action_chance(after_create.entities[actor_id], difficulty="trivial")
    # Exercise a completed handover regardless of the randomly generated fixture IDs.
    for attempt in range(1000):
        cmd2 = uuid5(cmd1, f"handover-{attempt}")
        digest = open_action_roll_digest(world_id=world_id, branch_id=branch_id, command_id=cmd2, ruleset_version=ruleset_version)
        if open_action_outcome(int(digest, 16) % 100 + 1, chance) == "succeeded":
            break
    else:
        raise AssertionError("No successful fixture roll")
    transfer_intent = OpenActionIntent(
        category="daily_life",
        action_summary="把缺角旧站牌底片郑重交给唐梨保管",
        difficulty="trivial",
        duration_seconds=300,
        participant_ids=(friend_id,),
        on_success=OpenOutcomePrimitives(
            transfer_artifact=ArtifactTransferPrimitive(artifact_id=artifact_id, new_holder_id=friend_id),
        ),
        on_partial=OpenOutcomePrimitives(
            transfer_artifact=ArtifactTransferPrimitive(artifact_id=artifact_id, new_holder_id=friend_id),
        ),
        on_failure=OpenOutcomePrimitives(),
    )
    res = engine.evaluate(
        after_create,
        transfer_intent,
        RuleContext(world_id=world_id, branch_id=branch_id, actor_id=actor_id, command_id=cmd2, ruleset_version=ruleset_version),
    )
    assert any(event.type == "core.open_action_resolved.v1" for event in res.events), res.outcome
    after_transfer = after_create
    for ev in res.events:
        after_transfer = apply_event(after_transfer, ev)
    assert after_transfer.entities[artifact_id].components["narrative_artifact"]["holder_id"] == str(friend_id)


def test_async_letter_stays_at_origin_until_arrival_then_read_and_reply_commit_privately():
    world_id, branch_id = uuid4(), uuid4()
    place_a, place_b, sender_id, recipient_id, friend_id = (uuid4() for _ in range(5))
    route_ab, route_ba = uuid4(), uuid4()
    state = WorldState.model_validate({
        "player_id": str(recipient_id),
        "current_tick": 1_000,
        "entities": {
            str(place_a): {
                "id": str(place_a), "kind": "place", "name": "照相馆",
                "components": {"place": PlaceComponent(routes=[PlaceRoute(
                    route_id=route_ab, from_place_id=place_a, to_place_id=place_b, travel_ticks=300,
                )]).model_dump(mode="json")},
            },
            str(place_b): {
                "id": str(place_b), "kind": "place", "name": "修理棚",
                "components": {"place": PlaceComponent(routes=[PlaceRoute(
                    route_id=route_ba, from_place_id=place_b, to_place_id=place_a, travel_ticks=300,
                )]).model_dump(mode="json")},
            },
            str(sender_id): {"id": str(sender_id), "kind": "character", "name": "邵文", "location_id": str(place_a)},
            str(recipient_id): {"id": str(recipient_id), "kind": "character", "name": "安宁", "location_id": str(place_b)},
            str(friend_id): {"id": str(friend_id), "kind": "character", "name": "唐梨", "location_id": str(place_a)},
        },
        "knowledge": [KnowledgeRecord(
            id=uuid4(), holder_id=sender_id, subject_id=recipient_id, claim="邵文认识安宁。",
            kind="memory", received_tick=1_000,
        ).model_dump(mode="json")],
    })
    sender_context = RuleContext(
        world_id=world_id, branch_id=branch_id, actor_id=sender_id,
        command_id=uuid4(), ruleset_version="1.0.0",
    )
    recipient_id_for_letter = recipient_id
    engine = RuleEngine()
    opening_command = sender_context.command_id
    for attempt in range(1000):
        opening_command = uuid5(sender_context.command_id, f"letter-{attempt}")
        digest = open_action_roll_digest(
            world_id=world_id, branch_id=branch_id, command_id=opening_command, ruleset_version="1.0.0",
        )
        if open_action_outcome(int(digest, 16) % 100 + 1, open_action_chance(
            state.entities[sender_id], difficulty="trivial",
        )) == "succeeded":
            break
    else:
        raise AssertionError("No successful fixture roll")
    private_body = "底片已经显影完成，请你到修理棚取走。"
    private_paraphrase = "底片洗好了，等安宁到修理棚时交给她。"
    send = engine.evaluate(state, OpenActionIntent(
        category="daily_life",
        action_summary="底片洗好了，等安宁到修理棚时来拿",
        participant_ids=(friend_id,),
        duration_seconds=60,
        difficulty="trivial",
        on_success=OpenOutcomePrimitives(leave_note=AsyncNotePrimitive(
            recipient_id=recipient_id_for_letter,
            text=private_body,
        ), witness_memory=private_paraphrase, rumor_seed="底片处理完成，通知安宁到修理棚取件。",
            resulting_whim=private_paraphrase, inscribe_core_memory=private_paraphrase),
    ), sender_context.model_copy(update={"command_id": opening_command}))
    assert send.outcome.status == "succeeded"
    action_event = next(event for event in send.events if isinstance(event, OpenActionResolvedEvent))
    assert action_event.policy_version == "open.action.v3"
    assert action_event.leave_note is None
    assert action_event.action_summary == "把一封封好的信留在当前地点"
    assert "witness_memory" not in action_event.model_dump(mode="json")
    assert action_event.rumor_seed is None
    assert action_event.resulting_whim is None
    assert action_event.inscribe_core_memory is None
    with pytest.raises(ValidationError):
        OpenActionResolvedEvent.model_validate(action_event.model_dump(mode="python") | {
            "rumor_seed": "这句没有出现在见证行动摘要里。",
        })
    assert any(isinstance(event, AsyncLetterChangedEvent) and event.operation == "send" for event in send.events)
    after_send = state
    for event in send.events:
        after_send = apply_event(after_send, event)
    (letter,) = after_send.async_letters
    stored_state = after_send.model_dump(mode="json")
    assert "async_letters" not in stored_state
    assert stored_state["metadata"]["private_letter_store"]["version"] == "async_letters.v1"
    assert letter.delivery_place_id == place_a
    assert letter.delivered_tick is None
    assert after_send.entities[recipient_id].components.get("inner_state", {}).get("inbox_notes", []) == []
    assert project_player_state(after_send.model_dump(mode="json"), str(recipient_id))["own_private_letters"] == []
    observer_projection = project_player_state(after_send.model_dump(mode="json"), str(friend_id))
    observer_context = build_open_action_context(after_send, friend_id)
    observer_context_json = json.dumps(observer_context, ensure_ascii=False)
    observer_records = [
        record.model_dump(mode="json") for record in after_send.knowledge if record.holder_id == friend_id
    ]
    observer_surfaces = json.dumps(
        {"projection": observer_projection, "context": observer_context, "records": observer_records},
        ensure_ascii=False,
    )
    assert "action_summary" not in observer_context_json
    for private_phrase in (private_body, private_paraphrase, "等安宁到修理棚时来拿", "通知安宁到修理棚取件"):
        assert private_phrase not in observer_surfaces
    assert not any(event.type == "core.knowledge_acquired.v1" for event in send.events)

    arrived_tick = after_send.current_tick + 300
    advanced = apply_event(after_send, TimeAdvancedEvent(to_tick=arrived_tick))
    movement = MovementCompletedEvent(
        actor_id=recipient_id, route_id=route_ba, from_place_id=place_b, to_place_id=place_a,
        started_tick=after_send.current_tick, arrived_tick=arrived_tick,
    )
    arrived = apply_event(advanced, movement)
    delivered = arrived.async_letters[0]
    assert delivered.delivered_tick == arrived_tick
    recipient_projection = project_player_state(arrived.model_dump(mode="json"), str(recipient_id))
    assert recipient_projection["own_private_letters"][0]["can_read"] is True
    assert recipient_projection["own_private_letters"][0]["text"] == delivered.text
    assert project_player_state(arrived.model_dump(mode="json"), str(friend_id))["own_private_letters"] == []

    read = engine.evaluate(arrived, AsyncLetterIntent(
        operation="read", letter_id=delivered.letter_id,
    ), RuleContext(
        world_id=world_id, branch_id=branch_id, actor_id=recipient_id,
        command_id=uuid4(), ruleset_version="1.0.0",
    ))
    assert read.outcome.status == "succeeded"
    after_read = arrived
    for event in read.events:
        after_read = apply_event(after_read, event)
    assert after_read.async_letters[0].read_tick == arrived_tick

    reply = engine.evaluate(after_read, AsyncLetterIntent(
        operation="reply", letter_id=delivered.letter_id, reply_text="我到了照相馆，我们现在一起看底片。",
    ), RuleContext(
        world_id=world_id, branch_id=branch_id, actor_id=recipient_id,
        command_id=uuid4(), ruleset_version="1.0.0",
    ))
    assert reply.outcome.status == "succeeded"
    after_reply = after_read
    for event in reply.events:
        after_reply = apply_event(after_reply, event)
    assert after_reply.async_letters[0].reply_letter_id is not None
    response_letter = next(row for row in after_reply.async_letters if row.reply_to_letter_id == delivered.letter_id)
    assert response_letter.delivered_tick == arrived_tick
    sender_projection = project_player_state(after_reply.model_dump(mode="json"), str(sender_id))
    assert any(row.get("reply_text") == response_letter.text for row in sender_projection["own_private_letters"])

    replayed = state
    for event in (*send.events, TimeAdvancedEvent(to_tick=arrived_tick), movement, *read.events, *reply.events):
        replayed = apply_event(replayed, event)
    assert state_hash(after_reply) == state_hash(replayed)
