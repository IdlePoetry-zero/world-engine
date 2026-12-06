"""Live, open-ended NPC follow-up probes on the saved intervene/away branches.

``prepare`` only checks and copies the prior saves. ``run`` is the explicit
network stage and uses the established shared DeepSeek Flash ¥20 ledger. Each
branch receives the same compound question to Meiling and the same open
invitation/response/attendance question to Cirno through the normal player
conversation endpoint. Answers are observations, not expected strings.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = ROOT / "scripts" / "retest-revisit-questions.py"
HELPERS = runpy.run_path(str(HELPER_PATH))

# Keep the established source pair and shared ledger used by the previous
# original-save retest. Never point these at a generated candidate save.
RUN_ROOT = ROOT / ".runtime" / "revisit-question-retests"
RUN_ID_DEFAULT = "compound-followup-2026-12-06"
ROUND_ID = "gensokyo-compound-followup-2026-12"
EVIDENCE_OUTPUT = ROOT / "docs" / "development" / "evidence" / "npc-compound-followup-live.json"
DEFAULT_RELEASE_BACKEND = ROOT / ".runtime" / "compound-release" / "backend"
EVIDENCE_DIR = ROOT / "docs" / "development" / "evidence"

QUESTIONS = {
    "cirno": {
        "name": "琪露诺",
        "aliases": ["琪露诺"],
        "question": (
            "琪露诺，你和美铃之间最近有没有什么关于冰场或比试的事？"
            "你记得谁提出过什么、对方如何回应，后来有没有人实际到场或做了什么？"
            "没发生、只是打算或记不清的部分，也可以直说。"
        ),
        "followup": "",
    },
    "meiling": {
        "name": "红美铃",
        "aliases": ["红美铃", "美铃"],
        "question": (
            "红美铃，你现在收着的原图画了哪些地方和路线？你亲手改过哪些地方，"
            "或者没有改过？关于最近的路况，谁跟你说过什么，你知道这消息从哪来吗？"
            "请按你看到或记得的说，不确定的部分可以保留。"
        ),
        "followup": (
            "红美铃，关于浅滩冰面和可能的比试，你能按先后说说自己亲自做过什么、"
            "和琪露诺谈过什么吗？你是否敲过冰或检查过厚度？这与琪露诺最近叫你来看冰"
            "或提出的邀请有什么关系（如果有）？记不清、没亲自看过或觉得是不同的事，也可以直说。"
        ),
    },
}


def save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf8")
    temporary.replace(path)


def load(path: Path) -> dict:
    return json.loads(path.read_text("utf8"))


def configure_helpers() -> None:
    # Reuse the audited original-save backup, snapshot, cost ledger, and
    # publication whitelist without changing the prior evidence or report.
    HELPERS["RUN_ROOT"] = RUN_ROOT
    HELPERS["PROBES"] = QUESTIONS
    for name in ("baseline_dialogue", "target_is_present", "publishable_branch", "prepare", "execute_stage"):
        HELPERS[name].__globals__["PROBES"] = QUESTIONS
    for name in ("ledger_path", "budget_usage"):
        HELPERS[name].__globals__["RUN_ROOT"] = RUN_ROOT


def action_source_metadata(module_path: Path, release_backend: Path) -> dict:
    module_path = module_path.resolve()
    release_backend = release_backend.resolve()
    if module_path != (release_backend / "world_engine" / "application" / "actions.py").resolve():
        raise RuntimeError("Imported actions module is outside the selected release backend")
    try:
        backend_relative = release_backend.relative_to(ROOT).as_posix()
    except ValueError:
        backend_relative = None
    return {
        "backend_relative_to_workspace": backend_relative,
        "module_relative_to_backend": "world_engine/application/actions.py",
        "sha256": hashlib.sha256(module_path.read_bytes()).hexdigest(),
    }


def import_actions_for_release(release_backend: Path) -> dict:
    configured = [Path(item).resolve() for item in os.environ.get("PYTHONPATH", "").split(os.pathsep) if item]
    expected_backend = release_backend.resolve()
    expected_actions = expected_backend / "world_engine" / "application" / "actions.py"
    if not expected_actions.is_file():
        raise RuntimeError(f"Release actions module does not exist: {expected_actions}")
    if expected_backend.resolve() not in configured:
        raise RuntimeError(
            "The live stage requires PYTHONPATH to include "
            f"{expected_backend}; no provider request was sent."
        )
    actions = importlib.import_module("world_engine.application.actions")
    actual = Path(actions.__file__).resolve()
    if actual != expected_actions.resolve():
        raise RuntimeError(
            f"Imported actions module from {actual}, expected {expected_actions}; "
            "no provider request was sent."
        )
    print(f"Verified release actions module: {actual}", flush=True)
    return action_source_metadata(actual, expected_backend)


def branch_episode_timeline(source_db: Path, saved: dict) -> dict:
    """Verify the earlier personal ice-check receipt against Cirno's latest invitation."""
    branch_uuid = UUID(saved["branch_id"])
    with sqlite3.connect(source_db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        branch = db.execute(
            "SELECT parent_branch_id,state_json FROM world_branches WHERE branch_id=?",
            (branch_uuid.hex,),
        ).fetchone()
        if branch is None:
            raise ValueError(f"Source branch is missing: {saved['branch_id']}")
        state = json.loads(branch["state_json"])
        entities = state.get("entities", {})
        ids_by_name = {row.get("name"): entity_id for entity_id, row in entities.items()}
        meiling_id = ids_by_name.get("红美铃")
        cirno_id = ids_by_name.get("琪露诺")
        if not meiling_id or not cirno_id:
            raise ValueError("Expected Meiling and Cirno in the saved branch state")

        branch_ids = [branch_uuid.hex]
        parent_id = branch["parent_branch_id"]
        while parent_id:
            branch_ids.append(parent_id)
            parent = db.execute(
                "SELECT parent_branch_id FROM world_branches WHERE branch_id=?", (parent_id,)
            ).fetchone()
            if parent is None:
                raise ValueError("Source branch ancestry is incomplete")
            parent_id = parent["parent_branch_id"]

        rows = []
        for ancestor_id in branch_ids:
            rows.extend(db.execute(
                "SELECT branch_id,sequence,tick,event_type,payload_json FROM world_events "
                "WHERE branch_id=? ORDER BY sequence", (ancestor_id,),
            ).fetchall())
    receipts = []
    latest_invitation = None
    for row in rows:
        payload = json.loads(row["payload_json"])
        record = payload.get("record") or {}
        claim = record.get("claim") or ""
        if (
            row["event_type"] == "core.knowledge_acquired.v1"
            and record.get("owner_id") == meiling_id
            and "蹲下敲冰测厚" in claim
            and "等冰层真正冻实" in claim
        ):
            receipts.append({
                "branch_id": str(UUID(row["branch_id"])),
                "sequence": row["sequence"],
                "tick": row["tick"],
                "event_type": row["event_type"],
                "claim": claim,
                "source_event_id": record.get("source_event_id"),
            })
        summary = payload.get("action_summary") or ""
        participant_ids = payload.get("participant_ids") or []
        if (
            row["event_type"] == "core.open_action_resolved.v1"
            and payload.get("actor_id") == cirno_id
            and meiling_id in participant_ids
            and any(term in summary for term in ("过来验", "喊她来验", "比试", "战书"))
        ):
            candidate = {
                "branch_id": str(UUID(row["branch_id"])),
                "sequence": row["sequence"],
                "tick": row["tick"],
                "event_type": row["event_type"],
                "action_summary": summary,
                "outcome": payload.get("outcome"),
            }
            if latest_invitation is None or (candidate["tick"], candidate["sequence"]) > (
                latest_invitation["tick"], latest_invitation["sequence"]
            ):
                latest_invitation = candidate
    if not receipts or latest_invitation is None:
        raise ValueError("Could not verify both the personal ice-check receipt and latest Cirno invitation")
    receipt = max(receipts, key=lambda item: (item["tick"], item["sequence"]))
    if receipt["tick"] >= latest_invitation["tick"]:
        raise ValueError("Expected personal ice-check receipt to predate Cirno's latest invitation")
    return {
        "meiling_personal_ice_check_receipt": receipt,
        "latest_cirno_invitation_to_meiling": latest_invitation,
        "source_head": {"sequence": saved["end_seq"], "tick": saved["end_tick"]},
        "verified_tick_order": receipt["tick"] < latest_invitation["tick"],
    }


def prepare(run_id: str) -> Path:
    configure_helpers()
    run_dir = RUN_ROOT / run_id
    if run_dir.exists():
        report_path = run_dir / "report.json"
        if not report_path.is_file():
            raise FileExistsError(f"Existing run folder has no report; refusing reuse: {run_dir}")
        report = load(report_path)
        if (
            report.get("run_id") != run_id
            or report.get("status") not in {None, "prepared_offline"}
            or report.get("run_kind") not in {None, "npc-compound-followup-live"}
        ):
            raise FileExistsError(f"Existing run is not an unused offline preparation: {run_dir}")
        if any(branch.get("messages") for branch in report.get("branches", {}).values()):
            raise FileExistsError(f"Existing run has conversation results; refusing reuse: {run_dir}")
        if set(report.get("branches", {})) != set(HELPERS["SOURCES"]):
            raise ValueError("Existing prepared run does not contain the exact source pair")
        for label, branch in report["branches"].items():
            source_saved = load(HELPERS["SOURCE_ROOT"] / HELPERS["SOURCES"][label] / "result.json")
            copied_saved = load(run_dir / "saves" / label / "source-result.json")
            if copied_saved != source_saved or branch["artifact"]["saved_state"]["head_seq"] != source_saved["end_seq"]:
                raise ValueError(f"Prepared source copy no longer matches {label}")
    else:
        report = HELPERS["prepare"](run_dir, run_id, ROUND_ID)
    report["probes"] = QUESTIONS
    report["run_kind"] = "npc-compound-followup-live"
    report["status"] = "prepared_offline"
    report["budget"]["round_id"] = ROUND_ID
    report["episode_timeline"] = {
        label: branch_episode_timeline(
            HELPERS["SOURCE_ROOT"] / source_folder / "world.db",
            load(HELPERS["SOURCE_ROOT"] / source_folder / "result.json"),
        )
        for label, source_folder in HELPERS["SOURCES"].items()
    }
    report["model_usage"] = HELPERS["budget_usage"](HELPERS["round_ledger"](ROUND_ID))
    save(run_dir / "report.json", report)
    print(json.dumps({
        "status": report["status"],
        "run_dir": str(run_dir),
        "sources": {
            label: {
                "head_seq": branch["artifact"]["saved_state"]["head_seq"],
                "tick": branch["artifact"]["saved_state"]["tick"],
                "state_hash": branch["artifact"]["saved_state"]["state_hash"],
            }
            for label, branch in report["branches"].items()
        },
        "shared_budget": report["model_usage"],
    }, ensure_ascii=False, indent=2), flush=True)
    return run_dir


async def replay_each_branch(run_dir: Path, report: dict) -> dict:
    evaluator_type = runpy.run_path(str(ROOT / "scripts" / "evaluate-living-world-v3.py"))["Evaluator"]
    ledger = HELPERS["round_ledger"](ROUND_ID)
    app = evaluator_type(f"compound-replay-{report['run_id']}", "flash", budget_ledger=ledger)
    results = {}
    database_type = HELPERS["Database"]
    repository_type = HELPERS["WorldRepository"]
    try:
        for label in HELPERS["SOURCES"]:
            isolated = run_dir / "saves" / label
            saved = load(isolated / "source-result.json")
            database = database_type("sqlite:///" + (isolated / "world.db").as_posix())
            try:
                repository = repository_type(database)
                with sqlite3.connect((isolated / "world.db").resolve().as_uri() + "?mode=ro", uri=True) as db:
                    world_id = UUID(db.execute("SELECT world_id FROM worlds LIMIT 1").fetchone()[0])
                branch_id = UUID(saved["branch_id"])
                final = repository.read_world(app.scope, world_id, branch_id)
                replay = repository.replay(app.scope, world_id, branch_id, from_genesis=True)
                results[label] = {
                    "head_seq": final.last_seq,
                    "state_hash": final.state_hash,
                    "replay_state_hash": replay.state_hash,
                    "replay_matches": replay.state_hash == final.state_hash,
                }
            finally:
                database.dispose()
    finally:
        await app.gateway.aclose()
        await app.inner.aclose()
    return results


def source_metadata_for_evidence(source: object) -> dict | None:
    if isinstance(source, dict):
        return {
            "backend_relative_to_workspace": source.get("backend_relative_to_workspace"),
            "module_relative_to_backend": source.get("module_relative_to_backend"),
            "sha256": source.get("sha256"),
        }
    if isinstance(source, str):
        module_path = Path(source)
        if module_path.is_file():
            backend = module_path.parents[2]
            try:
                backend_relative = backend.resolve().relative_to(ROOT).as_posix()
            except ValueError:
                backend_relative = None
            return {
                "backend_relative_to_workspace": backend_relative,
                "module_relative_to_backend": "world_engine/application/actions.py",
                "sha256": hashlib.sha256(module_path.read_bytes()).hexdigest(),
            }
    return None


def output_path_for(run_id: str, output: Path | None) -> Path:
    path = output if output is not None else EVIDENCE_DIR / f"npc-compound-followup-{run_id}.json"
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def export_evidence(
    run_id: str,
    actions_module: dict | str | None = None,
    *,
    output: Path | None = None,
    overwrite: bool = False,
) -> dict:
    configure_helpers()
    run_dir = RUN_ROOT / run_id
    report = load(run_dir / "report.json")
    if report.get("status") != "completed":
        raise RuntimeError("Only a completed live run can be exported.")
    branches = {
        label: HELPERS["publishable_branch"](run_dir, label, branch)
        for label, branch in report["branches"].items()
    }
    for label, replay in report.get("replay_verification", {}).items():
        branches[label]["replay_verification"] = replay
    evidence_output = output_path_for(run_id, output)
    if evidence_output.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite published evidence: {evidence_output}")
    evidence = {
        "schema": "npc-compound-followup-live/v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "source_pair": ["intervene-3", "away-3"],
        "question_design": "Open questions; the report preserves actual replies without expected answer strings or authored outcomes.",
        "questions": QUESTIONS,
        "verified_actions_module": source_metadata_for_evidence(
            actions_module or report.get("verified_actions_module")
        ),
        "branches": branches,
        "shared_deepseek_flash_usage": HELPERS["budget_usage"](HELPERS["round_ledger"](ROUND_ID)),
        "shared_budget_round": ROUND_ID,
        "episode_timeline": report.get("episode_timeline", {}),
    }
    save(evidence_output, evidence)
    print(json.dumps({
        "status": "evidence_exported",
        "evidence": str(evidence_output),
        "shared_usage": evidence["shared_deepseek_flash_usage"],
        "branch_checks": {
            label: {
                "tick_unchanged": branch.get("tick_unchanged"),
                "replay_matches": branch.get("replay_verification", {}).get("replay_matches"),
                "original_source_unchanged": branch.get("original_source_recheck_after_run", {}).get("matches_saved_source_snapshot"),
            }
            for label, branch in branches.items()
        },
    }, ensure_ascii=False, indent=2), flush=True)
    return evidence


async def run_live(
    run_id: str,
    release_backend: Path,
    output: Path | None,
    overwrite: bool,
) -> dict:
    configure_helpers()
    assert_helper_question_bank()
    actions_module = import_actions_for_release(release_backend)
    run_dir = RUN_ROOT / run_id
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"Prepare the isolated save copies first: {run_dir}")
    report = load(report_path)
    if report.get("run_kind") != "npc-compound-followup-live":
        raise RuntimeError("Prepared run does not match this probe harness.")
    if report.get("budget", {}).get("round_id") != ROUND_ID:
        raise RuntimeError("Prepared run is not attached to the shared ¥20 budget ledger.")
    report["probes"] = QUESTIONS
    report["status"] = "running"
    report["verified_actions_module"] = actions_module
    save(report_path, report)
    targets = [f"{branch}/{speaker}" for branch in HELPERS["SOURCES"] for speaker in ("cirno", "meiling")]
    report = await HELPERS["execute_stage"](run_dir, report, "initial", targets)
    expected_initial = {
        (branch, speaker, "initial"): QUESTIONS[speaker]["question"]
        for branch in HELPERS["SOURCES"]
        for speaker in ("cirno", "meiling")
    }
    assert_question_recordings(report, expected_initial)
    report = await HELPERS["execute_stage"](
        run_dir, report, "followups", [f"{branch}/meiling" for branch in HELPERS["SOURCES"]]
    )
    expected_followups = {
        (branch, "meiling", "followups"): QUESTIONS["meiling"]["followup"]
        for branch in HELPERS["SOURCES"]
    }
    assert_question_recordings(report, expected_followups)
    report["replay_verification"] = await replay_each_branch(run_dir, report)
    report["verified_actions_module"] = actions_module
    report["status"] = "completed"
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    save(report_path, report)
    export_evidence(run_id, actions_module, output=output, overwrite=overwrite)
    return report


