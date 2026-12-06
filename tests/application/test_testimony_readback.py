from __future__ import annotations

from uuid import uuid4

import pytest

from world_engine.application.testimony_readback import render_testimony_readback


def _artifact_experience(speaker_id, artifact_id, *, holder_id=None, description=None):
    holder_id = holder_id or speaker_id
    description = description or "一张折起的地图，上面画着一条通往旧桥的小路。"
    return {"artifacts": [
        {
            "evidence_ref": f"artifact:{artifact_id}",
            "semantic_type": "artifact_custody",
            "basis": "tracked_artifact_current_state",
            "artifact_id": str(artifact_id),
            "holder_id": str(holder_id),
            "holder_name": "Secret actor name",
            "at_tick": 4,
            "observed_at_tick": 5,
            "content_version": None,
            "content_edit_status": "not_tracked",
        },
        {
            "evidence_ref": f"artifact-description:{artifact_id}",
            "semantic_type": "artifact_description",
            "basis": "visible_artifact_public_description",
            "artifact_id": str(artifact_id),
            "at_tick": 5,
            "observed_at_tick": 5,
            "content_version": None,
            "content_edit_status": "not_tracked",
            "text": description,
        },
    ], "heard_claims": []}


def test_artifact_readback_requires_custody_and_separate_description_and_limits_edit_claim():
    speaker_id, listener_id, artifact_id = uuid4(), uuid4(), uuid4()
    experience = _artifact_experience(speaker_id, artifact_id)
    selection = {
        "artifact_id": str(artifact_id), "describe": True, "custody": True,
        "editing": True, "report_ref": None, "report_excerpt": None,
    }

    rendered = render_testimony_readback(
        selection, experience, speaker_id, listener_id, "你能描述那张地图现在是什么样吗？",
    )

    assert "一张折起的地图，上面画着一条通往旧桥的小路" in rendered
    assert "这件东西现在在我手里" in rendered
    assert "我不清楚它后来有没有被改动过" in rendered
    assert "从未改动" not in rendered
    assert str(artifact_id) not in rendered
    assert "Secret actor name" not in rendered
    assert "artifact-description" not in rendered


@pytest.mark.parametrize("mutation", [
    "wrong_holder", "missing_description", "bad_custody_ref", "future_observation",
])
def test_artifact_flags_fail_closed_without_verified_current_item(mutation):
    speaker_id, listener_id, artifact_id = uuid4(), uuid4(), uuid4()
    experience = _artifact_experience(speaker_id, artifact_id)
    custody, description = experience["artifacts"]
    if mutation == "wrong_holder":
        custody["holder_id"] = str(uuid4())
    elif mutation == "missing_description":
        experience["artifacts"].remove(description)
    elif mutation == "bad_custody_ref":
        custody["evidence_ref"] = "event:unverified"
    else:
        custody["observed_at_tick"] = custody["at_tick"] - 1

    rendered = render_testimony_readback({
        "artifact_id": str(artifact_id), "describe": True, "custody": True,
        "editing": True, "report_ref": None, "report_excerpt": None,
    }, experience, speaker_id, listener_id, "What does it look like and have you changed it?")

    assert rendered == ""


def test_report_readback_preserves_listener_attribution_negation_and_adjacent_uncertainty():
    speaker_id, listener_id = uuid4(), uuid4()
    source = "美铃，我补一条亲历给你：我自己走过从旧馆门口回到这里的路。至于村口到湖边的浅滩，我没有核实。"
    experience = {"artifacts": [], "heard_claims": [{
        "evidence_ref": "memory:report-1",
        "semantic_type": "reported_claim",
        "basis": "heard_from_listener",
        "speaker_id": str(listener_id),
        "speaker_name": "阿芦",
        "at_tick": 8,
        "text": source,
    }]}

    rendered = render_testimony_readback({
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": "memory:report-1",
        "report_excerpt": "我自己走过从旧馆门口回到这里的路",
    }, experience, speaker_id, listener_id, "你走过哪段路？")

    assert rendered == f"我记得你说过：『{source.split('：', 1)[1].split('。', 1)[0]}。至于村口到湖边的浅滩，我没有核实。』"
    assert "我记得你说过" in rendered
    assert "我没有核实" in rendered
    assert "美铃" not in rendered
    assert str(listener_id) not in rendered


def test_english_report_readback_quotes_exact_negative_statement_with_attribution():
    speaker_id, listener_id, witness_id = uuid4(), uuid4(), uuid4()
    source = "I did not walk past the bridge."
    experience = {"heard_claims": [{
        "evidence_ref": "knowledge:report-2",
        "semantic_type": "reported_claim",
        "basis": "shared_public_report",
        "speaker_id": str(witness_id),
        "speaker_name": "Tariq",
        "at_tick": 4,
        "text": source,
    }]}

    rendered = render_testimony_readback({
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": "knowledge:report-2", "report_excerpt": source,
    }, experience, speaker_id, listener_id, "Did you walk past the bridge?")

    assert rendered == f'I remember Tariq saying: “{source}”'
    assert "did not" in rendered
    assert str(witness_id) not in rendered


