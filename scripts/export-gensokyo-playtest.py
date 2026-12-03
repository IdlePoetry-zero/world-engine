"""Export a completed, synthetic Gensokyo route as a readable journal and replay.

Run from the repository root after the play runner has saved its final replay hash.
Only usage receipts and timing fields are published from the provider logs.
"""

import argparse
from collections import Counter
import gzip
import json
from math import ceil
from pathlib import Path
import runpy
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / ".runtime/gensokyo-journeys"
DEST = ROOT / "docs/development/evidence/gensokyo-pack-playtest"


def read_lines(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines() if line]


def compressed(path, obj):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    path.write_bytes(gzip.compress(data, mtime=0))


def summarize_calls(evidence):
    timings = [
        {
            "case": c["case"],
            "role": c["role"],
            "elapsed_seconds": c["seconds"],
            "error": c.get("error"),
        }
        for c in read_lines(evidence / "calls.jsonl")
    ]
    receipts = [
        {key: r.get(key) for key in ("status", "model", "usage", "finish_reason")}
        for r in read_lines(evidence / "wire.jsonl")
    ]
    tokens = Counter()
    for receipt in receipts:
        usage = receipt["usage"] or {}
        for field in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens"):
            tokens[field] += usage.get(field, 0)
    elapsed = sorted(
        c["elapsed_seconds"] for c in timings if c["case"] != "player-choice"
    )
    charges = (
        2 * (tokens["prompt_tokens"] - tokens["prompt_cache_hit_tokens"])
        + 0.04 * tokens["prompt_cache_hit_tokens"]
        + 8 * tokens["completion_tokens"]
    ) / 1e6
    return {
        "request_timings": timings,
        "provider_receipts": receipts,
        "measurements": {
            "calls": len(timings),
            "receipts": len(receipts),
            "tokens": dict(tokens),
            "received_usage_cny_estimate": round(charges, 6),
            "game_model_p95_seconds": elapsed[ceil(0.95 * len(elapsed)) - 1]
            if elapsed
            else None,
            "call_errors": sum(bool(c["error"]) for c in timings),
        },
    }


def export(route):
    folder = RUNS / route
    case = json.loads((folder / "play.json").read_text("utf8"))
    label = "gensokyo-pack-route-" + route.lower()
    case.update(summarize_calls(ROOT / ".runtime/v3-cloud-evaluation" / label))
    verifier = runpy.run_path(str(ROOT / "scripts/replay-v3-evidence.py"))
    with sqlite3.connect(
        (folder / "world.db").resolve().as_uri() + "?mode=ro", uri=True
    ) as db:
        db.row_factory = sqlite3.Row
        branch = db.execute(
            "SELECT * FROM world_branches WHERE branch_id=?",
            (case["branch_id"].replace("-", ""),),
        ).fetchone()
        if (
            branch is None
            or not case["replay_matches"]
            or case["state_hash"] != branch["state_hash"]
            or case["end_seq"] != branch["head_seq"]
        ):
            raise ValueError(
                "Stop the route runner and finish its replay check before exporting"
            )
        events = verifier["_read_source_events"](db, branch["branch_id"])
        initial = json.loads(branch["initial_state_json"])
    windows = []
    ids = []
    for row in events:
        ids.append({"event_id": row["event"]["event_id"]})
        if row["commit_boundary"]:
            windows.append({"events": ids})
            ids = []
    if ids:
        windows.append({"events": ids})
    replay = {
        "schema": "living-world-v3.gold-evidence.v1",
        "source_label": label,
        "scenario": {"theme": "gensokyo", "routing": "flash"},
        "state_anchor": {
            "world_id": case["world_id"],
            "branch_id": case["branch_id"],
            "initial_state": initial,
            "initial_state_hash": branch["initial_state_hash"],
            "final_state_hash": branch["state_hash"],
            "head_sequence": branch["head_seq"],
            "result_head_sequence": case["end_seq"],
            "result_state_hash": case["state_hash"],
            "final_tick": case["end_tick"],
        },
        "receipts": {"events": events, "event_windows": windows},
    }
    verification = verifier["_verify"](replay)
    if not verification["replay"]["ok"] or verification["source_integrity_issues"]:
        raise ValueError(
            f"Replay verification failed: {verification['source_integrity_issues']}"
        )
    case["initial_tick"] = initial["current_tick"]
    case["ledger_event_counts"] = dict(Counter(row["event"]["type"] for row in events))
    DEST.mkdir(parents=True, exist_ok=True)
    compressed(DEST / f"replay-{route.lower()}.json.gz", replay)
    compressed(DEST / f"route-{route.lower()}.json.gz", case)
    lines = [
        f"# 路线 {route} 实际游玩逐回合记录",
        "",
        "含剧透。每回合保留玩家原话、实际答复和账本序号。世界日从建档时刻算起。",
        "",
    ]
    for t in case["turns"]:
        lines.extend(
            [
                f"## 第 {t['turn']} 回合 · {t['place']}",
                "",
                f"世界日 {t['day']:.3f} · {t['mode']} · 账本 {t['seq'][0]} → {t['seq'][1]}",
                "",
                t["text"],
                "",
                t["response"],
                "",
            ]
        )
    (DEST / f"turns-{route.lower()}.md").write_text("\n".join(lines), "utf8")
    print(route, case["end_seq"], case["end_tick"], case["measurements"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("routes", nargs="+", choices=list("ABC"))
    for route in parser.parse_args().routes:
        export(route)
