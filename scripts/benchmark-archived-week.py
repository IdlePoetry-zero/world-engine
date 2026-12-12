"""Local forensic run: replay recorded decisions through the real worker, without network."""

from pathlib import Path
import json, os, time, sqlite3, asyncio, collections
from uuid import UUID
from types import SimpleNamespace as NS
from world_engine import runtime as rt
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.simulation import WorldAdvancePlan
from world_engine.application.operations import ModelOperations
from fastapi.testclient import TestClient

assert not os.environ.get("WORLD_ENGINE_DATABASE_URL")
from argparse import ArgumentParser

parser = ArgumentParser(description=__doc__)
parser.add_argument("recording", type=Path, help="Synthetic fixture directory with sources and wire logs")
parser.add_argument("out", type=Path, help="Empty local benchmark directory")
parser.add_argument("--theme", choices=("modern", "gensokyo"), required=True)
parser.add_argument("--label", required=True)
parser.add_argument("--scale", type=float, default=0.25)
parser.add_argument("--serial", action="store_true")
parser.add_argument("--capture", action="store_true", help="Map the legacy sequential fixture to real planning slots on the baseline")
parser.add_argument("--binding", type=Path, help="Reuse the same baseline response at each actor and tick regardless of concurrent ordering")
args = parser.parse_args()
if not args.label.isalnum() or args.scale < 0:
    parser.error("Choose an alphanumeric label and nonnegative latency scale")
run, theme, flag, scale = "compare", args.theme, ("off" if args.serial else "on"), args.scale
d, prior = args.out.resolve(), args.recording.resolve()
user = rt.local_identity(Path(".data").resolve())
rt.local_identity = lambda _: user
src = prior / "sources" / theme
m = json.loads((src / "base.json").read_bytes())
k = run + "-" + theme
dest = d / "week" / k
dest.mkdir(exist_ok=True, parents=True)
wid, bid = UUID(m["world"]), UUID(m["branch"])


def clone(f, p):
    assert not p.exists()
    with sqlite3.connect(f.resolve().as_uri() + "?mode=ro", uri=True) as a, sqlite3.connect(p) as b:
        a.backup(b)


def connect(p):
    db = Database("sqlite:///" + p.resolve().as_posix())
    return db, WorldRepository(db)


base = dest / "base.db"
if not base.exists():
    clone(src / "world.db", base)
    db, repo = connect(base)
    v = repo.read_world(user, wid, bid)
    assert v.state_hash == m["state_hash"]
    plan = WorldAdvancePlan(started_tick=m["tick"], target_tick=m["tick"] + 7 * m["day"])
    j = SimulationJobs(repo).enqueue_world_advance(
        user, wid, bid, plan, idempotency_key="offline-perf-" + k, speed="fast", depth="standard"
    )
    (dest / "job").write_text(str(j.job_id))
    db.dispose()
jobid = UUID((dest / "job").read_text())
folder = dest / (flag + "-" + args.label)
folder.mkdir()
target = folder / "world-engine.db"
clone(base, target)
calls = [
    json.loads(s)
    for s in (prior / "wire" / ("deepseek-week-" + theme + "-stay") / "calls.jsonl").read_bytes().splitlines()
    if b'/daily_life"' in s
]


def match_key(role, c):
    if isinstance(c, dict) and "scene_context" in c:
        t = c["scene_context"]
        return ("beat", t["actor"]["id"], str(t["world_background"]["current_tick"]))
    return (role,)


def slot(request, c):
    if request.role_task.value == "npc_decision" and isinstance(c, dict) and "actor" in c and "known_view" in c:
        return str(c["actor"]["id"]) + "/" + str(c["known_view"]["tick"])
    return None


fixture = json.loads(args.binding.read_bytes()) if args.binding else {}
captured = collections.defaultdict(list)
groups = collections.defaultdict(list)
for r in calls:
    groups[match_key(r["role"], r["context"])].append(r)
