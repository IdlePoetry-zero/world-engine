"""Resume one saved Modern City quiet run with a persistent RMB 5 HTTP guard."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import httpx

from budgeted_cloud_retest import (
    BudgetLedger,
    BudgetedDeepSeekTransport,
    RejectAllTransport,
)
from world_engine.adapters.models.contracts import ProviderKind
import world_engine.runtime as runtime


def _resume_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str], Path]:
    parser = argparse.ArgumentParser(
        description="Continue a saved Modern City quiet run behind a persistent RMB 5 DeepSeek request guard."
    )
    parser.add_argument("opening", choices=("modern_city",))
    parser.add_argument("mode", choices=("quiet",))
    parser.add_argument("duration", type=int)
    parser.add_argument("--resume", type=Path, required=True)
    parser.add_argument("--quiet-segments", type=int)
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args(argv)
    if args.duration < 1 or args.timeout < 1:
        parser.error("duration and timeout must be positive")

    evidence_root = (ROOT / ".runtime" / "autonomy-evidence").resolve()
    resume_path = args.resume if args.resume.is_absolute() else ROOT / args.resume
    data = resume_path.resolve(strict=True)
    if (data.parent != evidence_root or not data.name.startswith("controlled-modern_city-quiet-")
            or not data.is_dir()):
        parser.error("Resume must point to an existing controlled Modern City quiet evidence directory")
    evidence_path = data / "evidence.json"
    try:
        previous = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        parser.error("Resume evidence is missing or unreadable")
    if ((previous.get("opening"), previous.get("mode"), previous.get("duration"))
            != (args.opening, args.mode, args.duration)
            or previous.get("cloud") is not True
            or previous.get("provider_unavailable") is not False
            or "active_job" not in previous):
        parser.error("Resume must be an active, cloud-backed Modern City quiet run with matching parameters")
    segment_count = previous.get("segment_count", 3)
    if isinstance(segment_count, bool) or not isinstance(segment_count, int) or not 1 <= segment_count <= 24:
        parser.error("Saved quiet run has an invalid segment count")
    if args.quiet_segments is not None and args.quiet_segments != segment_count:
        parser.error("Use the saved run's quiet segment count")
    active_job = previous["active_job"]
    if not isinstance(active_job, dict) or active_job.get("status") not in {"queued", "running", "paused"}:
        parser.error("Saved run does not have a resumable active job")
    args.quiet_segments = segment_count

    verify_args = [
        "modern_city", "quiet", str(args.duration), "--resume", str(data),
        "--quiet-segments", str(segment_count), "--timeout", str(args.timeout), "--cloud",
        "--from-genesis", "--measure-storage", "--pin-engine-source",
    ]
    return args, verify_args, data


def main(argv: list[str] | None = None) -> None:
    args, verify_args, _ = _resume_args(argv)
    ledger_path = ROOT / ".runtime" / "budgeted-retest" / "modern_city-deepseek-flash.sqlite3"
    ledger = BudgetLedger(ledger_path)
    summary = ledger.summary()
    print(
        f"Budget ledger: {ledger.path}\n"
        f"Committed or reserved: ¥{summary['committed_micro_yuan'] / 1_000_000:.6f} / ¥5.000000; "
        f"remaining: ¥{summary['remaining_micro_yuan'] / 1_000_000:.6f}",
        flush=True,
    )

    verify_script = ROOT / "scripts" / "verify-autonomous-world.py"
    spec = importlib.util.spec_from_file_location("verify_autonomous_world_budgeted", verify_script)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the existing isolated verification runner")
    verify = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify)

    inner = httpx.AsyncHTTPTransport(trust_env=True, retries=0)
    guarded = BudgetedDeepSeekTransport(ledger, inner)
    reject = RejectAllTransport(ledger)
    original_gateway = runtime.ModelGateway
    original_invoke = runtime._invoke_worker_model_decision

    class BudgetStop(RuntimeError):
        pass

    def guarded_gateway(*positional, adapters=None, transports=None, **kwargs):
        if adapters is not None:
            raise RuntimeError("Custom adapters bypass the fixed retest guard; refusing to construct the model gateway")
        kwargs["transports"] = {
            ProviderKind.DEEPSEEK: guarded,
            ProviderKind.OPENAI_COMPATIBLE: reject,
            ProviderKind.OLLAMA: reject,
            ProviderKind.ANTHROPIC: reject,
        }
        return original_gateway(*positional, **kwargs)

    async def stop_after_budget_rejection(*positional, **kwargs):
        try:
            result = await original_invoke(*positional, **kwargs)
        except Exception:
            if ledger.was_rejected_in_this_process():
                raise BudgetStop("Retest stopped after a request was rejected by the spend guard") from None
            raise
        if ledger.was_rejected_in_this_process():
            raise BudgetStop("Retest stopped after a request was rejected by the spend guard")
        return result

    runtime.ModelGateway = guarded_gateway
    runtime._invoke_worker_model_decision = stop_after_budget_rejection
    original_argv = sys.argv
    original_cwd = Path.cwd()
    try:
        os.chdir(ROOT)
        sys.argv = [str(verify_script), *verify_args]
        verify.main()
    finally:
        sys.argv = original_argv
        os.chdir(original_cwd)
        runtime.ModelGateway = original_gateway
        runtime._invoke_worker_model_decision = original_invoke
        try:
            asyncio.run(inner.aclose())
        finally:
            final = ledger.summary()
            print(
                f"Budget ledger final: settled={final['settled_calls']}, "
                f"uncertain={final['uncertain_calls']}, pending={final['pending_calls']}, "
                f"rejected={final['rejected_calls']}; "
                f"committed or reserved ¥{final['committed_micro_yuan'] / 1_000_000:.6f} / ¥5.000000",
                flush=True,
            )


if __name__ == "__main__":
    main()
