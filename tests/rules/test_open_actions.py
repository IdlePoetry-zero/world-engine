from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import (
    OPEN_ACTION_POLICY,
    OpenActionResolvedEvent,
    open_action_chance,
    open_action_outcome,
    open_action_roll_digest,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules import RuleContext, RuleEngine


def _open_world_state():
    place_id, distant_place_id, actor_id, landlord_id, friend_id, radio_id = (uuid4() for _ in range(6))
    parts_holder_id, parts_sink_id, relation_landlord_id, relation_friend_id = (uuid4() for _ in range(4))
    state = WorldState.model_validate(
        {
            "player_id": str(actor_id),
            "metadata": {"pack_id": "modern_city", "title": "Open Action Test City"},
            "entities": {
                str(place_id): {
                    "id": str(place_id),
                    "kind": "place",
                    "name": "老街公寓客厅",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(distant_place_id): {
                    "id": str(distant_place_id),
                    "kind": "place",
                    "name": "城北仓库",
                    "components": {"place": {"place_type": "site", "routes": []}},
                },
                str(actor_id): {
                    "id": str(actor_id),
                    "kind": "character",
                    "name": "林默",
                    "location_id": str(place_id),
                    "components": {
                        "needs": {"rest": {"value": 60}, "social": {"value": 40}},
                        "skills": {"skills": {"skill.mechanics": {"level": "40", "experience": 100}}},
                        "attributes": {"values": {"attribute.dexterity": 10}},
                        "inventory": {"lots": [{
                            "lot_id": str(uuid4()),
                            "account_id": str(parts_holder_id),
                            "resource_id": "electronic_parts",
                            "quantity": "2",
                        }]},
                    },
                },
                str(landlord_id): {
                    "id": str(landlord_id),
                    "kind": "character",
                    "name": "房东老周",
                    "location_id": str(place_id),
                    "components": {"public_role": "房东"},
                },
                str(friend_id): {
                    "id": str(friend_id),
                    "kind": "character",
                    "name": "苏青",
                    "location_id": str(distant_place_id),
                    "components": {"public_role": "邻居"},
                },
                str(radio_id): {
                    "id": str(radio_id),
                    "kind": "item",
                    "name": "坏掉的老式收音机",
                    "location_id": str(place_id),
                    "components": {
                        "public_description": "一台外壳生锈、无法出声的老式收音机。",
                        "open_state_tags": {"tags": ["broken"], "revision": 1},
                    },
                },
            },
            "resources": {
                str(parts_holder_id): {
                    "resource_id": "electronic_parts",
                    "balance": "2",
                    "owner_id": str(actor_id),
                    "account_type": "holder",
                },
                str(parts_sink_id): {
                    "resource_id": "electronic_parts",
                    "balance": "0",
                    "owner_id": None,
                    "account_type": "consumption_sink",
                },
            },
            "relations": [
                {
                    "id": str(relation_landlord_id),
                    "from_id": str(landlord_id),
                    "to_id": str(actor_id),
                    "dimensions": {"trust": 10},
                },
                {
                    "id": str(relation_friend_id),
                    "from_id": str(friend_id),
                    "to_id": str(actor_id),
                    "dimensions": {"affection": 20},
                },
            ],
        }
    )
    return state, place_id, distant_place_id, actor_id, landlord_id, friend_id, radio_id, parts_holder_id


def _context(actor_id: UUID, command_id: UUID) -> RuleContext:
    return RuleContext(
        world_id=UUID(int=10),
        branch_id=UUID(int=20),
        command_id=command_id,
        actor_id=actor_id,
        ruleset_version="1.0.0",
    )


def _find_command_for_outcome(state: WorldState, actor_id: UUID, target_outcome: str, *, start=1, **kwargs) -> UUID:
    actor = state.entities[actor_id]
    chance = open_action_chance(actor, **kwargs)
    for seed in range(start, start + 499):
        cmd_id = UUID(int=1000 + seed)
        digest = open_action_roll_digest(
            world_id=UUID(int=10), branch_id=UUID(int=20), command_id=cmd_id, ruleset_version="1.0.0",
        )
        roll_val = int(digest, 16) % 100 + 1
        if open_action_outcome(roll_val, chance) == target_outcome:
            return cmd_id
    raise AssertionError(f"Could not find deterministic command seed for {target_outcome}")


def _with_pending_echoes(state: WorldState, actor_id: UUID, *, now: int, echoes: list[dict[str, object]]) -> WorldState:
    actor = state.entities[actor_id]
    components = dict(actor.components)
    components["inner_state"] = {"pending_echoes": echoes, "revision": 4}
    return state.model_copy(
        update={
            "current_tick": now,
            "entities": state.entities | {actor_id: actor.model_copy(update={"components": components})},
        }
    )


def _pending_echo(echo_id: UUID, target_id: UUID, initiator_id: UUID, *, trigger: int, expires: int, note: str):
    return {
        "echo_id": str(echo_id),
        "target_id": str(target_id),
        "initiator_id": str(initiator_id),
        "trigger_after_tick": trigger,
        "expires_tick": expires,
        "seed_note": note,
    }


def test_open_action_repair_appliance_consumes_parts_updates_tags_xp_trust_and_replays():
    state, _, _, actor_id, landlord_id, _, radio_id, parts_holder_id = _open_world_state()
    cmd_id = _find_command_for_outcome(
        state, actor_id, "succeeded",
        difficulty="standard", skill_id="skill.mechanics", attribute_id="attribute.dexterity",
    )
    intent = {
        "kind": "open_action",
        "category": "craft_repair",
        "action_summary": "拆机检修房东坏掉的老式收音机",
        "duration_seconds": 3600,
        "difficulty": "standard",
        "skill_id": "skill.mechanics",
        "attribute_id": "attribute.dexterity",
        "participant_ids": [str(landlord_id)],
        "resource_costs": [{"resource_id": "electronic_parts", "quantity": "1"}],
        "on_success": {
            "tag_changes": [{"target_id": str(radio_id), "remove_tags": ["broken"], "add_tags": ["repaired", "working"]}],
            "need_shifts": [{"need_key": "rest", "delta": -10}],
            "relation_shifts": [{"target_id": str(landlord_id), "dimension": "trust", "delta": 8}],
            "skill_xp": [{"skill_id": "skill.mechanics", "xp": 20}],
            "witness_memory": "林默用电子零件修好了客厅里生锈的老式收音机。",
        },
        "on_partial": {
            "tag_changes": [{"target_id": str(radio_id), "remove_tags": ["broken"], "add_tags": ["working_noisily"]}],
        },
        "on_failure": {
            "tag_changes": [{"target_id": str(radio_id), "add_tags": ["short_circuited"]}],
        },
    }
    res = RuleEngine().evaluate(state, intent, _context(actor_id, cmd_id))
    assert res.outcome.status == "succeeded"
    assert res.outcome.code == "open_action_succeeded"
    resolved = next(e for e in res.events if isinstance(e, OpenActionResolvedEvent))
    assert resolved.policy_version == OPEN_ACTION_POLICY

    after = state
    for event in res.events:
        after = apply_event(after, event)

    # Deterministic replay produces identical state hash.
    replayed = state
    for event in res.events:
        replayed = apply_event(replayed, event)
    assert state_hash(after) == state_hash(replayed)

    assert after.resources[parts_holder_id].balance == Decimal("1")
    assert after.entities[actor_id].components["inventory"]["lots"][0]["quantity"] == "1"
    assert after.entities[radio_id].components["open_state_tags"]["tags"] == ["repaired", "working"]
    from world_engine.domain.components import OpenStateTagsComponent
    from uuid import uuid4
    tags = OpenStateTagsComponent.model_validate(after.entities[radio_id].components["open_state_tags"])
    assert tags.visible_tags(actor_id) == tags.visible_tags(landlord_id) == ["repaired", "working"]
    assert tags.visible_tags(uuid4()) == []
    legacy = resolved.model_copy(update={"track_tag_witnesses": None})
    assert "track_tag_witnesses" not in legacy.model_dump(mode="json")
    assert after.entities[actor_id].components["skills"]["skills"]["skill.mechanics"]["experience"] == 120
    landlord_rel = next(r for r in after.relations if r.from_id == landlord_id and r.to_id == actor_id)
    assert landlord_rel.dimensions["trust"] == 18
    witness_owners = {rec.owner_id for rec in after.knowledge if rec.source_event_id == resolved.event_id}
    assert witness_owners == {actor_id, landlord_id}
    actor_receipt = next(
        rec for rec in after.knowledge
        if rec.owner_id == actor_id and rec.source_event_id == resolved.event_id
    )
    assert actor_receipt.action_outcome == "succeeded"
    receipt_context = build_open_action_context(after, actor_id)
    surfaced_receipt = next(
        memory for memory in receipt_context["recent_memories"]
        if memory["claim"] == actor_receipt.claim
    )
    assert surfaced_receipt["summary"] == actor_receipt.summary
    assert surfaced_receipt["action_outcome"] == "succeeded"
    assert surfaced_receipt["tick"] == resolved.resolved_tick


def test_open_action_shared_party_updates_needs_relations_and_context_visibility():
    state, place_id, _, actor_id, landlord_id, _, _, _ = _open_world_state()
    ctx = build_open_action_context(state, actor_id)
    assert ctx["actor"]["inventory"] == {"electronic_parts": "2"}
    assert len(ctx["co_located_people"]) == 1  # distant friend is strictly excluded!
    assert ctx["co_located_people"][0]["id"] == str(landlord_id)
    assert ctx["local_items"][0]["state_tags"] == ["broken"]

    cmd_id = _find_command_for_outcome(state, actor_id, "succeeded", difficulty="trivial")
    intent = {
        "kind": "open_action",
        "category": "social_gathering",
        "action_summary": "在客厅煮茶聊天开一场小型邻里茶话会",
        "duration_seconds": 5400,
        "difficulty": "trivial",
        "participant_ids": [str(landlord_id)],
        "on_success": {
            "tag_changes": [{"target_id": str(place_id), "add_tags": ["tea_party_hosted"]}],
            "need_shifts": [{"need_key": "social", "delta": 30}],
            "relation_shifts": [{"target_id": str(landlord_id), "dimension": "familiarity", "delta": 6}],
            "witness_memory": "林默和房东老周在客厅举办了一场轻松的茶话会。",
        },
    }
    res = RuleEngine().evaluate(state, intent, _context(actor_id, cmd_id))
    assert res.outcome.status == "succeeded"
    after = state
    for event in res.events:
        after = apply_event(after, event)
    assert "tea_party_hosted" in after.entities[place_id].components["open_state_tags"]["tags"]
    assert after.entities[actor_id].components["needs"]["social"]["value"] == 70


def test_unwitnessed_open_action_cannot_publish_a_new_rumor():
    state, place_id, _, actor_id, _, _, _, _ = _open_world_state()
    summary = "林默独自在家藏起了房东的钥匙。"
    resolution = RuleEngine().evaluate(
        state,
        {
            "kind": "open_action",
            "category": "daily_life",
            "action_summary": summary,
            "duration_seconds": 600,
            "difficulty": "trivial",
            "on_success": {"rumor_seed": summary},
            "on_partial": {"rumor_seed": summary},
            "on_failure": {"rumor_seed": summary},
        },
        _context(actor_id, UUID(int=901)),
    )
    resolved = next(event for event in resolution.events if isinstance(event, OpenActionResolvedEvent))
    assert resolved.rumor_seed is None
    after = state
    for event in resolution.events:
        after = apply_event(after, event)
    assert "macro_state" not in after.entities[place_id].components


def test_open_action_rejects_insufficient_resources_and_distant_targets():
    state, _, _, actor_id, _, friend_id, _, _ = _open_world_state()
    engine = RuleEngine()

    # 1. Insufficient inventory cannot bypass conservation.
    bad_cost = engine.evaluate(
        state,
        {
            "kind": "open_action",
            "action_summary": "消耗不存在的十份电子零件",
            "resource_costs": [{"resource_id": "electronic_parts", "quantity": "10"}],
        },
        _context(actor_id, UUID(int=77)),
    )
    assert bad_cost.outcome.status == "rejected"
    assert bad_cost.outcome.code == "open_action_resource_unavailable"
    assert bad_cost.events == []

    # 2. Distant character cannot be pulled into a local party or relation shift.
    bad_participant = engine.evaluate(
        state,
        {
            "kind": "open_action",
            "action_summary": "强行把远在城北的邻居拉进客厅茶话会",
            "participant_ids": [str(friend_id)],
        },
        _context(actor_id, UUID(int=78)),
    )
    assert bad_participant.outcome.status == "rejected"
    assert bad_participant.outcome.code == "open_action_participant_unavailable"
    assert bad_participant.events == []


def test_open_action_establishes_stranger_relation_transitions_label_and_updates_inner_state():
    state, place_id, _, actor_id, _, _, _, _ = _open_world_state()
    stranger_id = uuid4()
    payload = state.model_dump(mode="json")
    payload["entities"][str(stranger_id)] = {
        "id": str(stranger_id),
        "kind": "character",
        "name": "陆川",
        "location_id": str(place_id),
        "components": {"public_role": "自由摄影师"},
    }
    payload["entities"][str(actor_id)]["components"]["inner_state"] = {
        "mood": "平静",
        "active_whim": "想认识些志同道合的新朋友",
        "life_pursuit": "追求自由旅行与记录城市故事",
        "recent_action_tags": [],
        "revision": 1,
    }
    world = WorldState.model_validate(payload)

    ctx = build_open_action_context(world, actor_id)
    assert ctx["actor"]["survival_pressure_active"] is False
    assert ctx["actor"]["inner_state"]["life_pursuit"] == "追求自由旅行与记录城市故事"
    stranger_entry = next(p for p in ctx["co_located_people"] if p["id"] == str(stranger_id))
    assert stranger_entry["relation_label"] == "stranger"

    cmd_id = _find_command_for_outcome(world, actor_id, "succeeded", difficulty="trivial")
    intent = {
        "kind": "open_action",
        "category": "social_gathering",
        "action_summary": "和陆川在客厅聊摄影和旅行见闻",
        "duration_seconds": 3600,
        "difficulty": "trivial",
        "participant_ids": [str(stranger_id)],
        "on_success": {
            "relation_shifts": [{"target_id": str(stranger_id), "dimension": "affection", "delta": 12}],
            "relation_labels": [{"target_id": str(stranger_id), "new_label": "friend", "reason": "聊得非常投机"}],
            "witness_memory": "林默和陆川聊起旅行摄影，一见如故成了朋友。",
            "resulting_mood": "兴致勃勃",
            "resulting_whim": "周末约陆川去城郊采风",
        },
    }
    res = RuleEngine().evaluate(world, intent, _context(actor_id, cmd_id))
    assert res.outcome.status == "succeeded"

    after = world
    for event in res.events:
        after = apply_event(after, event)

    rel = next(r for r in after.relations if r.from_id == stranger_id and r.to_id == actor_id)
    assert rel.label == "friend"
    assert rel.dimensions["affinity"] == 12
    inner = after.entities[actor_id].components["inner_state"]
    assert inner["mood"] == "兴致勃勃"
    assert inner["active_whim"] == "周末约陆川去城郊采风"
    assert inner["life_pursuit"] == "追求自由旅行与记录城市故事"
    assert len(inner["recent_action_tags"]) == 1


def test_authored_tag_visibility_respects_explicit_public_subset():
    from uuid import uuid4
    from world_engine.domain.components import OpenStateTagsComponent
    tags = OpenStateTagsComponent(tags=["broken", "mystery"], public_tags=["broken"])
    assert tags.visible_tags(uuid4()) == ["broken"]


def test_author_only_observation_does_not_reveal_a_hidden_item_to_rules_or_model():
    from uuid import uuid4
    from world_engine.domain.components import KnowledgeRecord, VisibilityScope
    from world_engine.application.visibility import project_player_state
    state, _, _, actor, _, _, radio, _ = _open_world_state()
    hidden = state.entities[radio].model_copy(update={"components": {"hidden": True}})
    record = KnowledgeRecord(id=uuid4(), holder_id=actor, subject_id=radio, claim="private note",
                             kind="observation", visibility=VisibilityScope(policy="author_only"))
    state = state.model_copy(update={"entities": state.entities | {radio: hidden}, "knowledge": [record]})
    assert str(radio) not in project_player_state(state.model_dump(mode="json"), str(actor))["entities"]
    assert all(item["id"] != str(radio) for item in build_open_action_context(state, actor)["local_items"])
    result = RuleEngine().evaluate(state, {
        "kind": "open_action", "action_summary": "检查物件",
        "on_success": {"tag_changes": [{"target_id": str(radio), "add_tags": ["checked"]}]},
    }, _context(actor, uuid4()))
    assert result.outcome.code == "open_action_target_unseen"
    assert not result.events


def test_open_social_routine_preserves_fractional_scores_and_needs_verified_evidence_at_extremes():
    state, _, _, actor, other, _, _, _ = _open_world_state()
    relation = next(r for r in state.relations if r.from_id == other and r.to_id == actor)
    intent = {
        "kind": "open_action", "category": "social_gathering", "difficulty": "trivial",
        "action_summary": "一道整理书架", "participant_ids": [str(other)],
        "on_success": {"relation_shifts": [{"target_id": str(other), "dimension": "trust", "delta": 8}],
                       "skill_xp": [{"skill_id": "skill.mechanics", "xp": 1}]},
    }
    for initial, ordinal, expected in (("60.25", 1, "62.25"), ("60.25", 2, "61.25"), ("82.25", 1, "82.25")):
        changed = relation.model_copy(update={"dimensions": {"trust": Decimal(initial)},
                                              "open_routine_counts": {"social_gathering.trust": ordinal - 1} if ordinal > 1 else {}})
        before = state.model_copy(update={"relations": [changed if r.id == changed.id else r for r in state.relations]})
        key = _find_command_for_outcome(before, actor, "succeeded", difficulty="trivial")
        resolution = RuleEngine().evaluate(before, intent, _context(actor, key))
        recorded = next(e for e in resolution.events if isinstance(e, OpenActionResolvedEvent))
        assert recorded.relationship_settlements[0].after == Decimal(expected)
        after = before
        for event in resolution.events:
            after = apply_event(after, event)
        assert next(r for r in after.relations if r.id == changed.id).dimensions["trust"] == Decimal(expected)


def test_open_relation_label_requires_player_agency_and_mutual_partnership():
    state, _, _, player, other, _, _, _ = _open_world_state()
    for actor, target, label, code in (
        (other, player, "friend", "open_action_player_relation_choice"),
        (player, other, "partner", "open_action_partnership_unconfirmed"),
    ):
        intent = {
            "kind": "open_action", "action_summary": "交谈", "participant_ids": [str(target)],
            "on_success": {"relation_labels": [{"target_id": str(target), "new_label": label, "reason": "亲切"}]},
        }
        outcome = RuleEngine().evaluate(state, intent, _context(actor, uuid4()))
        assert outcome.outcome.code == code
        assert not outcome.events


def test_open_action_can_optionally_settle_one_due_echo_and_replay_without_clearing_others():
    state, _, _, actor, initiator, _, _, _ = _open_world_state()
    due_id, future_id = uuid4(), uuid4()
    state = _with_pending_echoes(
        state,
        actor,
        now=1_000,
        echoes=[
            _pending_echo(due_id, actor, initiator, trigger=900, expires=5_000, note="答应送回借来的地图"),
            _pending_echo(future_id, actor, initiator, trigger=2_000, expires=8_000, note="下周再聊新地图"),
        ],
    )
    context = build_open_action_context(state, actor)
    assert context["actor"]["inner_state"]["due_echoes"] == [
        {"echo_id": str(due_id), "initiator_id": str(initiator), "seed_note": "答应送回借来的地图"}
    ]

    command_id = _find_command_for_outcome(state, actor, "succeeded", difficulty="trivial")
    result = RuleEngine().evaluate(
        state,
        {
            "kind": "open_action",
            "category": "daily_life",
            "action_summary": "将借来的地图交还给邻居，并说明迟还的缘由",
            "duration_seconds": 600,
            "difficulty": "trivial",
            "on_success": {
                "settled_echo_id": str(due_id),
                "echo_settlement": "地图已经归还，也向邻居解释了迟还的缘由。",
            },
        },
        _context(actor, command_id),
    )
    assert result.outcome.status == "succeeded"
    resolved = next(event for event in result.events if isinstance(event, OpenActionResolvedEvent))
    assert resolved.settled_echo_id == due_id
    assert resolved.echo_settlement == "地图已经归还，也向邻居解释了迟还的缘由。"

    after = state
    replayed = state
    for event in result.events:
        after = apply_event(after, event)
        replayed = apply_event(replayed, event)
    assert state_hash(after) == state_hash(replayed)
    remaining = after.entities[actor].components["inner_state"]["pending_echoes"]
    assert [item["echo_id"] for item in remaining] == [str(future_id)]
    closure, = [k for k in after.knowledge if k.claim == resolved.echo_settlement]
    assert closure.owner_id == actor and closure.source_event_id == resolved.event_id

    # Fields absent from pre-feature event payloads stay absent when loaded and serialized.
    legacy_payload = resolved.model_dump(mode="json")
    legacy_payload.pop("settled_echo_id")
    legacy_payload.pop("echo_settlement")
    old_hash = hashlib.sha256(
        json.dumps(legacy_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    reloaded = OpenActionResolvedEvent.model_validate(legacy_payload)
    reserialized = reloaded.model_dump(mode="json")
    assert reserialized == legacy_payload
    assert hashlib.sha256(
        json.dumps(reserialized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() == old_hash


def test_open_action_echo_settlement_checks_actor_and_window_in_rules_and_reducer():
    state, _, _, actor, initiator, _, _, _ = _open_world_state()
    due_id, future_id, wrong_owner_id, unknown_id = (uuid4() for _ in range(4))
    state = _with_pending_echoes(
        state,
        actor,
        now=1_000,
        echoes=[
            _pending_echo(due_id, actor, initiator, trigger=900, expires=5_000, note="到期的借书约定"),
            _pending_echo(future_id, actor, initiator, trigger=2_000, expires=8_000, note="尚未到期的约定"),
            _pending_echo(wrong_owner_id, initiator, actor, trigger=900, expires=5_000, note="附错对象的回响"),
        ],
    )
    intent = {
        "kind": "open_action",
        "action_summary": "归还地图并说明迟还原因",
        "duration_seconds": 600,
        "difficulty": "trivial",
        "on_success": {
            "settled_echo_id": str(due_id),
            "echo_settlement": "地图已归还，迟还的缘由也已说明。",
        },
    }
    command_id = _find_command_for_outcome(state, actor, "succeeded", difficulty="trivial")
    result = RuleEngine().evaluate(state, intent, _context(actor, command_id))
    assert result.outcome.status == "succeeded"

    for invalid_echo_id, expected_code in (
        (unknown_id, "open_action_echo_unavailable"),
        (future_id, "open_action_echo_not_due"),
        (wrong_owner_id, "open_action_echo_unavailable"),
    ):
        invalid_intent = {
            **intent,
            "on_success": {
                "settled_echo_id": str(invalid_echo_id),
                "echo_settlement": "已经处理。",
            },
        }
        rejected = RuleEngine().evaluate(state, invalid_intent, _context(actor, uuid4()))
        assert rejected.outcome.code == expected_code
        assert rejected.events == []

    # A forged event cannot bypass either the owner check or the time-window check.
    for invalid_echo_id in (future_id, wrong_owner_id):
        replay = state
        with pytest.raises(InvalidEvent):
            for event in result.events:
                if isinstance(event, OpenActionResolvedEvent):
                    event = event.model_copy(update={"settled_echo_id": invalid_echo_id})
                replay = apply_event(replay, event)


def test_custody_and_actor_only_motives_survive_an_independent_second_choice():
    state, place, _, actor, other, *_ = _open_world_state()

    def act(who, receiver, summary, effect, refs=()):
        nonlocal state
        command = _find_command_for_outcome(state, who, "succeeded", start=500 if refs else 1, difficulty="standard")
        result = RuleEngine().evaluate(state, {
            "kind": "open_action", "action_summary": summary, "participant_ids": [str(receiver)],
            "basis_memory_ids": list(map(str, refs)), "on_success": effect,
        }, _context(who, command))
        assert result.outcome.code == "open_action_succeeded"
        for event in result.events:
            state = apply_event(state, event)

    act(actor, other, "试做一份图样", {
        "create_artifact": {"name": "图样", "description": "一页铅笔稿", "holder_id": str(other)},
    })
    prior = next(k for k in state.knowledge if k.owner_id == other and k.material_receipts)
    someone_else = next(k for k in state.knowledge if k.owner_id == actor and k.material_receipts)
    token = prior.material_receipts[0]
    assert token.holder_id == other and token.item_id in state.entities
    context = build_open_action_context(state, other)
    assert any(str(prior.id) == k["memory_id"] for k in context["recent_memories"])
    act(other, actor, "我想保管原件", {
        "transfer_artifact": {"artifact_id": str(token.item_id), "new_holder_id": str(place)},
    }, [prior.id, someone_else.id, uuid4()])
    mine = next(k for k in state.knowledge if k.owner_id == other and k.decision_basis_ids)
    assert mine.decision_basis_ids == (prior.id,)
    assert mine.material_receipts[0].holder_id == place and "留在" in mine.claim
    assert "我想保管原件" not in mine.summary
    assert not any(k.decision_basis_ids for k in state.knowledge if k.owner_id == actor)