async def finalize_saved_run(
    run_id: str,
    release_backend: Path,
    output: Path | None,
    overwrite: bool,
) -> dict:
    """Finish evidence/replay checks for already completed messages, without model requests."""
    configure_helpers()
    assert_helper_question_bank()
    actions_module = import_actions_for_release(release_backend)
    run_dir = RUN_ROOT / run_id
    report_path = run_dir / "report.json"
    report = load(report_path)
    if report.get("run_kind") != "npc-compound-followup-live":
        raise RuntimeError("Prepared run does not match this probe harness.")
    expected_messages = {
        (branch, speaker, stage): QUESTIONS[speaker]["question"]
        for branch in HELPERS["SOURCES"]
        for speaker in ("cirno", "meiling")
        for stage in ("initial",)
    }
    expected_messages.update({
        (branch, "meiling", "followups"): QUESTIONS["meiling"]["followup"]
        for branch in HELPERS["SOURCES"]
    })
    assert_question_recordings(report, expected_messages)
    if any(
        row.get("status") not in {"completed", "returned"}
        for branch in report["branches"].values()
        for row in branch.get("messages", [])
    ):
        raise RuntimeError("Cannot finalize: not all saved live messages completed.")
    report["replay_verification"] = await replay_each_branch(run_dir, report)
    report["verified_actions_module"] = actions_module
    report["status"] = "completed"
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    save(report_path, report)
    export_evidence(run_id, actions_module, output=output, overwrite=overwrite)
    return report


