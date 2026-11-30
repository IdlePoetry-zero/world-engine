"""Audit personal supplies at each deprivation receipt using the actual branch ledger."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import zlib


def inspect(directory: Path) -> dict:
    evidence = json.loads((directory / "evidence.json").read_text(encoding="utf-8-sig"))
    branch_id = evidence["branch_id"].replace("-", "")
    database = (directory / "world-engine.db").resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(database, uri=True) as db:
        db.execute("begin")
        head, digest, raw = db.execute(
            "select head_seq,state_hash,state_json from world_branches where branch_id=?", (branch_id,)
        ).fetchone()
        if evidence.get("last_seq") != head or evidence.get("final_hash") != digest:
            raise ValueError("Evidence and ledger must describe the same captured head.")
        state = json.loads(raw)
        roles = state["metadata"].get("resource_roles", {})
        resources = [roles.get("food_resource_id"), roles.get("water_resource_id")]
        actors = {k: e["name"] for k, e in state["entities"].items() if e["kind"] in ("person", "character")}
        balances = defaultdict(Decimal)
        account_owner = {}
        for key, account in state["resources"].items():
            owner, resource = account["owner_id"], account["resource_id"]
            if owner in actors and resource in resources and account["account_type"] == "holder":
                account_owner[key.replace("-", "")] = (owner, resource)
                balances[owner, resource] += Decimal(account["balance"])
        postings = iter(db.execute(
            """select e.sequence,l.account_id,l.delta from world_events e
               join ledger_postings l on l.event_id=e.event_id
               where e.branch_id=? and l.resource_id in (?,?) order by e.sequence desc""",
            (branch_id, *resources),
        ))
        posting = next(postings, None)
        availability = Counter()
        affected = set()
        first = {}
        timeline = []
        for seq, tick, document, blob in db.execute(
            """select e.sequence,e.tick,e.payload_json,p.compressed_bytes from world_events e
               left join world_event_payloads p on p.event_id=e.event_id
               where e.branch_id=? and e.event_type='core.background_deprivation_resolved.v1'
               order by e.sequence desc""", (branch_id,)
        ):
            # Undo every later posting, including any posting in this event,
            # to recover the holder balances immediately before the receipt.
            while posting and posting[0] >= seq:
                _, account_id, delta = posting
                if account_id in account_owner:
                    balances[account_owner[account_id]] -= Decimal(delta)
                posting = next(postings, None)
            payload = json.loads(zlib.decompress(blob) if blob else document)
            for row in payload["subjects"]:
                if row["expected_damage"] <= 0:
                    continue
                actor = row["entity_id"]
                food, water = [balances[actor, resource] for resource in resources]
                availability[f"food={food > 0},water={water > 0}"] += 1
                affected.add(actor)
                first[actor] = dict(name=actors.get(actor), actor_id=actor, sequence=seq, tick=tick,
                                    food_balance=str(food), water_balance=str(water))
                timeline.append(first[actor])
    return dict(branch_id=evidence["branch_id"], head=head, state_hash=digest,
                damaging_receipts=sorted(timeline, key=lambda row: row["sequence"]),
                actor_count=len(affected), damaging_receipts_by_personal_balances=dict(availability),
                first_damaging_receipt_per_actor=sorted(first.values(), key=lambda row: row["sequence"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(inspect(parser.parse_args().directory), ensure_ascii=False, indent=2))
