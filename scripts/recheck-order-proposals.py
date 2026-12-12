"""Exercise original fixed order proposals without running cloud generation or committing a purchase."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID
from contextlib import closing
import json, sqlite3, sys, zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from world_engine.runtime import local_identity
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from world_engine.application.npc_planning import NpcPlanningApplication


async def check(view, seq, plan, review, user):
    a = UUID(review["actor_id"])
    request = SimpleNamespace(
        world_id=UUID(review["world_id"]),
        branch_id=UUID(review["branch_id"]),
        actor_id=a,
        request_id=UUID(review["decision_request_id"]),
        causal_subject_id=UUID(review["scheduled_event_id"]),
        expected_state_version=review["based_on_state_version"],
    )
    state = view.state
    assert (
        view.branch.state_version == request.expected_state_version and state.current_tick == review["at_tick"]
    )
    results = []
    units = plan["steps"][0]["arguments"]["quantity"]
    for q in (units, 2):
        proposal = {k: plan[k] for k in ["goal_ids", "steps", "reason"]}
        proposal = json.loads(json.dumps(proposal))
        proposal["steps"][0]["arguments"]["quantity"] = q

        class Mock:
            async def generate(self, scope, request):
                return SimpleNamespace(
                    normalized_output=dict(kind="plan", **proposal),
                    call_trace=SimpleNamespace(request_id=review["model_call_id"]),
                )

        result = await NpcPlanningApplication(Mock()).propose(
            user, request, state, a, state_version=request.expected_state_version
        )
        results.append(dict(units=q, status=result.status, code=result.error_code))
    print(seq, results, flush=True)
    return dict(head=view.branch.head_seq, seq=seq, tick=state.current_tick, tests=results)


async def main():
    work = ROOT / ".runtime/five-stage-play/runs/five-modern-away/world.db"
    jobs = json.loads(
        (ROOT / "docs/development/five-stage-evidence-20261212/order-preflight.json").read_bytes()
    )
    target = Path(sys.argv[1])
    with (
        closing(sqlite3.connect(work.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(":memory:")) as con,
    ):
        src.backup(con)

        def load(seq):
            data, z = con.execute(
                "select payload_json,p.compressed_bytes from world_events e left join world_event_payloads p on p.event_id=e.event_id where sequence=?",
                (seq,),
            ).fetchone()
            return json.loads(zlib.decompress(z) if z else data)

        user = local_identity(ROOT / ".data")
        db = Database("sqlite:///" + work.as_posix())
        try:
            repo = WorldRepository(db)
            results = []
            for job in jobs:
                seq = job["plan_seq"]
                b, r = load(seq), load(seq + 1)
                assert b["plan"]["plan_id"] == r["plan_id"]
                head = job["start_head"]
                version = con.execute(
                    "select state_version_after from world_events where sequence=?", (head,)
                ).fetchone()[0]
                original = repo.replay(user, UUID(r["world_id"]), UUID(r["branch_id"]), through_seq=head)
                assert original.last_seq == head
                view = SimpleNamespace(state=original.state, branch=SimpleNamespace(state_version=version, head_seq=head))
                results.append(await check(view, seq, b["plan"], r, user))
            assert all(
                x["tests"][0]["code"] == "npc_plan_first_step_unavailable"
                and x["tests"][1]["status"] == "ready"
                for x in results
            )
            target.write_text(json.dumps(results, indent=2) + "\n", encoding="utf8")
        finally:
            db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
