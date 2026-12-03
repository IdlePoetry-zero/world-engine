from __future__ import annotations

import gzip
import json
from pathlib import Path
import runpy


def test_followup_export_contains_only_compact_non_private_evidence(tmp_path):
    sentinel = "PRIVATE_REPLY_BODY_SENTINEL_91f3"
    source = tmp_path / "v4-letter-normal-beats"
    source.mkdir()
    report = {
        "status": "passed",
        "source": {"label": "v4-letter-delivery"},
        "job": {
            "encountered_recipient_beat": True,
            "target_tick": 2_595_900,
            "final_tick": 2_595_900,
        },
        "target_model_evidence": {
            "classification": "model_proposal_blocked_for_controlled_participant",
            "model_call_attempted": True,
            "model_response_received": True,
            "reported_models": ["offline-mock"],
            "proposal_decision": "execute",
            "host_response_source": "policy",
            "host_living_npc_decision": "defer",
            "host_response_explanation": sentinel,
            "proposed_letter_actions": [{"outcome": "on_success", "operation": "read"}],
        },
        "npc_model_context": {
            "actual_target_call_indices": [25],
            "incoming_reply_text_present_in_actual_model_request": True,
            "system_prompts_and_user_messages": [{"messages": [{"content": sentinel}]}],
        },
        "reaction": {
            "mentioned": True,
            "read": False,
            "reply": False,
            "left_unread": True,
            "independent_action_observed": False,
            "reply_texts": [sentinel],
            "action_summaries": [sentinel],
            "proposed_letter_actions": [{"outcome": "on_success", "operation": "read"}],
        },
        "verification": {
            "reply_visible_to_actual_model": True,
            "final_replay_matches_head": True,
            "source_letter_report_preserved": True,
            "source_database_preserved": True,
        },
        "classification_correction": {"corrected_offline": True},
        "model_calls": [{"messages": [{"content": sentinel}]}],
        "new_events": [{"payload": {"private_text": sentinel}}],
    }
    (source / "letter-followup.json").write_text(json.dumps(report), encoding="utf8")

    exporter = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "export-v4-probe-evidence.py"))
    output = tmp_path / "evidence"
    exporter["export"].__globals__["destination"] = output
    exporter["export"](source)

    exported_path = output / "v4-letter-normal-beats-observations.json.gz"
    exported = json.loads(gzip.decompress(exported_path.read_bytes()).decode("utf8"))
    exported_text = json.dumps(exported, ensure_ascii=False)
    summary = exported["observations"]["letter_followup"]

    assert summary["classification"] == "model_proposal_blocked_for_controlled_participant"
    assert summary["target_beat"]["model_response_received"] is True
    assert summary["target_beat"]["host_living_npc_decision"] == "defer"
    assert summary["reaction"]["read_committed"] is False
    assert summary["reaction"]["reply_committed"] is False
    assert summary["verification"]["reply_visible_to_actual_model"] is True
    assert summary["classification_corrected_offline"] is True
    assert summary["private_payloads_in_observation"] is False
    assert sentinel not in exported_text
    assert sorted(path.name for path in output.iterdir()) == [exported_path.name]
