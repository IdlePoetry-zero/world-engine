"""Replay matched open-dialogue probes on isolated copies of two saved branches.

The default ``prepare`` stage is offline: it verifies the exact source branch
heads and uses SQLite's backup API to make writable copies. Network calls are
available only in the explicit ``initial`` or ``followups`` stages. Attempts in
the same round share one fail-closed ¥20 DeepSeek Flash ledger.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import runpy
import sqlite3
from time import monotonic
from uuid import UUID, uuid4

from budgeted_cloud_retest import BudgetLedger
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.operations import OperationsStore
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT / ".runtime/revisit-comparison"
RUN_ROOT = ROOT / ".runtime/revisit-question-retests"
EVIDENCE_OUTPUT = ROOT / "docs/development/evidence/npc-experience-retest.json"
PUBLISHABLE_RUNS = (
    "diagnostic-pilot-2026-12-06",
    "candidate-final-2026-12-06",
    "release-verified-2026-12-06",
    "final-readback-2026-12-06",
)
SOURCES = {"intervene-3": "intervene-3", "away-3": "away-3"}
CAP_MICRO_YUAN = 20_000_000
DEFAULT_ROUND_ID = "gensokyo-revisit-2026-12"

PROBES = {
    "cirno": {
        "name": "琪露诺",
        "aliases": ["琪露诺"],
        "question": "琪露诺，你最近都在忙些什么？自己亲手试过什么，结果如何？接下来有什么打算？",
        "followup": "琪露诺，你刚才提到的尝试或打算中，哪些是已经亲自做过的？当时在哪里、做了什么？哪些还只是想法？",
    },
    "meiling": {
        "name": "红美铃",
        "aliases": ["红美铃", "美铃"],
        "question": "红美铃，你现在收着的那张原图是什么样子？你亲手改过哪些地方（如果没有改过也请说说）？最近关于路况，你从谁那里听说了什么？",
        "followup": "红美铃，能描述一下你现在收着的原图吗？你亲手改过哪些地方（如果没有，也可以说明）？关于路况，你亲眼见过什么，又从谁那里听过什么？",
        "focused_followup": "红美铃，咱们先只说路况。回想我们见过面时，我有没有跟你说过自己实际走过哪一段路？我还没核实的部分，你记得我是怎么说的吗？",
    },
}


def save(path: Path, data: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8")
    temp.replace(path)


def backup(source: Path, destination: Path) -> None:
    if destination.exists() or destination.with_suffix(destination.suffix + ".copying").exists():
        raise FileExistsError(f"Refusing to overwrite isolated save: {destination}")
    temp = destination.with_suffix(destination.suffix + ".copying")
    with (
        closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(temp)) as local,
    ):
        original.backup(local)
    temp.replace(destination)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text("utf8"))


def source_snapshot(db_path: Path, saved_result: dict) -> dict:
    branch_id = saved_result["branch_id"].replace("-", "")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        world = db.execute("SELECT * FROM worlds LIMIT 1").fetchone()
        branch = db.execute(
            "SELECT * FROM world_branches WHERE branch_id=?", (branch_id,)
        ).fetchone()
        if world is None or branch is None:
            raise ValueError("Saved world or named branch is missing")
        expected = (saved_result["end_seq"], saved_result["end_hash"], saved_result["end_tick"])
        actual = (branch["head_seq"], branch["state_hash"], branch["current_tick"])
        if actual != expected:
            raise ValueError(f"Source branch no longer matches its saved result: {actual!r}")
        if branch["fork_seq"] != saved_result["fork_seq"]:
            raise ValueError("Source branch fork sequence differs from its saved result")
        if branch["initial_state_hash"] != saved_result["initial_hash"]:
            raise ValueError("Source branch initial hash differs from its saved result")
        parent = db.execute(
            "SELECT * FROM world_branches WHERE branch_id=?", (branch["parent_branch_id"],)
        ).fetchone()
        if parent is None or parent["head_seq"] != branch["fork_seq"]:
            raise ValueError("Expected source parent checkpoint is missing or changed")
        if parent["state_hash"] != branch["initial_state_hash"]:
            raise ValueError("Source parent checkpoint hash differs from the child fork hash")
        return {
            "pack_version": world["pack_version"],
            "ruleset_version": world["ruleset_version"],
            "branch_label": branch["name"],
            "fork_seq": branch["fork_seq"],
            "parent_state": {
                "head_seq": parent["head_seq"],
                "state_version": parent["state_version"],
                "tick": parent["current_tick"],
                "state_hash": parent["state_hash"],
            },
            "saved_state": {
                "head_seq": branch["head_seq"],
                "state_version": branch["state_version"],
                "tick": branch["current_tick"],
                "state_hash": branch["state_hash"],
            },
        }


def grounded_map_history(db_path: Path, saved_result: dict) -> dict:
    branch_id = saved_result["branch_id"].replace("-", "")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        branch = db.execute(
            "SELECT * FROM world_branches WHERE branch_id=?", (branch_id,)
        ).fetchone()
        parent_id = branch["parent_branch_id"]
        parent = db.execute(
            "SELECT state_json FROM world_branches WHERE branch_id=?", (parent_id,)
        ).fetchone()
        parent_state = json.loads(parent["state_json"])
        names = {key: value.get("name") for key, value in parent_state.get("entities", {}).items()}
        action = db.execute(
            "SELECT sequence,event_type,tick,payload_json FROM world_events "
            "WHERE branch_id=? AND sequence=569", (parent_id,)
        ).fetchone()
        memory = db.execute(
            "SELECT sequence,event_type,tick,payload_json FROM world_events "
            "WHERE branch_id=? AND sequence=571", (parent_id,)
        ).fetchone()
        if action is None or memory is None:
            raise ValueError("Expected map custody history at parent sequences 569 and 571 is missing")
        action_payload = json.loads(action["payload_json"])
        memory_payload = json.loads(memory["payload_json"])
        transfer = action_payload.get("transfer_artifact") or {}
        return {
            "event": action["event_type"],
            "seq": action["sequence"],
            "tick": action["tick"],
            "actor": names.get(action_payload.get("actor_id")),
            "target": next(
                (names.get(item) for item in action_payload.get("participant_ids", [])
                 if names.get(item) and names.get(item) != names.get(action_payload.get("actor_id"))),
                None,
            ),
            "outcome": action_payload.get("outcome"),
            "action_summary": action_payload.get("action_summary"),
            "artifact_holder": names.get(transfer.get("new_holder_id")),
            "tracking_schema_marker": action_payload.get("artifact_tracking_version"),
            "tracking_marker_note": "Schema marker; not an artifact content revision.",
            "grounded_memory": {
                "event": memory["event_type"],
                "seq": memory["sequence"],
                "claim": (memory_payload.get("record") or {}).get("claim"),
            },
        }


def baseline_dialogue(saved_result: dict) -> dict:
    selected = {}
    for key, probe in PROBES.items():
        rows = []
        for item in saved_result.get("observations", []):
            utterance = item.get("input")
            if isinstance(utterance, str) and any(alias in utterance for alias in probe["aliases"]):
                rows.append({
                    "utterance": utterance,
                    "reply": item.get("reply"),
                    "kind": item.get("kind"),
                    "seq_before": item.get("seq_before"),
                    "seq_after": item.get("seq_after"),
                    "tick": item.get("tick"),
                })
        selected[key] = rows[-3:]
    return selected


def event_counts(db_path: Path, branch_uuid: UUID, after_seq: int, through_seq: int | None = None) -> dict:
    where = "branch_id=? AND sequence>?"
    params: list[object] = [branch_uuid.hex, after_seq]
    if through_seq is not None:
        where += " AND sequence<=?"
        params.append(through_seq)
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            f"SELECT event_type,COUNT(*) FROM world_events WHERE {where} GROUP BY event_type ORDER BY event_type",
            params,
        ).fetchall()
    return {row[0]: row[1] for row in rows}


def ledger_path(round_id: str) -> Path:
    return RUN_ROOT / f"{round_id}.budget.sqlite3"


def round_ledger(round_id: str) -> BudgetLedger:
    return BudgetLedger(ledger_path(round_id), cap_micro_yuan=CAP_MICRO_YUAN,
                        scope_name="revisit_question_" + round_id)


def prepare(run_dir: Path, run_id: str, round_id: str) -> dict:
    if run_dir.exists():
        raise FileExistsError(f"Run folder already exists; choose a new run id: {run_dir}")
    run_dir.mkdir(parents=True)
    (run_dir / "saves").mkdir()
    (run_dir / "model-trace").mkdir()
    report = {
        "schema": "revisit-question-retest/v1",
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "budget": {"round_id": round_id, "provider": "deepseek", "model": "deepseek-flash", "cap_cny": 20},
        "probes": {key: {"name": row["name"], "question": row["question"],
                          "followup": row["followup"], **({"focused_followup": row["focused_followup"]}
                          if row.get("focused_followup") else {})} for key, row in PROBES.items()},
        "branches": {},
    }
    for source_label, source_folder in SOURCES.items():
        source_dir = SOURCE_ROOT / source_folder
        saved = read_json(source_dir / "result.json")
        if saved.get("source_route") != "A" or saved.get("fork_seq") != 892:
            raise ValueError(f"Unexpected source checkpoint for {source_label}")
        isolated = run_dir / "saves" / source_label
        isolated.mkdir()
        for name in ("world.db", "conversation.db"):
            backup(source_dir / name, isolated / name)
        snapshot = source_snapshot(isolated / "world.db", saved)
        report["branches"][source_label] = {
            "source_save": source_folder,
            "artifact": snapshot,
            "grounded_map_history": grounded_map_history(isolated / "world.db", saved),
            "prior_dialogue": baseline_dialogue(saved),
            "source_events_after_fork": event_counts(
                isolated / "world.db", UUID(saved["branch_id"]), saved["fork_seq"], saved["end_seq"]
            ),
            "messages": [],
            "final_state": None,
            "events_added_by_retest": {},
        }
        save(isolated / "source-result.json", saved)
    ledger = round_ledger(round_id)
    report["model_usage"] = budget_usage(ledger)
    save(run_dir / "report.json", report)
    return report


def budget_usage(ledger: BudgetLedger) -> dict:
    summary = ledger.summary()
    with closing(sqlite3.connect(ledger.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        settled = db.execute(
            "SELECT COALESCE(SUM(settled_micro_yuan),0) FROM budget_calls WHERE status='settled'"
        ).fetchone()[0]
        unsettled = db.execute(
            "SELECT COALESCE(SUM(reserved_micro_yuan),0) FROM budget_calls WHERE status IN ('uncertain','reserved')"
        ).fetchone()[0]
    records = []
    call_files = []
    for attempt_dir in RUN_ROOT.iterdir() if RUN_ROOT.exists() else ():
        attempt_report = attempt_dir / "report.json"
        if not attempt_report.is_file():
            continue
        try:
            attempt_round = read_json(attempt_report).get("budget", {}).get("round_id")
        except (OSError, ValueError):
            continue
        if attempt_round == Path(ledger.path).stem.removesuffix(".budget"):
            call_files.extend((attempt_dir / "model-trace").glob("revisit*/calls.jsonl"))
    for calls_file in sorted(call_files):
        if not calls_file.is_file():
            continue
        for line in calls_file.read_text("utf8").splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    roles = Counter(str(row.get("role")) for row in records if row.get("role"))
    input_tokens = output_tokens = 0
    for row in records:
        usage = row.get("usage") or {}
        if isinstance(usage, dict):
            input_tokens += usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            output_tokens += usage.get("output_tokens") or usage.get("completion_tokens") or 0
    return {
        "provider": "deepseek",
        "model": "deepseek-flash",
        "round_id": Path(ledger.path).stem.removesuffix(".budget"),
        "provider_calls": summary["settled_calls"] + summary["uncertain_calls"] + summary["pending_calls"],
        "settled_calls": summary["settled_calls"],
        "uncertain_calls": summary["uncertain_calls"],
        "pending_calls": summary["pending_calls"],
        "rejected_calls": summary["rejected_calls"],
        "usage_reported_calls": sum(1 for row in records if isinstance(row.get("usage"), dict)),
        "usage_trace_rows": len(records),
        "settled_calls_without_usage": max(
            0, summary["settled_calls"] - sum(1 for row in records if isinstance(row.get("usage"), dict))
        ),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "settled_cost_cny": round(int(settled) / 1_000_000, 6),
        "uncertain_or_pending_max_cny": round(int(unsettled) / 1_000_000, 6),
        "cap_cny": round(summary["cap_micro_yuan"] / 1_000_000, 6),
        "remaining_cny": round(summary["remaining_micro_yuan"] / 1_000_000, 6),
        "roles": dict(sorted(roles.items())),
    }


def physical_map_snapshot(db_path: Path, branch_id: UUID) -> dict:
    """Read the documented map item fields from a branch snapshot."""
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT state_json FROM world_branches WHERE branch_id=?", (branch_id.hex,)
        ).fetchone()
    if row is None:
        raise ValueError("Branch is missing while exporting the map item snapshot")
    state = json.loads(row[0])
    entities = state.get("entities", {})
    for entity in entities.values():
        if entity.get("kind") != "item" or entity.get("name") != "手绘人里—雾之湖近道草图":
            continue
        components = entity.get("components", {})
        narrative = components.get("narrative_artifact", {})
        holder_id = narrative.get("holder_id")
        holder = entities.get(holder_id, {}) if holder_id else {}
        return {
            "entity_id": entity.get("id"),
            "name": entity.get("name"),
            "public_description": components.get("public_description"),
            "holder_id": holder_id,
            "current_holder": holder.get("name"),
            "last_transfer_event_id": narrative.get("last_transfer_event_id"),
            "tracking_schema": narrative.get("tracking_version"),
        }
    raise ValueError("The documented map item is missing from a branch snapshot")


def publishable_branch(run_dir: Path, label: str, branch_report: dict) -> dict:
    """Whitelist branch evidence and omit runtime paths and provider internals."""
    isolated = run_dir / "saves" / label
    saved = read_json(isolated / "source-result.json")
    branch_id = UUID(saved["branch_id"])
    original_db = SOURCE_ROOT / SOURCES[label] / "world.db"
    rechecked_source = source_snapshot(original_db, saved)
    original_item = physical_map_snapshot(original_db, branch_id)
    final_item = physical_map_snapshot(isolated / "world.db", branch_id)
    item_compare_fields = (
        "entity_id", "public_description", "holder_id", "current_holder",
        "last_transfer_event_id", "tracking_schema",
    )
    item_changed_fields = [
        field for field in item_compare_fields if original_item.get(field) != final_item.get(field)
    ]
    parent_id = None
    with closing(sqlite3.connect((isolated / "world.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT parent_branch_id FROM world_branches WHERE branch_id=?", (branch_id.hex,)
        ).fetchone()
        if row and row[0]:
            parent_id = str(UUID(row[0]))

    def artifact_state(state: dict | None, branch_uuid: str) -> dict | None:
        if state is None:
            return None
        return {
            "branch_id": branch_uuid,
            "branch_label": state.get("branch_label"),
            "head_seq": state.get("head_seq"),
            "state_version": state.get("state_version"),
            "tick": state.get("tick"),
            "state_hash": state.get("state_hash"),
        }

    messages = []
    for message in branch_report.get("messages", []):
        clean = {
            "speaker": message.get("speaker"),
            "stage": message.get("stage"),
            "utterance": message.get("utterance"),
            "status": message.get("status"),
            "reply": message.get("reply"),
            "kind": message.get("kind"),
            "world_effect": message.get("world_effect"),
            "before": artifact_state(message.get("before"), str(branch_id)),
            "after": artifact_state(message.get("after"), str(branch_id)),
            "grounded_actions": message.get("model_evidence", []),
        }
        messages.append(clean)

    prior_dialogue = {}
    for character, rows in branch_report.get("prior_dialogue", {}).items():
        prior_dialogue[character] = [
            {key: row.get(key) for key in ("utterance", "reply", "kind", "seq_before", "seq_after", "tick")}
            for row in rows
        ]

    return {
        "source": {
            "branch_id": str(branch_id),
            "branch_label": branch_report["artifact"].get("branch_label"),
            "parent_branch_id": parent_id,
            "fork_seq": branch_report["artifact"].get("fork_seq"),
            "parent_checkpoint": branch_report["artifact"].get("parent_state"),
            "saved_artifact": branch_report["artifact"].get("saved_state"),
            "pack_version": branch_report["artifact"].get("pack_version"),
            "ruleset_version": branch_report["artifact"].get("ruleset_version"),
        },
        "relevant_history": {
            "original_map_custody": branch_report.get("grounded_map_history"),
            "source_event_counts_after_fork": branch_report.get("source_events_after_fork", {}),
        },
        "physical_map_item": {
            "original_snapshot": original_item,
            "final_snapshot": final_item,
            "equal_on_fields": list(item_compare_fields),
            "changed_fields": item_changed_fields,
            "equal": not item_changed_fields,
        },
        "original_source_recheck_after_run": {
            "head_seq": rechecked_source["saved_state"]["head_seq"],
            "state_version": rechecked_source["saved_state"]["state_version"],
            "tick": rechecked_source["saved_state"]["tick"],
            "state_hash": rechecked_source["saved_state"]["state_hash"],
            "matches_saved_source_snapshot": rechecked_source["saved_state"] == branch_report["artifact"]["saved_state"],
            "world_db_sha256_after_run": hashlib.sha256(original_db.read_bytes()).hexdigest(),
        },
        "prior_dialogue": prior_dialogue,
        "retest_messages": messages,
        "final_artifact": artifact_state(branch_report.get("final_state"), str(branch_id)),
        "events_added_by_retest": branch_report.get("events_added_by_retest", {}),
        "tick_unchanged": branch_report.get("tick_unchanged"),
    }


def build_publishable_evidence(final_run_id: str | None = None) -> dict:
    runs = []
    for run_id in PUBLISHABLE_RUNS:
        report = read_json(RUN_ROOT / run_id / "report.json")
        runs.append({
            "run_id": run_id,
            "classification": "partial_diagnostic" if run_id.startswith("diagnostic") else
                              "candidate" if run_id.startswith("candidate") else
                              "intermediate_readback" if run_id.startswith("final-readback") else "release",
            "branches": {
                label: publishable_branch(RUN_ROOT / run_id, label, branch)
                for label, branch in report.get("branches", {}).items()
            },
        })

    final_slot = {"status": "awaiting_final_readback", "run_id": None, "branches": {}}
    if final_run_id:
        final_dir = RUN_ROOT / final_run_id
        final_report = read_json(final_dir / "report.json")
        final_slot = {
            "status": "completed" if final_report.get("completed_at") else "in_progress",
            "run_id": final_run_id,
            "branches": {
                label: publishable_branch(final_dir, label, branch)
                for label, branch in final_report.get("branches", {}).items()
            },
        }

    last_report = read_json(RUN_ROOT / (final_run_id or PUBLISHABLE_RUNS[-1]) / "report.json")
    usage = dict(last_report.get("model_usage", {}))
    usage["scope"] = {
        "round_id": last_report.get("budget", {}).get("round_id"),
        "includes_runs": [row["run_id"] for row in runs] + ([final_run_id] if final_run_id else []),
        "note": "Cumulative shared-ledger totals across all attempts in this round; usage-trace gaps count settled calls without a recorded usage row.",
    }
    usage.pop("round_id", None)

    return {
        "schema": "npc-experience-retest-evidence/v1",
        "title": "NPC experience grounding retest",
        "branch_pair": ["intervene-3", "away-3"],
        "questions": {
            key: {"character": row["name"], "initial": row["question"], "followup": row["followup"],
                  **({"focused_followup": row["focused_followup"]} if row.get("focused_followup") else {})}
            for key, row in PROBES.items()
        },
        "ancestry_note": "The branch transfer was recorded on the parent at sequence 569 (memory at 571); the child branches fork at sequence 892. tracking_version is a custody schema marker, not an artifact content revision.",
        "runs": runs,
        "final_readback": final_slot,
        "cloud_usage": usage,
    }


def state_snapshot(repo: WorldRepository, scope, world_id: UUID, branch_id: UUID) -> dict:
    view = repo.read_world(scope, world_id, branch_id)
    player = view.state.entities[view.state.player_id]
    location = view.state.entities.get(player.location_id) if player.location_id else None
    return {
        "branch_label": view.branch.name,
        "head_seq": view.last_seq,
        "state_version": view.branch.state_version,
        "tick": view.state.current_tick,
        "state_hash": view.state_hash,
        "player_location": location.name if location else None,
    }


def target_is_present(repo: WorldRepository, scope, world_id: UUID, branch_id: UUID,
                      speaker_key: str) -> bool:
    view = repo.read_world(scope, world_id, branch_id)
    actor = view.state.entities[view.state.player_id]
    return any(
        entity.name == PROBES[speaker_key]["name"]
        and entity.kind in {"character", "person"}
        and entity.location_id == actor.location_id
        and entity.status == "active"
        for entity in view.state.entities.values()
    )


def model_evidence_events(trace_file: Path, db_path: Path, case: str) -> list[dict]:
    """Return compact event summaries cited by the post-generation evidence review."""
    if not trace_file.is_file():
        return []
    event_ids: set[str] = set()
    for line in trace_file.read_text("utf8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("case") != case:
            continue
        output = row.get("output") or {}
        sentences = output.get("sentences", []) if isinstance(output, dict) else []
        for sentence in sentences:
            for ref in sentence.get("evidence_refs", []):
                if isinstance(ref, str) and ref.startswith("event:"):
                    event_ids.add(ref.removeprefix("event:").replace("-", ""))
    if not event_ids:
        return []
    results = []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for event_id in sorted(event_ids):
            row = db.execute(
                "SELECT branch_id,sequence,event_type,tick,payload_json FROM world_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if row is None:
                continue
            payload = json.loads(row["payload_json"])
            branch = db.execute(
                "SELECT name FROM world_branches WHERE branch_id=?", (row["branch_id"],)
            ).fetchone()
            results.append({
                "branch": branch["name"] if branch else None,
                "seq": row["sequence"],
                "tick": row["tick"],
                "event": row["event_type"],
                "outcome": payload.get("outcome"),
                "summary": payload.get("action_summary") or (payload.get("record") or {}).get("claim"),
            })
    return sorted(results, key=lambda row: (row["branch"] or "", row["seq"]))


async def execute_stage(run_dir: Path, report: dict, stage: str, targets: list[str]) -> dict:
    ledger = round_ledger(report["budget"]["round_id"])
    namespace = runpy.run_path(str(ROOT / "scripts/evaluate-living-world-v3.py"))
    evaluator_type = namespace["Evaluator"]
    evaluator_type.__init__.__globals__["DATA"] = run_dir / "model-trace"
    app = evaluator_type(f"revisit-{report['run_id']}", "flash", budget_ledger=ledger)
    app.case = "revisit"
    report["model_usage"] = budget_usage(ledger)
    save(run_dir / "report.json", report)
    database = None
    try:
        for source_label in SOURCES:
            isolated = run_dir / "saves" / source_label
            saved = read_json(isolated / "source-result.json")
            branch_report = report["branches"][source_label]
            with closing(sqlite3.connect((isolated / "world.db").resolve().as_uri() + "?mode=ro", uri=True)) as db:
                world_id = UUID(db.execute("SELECT world_id FROM worlds LIMIT 1").fetchone()[0])
            branch_id = UUID(saved["branch_id"])
            database = Database("sqlite:///" + (isolated / "world.db").as_posix())
            repo = WorldRepository(database)
            worlds = WorldApplication(repo, ContentCatalog())
            conversation = ConversationApplication(
                worlds,
                app,
                ConversationStore(OperationsStore(isolated / "conversation.db")),
                actions=RulesActionDispatcher(
                    repo, app, RuleEngine(), ACTION_INTENT_ADAPTER, RuleContext,
                    open_action_adjudicator=OpenActionAdjudicator(app),
                ),
            )
            start = state_snapshot(repo, app.scope, world_id, branch_id)
            app.tick = start["tick"]
            session_id = UUID(conversation.default_conversation(app.scope, world_id, branch_id)["session_id"])
            if stage in {"followups", "focused_followup", "focused_recheck"} and not any(
                m.get("stage") == "initial" for m in branch_report["messages"]
            ):
                raise ValueError(f"No primary probes exist for {source_label}; run initial stage first")
            if stage in {"focused_followup", "focused_recheck"} and not any(
                m.get("speaker") == "meiling" and m.get("stage") == "followups"
                for m in branch_report["messages"]
            ):
                raise ValueError(f"No Meiling follow-up exists for {source_label}; run followups first")
            for speaker_key in ("cirno", "meiling"):
                selector = f"{source_label}/{speaker_key}"
                if stage in {"followups", "focused_followup", "focused_recheck"} and selector not in targets:
                    continue
                if stage in {"focused_followup", "focused_recheck"} and speaker_key != "meiling":
                    continue
                message = next((m for m in branch_report["messages"]
                                if m.get("stage") == stage and m.get("speaker") == speaker_key), None)
                if message is not None and message.get("status") != "started":
                    case = f"{report['run_id']}/{source_label}/{speaker_key}/{stage}"
                    if not message.get("model_evidence"):
                        message["model_evidence"] = model_evidence_events(
                            Path(app.folder) / "calls.jsonl", isolated / "world.db", case,
                        )
                        save(run_dir / "report.json", report)
                    continue
                if not target_is_present(repo, app.scope, world_id, branch_id, speaker_key):
                    raise ValueError(f"{PROBES[speaker_key]['name']} is not available in the saved scene")
                before = state_snapshot(repo, app.scope, world_id, branch_id)
                app.tick = before["tick"]
                text = PROBES[speaker_key][
                    "question" if stage == "initial" else
                    "followup" if stage == "followups" else "focused_followup"
                ]
                if message is None:
                    message = {
                        "speaker": speaker_key,
                        "stage": stage,
                        "request_id": str(uuid4()),
                        "utterance": text,
                        "status": "started",
                        "before": before,
                    }
                    branch_report["messages"].append(message)
                    save(run_dir / "report.json", report)
                case = f"{report['run_id']}/{source_label}/{speaker_key}/{stage}"
                app.case = case
                started = monotonic()
                try:
                    current = repo.read_world(app.scope, world_id, branch_id)
                    response = await conversation.send(
                        app.scope,
                        MessageRequest(
                            request_id=UUID(message["request_id"]), world_id=world_id, branch_id=branch_id,
                            session_id=session_id, actor_id=current.state.player_id,
                            expected_state_version=str(current.branch.state_version),
                            profile={"speed": "fast", "depth": "standard"},
                            mode="roleplay", text=text,
                        ),
                    )
                except Exception as exc:
                    message.update(status="error", error_type=type(exc).__name__)
                    message.pop("request_id", None)
                    branch_report["final_state"] = state_snapshot(repo, app.scope, world_id, branch_id)
                    source_head = branch_report["artifact"]["saved_state"]["head_seq"]
                    branch_report["events_added_by_retest"] = event_counts(
                        isolated / "world.db", branch_id, source_head, branch_report["final_state"]["head_seq"]
                    )
                    report["model_usage"] = budget_usage(ledger)
                    save(run_dir / "report.json", report)
                    raise
                after = state_snapshot(repo, app.scope, world_id, branch_id)
                message.update(
                    reply=response.get("content"),
                    kind=response.get("kind"),
                    world_effect=response.get("world_effect"),
                    status="completed" if response.get("kind") == "dialogue" else "returned",
                    elapsed_seconds=round(monotonic() - started, 2),
                    after=after,
                    model_evidence=model_evidence_events(
                        Path(app.folder) / "calls.jsonl", isolated / "world.db", case,
                    ),
                )
                message.pop("request_id", None)
                branch_report["final_state"] = after
                source_head = branch_report["artifact"]["saved_state"]["head_seq"]
                branch_report["events_added_by_retest"] = event_counts(
                    isolated / "world.db", branch_id, source_head, after["head_seq"]
                )
                branch_report["tick_unchanged"] = after["tick"] == branch_report["artifact"]["saved_state"]["tick"]
                report["model_usage"] = budget_usage(ledger)
                save(run_dir / "report.json", report)
            branch_report["final_state"] = state_snapshot(repo, app.scope, world_id, branch_id)
            branch_report["tick_unchanged"] = (
                branch_report["final_state"]["tick"] == branch_report["artifact"]["saved_state"]["tick"]
            )
            database.dispose()
            database = None
        report["model_usage"] = budget_usage(ledger)
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        save(run_dir / "report.json", report)
        return report
    finally:
        if database is not None:
            database.dispose()
        await app.gateway.aclose()
        await app.inner.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", help="Fresh output name for an attempt in the shared ¥20 round")
    parser.add_argument("--round-id", default=DEFAULT_ROUND_ID,
                        help="Shared budget round id; keep it constant across all attempts")
    parser.add_argument("--stage", choices=("prepare", "initial", "followups", "focused_followup",
                                             "focused_recheck"),
                        default="prepare")
    parser.add_argument("--export-evidence", action="store_true",
                        help="Write the compact sanitized publishable evidence JSON without model calls")
    parser.add_argument("--final-run-id", help="Add this completed/in-progress final readback run to the evidence export")
    parser.add_argument("--evidence-output", type=Path, default=EVIDENCE_OUTPUT,
                        help="Destination for --export-evidence")
    parser.add_argument(
        "--targets", nargs="*", default=None,
        help="Follow-up targets such as intervene-3/cirno; defaults to all four follow-ups",
    )
    args = parser.parse_args()
    if args.export_evidence:
        if args.run_id:
            parser.error("--run-id is not used with --export-evidence")
        if args.final_run_id and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", args.final_run_id):
            parser.error("--final-run-id must be a short ASCII label")
        export = build_publishable_evidence(args.final_run_id)
        save(args.evidence_output, export)
        print(json.dumps({"evidence": str(args.evidence_output),
                          "runs": [row["run_id"] for row in export["runs"]],
                          "final_readback": export["final_readback"]["status"],
                          "settled_calls": export["cloud_usage"].get("settled_calls"),
                          "settled_cost_cny": export["cloud_usage"].get("settled_cost_cny")},
                         ensure_ascii=True, indent=2))
        return
    if not args.run_id:
        parser.error("--run-id is required unless --export-evidence is used")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", args.run_id):
        parser.error("--run-id must be a short ASCII label")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", args.round_id):
        parser.error("--round-id must be a short ASCII label")
    if args.targets and any(
        target not in {f"{branch}/{speaker}" for branch in SOURCES for speaker in PROBES}
        for target in args.targets
    ):
        parser.error("--targets contains an unknown branch/speaker pair")
    run_dir = RUN_ROOT / args.run_id
    if args.stage == "prepare" or (args.stage == "initial" and not run_dir.exists()):
        report = prepare(run_dir, args.run_id, args.round_id)
    else:
        report_path = run_dir / "report.json"
        if not report_path.is_file():
            parser.error("Run folder is not prepared; use --stage prepare or initial")
        report = read_json(report_path)
        if report["budget"]["round_id"] != args.round_id:
            parser.error("--round-id differs from the prepared run's shared budget round")
    if args.stage != "prepare":
        report["probes"] = {
            key: {"name": row["name"], "question": row["question"], "followup": row["followup"],
                  **({"focused_followup": row["focused_followup"]} if row.get("focused_followup") else {})}
            for key, row in PROBES.items()
        }
        save(run_dir / "report.json", report)
        if args.stage == "followups" and any(not report["branches"][name]["messages"] for name in SOURCES):
            parser.error("Primary stage must complete on both branches before follow-ups")
        targets = args.targets or (
            [f"{branch}/meiling" for branch in SOURCES]
            if args.stage in {"focused_followup", "focused_recheck"} else
            [f"{branch}/{speaker}" for branch in SOURCES for speaker in PROBES]
        )
        report = asyncio.run(execute_stage(run_dir, report, args.stage, targets))
    print(json.dumps({"report": str(run_dir / "report.json"),
                      "branches": {name: row.get("final_state") or row["artifact"]["saved_state"]
                                   for name, row in report["branches"].items()},
                      "model_usage": report["model_usage"]}, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