def assert_question_recordings(report: dict, expected: dict[tuple[str, str, str], str]) -> None:
    """Fail the run if a sent prompt differs from the intended question."""
    for (branch, speaker, stage), text in expected.items():
        message = next(
            (row for row in report["branches"][branch]["messages"]
             if row.get("speaker") == speaker and row.get("stage") == stage),
            None,
        )
        if message is None or message.get("utterance") != text:
            raise AssertionError(f"Recorded prompt mismatch for {branch}/{speaker}/{stage}")


def assert_helper_question_bank() -> None:
    """Check runpy-loaded helper functions will read this harness's questions."""
    actual = HELPERS["execute_stage"].__globals__.get("PROBES")
    if actual is not QUESTIONS:
        raise AssertionError("The live execution helper is not bound to this harness's question bank")
    for speaker in ("cirno", "meiling"):
        if actual[speaker].get("question") != QUESTIONS[speaker]["question"]:
            raise AssertionError(f"Question bank mismatch for {speaker}; no provider request was sent")
    if actual["meiling"].get("followup") != QUESTIONS["meiling"]["followup"]:
        raise AssertionError("Meiling follow-up mismatch; no provider request was sent")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("prepare", "run", "finalize", "export"), required=True)
    parser.add_argument("--run-id", default=RUN_ID_DEFAULT)
    parser.add_argument(
        "--release-backend",
        default=os.environ.get("WORLD_ENGINE_RELEASE_BACKEND", str(DEFAULT_RELEASE_BACKEND)),
        help="Backend archive whose actions.py must be imported for the live stage",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Evidence JSON path; defaults to a filename containing this run ID",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow replacing the selected evidence JSON during an explicit export",
    )
    args = parser.parse_args()
    if args.stage == "prepare":
        prepare(args.run_id)
    elif args.stage == "run":
        asyncio.run(run_live(args.run_id, Path(args.release_backend), args.output, args.overwrite))
    elif args.stage == "finalize":
        asyncio.run(finalize_saved_run(args.run_id, Path(args.release_backend), args.output, args.overwrite))
    else:
        export_evidence(args.run_id, output=args.output, overwrite=args.overwrite)


if __name__ == "__main__":
    main()
