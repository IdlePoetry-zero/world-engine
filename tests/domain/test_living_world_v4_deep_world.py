from __future__ import annotations

from uuid import uuid4, uuid5

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.visibility import project_player_state
from world_engine.domain.components import NpcInnerStateComponent
from world_engine.domain.macro_evolution import (
    MacroEvolutionRecordedEvent,
    MacroStateComponent,
    OrgStanceNote,
    RumorNote,
    project_public_macro_state,
)
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import (
    OPEN_ACTION_POLICY,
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
from world_engine.rules.contracts import OpenActionIntent, RuleContext
from world_engine.rules.engine import RuleEngine


def test_v4_backward_compatibility_empty_fields_excluded():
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
        policy_version=OPEN_ACTION_POLICY,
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
    cmd2 = uuid4()
    transfer_intent = OpenActionIntent(
        actor_id=actor_id,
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
        RuleContext(world_id=world_id, branch_id=branch_id, command_id=cmd2, ruleset_version=ruleset_version),
    )
    assert res.accepted is True
    after_transfer = after_create
    for ev in res.events:
        after_transfer = apply_event(after_transfer, ev)
    assert after_transfer.entities[artifact_id].components["narrative_artifact"]["holder_id"] == str(friend_id)
