from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.errors import InvalidLease
from world_engine.domain.models import NewWorld, WorldEntity, WorldState
from world_engine.runtime import build_application, local_identity
from world_engine.simulation.contracts import WorldAdvancePlan
from world_engine.simulation.prefetch import NpcBeatPrefetchPolicy


def _new_world(repo, scope):
    actor_id = uuid4()
    return repo.create_world(scope, NewWorld(
        title="Prefetch budget test",
        state=WorldState(
            player_id=actor_id,
            entities={actor_id: WorldEntity(id=actor_id, kind="character", name="Player")},
        ),
    ))


def _enqueue(scope, repo, world, policy):
    return SimulationJobs(repo, prefetch_policy=policy).enqueue(
        scope, world.world.world_id, world.branch.branch_id,
        WorldAdvancePlan(started_tick=0, target_tick=3600),
        idempotency_key="budgeted-seven-day-replay", speed="balanced", depth="deep",
    )


def test_prefetch_budget_is_lease_protected_and_mutable_payload_is_idempotent(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    policy = NpcBeatPrefetchPolicy(max_total_prefetch_calls=2)
    with TestClient(app, base_url="http://127.0.0.1:8000"):
        scope = local_identity(tmp_path)
        repo = app.state.worlds.repository
        world = _new_world(repo, scope)
        jobs = SimulationJobs(repo, prefetch_policy=policy)
        job = _enqueue(scope, repo, world, policy)
        lease = repo.claim_job("budget-worker")
        assert lease is not None

        assert jobs.reserve_prefetch_budget(lease, requested=3) == 2
        repo.mark_living_npc_prefetch_attempt(lease)
        assert jobs.settle_prefetch_budget(lease) == 1
        jobs.update_progress_stage(scope, lease, stage="waiting_model_decision")

        before = repo.read_job(scope, job.job_id)
        assert before.payload["living_npc_prefetch_budget_remaining"] == 1
        assert before.payload["living_npc_prefetch_calls_used"] == 1
        assert before.payload["simulation_progress"]["stage"] == "waiting_model_decision"

        reentered = _enqueue(scope, repo, world, policy)
        assert reentered.payload["living_npc_prefetch_budget_remaining"] == 1
        assert reentered.payload["living_npc_prefetch_calls_used"] == 1
        assert reentered.payload["simulation_progress"] == before.payload["simulation_progress"]


def test_expired_worker_refunds_only_undispatched_prefetch_slots(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    policy = NpcBeatPrefetchPolicy(max_total_prefetch_calls=2)
    with TestClient(app, base_url="http://127.0.0.1:8000"):
        scope = local_identity(tmp_path)
        repo = app.state.worlds.repository
        world = _new_world(repo, scope)
        job = _enqueue(scope, repo, world, policy)
        now = datetime.now(timezone.utc)
        old_lease = repo.claim_job("old-prefetch-worker", lease_seconds=1, now=now)
        assert old_lease is not None
        assert repo.reserve_living_npc_prefetch_budget(old_lease, requested=2) == 2
        repo.mark_living_npc_prefetch_attempt(old_lease)

        replacement = repo.claim_job("replacement-worker", now=now + timedelta(seconds=2))
        assert replacement is not None and replacement.job_id == job.job_id
        current = repo.read_job(scope, job.job_id)
        assert current.payload["living_npc_prefetch_budget_remaining"] == 1
        assert current.payload["living_npc_prefetch_calls_used"] == 1
        with pytest.raises(InvalidLease):
            repo.mark_living_npc_prefetch_attempt(old_lease)
