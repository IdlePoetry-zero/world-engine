"""Recheck archived first steps at their exact pre-decision heads, without paying, hiring or changing a save."""

import argparse
import asyncio
import json
import sqlite3
import tempfile
import zlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from round31_spend import tag
from world_engine.application.npc_planning import NpcPlanningApplication
from world_engine.runtime import local_identity
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".runtime/round31/cloud/runs"


async def audit(line, seq, capability):
    folder = HOME / ("month-modern-" + line)
    with tempfile.TemporaryDirectory(dir=HOME.parent) as tmp:
        work = Path(tmp) / "copy.db"
        with (
            closing(sqlite3.connect((folder / "world.db").resolve().as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(work)) as con,
        ):
            src.backup(con)
            data, compressed, version = con.execute(
                """select e.payload_json,p.compressed_bytes,e.state_version_after
                from world_events e left join world_event_payloads p on p.event_id=e.event_id
                where e.sequence=? and e.event_type like '%.npc_plan_review_resolved.%'""",
                (seq,),
            ).fetchone()
            r = json.loads(zlib.decompress(compressed) if compressed else data)
            head, previous_version = con.execute(
                """select sequence,state_version_after from world_events
                where state_version_after<? order by sequence desc limit 1""",
                (version,),
            ).fetchone()
        assert previous_version == r["based_on_state_version"]
        db = Database("sqlite:///" + work.as_posix())
        try:
            repo = WorldRepository(db)
            user = local_identity(ROOT / ".data")
            person = UUID(r["actor_id"])
            req = SimpleNamespace(
                world_id=UUID(r["world_id"]),
                branch_id=UUID(r["branch_id"]),
                actor_id=person,
                request_id=UUID(r["decision_request_id"]),
                causal_subject_id=UUID(r["scheduled_event_id"]),
                expected_state_version=previous_version,
            )
            old = repo.replay(user, req.world_id, req.branch_id, through_seq=head)
            assert old.state.current_tick == r["at_tick"] and old.last_seq == head
            results = []
            for raw in (folder / "review-local.jsonl").read_bytes().splitlines():
                if not raw.endswith(b"}"):
                    continue
                item = json.loads(raw)
                if item.get("parent") != tag(req.request_id) or item.get("actor") != str(person):
                    continue
                output = item.get("decision", {})
                if not any(x["capability_id"] == capability for x in output.get("steps", [])):
                    continue

                class Model:
                    async def generate(self, scope, request):
                        return SimpleNamespace(normalized_output=output)

                res = await NpcPlanningApplication(Model()).propose(
                    user, req, old.state, person, state_version=previous_version
                )
                check = res.first_step_preflight
                results.append(
                    dict(
                        logical=item["request"],
                        status=res.status,
                        reason=res.error_code,
                        first_step=check.status if check else None,
                        first_code=check.resolution.outcome.code if check else None,
                        proposals=[str(x.type) for x in check.proposed_events] if check else [],
                    )
                )
            assert results
            return dict(
                line=line,
                seq=seq,
                previous_head=head,
                state_hash=old.state_hash,
                tick=r["at_tick"],
                outcomes=results,
            )
        finally:
            db.dispose()


async def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--stay", type=int, nargs="+", required=True)
    args.add_argument("--away", type=int, nargs="+", required=True)
    args.add_argument("--action", choices=("take_job", "speak"), default="take_job")
    args.add_argument("--out", type=Path, required=True)
    a = args.parse_args()
    saved = [
        await audit(line, seq, f"world.action.{a.action}.v1")
        for line in ("stay", "away") for seq in getattr(a, line)
    ]
    a.out.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf8")
    print([(r["line"], r["previous_head"], [j["status"] for j in r["outcomes"]]) for r in saved])


if __name__ == "__main__":
    asyncio.run(main())
