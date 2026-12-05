"""Export evidence from the two synthetic, isolated revisit playthroughs."""

import json
from pathlib import Path
import runpy
import sqlite3
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".runtime/revisit-comparison"
READ_EVENTS = runpy.run_path(str(ROOT / "scripts/replay-v3-evidence.py"))["_read_source_events"]


def read_json(path):
    return json.loads(path.read_text("utf8"))


def receipt_rows(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines()] if path.exists() else []


def export(label):
    case = read_json(WORK / label / "result.json")
    for item in case["observations"]:
        job = item.get("simulation")
        if job:
            item["simulation"] = {key: job.get(key) for key in
                                  ("status", "requested_kind", "progress", "authorization_boundary")}
    uri = (WORK / label / "world.db").resolve().as_uri() + "?mode=ro"
    branch = case["branch_id"].replace("-", "")
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        state = json.loads(conn.execute("SELECT state_json FROM world_branches WHERE branch_id=?", (branch,)).fetchone()[0])
        events = READ_EVENTS(conn, branch)
    names = {key: entity["name"] for key, entity in state["entities"].items()}
    case["author_audit"] = []
    for entry in events:
        if entry["sequence"] <= case["initial_seq"]:
            continue
        event = entry["event"]
        kind = event["type"]
        actor = names.get(event.get("actor_id"))
        if kind in ("core.npc_plan_created.v1", "core.npc_plan_revised.v1"):
            plan = event["plan"]
            detail = {key: plan.get(key) for key in
                      ("plan_id", "reason", "goal_ids", "status", "current_step", "last_failure", "steps")}
        elif kind == "core.open_action_resolved.v1":
            detail = {key: event.get(key) for key in ("outcome", "action_summary")}
        elif kind == "core.travel_journey_changed.v1":
            trip = event["journey"]
            detail = {"operation": event["operation"], "status": trip["status"],
                      "from": names.get(trip["from_place_id"]), "to": names.get(trip["to_place_id"])}
        elif kind == "core.relation_dimension_changed.v1":
            detail = {key: event[key] for key in event if key in
                      ("from_id", "to_id", "dimension", "delta", "old_value", "new_value", "reason", "relation_id")}
        elif kind == "core.organization_strategy_review_resolved.v1":
            receipt = event.get("review") or event.get("record") or {}
            actor = names.get(receipt.get("organization_id"))
            detail = {key: receipt.get(key) for key in ("selected_goal_id", "reason", "decision")}
        else:
            continue
        case["author_audit"].append({"seq": entry["sequence"], "tick": entry["tick"],
                                     "type": kind, "actor": actor, "detail": detail})
    traces = ROOT / ".runtime/v3-cloud-evaluation" / ("old-save-" + label)
    case["author_model_decisions"] = []
    for row in receipt_rows(traces / "calls.jsonl"):
        ctx = row.get("context") or {}
        ctx = ctx.get("scene_context", ctx)
        actor = ctx.get("actor") or {}
        output = row.get("output") or {}
        if not actor.get("name") or not (output.get("kind") or output.get("decision")):
            continue
        prior = ctx.get("continuation_context")
        case["author_model_decisions"].append({
            "actor": actor["name"], "role": row["role"], "request_id": row.get("request_id"),
            "decision": output.get("kind") or output.get("decision"), "reason": output.get("reason"),
            "continuation_context_received": prior is not None,
            "considered_goals": [{key: goal.get(key) for key in
                                  ("goal_id", "title", "prior_plan_attempts", "verified_substantive_conditions_satisfied",
                                   "substantive_condition_count")} for goal in (prior or {}).get("goals", [])],
        })
    wire = receipt_rows(traces / "wire.jsonl")
    case["provider"] = {"receipts": len(wire), "models": sorted({r["model"] for r in wire if r.get("model")}),
                        **{key: sum((r.get("usage") or {}).get(key, 0) for r in wire)
                           for key in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens")}}
    return case


if __name__ == "__main__":
    branches = {label: export(label) for label in
                ("intervene", "away", "intervene-2", "away-2", "intervene-3", "away-3")}
    if len({(r["initial_hash"], r["initial_seq"], r["initial_tick"]) for r in branches.values()}) != 1:
        raise ValueError("Branches do not start from the same checkpoint")
    for case in branches.values():
        if not any(row.get("replay_matches") and row["state_hash"] == case["end_hash"]
                   for row in case["observations"]):
            raise ValueError("Verify both final snapshots before export")
    with closing(sqlite3.connect((WORK / "budget.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        costs = db.execute("SELECT status, count(*), sum(settled_micro_yuan), sum(reserved_micro_yuan) "
                           "FROM budget_calls GROUP BY status").fetchall()
    result = {"branches": branches, "budget_cap_yuan": 20, "budget": [
        {"status": status, "calls": n, "settled_yuan": settled / 1e6,
         "held_yuan": reserved / 1e6 if status in ("reserved", "uncertain") else 0}
        for status, n, settled, reserved in costs]}
    destination = ROOT / "docs/development/evidence/world-revisit-comparison.json"
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8")