@pytest.mark.parametrize("source,excerpt", [
    ("你去过那座桥吗？", "你去过那座桥吗？"),
    ("You walked past the bridge?", "You walked past the bridge"),
    ("试试把桥画下来。", "试试把桥画下来。"),
    ("如果天气晴朗，我会去。", "如果天气晴朗，我会去。"),
    ("我希望桥已经开放。", "我希望桥已经开放。"),
    ("我亲自走过", "我亲自走过"),
    ('I heard someone say “the bridge is open.”', 'I heard someone say “the bridge is open.”'),
    ("I wish the bridge were open.", "I wish the bridge were open."),
    ("Please open the bridge.", "Please open the bridge."),
])
def test_questions_wishes_instructions_quotes_and_truncations_are_not_rendered(source, excerpt):
    speaker_id, listener_id = uuid4(), uuid4()
    experience = {"heard_claims": [{
        "evidence_ref": "memory:unsafe",
        "semantic_type": "reported_claim",
        "basis": "heard_from_listener",
        "speaker_id": str(listener_id),
        "speaker_name": "Morgan",
        "at_tick": 1,
        "text": source,
    }]}
    rendered = render_testimony_readback({
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": "memory:unsafe", "report_excerpt": excerpt,
    }, experience, speaker_id, listener_id, "What did you say?")

    assert rendered == ""


def test_unattributed_or_non_exact_report_selection_returns_empty():
    speaker_id, listener_id = uuid4(), uuid4()
    experience = {"heard_claims": [{
        "evidence_ref": "knowledge:unknown",
        "semantic_type": "reported_claim",
        "basis": "shared_typed_report",
        "speaker_id": None,
        "speaker_name": "Unknown source",
        "at_tick": 2,
        "text": "The bridge is closed.",
    }, {
        "evidence_ref": "memory:known",
        "semantic_type": "reported_claim",
        "basis": "heard_from_listener",
        "speaker_id": str(listener_id),
        "speaker_name": "Morgan",
        "at_tick": 3,
        "text": "I crossed the bridge yesterday.",
    }]}

    assert render_testimony_readback({
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": "knowledge:unknown", "report_excerpt": "The bridge is closed.",
    }, experience, speaker_id, listener_id, "What did you hear?") == ""
    assert render_testimony_readback({
        "artifact_id": None, "describe": False, "custody": False, "editing": False,
        "report_ref": "memory:known", "report_excerpt": "crossed the bridge yesterday.",
    }, experience, speaker_id, listener_id, "What did I say?") == ""


def test_current_holder_already_named_by_description_is_not_repeated():
    speaker_id, listener_id, artifact_id = uuid4(), uuid4(), uuid4()
    experience = _artifact_experience(
        speaker_id,
        artifact_id,
        description="The folded map is held by Mara, with inked paths across it.",
    )
    experience["artifacts"][0]["holder_name"] = "Mara"

    rendered = render_testimony_readback({
        "artifact_id": str(artifact_id), "describe": True, "custody": True,
        "editing": False, "report_ref": None, "report_excerpt": None,
    }, experience, speaker_id, listener_id, "What can you tell me about that map?")

    assert "held by Mara" in rendered
    assert "I have it with me now" not in rendered


def test_witness_readback_keeps_observer_and_subject_bound_to_the_same_event():
    speaker_id, listener_id, subject_id, event_id = (uuid4() for _ in range(4))
    experience = {"witnessed_actions": [{
        "evidence_ref": f"witness:{event_id}",
        "semantic_type": "witnessed_action",
        "basis": "witnessed_action_receipt",
        "observer_id": str(speaker_id),
        "listener_id": str(listener_id),
        "subject_id": str(subject_id),
        "subject_name": "Mei",
        "event_id": str(event_id),
        "at_tick": 8,
        "outcome": "succeeded",
        "text": "Mei checked the blue map.",
    }]}
    selection = {
        "witness_ref": f"witness:{event_id}",
        "witness_excerpt": "Mei checked the blue map.",
    }

    rendered = render_testimony_readback(
        selection, experience, speaker_id, listener_id, "Did you see Mei check the blue map?",
    )

    assert rendered == 'I saw it happen: “Mei checked the blue map.”'
    assert render_testimony_readback(
        selection, experience, uuid4(), listener_id, "Did you see Mei check the blue map?",
    ) == ""
    assert render_testimony_readback(
        selection, experience, speaker_id, listener_id, "Did you see Morgan check the blue map?",
    ) == ""


def test_pair_meeting_readback_reports_registration_without_claiming_arrival():
    from world_engine.application.testimony_context import retell_selected_action

    speaker_id, listener_id, invitation_id = uuid4(), uuid4(), uuid4()
    row = {
        "evidence_ref": f"meeting-attendance:{invitation_id}",
        "semantic_type": "settled_action",
        "basis": "pair_meeting_attendance",
        "speaker_id": str(speaker_id),
        "listener_id": str(listener_id),
        "speaker_name": "Mara",
        "listener_name": "Morgan",
        "invitation_id": str(invitation_id),
        "meeting_start_tick": 180,
        "at_tick": 190,
        "registrations": {str(speaker_id): 185, str(listener_id): 190},
        "text": "I registered my attendance for our meeting starting at tick 180. You also registered your attendance for that same meeting.",
    }
    experience = {"settled_actions": [row]}

    rendered = retell_selected_action(
        row["evidence_ref"], experience, "Mara", "Did you attend our meeting?",
    )

    assert rendered == "I registered my attendance for our meeting. You registered too."
    assert "arrived" not in rendered
    assert retell_selected_action(
        row["evidence_ref"], experience, "Mara", "Will you attend our meeting?",
    ) == ""
