"""Export only isolated V4 fixtures, including portable genesis-to-head replay records."""
import argparse
import json
from pathlib import Path
import runpy
import sqlite3


shared = runpy.run_path(str(Path(__file__).with_name("replay-v3-evidence.py")))
root = Path(__file__).resolve().parents[1]
destination = root / "docs/development/evidence/living-world-v4"


def _safe_followup_observation(record):
    job = record.get("job") if isinstance(record.get("job"), dict) else {}
    reaction = record.get("reaction") if isinstance(record.get("reaction"), dict) else {}
    verification = record.get("verification") if isinstance(record.get("verification"), dict) else {}
    model_context = record.get("npc_model_context") if isinstance(record.get("npc_model_context"), dict) else {}
    evidence = record.get("target_model_evidence")
    if not isinstance(evidence, dict):
        evidence = record.get("classification_correction")
    if not isinstance(evidence, dict):
        evidence = {}
    target_calls = model_context.get("actual_target_call_indices")
    target_calls = target_calls if isinstance(target_calls, list) else []
    actions = evidence.get("proposed_letter_actions") or reaction.get("proposed_letter_actions") or []
    safe_actions = [
        {"outcome": action.get("outcome"), "operation": action.get("operation")}
        for action in actions
        if isinstance(action, dict) and action.get("operation") in {"read", "send", "reply"}
    ]
    models = evidence.get("reported_models")
    if not isinstance(models, list):
        models = []
    return {
        "schema": "living-world-v4-letter-followup-observation.v1",
        "source_label": (record.get("source") or {}).get("label"),
        "status": record.get("status"),
        "classification": evidence.get("classification"),
        "target_beat": {
            "encountered": bool(job.get("encountered_recipient_beat")),
            "target_tick": job.get("target_tick"),
            "final_tick": job.get("final_tick"),
            "model_call_attempted": bool(evidence.get("model_call_attempted")),
            "model_response_received": bool(evidence.get("model_response_received")),
            "target_model_call_count": len(target_calls),
            "reported_models": [model for model in models if isinstance(model, str)],
            "proposal_decision": evidence.get("proposal_decision"),
            "host_response_source": evidence.get("host_response_source"),
            "host_living_npc_decision": evidence.get("host_living_npc_decision"),
        },
        "reaction": {
            "mentioned_reply_topic": bool(reaction.get("mentioned")),
            "proposed_letter_actions": safe_actions,
            "read_committed": bool(reaction.get("read")),
            "reply_committed": bool(reaction.get("reply")),
            "left_unread": bool(reaction.get("left_unread")),
            "independent_action_committed": bool(reaction.get("independent_action_observed")),
        },
        "verification": {
            "reply_visible_to_actual_model": bool(model_context.get(
                "incoming_reply_text_present_in_actual_model_request",
                verification.get("reply_visible_to_actual_model"),
            )),
            "final_replay_matches_head": bool(verification.get("final_replay_matches_head")),
            "source_letter_report_preserved": bool(verification.get("source_letter_report_preserved")),
            "source_database_preserved": bool(verification.get("source_database_preserved")),
        },
        "classification_corrected_offline": bool(record.get("classification_correction", {}).get("corrected_offline")),
        "private_payloads_in_observation": False,
    }


def _export_replay_archives(folder, filename_prefix):
    files = sorted(p for p in folder.rglob("*") if p.suffix in {".db", ".sqlite3"} and "operations" not in p.name)
    sequence = 0
    for file in files:
        with sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            branches = db.execute("SELECT * FROM world_branches ORDER BY branch_id").fetchall()
            for branch in branches:
                assert branch["parent_branch_id"] is None
                sequence += 1
                events = shared["_read_source_events"](db, branch["branch_id"])
                transactions = []
                batch = []
                for event in events:
                    batch.append(event["event"])
                    if event["commit_boundary"]:
                        transactions.append({"events": batch})
                        batch = []
                if batch:
                    raise ValueError("The final transaction lacks a commit boundary")
                artifact = {
                    "schema": "living-world-v3.gold-evidence.v1", "source_label": folder.name,
                    "scenario": {"theme": "city", "routing": "flash"},
                    "state_anchor": {
                        "initial_state": json.loads(branch["initial_state_json"]), "initial_state_hash": branch["initial_state_hash"],
                        "final_state_hash": branch["state_hash"], "result_state_hash": branch["state_hash"],
                        "head_sequence": branch["head_seq"], "result_head_sequence": branch["head_seq"],
                        "final_tick": branch["current_tick"],
                    },
                    "window_source": "repository commit boundaries", "receipts": {"events": events, "event_windows": transactions},
                }
                shared["_write_json_or_gzip"](destination / f"{filename_prefix}-replay-{sequence}.json.gz", artifact)
    return sequence


def export(folder, *, observations_only=False):
    transcripts = {}
    followup_path = folder / "letter-followup.json"
    if followup_path.is_file():
        record = json.loads(followup_path.read_text("utf8"))
        transcripts["letter_followup"] = _safe_followup_observation(record)
    for name in ("dialogue", "artifact", "letter"):
        evidence = folder / (name + ".json")
        if evidence.exists():
            record = json.loads(evidence.read_text("utf8"))
            record.pop("model_calls", None)
            if name == "dialogue":
                record = {
                    "continuous_session": record["continuous_session"],
                    "verification": record["verification"],
                    "turns": [{k: t[k] for k in ("turn","probe_tag","request","response","world_before","world_after")}
                              for t in record["turns"]],
                }
            transcripts[name] = record
    for file in sorted(folder.glob("commitments/*/summary.json")):
        transcripts.setdefault("commitments", []).extend(json.loads(file.read_text("utf8"))["scenarios"])
    cache = folder / "v4-commitment-cache-receipt-retest.json"
    if cache.is_file():
        result = json.loads(cache.read_text("utf8"))
        transcripts["cache"] = {k:v for k,v in result.items() if k in {"probe","retest_label","status","cache"}}
    receipts = []
    wire_path = folder / "wire.jsonl"
    for line in wire_path.read_text("utf8").splitlines() if wire_path.exists() else []:
        wire = json.loads(line)
        receipts.append({k: wire.get(k) for k in ("status", "model", "usage", "finish_reason", "error")})
    call_path = folder / "calls.jsonl"
    calls = [json.loads(call) for call in call_path.read_text("utf8").splitlines()] if call_path.exists() else []
    with_response = [r for r in calls if r.get("error") not in {"network", "timeout", "client"}] if len(calls) != len(receipts) else calls
    for row, receipt in zip(with_response, receipts, strict=True):
        receipt.update({k:row.get(k) for k in ("case","role","seconds","request_speed","deadline_seconds","error","schema_ref")})
    missing = [{k:r.get(k) for k in ("case","role","seconds","error")} for r in calls if r not in with_response]
    shared["_write_json_or_gzip"](destination / (folder.name + "-observations.json.gz"), {
        "observations":transcripts, "receipts":receipts, "requests_without_provider_receipt":missing,
    })
    if observations_only:
        return
    label = folder.name + "-followup" if followup_path.is_file() else folder.name
    sequence = _export_replay_archives(folder, label)
    print(folder.name, len(receipts), "model receipts,", sequence, "replay archives")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", nargs="+")
    parser.add_argument("--observations-only", action="store_true")
    args = parser.parse_args()
    for name in args.labels:
        if not name.startswith("v4-") or not name.replace("-", "").isalnum():
            parser.error("Expected a synthetic v4- evaluation label")
        export(root / ".runtime/v3-cloud-evaluation" / name, observations_only=args.observations_only)
