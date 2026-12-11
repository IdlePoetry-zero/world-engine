"""Measure the real simulation worker with deterministic delayed model responses.

The fixture runs a seven-day world advance through the application lifespan
worker. Provider latency is simulated locally; all elapsed values are measured
with perf_counter and no external model endpoint is contacted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from fastapi.testclient import TestClient

from world_engine.application.operations import ModelOperations
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.application import living_world_host
from world_engine.domain.models import JobStatus, NewWorld, WorldEntity, WorldState
from world_engine.domain.open_actions import build_living_npc_beat_schedule
from world_engine.runtime import build_application, local_identity
from world_engine.simulation.contracts import WorldAdvancePlan
from world_engine.simulation.prefetch import NpcBeatPrefetchPolicy


WORLD_ID = uuid5(NAMESPACE_URL, "world-engine-prefetch-benchmark-world")
BRANCH_ID = uuid5(NAMESPACE_URL, "world-engine-prefetch-benchmark-branch")
PLAYER_ID = uuid5(NAMESPACE_URL, "world-engine-prefetch-benchmark-player")
DAY_SECONDS = 86_400
DAYS = 7
DATABASE_OVERRIDE_NAMES = (
    "WORLD_ENGINE_DATABASE_URL",
    "WORLD_ENGINE_DATA_DIRECTORY",
    "WORLD_ENGINE_DATA_DIR",
)


def _fixed_id(name: str):
    return uuid5(NAMESPACE_URL, f"world-engine-prefetch-benchmark:{name}")


def _benchmark_state(beat_count: int) -> WorldState:
    entities = {
        PLAYER_ID: WorldEntity(id=PLAYER_ID, kind="character", name="Benchmark player"),
    }
    pairs = []
    for index in range(beat_count):
        place_id = _fixed_id(f"place:{index}")
        actor_id = _fixed_id(f"npc:{index}")
        entities[place_id] = WorldEntity(
            id=place_id, kind="place", name=f"Place {index}",
            components={"place": {"place_type": "site", "routes": []}},
        )
        entities[actor_id] = WorldEntity(
            id=actor_id, kind="character", name=f"NPC {index}", location_id=place_id,
        )
        pairs.append((actor_id, index))
    base = WorldState(
        current_tick=0,
        calendar={"day_seconds": DAY_SECONDS},
        player_id=PLAYER_ID,
        entities=entities,
    )
    interval = (DAY_SECONDS * DAYS) // (beat_count + 1)
    schedules = [
        build_living_npc_beat_schedule(
            base, actor_id,
            first_tick=interval * (index + 1),
            check_every_days=DAYS + 1,
            max_runs=1,
            allow_group_scene=False,
        )
        for actor_id, index in pairs
    ]
    return base.model_copy(update={"scheduled_events": schedules})


def _run_case(
    *, enabled: bool, beat_count: int, latency_seconds: float, timeout_seconds: float,
    force_context_miss: bool = False,
):
    database_overrides = {
        name: os.environ[name]
        for name in DATABASE_OVERRIDE_NAMES
        if os.environ.get(name)
    }
    if database_overrides:
        raise RuntimeError(
            "Refusing to run the benchmark with persistent database overrides: "
            + ", ".join(sorted(database_overrides))
            + ". Unset them so each case uses its own temporary SQLite directory."
        )

    active_calls = 0
    max_active_calls = 0
    call_count = 0
    context_checks: list[bool] = []

    async def delayed_defer(_self, _scope, _request):
        nonlocal active_calls, max_active_calls, call_count
        active_calls += 1
        call_count += 1
        max_active_calls = max(max_active_calls, active_calls)
        try:
            await asyncio.sleep(latency_seconds)
            return SimpleNamespace(normalized_output={
                "decision": "defer",
                "reason": "Deterministic benchmark replay.",
            })
        finally:
            active_calls -= 1

    previous_generate = ModelOperations.generate
    previous_compatibility = living_world_host.living_npc_prefetch_is_compatible
    forced_miss = False

    def track_compatibility(*args, **kwargs):
        nonlocal forced_miss
        if force_context_miss and not forced_miss:
            forced_miss = True
            context_checks.append(False)
            return False
        matched = previous_compatibility(*args, **kwargs)
        context_checks.append(matched)
        return matched

    ModelOperations.generate = delayed_defer
    living_world_host.living_npc_prefetch_is_compatible = track_compatibility
    env_values = {
        "WORLD_ENGINE_LIVING_NPC_PREFETCH": "on" if enabled else "off",
        "WORLD_ENGINE_LIVING_NPC_PREFETCH_CONCURRENCY": "3",
        "WORLD_ENGINE_LIVING_NPC_PREFETCH_BATCH_SIZE": "4",
        "WORLD_ENGINE_LIVING_NPC_PREFETCH_WINDOW_DAYS": str(DAYS),
        "WORLD_ENGINE_LIVING_NPC_PREFETCH_TOTAL_BUDGET": "12" if enabled else "0",
        "WORLD_ENGINE_LIVING_NPC_PREFETCH_DEADLINE_SECONDS": "90",
    }
    prior_env = {key: os.environ.get(key) for key in env_values}
    os.environ.update(env_values)
    try:
        with tempfile.TemporaryDirectory(prefix="living-npc-prefetch-") as temporary:
            directory = Path(temporary)
            app = build_application(data_directory=directory, run_simulation_worker=True)
            with TestClient(app, base_url="http://127.0.0.1:8000"):
                scope = local_identity(directory)
                repository = app.state.worlds.repository
                world = repository.create_world(scope, NewWorld(
                    world_id=WORLD_ID,
                    branch_id=BRANCH_ID,
                    title="Living NPC prefetch benchmark",
                    state=_benchmark_state(beat_count),
                ))
                policy = NpcBeatPrefetchPolicy(
                    enabled=enabled,
                    max_concurrency=3,
                    max_batch_size=4,
                    max_window_days=DAYS,
                    max_total_prefetch_calls=12 if enabled else 0,
                    deadline_seconds=90,
                )
                job = SimulationJobs(repository, prefetch_policy=policy).enqueue_world_advance(
                    scope,
                    world.world.world_id,
                    world.branch.branch_id,
                    WorldAdvancePlan(started_tick=0, target_tick=DAY_SECONDS * DAYS),
                    idempotency_key=f"benchmark-{'parallel' if enabled else 'serial'}",
                    speed="balanced",
                    depth="deep",
                )
                started = time.perf_counter()
                deadline = started + timeout_seconds
                while time.perf_counter() < deadline:
                    current = repository.read_job(scope, job.job_id)
                    if current.status is not JobStatus.RUNNING and current.status is not JobStatus.QUEUED:
                        break
                    time.sleep(0.02)
                elapsed = time.perf_counter() - started
                current = repository.read_job(scope, job.job_id)
                if current.status is not JobStatus.SUCCEEDED:
                    raise RuntimeError(
                        f"Benchmark worker ended as {current.status.value}: {current.result}"
                    )
                final_view = repository.read_world(scope, world.world.world_id, world.branch.branch_id)
                genesis_replay = repository.replay(
                    scope,
                    world.world.world_id,
                    world.branch.branch_id,
                    from_genesis=True,
                )
                replay_matches_final = genesis_replay.state_hash == final_view.state_hash
                if not replay_matches_final:
                    raise RuntimeError(
                        "Genesis event replay hash differs from the committed branch head."
                    )
                replay_events = repository.list_events(
                    scope, world.world.world_id, world.branch.branch_id, after_seq=0, limit=500,
                ).events
                attempts = current.payload.get("living_npc_prefetch_calls_used", 0)
                hits = sum(context_checks)
                return {
                    "mode": (
                        "parallel_forced_context_miss" if force_context_miss
                        else "parallel" if enabled else "serial"
                    ),
                    "simulated_days": DAYS,
                    "living_npc_beats": beat_count,
                    "synthetic_model_latency_ms": round(latency_seconds * 1000, 2),
                    "elapsed_seconds": round(elapsed, 4),
                    "model_calls": call_count,
                    "max_parallel_model_calls": max_active_calls,
                    "final_state_hash": final_view.state_hash,
                    "genesis_replay_state_hash": genesis_replay.state_hash,
                    "genesis_replay_matches_final_state": replay_matches_final,
                    "final_tick": final_view.state.current_tick,
                    "event_count": len(replay_events),
                    "prefetch_attempts": attempts,
                    "prefetch_revalidations": len(context_checks),
                    "prefetch_hits": sum(context_checks),
                    "prefetch_context_misses": len(context_checks) - sum(context_checks),
                    "prefetch_discarded": max(0, attempts - sum(context_checks)),
                    "persisted_prefetch_calls_used": current.payload.get("living_npc_prefetch_calls_used", 0),
                    "prefetch_budget_remaining": current.payload.get("living_npc_prefetch_budget_remaining", 0),
                }
    finally:
        ModelOperations.generate = previous_generate
        living_world_host.living_npc_prefetch_is_compatible = previous_compatibility
        for key, value in prior_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beats", type=int, default=17)
    parser.add_argument("--latency-seconds", type=float, default=0.5)
    parser.add_argument("--timeout-seconds", type=float, default=120)
    args = parser.parse_args()
    if not 2 <= args.beats <= 64 or not 0.001 <= args.latency_seconds <= 5:
        parser.error("beats must be 2..64 and latency must be 0.001..5 seconds")

    serial = _run_case(
        enabled=False, beat_count=args.beats, latency_seconds=args.latency_seconds,
        timeout_seconds=args.timeout_seconds,
    )
    parallel = _run_case(
        enabled=True, beat_count=args.beats, latency_seconds=args.latency_seconds,
        timeout_seconds=args.timeout_seconds,
    )
    invalidation_probe = _run_case(
        enabled=True, beat_count=args.beats, latency_seconds=args.latency_seconds,
        timeout_seconds=args.timeout_seconds, force_context_miss=True,
    )
    identical = (
        serial["final_state_hash"] == parallel["final_state_hash"]
        and serial["genesis_replay_state_hash"] == parallel["genesis_replay_state_hash"]
        and serial["genesis_replay_matches_final_state"]
        and parallel["genesis_replay_matches_final_state"]
        and serial["final_tick"] == parallel["final_tick"]
        and serial["event_count"] == parallel["event_count"]
    )
    result = {
        "benchmark": "seven_day_living_npc_worker_replay",
        "provider": "local deterministic delayed fixture; no network calls",
        "measured_with": "time.perf_counter",
        "identical_outcome_and_hash": identical,
        "speedup_percent": round(
            (1 - parallel["elapsed_seconds"] / serial["elapsed_seconds"]) * 100, 2,
        ),
        "serial_fallback_after_forced_context_miss": (
            invalidation_probe["prefetch_context_misses"] >= 1
            and invalidation_probe["final_state_hash"] == serial["final_state_hash"]
            and invalidation_probe["genesis_replay_state_hash"] == serial["genesis_replay_state_hash"]
            and invalidation_probe["genesis_replay_matches_final_state"]
            and invalidation_probe["final_tick"] == serial["final_tick"]
            and invalidation_probe["event_count"] == serial["event_count"]
        ),
        "serial": serial,
        "parallel": parallel,
        "forced_context_miss_probe": invalidation_probe,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not identical or not result["serial_fallback_after_forced_context_miss"]:
        raise SystemExit("Replay outcomes or context-miss fallback differ.")


if __name__ == "__main__":
    main()
