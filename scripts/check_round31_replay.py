"""Offline, resumable proof of a long synthetic trial, from genesis through every event.

While workers run, check complete prefixes against *persisted* snapshot hashes.
Successive segments touch at exactly one verified snapshot. The local journal
does not hold prompts, save contents or credentials. Unfinished work cannot
be used as evidence of a completed trial.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".runtime/round31/cloud"
sys.path.insert(0, str(ROOT / "backend"))

from world_engine.runtime import local_identity
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def seal(db, branch, seq):
    hasher = sha256()
    # Include authorization, causal, commitment and command fields. Compressed
    # bodies live outside the event row and have to be covered as well.
    for sql in (
        "select initial_state_json from world_branches where branch_id=? and ?>=0",
        """select e.*,hex(p.compressed_bytes) from world_events e
        left join world_event_payloads p on p.event_id=e.event_id
        where e.branch_id=? and e.sequence<=? order by e.sequence""",
        """select c.* from world_commands c where c.command_id in
        (select distinct command_id from world_events where branch_id=? and sequence<=?) order by c.command_id""",
    ):
        for row in db.execute(sql, (branch.hex, seq)):
            hasher.update(json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode("utf8"))
            hasher.update(b"\n")
    return hasher.hexdigest()


def prove(folder, *, complete=False, minimum=600):
    source = json.loads((folder / "report.json").read_bytes())
    meta = source["source"]
    b, w = UUID(meta["branch"]), UUID(meta["world"])
    journal = folder / "proof.json"
    history = json.loads(journal.read_bytes()) if journal.exists() else []
    parent = history[-1]["through"] if history else 0
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        copy = Path(temp) / "sealed.db"
        with closing(
            sqlite3.connect((folder / "world.db").resolve().as_uri() + "?mode=ro", uri=True)
        ) as active:
            if not complete:
                row = active.execute(
                    "select max(last_seq) from world_snapshots where branch_id=?", (b.hex,)
                ).fetchone()
                if (row[0] or 0) - parent < minimum:
                    return None
            with closing(sqlite3.connect(copy)) as dbc:
                active.backup(dbc)
        with closing(sqlite3.connect(copy)) as dbc:
            head, head_hash = dbc.execute(
                "select head_seq,state_hash from world_branches where branch_id=?", (b.hex,)
            ).fetchone()
            if history:
                assert history[0]["from"] == 0 and all(
                    x["through"] == y["from"] and x["hash"] == y["from_hash"]
                    for x, y in zip(history, history[1:])
                )
                assert history[0]["from_hash"] == meta["state_hash"]
                assert seal(dbc, b, parent) == history[-1]["prefix"]
            finish = source.get("finish_head", head)
            assert parent <= finish <= head
            if complete:
                assert "finish_hash" in source and source["finished"]
                stop, expected = finish, source["finish_hash"]
            else:
                boundary = dbc.execute(
                    "select last_seq,state_hash from world_snapshots where branch_id=? and last_seq<=? order by last_seq desc limit 1",
                    (b.hex, finish),
                ).fetchone()
                if not boundary or boundary[0] - parent < minimum:
                    return None
                stop, expected = boundary
            prefix = seal(dbc, b, stop)
            # For a tail after the stop, use the last already-proven snapshot.
            # A pre-interview boundary might not itself be a snapshot.
            if complete and parent == stop and history:
                parent = history[-1]["from"]
                history = history[:-1]
        db = Database("sqlite:///" + copy.as_posix())
        repo = WorldRepository(db)
        user = local_identity(ROOT / ".data")
        start_hash = history[-1]["hash"] if history else meta["state_hash"]

        def play(seq):
            if parent:
                return repo.replay_from_checkpoint(
                    user, w, b, checkpoint_seq=parent, through_seq=seq, checkpoint_hash=start_hash
                )
            return repo.replay(user, w, b, through_seq=seq, from_genesis=True)

        try:
            t = time.perf_counter()
            pre = play(stop)
            assert pre.state_hash == expected and pre.last_seq == stop
            receipt = {
                "from": parent,
                "through": stop,
                "hash": expected,
                "from_hash": start_hash,
                "prefix": prefix,
                "replay_s": round(time.perf_counter() - t, 3),
            }
            history.append(receipt)
            # The final interview boundary may not be a stored checkpoint.
            # Keep the last reusable checkpoint and include the tail only in
            # the returned proof so a second audit can replay it independently.
            if not complete:
                tmp = journal.with_suffix(".partial")
                tmp.write_text(json.dumps(history, indent=2) + "\n", encoding="utf8")
                tmp.replace(journal)
            print(folder.name, receipt["from"], receipt["through"], receipt["replay_s"], flush=True)
            if complete:
                after = play(head) if head != stop else pre
                assert after.state_hash == head_hash and after.last_seq == head
                return pre, history, {stop: expected, head: head_hash}
            return stop
        finally:
            db.dispose()


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "trials",
        nargs="+",
        choices=[
            "month-" + theme + "-" + line for theme in ("modern", "gensokyo") for line in ("stay", "away")
        ],
    )
    p.add_argument(
        "--interval", type=int, default=0, help="Seconds between offline checks until each scene is saved"
    )
    p.add_argument("--minimum", type=int, default=600)
    args = p.parse_args()
    if args.minimum < 1 or args.interval < 0:
        p.error("Invalid interval or minimum")
    while True:
        active = False
        for trial in args.trials:
            folder = HOME / "runs" / trial
            report = json.loads((folder / "report.json").read_bytes())
            active |= "finish_head" not in report
            if not report.get("finished"):
                prove(folder, minimum=args.minimum)
        if not active or not args.interval:
            return
        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    main()