used = collections.Counter()
seen = []
missing = []
peak = running = 0
waits = []


async def recorded(self, scope, request):
    global peak, running
    try:
        c = json.loads(request.messages[-1].content)
    except Exception:
        c = {}
    key = match_key(request.role_task.value, c)
    if key not in groups:
        missing.append(key)
        raise ValueError("unmatched offline request")
    group = groups[key]
    ix = used[key]
    used[key] += 1
    logical = slot(request, c)
    if args.binding and logical:
        if logical not in fixture:
            missing.append(key)
            raise ValueError("A planning slot is absent from the baseline")
        indices = fixture[logical]
        order = used[("bound",logical)]
        used[("bound",logical)] += 1
        row = calls[indices[order % len(indices)]]
    else:
        if key[0] != "beat" and ix >= len(group):
            missing.append(key)
            raise ValueError("out of recorded responses")
        row = group[ix % len(group)]
    if logical and args.capture:
        captured[logical].append(calls.index(row))
    seen.append((key[0], row["request_id"], row["seconds"]))
    running += 1
    peak = max(peak, running)
    start_wait = time.perf_counter()
    try:
        await asyncio.sleep(scale * row["seconds"])
    finally:
        waits.append((start_wait, time.perf_counter()))
        running -= 1
    if "output" not in row:
        raise ValueError("archived model failure")
    return NS(
        normalized_output=row["output"],
        call_trace=NS(request_id=row["request_id"]),
        provider_request_id=row["request_id"],
    )


ModelOperations.generate = recorded
rt.migrate = lambda _: None  # source DB created with metadata.create_all, no alembic stamp
os.environ["WORLD_ENGINE_LIVING_NPC_PREFETCH"] = flag
import logging

logging.getLogger("world_engine.runtime").addHandler(logging.StreamHandler())
logging.getLogger("world_engine.runtime").setLevel(logging.INFO)
app = rt.build_application(data_directory=folder, port=18289)
db, repo = connect(target)
stages = set()
first = None
start = time.perf_counter()
with TestClient(app):
    while True:
        job = repo.read_job(user, jobid)
        progress = job.payload.get("simulation_progress") or {}
        if first is None and job.status != "queued":
            first = time.perf_counter() - start
        stages.add(str(progress.get("stage")))
        if job.status not in ("queued", "running") or time.perf_counter() - start > 900:
            break
        time.sleep(0.075)
    took = time.perf_counter() - start
v = repo.read_world(user, wid, bid)
union = last = 0.0
for left, right in sorted(waits):
    union += max(0.0, right - max(left, last))
    last = max(last, right)
replay_start = time.perf_counter()
receipt = dict(
    prefetch=job.payload.get("living_npc_prefetch_calls_used"),
    status=job.status,
    reason=(job.result or {}).get("reason_code"),
    scale=scale,
    seconds=round(took, 2),
    stages=sorted(stages),
    peak=peak,
    unmatched=len(missing),
    source_calls=len(calls),
    calls=len(seen),
    unique_calls=len(set(r[1] for r in seen)),
    max_eligible=sum(r["seconds"] for r in calls if r["schema_title"] == "OpenActionAdjudicationEnvelope"),
    original=sum(r["seconds"] for r in calls),
    tick=v.state.current_tick,
    version=v.branch.state_version,
    hash=v.state_hash,
    replay=repo.replay(user, wid, bid, from_genesis=True).state_hash,
)
receipt.update(
    replay_seconds=round(time.perf_counter() - replay_start, 3),
    queue_upper_seconds=first,
    model_wait_union_seconds=round(union, 3),
    window_timings=job.payload.get("window_timings"),
)
print(receipt)
assert not missing and receipt["hash"] == receipt["replay"] and receipt["status"] == "succeeded"
assert receipt["tick"] == m["tick"] + 7 * m["day"]
if args.capture:
    (folder / "bindings.json").write_text(json.dumps(captured))
(folder / "result.json").write_text(json.dumps(receipt, default=str))
db.dispose()
