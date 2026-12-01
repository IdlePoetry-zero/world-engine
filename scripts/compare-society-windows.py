"""Compare committed activity up to the same elapsed tick in two quiet runs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import zlib


def metadata(folder):
    return json.loads((folder / "evidence.json").read_bytes())


def measure(folder, duration):
    evidence = metadata(folder)
    branch = evidence["branch_id"].replace("-", "")
    end = int(evidence["start"]) + duration
    uri = (folder / "world-engine.db").resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        db.execute("BEGIN")
        head, digest = db.execute(
            "SELECT head_seq,state_hash FROM world_branches WHERE branch_id=?", (branch,)
        ).fetchone()
        if (head, digest) != (evidence["last_seq"], evidence["final_hash"]):
            raise ValueError("Evidence does not match the captured database.")
        rows = db.execute("""
            SELECT e.sequence,e.tick,e.event_type,e.payload_json,p.compressed_bytes
            FROM world_events e LEFT JOIN world_event_payloads p ON p.event_id=e.event_id
            WHERE e.branch_id=? AND e.tick<=? ORDER BY e.sequence
        """, (branch, end))
        plan_actors, hurt, first_steps, reviews = set(), set(), Counter(), Counter()
        counts = Counter()
        sequence = last_tick = 0
        for sequence, last_tick, kind, raw, compressed in rows:
            short = kind.split(".")[1]
            if short not in {
                "npc_plan_created", "organization_strategy_review_resolved",
                "background_deprivation_resolved", "knowledge_acquired", "market_trade_executed",
            }:
                continue
            data = json.loads(zlib.decompress(compressed) if compressed else raw)
            if short == "background_deprivation_resolved":
                for actor in data["subjects"]:
                    if actor["expected_damage"] > 0:
                        hurt.add(actor["entity_id"])
                        counts["damaging_subject_receipts"] += 1
            elif short == "npc_plan_created":
                plan = data["plan"]
                plan_actors.add(plan["actor_id"])
                first_steps[plan["steps"][0]["capability_id"]] += 1
            elif short == "knowledge_acquired":
                if " privately said to " in data["record"].get("claim", ""):
                    counts["private_message_receipts"] += 1
            elif short == "organization_strategy_review_resolved":
                reviews[data["review"]["reason"]] += 1
            else:
                counts["executed_market_trades"] += 1
    return dict(branch=evidence["branch_id"], cutoff_tick=end, last_event_tick=last_tick,
                last_event_sequence=sequence, people_with_plans=len(plan_actors),
                people_with_deprivation_injury=len(hurt), first_steps=dict(first_steps),
                strategy_review_reasons=dict(reviews), measured=dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("older", type=Path)
    parser.add_argument("newer", type=Path)
    args = parser.parse_args()
    folders = [args.older, args.newer]
    duration = min(int(e["last_tick"]) - int(e["start"]) for e in map(metadata, folders))
    print(json.dumps([measure(folder, duration) for folder in folders], ensure_ascii=False, indent=2))
