"""Summarize a real verification run without exposing prompts or credentials."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path
import sqlite3
from statistics import median


def timings(seconds):
    if not seconds:
        return {"n": 0}
    times = sorted(seconds)
    return {
        "n": len(times),
        "median_seconds": round(median(times), 3),
        "p95_seconds": round(times[ceil(0.95 * len(times)) - 1], 3),
        "sum_seconds": round(sum(times), 3),
    }


def report(directory):
    evidence = json.loads((directory / "evidence.json").read_text(encoding="utf-8"))
    def readonly(name):
        return sqlite3.connect((directory / name).resolve().as_uri() + "?mode=ro", uri=True)

    by_route = defaultdict(list)
    seconds = []
    errors = Counter()
    usage = Counter()
    jobs = defaultdict(list)
    with readonly("operations.db") as db:
        for (raw,) in db.execute("SELECT document FROM calls"):
            call = json.loads(raw)
            if (call["world_id"], call["branch_id"]) != (evidence["world_id"], evidence["branch_id"]):
                continue
            if call.get("usage"):
                usage.update({k: call["usage"].get(k) or 0 for k in (
                    "input_tokens", "output_tokens", "reasoning_tokens", "cached_input_tokens",
                )})
            if call.get("error_code"):
                errors[call["error_code"]] += 1
            if not call.get("ended_at"):
                continue
            elapsed = (datetime.fromisoformat(call["ended_at"]) - datetime.fromisoformat(call["started_at"])).total_seconds()
            seconds.append(elapsed)
            by_route["/".join((call["role_task"], call["speed_profile"], call["depth_profile"]))].append(elapsed)

    with readonly("world-engine.db") as db:
        day_seconds, = db.execute(
            "SELECT json_extract(initial_state_json, '$.calendar.day_seconds') FROM world_branches WHERE branch_id=?",
            (evidence["branch_id"].replace("-", ""),),
        ).fetchone()
        rows = db.execute(
            "SELECT json_extract(c.payload_json, '$.job_id'), e.committed_at, e.tick "
            "FROM world_events e JOIN world_commands c USING(command_id) "
            "WHERE e.world_id=? AND e.branch_id=? AND e.commit_boundary=1 "
            "AND c.command_type='simulation.window' ORDER BY e.sequence",
            (evidence["world_id"].replace("-", ""), evidence["branch_id"].replace("-", "")),
        )
        for job_id, timestamp, tick in rows:
            jobs[job_id].append((datetime.fromisoformat(timestamp), tick))
    gaps = [(b[0] - a[0]).total_seconds() for rows in jobs.values() for a, b in zip(rows, rows[1:])]
    segments = {row['job_id']: row for row in evidence.get('jobs', [])}
    active = evidence.get('active_job')
    if active:
        segments[active['job_id']] = active
    elapsed_by_segment = []
    known_pauses = Counter()
    for boundary in evidence.get('source_recovery_history', []):
        if all(boundary.get(field) for field in ('job_id', 'prepared_at', 'paused_at')):
            known_pauses[boundary['job_id']] += (
                datetime.fromisoformat(boundary['prepared_at']) - datetime.fromisoformat(boundary['paused_at'])
            ).total_seconds()
    for row in segments.values():
        elapsed = (datetime.fromisoformat(row['updated_at']) - datetime.fromisoformat(row['created_at'])).total_seconds()
        elapsed_by_segment.append({
            'world_days_advanced': (int(row['committed_through_tick']) - int(row['started_tick'])) / day_seconds,
            'wall_seconds_including_pauses': round(elapsed, 3), 'status': row['status'],
            'documented_developer_pause_seconds': round(known_pauses[row['job_id']], 3),
        })
    return {
        "opening": evidence["opening"], "pack": evidence.get("pack"),
        "world_id": evidence["world_id"], "head_sequence": evidence.get("last_seq"),
        "world_days": (int(evidence["last_tick"]) - int(evidence["start"])) / day_seconds,
        "cloud": evidence.get("cloud"), "requests": timings(seconds),
        "routes": {k: timings(v) for k, v in sorted(by_route.items())},
        "reported_usage": dict(usage), "error_codes": dict(errors),
        "simulation_window_commit_gaps": timings(gaps),
        "largest_gap_seconds": round(max(gaps, default=0), 3),
        "player_wait_segments": elapsed_by_segment,
        "segments_with_window_commits": len(jobs),
        "notes": "Commit gaps include model waits, host restarts and pauses inside a segment. "
                 "Request totals overlap commit gaps. Token totals use provider-reported usage only.",
        "instrumented_phases": evidence.get("storage_timings"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.directory), indent=2, ensure_ascii=False))
