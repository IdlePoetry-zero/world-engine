from uuid import uuid4

from world_engine.application.scene_followups import (
    current_evidence_for_scene_followups,
    project_scene_followups,
)
from world_engine.application.dispatch.dialogue import _matching_scene_followups
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION


def test_projection_includes_only_pair_topics_and_visible_tracked_items():
    actor_id, person_id, bystander_id, place_id = (str(uuid4()) for _ in range(4))
    exchange_id, reply_id, opening_id, lone_id, common_id = (str(uuid4()) for _ in range(5))
    visible_item_id, hidden_item_id, legacy_item_id = (str(uuid4()) for _ in range(3))
    state = {
        "current_tick": 100,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "location_id": place_id},
            person_id: {"id": person_id, "kind": "character", "name": "红美铃", "location_id": place_id},
            bystander_id: {"id": bystander_id, "kind": "person", "name": "旁人", "location_id": place_id},
            place_id: {"id": place_id, "kind": "place", "name": "廊下"},
            visible_item_id: {
                "id": visible_item_id, "kind": "item", "name": "手绘近道草图",
                "components": {"narrative_artifact": {
                    "holder_id": person_id,
                    "created_tick": "0",
                    "last_transfer_event_id": str(uuid4()),
                    "updated_tick": "80",
                    "tracking_version": ARTIFACT_TRACKING_VERSION,
                }},
            },
            hidden_item_id: {
                "id": hidden_item_id, "kind": "item", "name": "未见过的私人物件",
                "components": {"narrative_artifact": {
                    "holder_id": person_id, "created_tick": "0",
                    "last_transfer_event_id": str(uuid4()), "updated_tick": "80",
                    "tracking_version": ARTIFACT_TRACKING_VERSION,
                }},
            },
            legacy_item_id: {
                "id": legacy_item_id, "kind": "item", "name": "缺少追踪凭据的旧物",
                "components": {"narrative_artifact": {"holder_id": person_id}},
            },
        },
        "knowledge": [
            {
                "id": reply_id, "holder_id": actor_id, "subject_id": person_id,
                "kind": "memory", "claim": "那张手绘近道草图，我先收着。", "received_tick": "20",
                "visibility": {"policy": "private"},
                "provenance": [{"kind": "observation", "reference_id": exchange_id}],
            },
            {
                "id": opening_id, "holder_id": person_id, "subject_id": actor_id,
                "kind": "memory", "claim": "请把原图交我保管。", "received_tick": "20",
                "visibility": {"policy": "private"},
                "provenance": [{"kind": "observation", "reference_id": exchange_id}],
            },
            {
                "id": lone_id, "holder_id": actor_id, "subject_id": person_id,
                "kind": "memory", "claim": "这段只由我记录的私话。", "received_tick": "30",
                "visibility": {"policy": "private"},
                "provenance": [{"kind": "observation", "reference_id": str(uuid4())}],
            },
            {
                "id": common_id, "owner_id": str(uuid4()), "subject_id": person_id,
                "kind": "observation", "claim": "她在廊下整理过图纸。", "received_tick": "90",
                "visibility": {"policy": "subject_ids", "subject_ids": [actor_id, person_id]},
            },
            {
                "id": str(uuid4()), "holder_id": actor_id, "subject_id": person_id,
                "kind": "memory", "claim": "未来才会听到的话。", "received_tick": "101",
                "visibility": {"policy": "private"},
                "provenance": [{"kind": "observation", "reference_id": str(uuid4())}],
            },
            {
                "id": str(uuid4()), "holder_id": actor_id, "subject_id": bystander_id,
                "kind": "memory", "claim": "旁人相关的旧话。", "received_tick": "10",
                "visibility": {"policy": "private"},
                "provenance": [{"kind": "observation", "reference_id": str(uuid4())}],
            },
        ],
    }
    projected_entities = {
        actor_id: {"id": actor_id, "kind": "character", "location_id": place_id},
        person_id: {"id": person_id, "kind": "character", "name": "红美铃", "location_id": place_id},
        bystander_id: {"id": bystander_id, "kind": "person", "name": "旁人", "location_id": place_id},
        place_id: {"id": place_id, "kind": "place", "name": "廊下"},
        visible_item_id: {"id": visible_item_id, "kind": "item", "name": "手绘近道草图"},
    }

    rows = project_scene_followups(state, actor_id, projected_entities)

    assert [row["id"] for row in rows] == [common_id, reply_id, f"artifact:{visible_item_id}"]
    assert rows[0] == {
        "id": common_id,
        "person_id": person_id,
        "person_name": "红美铃",
        "summary": "她在廊下整理过图纸。",
        "source_label": "共同见闻",
        "tick": "90",
        "question": "我问红美铃：我之前了解到「她在廊下整理过图纸。」，想再问问这件事当时的情况。你愿意说说吗？",
    }
    assert rows[1]["source_label"] == "当面交谈"
    assert "我问红美铃：" in rows[1]["question"]
    assert rows[2] == {
        "id": f"artifact:{visible_item_id}",
        "person_id": person_id,
        "person_name": "红美铃",
        "summary": "「手绘近道草图」目前由红美铃保管。",
        "source_label": "实物保管",
        "tick": "80",
        "question": "我问红美铃：你手边这件「手绘近道草图」，能跟我说说它的情况吗？",
    }
    current_sources, admissible_ids = current_evidence_for_scene_followups(rows)
    assert current_sources == [{
        "evidence_ref": f"artifact:{visible_item_id}",
        "source_type": "tracked_artifact_custody",
        "artifact_id": visible_item_id,
        "summary": "「手绘近道草图」目前由红美铃保管。",
        "holder_id": person_id,
        "tick": "80",
    }]
    assert admissible_ids == {f"artifact:{visible_item_id}"}
    assert lone_id not in {row["id"] for row in rows}
    assert hidden_item_id not in str(rows)
    assert legacy_item_id not in str(rows)
    assert bystander_id not in str(rows)
    assert project_scene_followups(state, actor_id, projected_entities, traveling=True) == []


def test_projection_requires_the_old_dialogue_on_both_sides():
    actor_id, person_id, place_id = (str(uuid4()) for _ in range(3))
    state = {
        "current_tick": 5,
        "entities": {
            actor_id: {"id": actor_id, "kind": "character", "location_id": place_id},
            person_id: {"id": person_id, "kind": "character", "name": "邻居", "location_id": place_id},
        },
        "knowledge": [{
            "id": str(uuid4()), "holder_id": actor_id, "subject_id": person_id,
            "kind": "memory", "claim": "旧谈话", "received_tick": "5",
            "visibility": {"policy": "private"},
            "provenance": [{"kind": "observation", "reference_id": str(uuid4())}],
        }],
    }
    projected = {
        actor_id: {"id": actor_id, "kind": "character", "location_id": place_id},
        person_id: {"id": person_id, "kind": "character", "name": "邻居", "location_id": place_id},
    }

    assert project_scene_followups(state, actor_id, projected) == []


def test_legacy_exact_text_matches_remain_and_explicitly_cleared_targets_do_not_match():
    followup = {"id": "followup-1", "person_id": "person-1", "question": "你还记得那张地图吗？"}
    rows = [followup]
    assert _matching_scene_followups(rows, followup["question"], recipient_cleared=False) == rows
    assert _matching_scene_followups(rows, followup["question"], recipient_cleared=True) == []
