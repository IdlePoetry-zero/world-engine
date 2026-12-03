"""One-shot retest of saved commitment decision receipts through production code.

Importing this helper is inert. A caller explicitly supplies an app and awaits
run(app); the helper selects one saved remind request and one saved allow_miss
request, then invokes application.model_decisions.invoke_model_decision once
for each distinct receipt.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Iterable
from uuid import UUID, uuid4

from world_engine.application.model_decisions import (
    InvalidModelDecisionOutput,
    _compact_commitment_prompt_data,
    invoke_model_decision,
)
from world_engine.domain.models import (
    AccessScope,
    JobLease,
    JobRecord,
    JobStatus,
)
from world_engine.simulation.contracts import DecisionRequest


_PREFERENCE_OPTION = {
    "remind": "settle_commitment_interrupt",
    "allow_miss": "settle_commitment_proceed",
}


def _default_evidence_files() -> list[Path]:
    runtime = Path(__file__).resolve().parents[1] / ".runtime" / "v3-cloud-evaluation"
    for run_name in ("v4-commitments-retest", "v4-commitments"):
        files = sorted((runtime / run_name / "commitments").glob("*/evidence.jsonl"))
        if files:
            return files
    return []


def _saved_boundary_usage(evidence_file: str | Path, scenario_id: str, tick: int) -> list[dict[str, Any]]:
    """Read only the original provider receipts for this exact boundary decision."""
    calls_path = Path(evidence_file).parents[2] / "calls.jsonl"
    if not calls_path.is_file():
        return []
    rows = []
    for line in calls_path.read_text(encoding="utf-8").splitlines():
        try:
            call = json.loads(line)
        except json.JSONDecodeError:
            continue
        output = call.get("output")
        if (
            call.get("case") != "commitment-" + scenario_id
            or call.get("tick") != tick
            or call.get("role") != "npc_decision"
            or not isinstance(output, dict)
            or output.get("option_id") not in _PREFERENCE_OPTION.values()
        ):
            continue
        usage = call.get("usage") or {}
        rows.append({
            "input_tokens": usage.get("input_tokens"),
            "cached_input_tokens": usage.get("cached_input_tokens"),
            "non_cached_input_tokens": usage.get("non_cached_input_tokens"),
        })
    return rows


def load_saved_requests(evidence_files: Iterable[str | Path] | None = None) -> list[dict[str, Any]]:
    """Load one recorded request for each distinct explicit preference."""
    paths = [Path(path) for path in evidence_files] if evidence_files is not None else _default_evidence_files()
    selected: dict[str, dict[str, Any]] = {}
    for path in paths:
        if not path.is_file():
            continue
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        scenario_metadata = {
            row["scenario_id"]: {
                key: row[key]
                for key in ("world_id", "branch_id", "job_id")
                if row.get(key) is not None
            }
            for row in rows
            if row.get("kind") == "scenario_input" and row.get("scenario_id")
        }
        for row in rows:
            if row.get("kind") != "model_boundary_decision":
                continue
            try:
                decision = DecisionRequest.model_validate(row["request"])
            except (KeyError, TypeError, ValueError):
                continue
            if decision.kind != "player.commitment_conflict":
                continue
            options = [option.model_dump(mode="json") for option in decision.options]
            compact = _compact_commitment_prompt_data(decision, options)
            if compact is None or compact["authorization"] not in _PREFERENCE_OPTION:
                continue
            preference = str(compact["authorization"])
            selected.setdefault(preference, {
                "scenario_id": row.get("scenario_id", path.stem),
                "source_file": str(path),
                "decision": decision,
                "preference": preference,
                "baseline_calls": _saved_boundary_usage(path, str(row.get("scenario_id", "")), decision.at_tick),
                **scenario_metadata.get(row.get("scenario_id"), {}),
            })
            if set(selected) == set(_PREFERENCE_OPTION):
                return [selected[key] for key in ("remind", "allow_miss")]
    raise InvalidModelDecisionOutput(
        "The saved receipts must include distinct remind and allow_miss commitment requests."
    )


def _usage_receipt(result: Any, request) -> dict[str, Any]:
    trace = getattr(result, "call_trace", None)
    usage = getattr(trace, "usage", None)
    return {
        "model_call_id": getattr(trace, "request_id", None),
        "model": getattr(trace, "reported_model", None) or getattr(trace, "requested_model", None),
        "input_tokens": getattr(usage, "input_tokens", None),
        "cached_input_tokens": getattr(usage, "cached_input_tokens", None),
        "non_cached_input_tokens": getattr(usage, "non_cached_input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "input_characters": sum(len(message.content) for message in request.messages),
    }


async def run(app: Any, *, evidence_files: Iterable[str | Path] | None = None) -> dict[str, Any]:
    """Retest two different saved requests through the configured production route."""
    folder = Path(app.folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    output_path = folder / "v4-commitment-cache-receipt-retest.json"
    if output_path.is_file():
        previous = json.loads(output_path.read_text(encoding="utf-8"))
        previous["reused_existing_receipt"] = True
        output_path.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding="utf-8")
        return previous
    saved = load_saved_requests(evidence_files)
    scope = app.scope if isinstance(app.scope, AccessScope) else AccessScope.model_validate(app.scope)
    now = datetime.now(timezone.utc)
    model_calls: list[dict[str, Any]] = []

    class AppOperations:
        async def generate(self, request_scope, request):
            result = await app.generate(request_scope, request)
            model_calls.append(_usage_receipt(result, request))
            return result

    operations = AppOperations()
    report: dict[str, Any] = {
        "probe": "v4-commitment-decision-cache",
        "retest_label": "receipt-retest",
        "status": "running",
        "saved_receipt_baseline": {
            "calls": [call for row in saved for call in row["baseline_calls"]],
        },
        "input_requests": [
            {
                "scenario_id": row["scenario_id"],
                "preference": row["preference"],
                "request_id": str(row["decision"].request_id),
                "source_file": row["source_file"],
            }
            for row in saved
        ],
        "requests": [],
    }
    try:
        fingerprints = set()
        for row in saved:
            decision: DecisionRequest = row["decision"]
            fingerprint = (
                decision.title,
                tuple((option.option_id, option.effect_summary) for option in decision.options),
            )
            if fingerprint in fingerprints:
                raise InvalidModelDecisionOutput("Saved receipt requests must have distinct prompt content.")
            fingerprints.add(fingerprint)
            if hasattr(app, "case"):
                app.case = "v4-commitment-receipt-retest-" + row["scenario_id"]
            if hasattr(app, "tick"):
                app.tick = decision.at_tick
            lease = JobLease(
                job_id=UUID(row["job_id"]) if row.get("job_id") else uuid4(),
                world_id=UUID(row["world_id"]) if row.get("world_id") else uuid4(),
                branch_id=UUID(row["branch_id"]) if row.get("branch_id") else uuid4(),
                worker_id="v4-commitment-cache-receipt-retest",
                fencing_token=1,
                expires_at=now + timedelta(minutes=5),
            )
            job = JobRecord(
                job_id=lease.job_id,
                tenant_id=scope.tenant_id,
                world_id=lease.world_id,
                branch_id=lease.branch_id,
                job_type="simulation.world_advance",
                status=JobStatus.RUNNING,
                payload={"speed": "balanced", "depth": "deep"},
                attempt_count=1,
                fencing_token=1,
                created_at=now,
                updated_at=now,
            )
            call_start = len(model_calls)
            try:
                response = await invoke_model_decision(operations, scope, lease, job, decision)
                expected = _PREFERENCE_OPTION[row["preference"]]
                report["requests"].append({
                    "scenario_id": row["scenario_id"],
                    "preference": row["preference"],
                    "request_id": str(decision.request_id),
                    "option_id": response.option_id,
                    "matches_explicit_preference": response.option_id == expected,
                    "model_calls": model_calls[call_start:],
                    "status": "completed",
                })
            except Exception as error:
                report["requests"].append({
                    "scenario_id": row["scenario_id"],
                    "preference": row["preference"],
                    "request_id": str(decision.request_id),
                    "error": type(error).__name__,
                    "model_calls": model_calls[call_start:],
                    "status": "failed",
                })
        successful = [row for row in report["requests"] if row["status"] == "completed"]
        input_tokens = [call["input_tokens"] for row in successful for call in row["model_calls"]]
        cached_tokens = [call["cached_input_tokens"] for row in successful for call in row["model_calls"]]
        baseline_calls = report["saved_receipt_baseline"]["calls"]
        baseline_input = [call["input_tokens"] for call in baseline_calls]
        baseline_cached = [call["cached_input_tokens"] for call in baseline_calls]
        input_total = (
            sum(input_tokens)
            if input_tokens and all(value is not None for value in input_tokens) else None
        )
        cached_total = (
            sum(cached_tokens)
            if cached_tokens and all(value is not None for value in cached_tokens) else None
        )
        baseline_input_total = (
            sum(baseline_input)
            if baseline_input and all(value is not None for value in baseline_input) else None
        )
        baseline_cached_total = (
            sum(baseline_cached)
            if baseline_cached and all(value is not None for value in baseline_cached) else None
        )
        report["saved_receipt_baseline"].update({
            "input_tokens": baseline_input_total,
            "cached_input_tokens": baseline_cached_total,
            "ratio": (
                baseline_cached_total / baseline_input_total
                if baseline_cached_total is not None
                and baseline_input_total is not None
                and baseline_input_total > 0 else None
            ),
        })
        report["cache"] = {
            "input_tokens": input_total,
            "cached_input_tokens": cached_total,
            "ratio": (
                cached_total / input_total
                if cached_total is not None
                and input_total is not None
                and input_total > 0 else None
            ),
        }
        report["status"] = (
            "completed" if len(successful) == len(saved) else "failed"
        )
    except Exception as error:
        report["status"] = "failed"
        report["error"] = type(error).__name__
    finally:
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
