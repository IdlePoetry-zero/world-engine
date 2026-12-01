"""Compare historical replay and SQLite tick-projection paths without mutating the source DB.

Example (modern-city historical acceptance ledger):

    ./.runtime/venv313/Scripts/python.exe scripts/benchmark-historical-storage.py \
      --database .runtime/autonomy-evidence/controlled-modern_city-continued-v_rqe6z5/world-engine.db \
      --tenant-id c1c34d3b-9545-4bfa-ac7a-1bf9b4c90b93 \
      --user-id 54ca5428-f342-4fb8-aeb5-4f67ff907a0d \
      --world-id 2f1abc3a-b0b9-5419-8136-4fb2438a279d \
      --branch-id 85e5fe38-081a-5cff-80e7-d297ad4bdbe7 \
      --through-seq 128 --samples 2

Replay reads the source through an immutable SQLite URI. The write comparison
uses two temporary SQLite backups, so its deterministic `core.tick` is never
committed to the acceptance ledger.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from uuid import UUID, uuid4, uuid5

from sqlalchemy import create_engine, event, select, text

from world_engine.domain.models import AccessScope, CommandEnvelope, TimeAdvancedEvent
from world_engine.domain.reducers import state_json
from world_engine.storage import npc_plan_replay, repository as repository_module
from world_engine.storage.database import Database
from world_engine.storage.models import BranchRow, EventRow, SnapshotRow
from world_engine.storage.repository import WorldRepository


_COMMAND_NAMESPACE = UUID("67bb7859-04fe-43fd-a777-75b43b82c3ef")


@contextmanager
def _comparison_mode(mode: str) -> Iterator[None]:
    """Temporarily switch only the selected optimization off for its baseline."""
    original_batch = repository_module._trusted_reducer_batch
    original_plan_replay = npc_plan_replay.replay_npc_plan_batch
    original_tick_patch = repository_module._can_patch_tick_projection_incrementally
    if mode == "baseline":
        def detached_batch(state, **kwargs):
            kwargs.pop("copy_input", None)
            return original_batch(state, **kwargs)

        def reparsed_plan_batch(*args, **kwargs):
            kwargs.pop("parsed_events", None)
            return original_plan_replay(*args, **kwargs)

        repository_module._trusted_reducer_batch = detached_batch
        npc_plan_replay.replay_npc_plan_batch = reparsed_plan_batch
        repository_module._can_patch_tick_projection_incrementally = lambda **_kwargs: False
    try:
        yield
    finally:
        repository_module._trusted_reducer_batch = original_batch
        npc_plan_replay.replay_npc_plan_batch = original_plan_replay
        repository_module._can_patch_tick_projection_incrementally = original_tick_patch


def _sqlite_url(path: Path, *, readonly: bool) -> str:
    suffix = "?mode=ro&immutable=1&uri=true" if readonly else ""
    return f"sqlite+pysqlite:///file:{path.resolve().as_posix()}{suffix}"


def _median_seconds(samples: list[float]) -> float:
    return round(statistics.median(samples), 3)


def _replay_comparison(
    database_path: Path,
    scope: AccessScope,
    world_id: UUID,
    branch_id: UUID,
    through_seq: int,
    samples: int,
) -> dict[str, object]:
    engine = create_engine(_sqlite_url(database_path, readonly=True), connect_args={"check_same_thread": False})
    repository = WorldRepository(engine)
    timings: dict[str, list[float]] = {"baseline": [], "current": []}
    hashes: set[str] = set()
    try:
        for mode in ("current", "baseline") * samples:
            with _comparison_mode(mode):
                started = time.perf_counter()
                view = repository.replay(
                    scope, world_id, branch_id, through_seq=through_seq, from_genesis=True,
                )
                timings[mode].append(time.perf_counter() - started)
                hashes.add(view.state_hash)
        if len(hashes) != 1:
            raise RuntimeError(f"Historical replay hashes diverged: {sorted(hashes)}")
        return {
            "through_seq": through_seq,
            "baseline_median_seconds": _median_seconds(timings["baseline"]),
            "current_median_seconds": _median_seconds(timings["current"]),
            "samples_per_mode": samples,
            "state_hash": next(iter(hashes)),
        }
    finally:
        engine.dispose()


def _checkpoint_replay_comparison(
    database_path: Path,
    scope: AccessScope,
    world_id: UUID,
    branch_id: UUID,
    through_seq: int,
    samples: int,
) -> dict[str, object]:
    """Compare genesis replay with a pinned midpoint checkpoint on isolated copies."""
    if through_seq < 2:
        return {"skipped": "A sequence of at least two events is required."}
    source_engine = create_engine(
        _sqlite_url(database_path, readonly=True),
        connect_args={"check_same_thread": False},
    )
    source_repository = WorldRepository(source_engine, snapshot_interval=0)
    try:
        with source_repository._transaction() as session:
            branch = session.get(BranchRow, branch_id)
            if branch is None or branch.parent_branch_id is not None:
                return {"skipped": "The benchmark requires a root branch."}
            target_boundary = session.scalar(
                select(EventRow.sequence)
                .where(
                    EventRow.branch_id == branch_id,
                    EventRow.sequence <= through_seq,
                    EventRow.commit_boundary.is_(True),
                )
                .order_by(EventRow.sequence.desc())
                .limit(1)
            )
            if target_boundary is None or target_boundary < 2:
                return {"skipped": "The requested range has fewer than two committed events."}
            checkpoint_record = session.execute(
                select(EventRow.sequence, EventRow.state_version_after)
                .where(
                    EventRow.branch_id == branch_id,
                    EventRow.sequence <= target_boundary // 2,
                    EventRow.commit_boundary.is_(True),
                )
                .order_by(EventRow.sequence.desc())
                .limit(1)
            ).one_or_none()
            if checkpoint_record is None or checkpoint_record.sequence == 0:
                return {"skipped": "No midpoint command boundary is available."}
            checkpoint_seq = checkpoint_record.sequence
            checkpoint_version = checkpoint_record.state_version_after

        checkpoint_view = source_repository.replay(
            scope, world_id, branch_id, through_seq=checkpoint_seq, from_genesis=True,
        )
        if checkpoint_view.last_seq != checkpoint_seq:
            raise RuntimeError("The checkpoint prefix did not end at the pinned command boundary.")

        results: dict[str, dict[str, object]] = {}
        with tempfile.TemporaryDirectory(prefix="world-engine-checkpoint-replay-") as temporary:
            source = sqlite3.connect(
                f"file:{database_path.resolve().as_posix()}?mode=ro&immutable=1", uri=True,
            )
            try:
                repositories: dict[str, WorldRepository] = {}
                databases: list[Database] = []
                try:
                    for mode in ("baseline", "checkpoint"):
                        clone_path = Path(temporary) / f"{mode}.sqlite"
                        clone = sqlite3.connect(clone_path)
                        try:
                            source.backup(clone)
                        finally:
                            clone.close()
                        database = Database(f"sqlite:///{clone_path.as_posix()}")
                        databases.append(database)
                        repository = WorldRepository(database, snapshot_interval=0)
                        repositories[mode] = repository
                        if mode == "checkpoint":
                            with repository._transaction(write=True) as session:
                                session.add(SnapshotRow(
                                    snapshot_id=uuid4(),
                                    world_id=world_id,
                                    branch_id=branch_id,
                                    last_seq=checkpoint_seq,
                                    state_version=checkpoint_version,
                                    current_tick=checkpoint_view.state.current_tick,
                                    state_hash=checkpoint_view.state_hash,
                                    state_json=state_json(checkpoint_view.state),
                                    created_at=datetime.now(timezone.utc),
                                ))
                    timings: dict[str, list[float]] = {"baseline": [], "checkpoint": []}
                    hashes: set[str] = set()
                    for mode in ("checkpoint", "baseline") * samples:
                        repository = repositories[mode]
                        started = time.perf_counter()
                        if mode == "baseline":
                            view = repository.replay(
                                scope, world_id, branch_id, through_seq=target_boundary, from_genesis=True,
                            )
                        else:
                            view = repository.replay_from_checkpoint(
                                scope,
                                world_id,
                                branch_id,
                                checkpoint_seq=checkpoint_seq,
                                through_seq=target_boundary,
                                checkpoint_hash=checkpoint_view.state_hash,
                            )
                        timings[mode].append(time.perf_counter() - started)
                        hashes.add(view.state_hash)
                    if len(hashes) != 1:
                        raise RuntimeError(f"Genesis and checkpoint replay hashes diverged: {sorted(hashes)}")
                    results = {
                        "through_seq": target_boundary,
                        "checkpoint_seq": checkpoint_seq,
                        "samples_per_mode": samples,
                        "genesis_median_seconds": _median_seconds(timings["baseline"]),
                        "checkpoint_median_seconds": _median_seconds(timings["checkpoint"]),
                        "state_hash": next(iter(hashes)),
                    }
                finally:
                    for database in databases:
                        database.dispose()
            finally:
                source.close()
        return results
    finally:
        source_engine.dispose()


def _file_bytes(path: Path) -> int:
    wal = path.with_name(path.name + "-wal")
    return path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)


def _write_comparison(
    database_path: Path,
    scope: AccessScope,
    world_id: UUID,
    branch_id: UUID,
) -> dict[str, object]:
    results: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="world-engine-historical-write-") as temporary:
        source = sqlite3.connect(
            f"file:{database_path.resolve().as_posix()}?mode=ro&immutable=1", uri=True,
        )
        try:
            for mode in ("baseline", "current"):
                clone_path = Path(temporary) / f"{mode}.sqlite"
                clone = sqlite3.connect(clone_path)
                try:
                    source.backup(clone)
                finally:
                    clone.close()

                database = Database(f"sqlite:///{clone_path.as_posix()}")
                engine = database.engine
                event.listen(engine, "connect", lambda connection, _record: connection.execute(
                    "PRAGMA wal_autocheckpoint=0",
                ))
                bound_projection_bytes: list[int] = []

                def capture_update(_connection, _cursor, statement, parameters, context, executemany):
                    if (
                        executemany
                        or not isinstance(statement, str)
                        or not statement.lstrip().lower().startswith("update world_branches")
                    ):
                        return
                    keys = getattr(context.compiled, "positiontup", None)
                    if not keys or not isinstance(parameters, (tuple, list)):
                        return
                    payload = dict(zip(keys, parameters)).get("state_json")
                    if isinstance(payload, str):
                        bound_projection_bytes.append(len(payload.encode("utf-8")))

                event.listen(engine, "before_cursor_execute", capture_update)
                # Keep checkpoint materialization out of this projection-write
                # comparison; periodic snapshots are measured independently.
                repository = WorldRepository(database, snapshot_interval=0)
                try:
                    before = repository.read_world(scope, world_id, branch_id)
                    command_id = uuid5(_COMMAND_NAMESPACE, "historical-core-tick")
                    command = CommandEnvelope(
                        command_id=command_id,
                        actor_id=before.state.player_id or scope.user_id,
                        idempotency_key="historical-core-tick",
                        expected_state_version=before.branch.state_version,
                        command_type="core.tick",
                    )
                    tick = TimeAdvancedEvent(
                        event_id=uuid5(command_id, "tick-event"),
                        to_tick=before.state.current_tick + 1,
                    )
                    file_bytes_before = _file_bytes(clone_path)
                    with _comparison_mode(mode):
                        started = time.perf_counter()
                        result = repository.commit_command(
                            scope, world_id, branch_id, command, [tick],
                        )
                        elapsed = time.perf_counter() - started
                    file_bytes_after = _file_bytes(clone_path)
                    with engine.connect() as connection:
                        stored_projection_bytes = connection.execute(
                            text("SELECT length(state_json) FROM world_branches WHERE branch_id=:branch_id"),
                            {"branch_id": branch_id.hex},
                        ).scalar_one()
                    verified = WorldRepository(engine).read_world(scope, world_id, branch_id)
                    if verified.state_hash != result.state_hash:
                        raise RuntimeError(f"Stored write projection diverged in {mode} mode.")
                    results.append({
                        "mode": mode,
                        "commit_seconds": round(elapsed, 3),
                        "state_json_parameter_bytes": bound_projection_bytes[-1] if bound_projection_bytes else 0,
                        "stored_projection_bytes": stored_projection_bytes,
                        "database_plus_wal_delta_bytes": file_bytes_after - file_bytes_before,
                        "event_range": [result.first_seq, result.last_seq],
                        "state_hash": result.state_hash,
                    })
                finally:
                    event.remove(engine, "before_cursor_execute", capture_update)
                    database.dispose()
        finally:
            source.close()

    if (
        results[0]["state_hash"] != results[1]["state_hash"]
        or results[0]["event_range"] != results[1]["event_range"]
    ):
        raise RuntimeError("Historical write variants produced different state or event boundaries.")
    return {"variants": results, "same_state_and_event_range": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--tenant-id", type=UUID, required=True)
    parser.add_argument("--user-id", type=UUID, required=True)
    parser.add_argument("--world-id", type=UUID, required=True)
    parser.add_argument("--branch-id", type=UUID, required=True)
    parser.add_argument("--through-seq", type=int, default=128)
    parser.add_argument("--samples", type=int, default=2)
    parser.add_argument(
        "--write-only", action="store_true",
        help="measure only cloned-database writes; both write variants disable periodic snapshots",
    )
    parser.add_argument(
        "--checkpoint-replay-only", action="store_true",
        help="measure genesis versus pinned-checkpoint replay only",
    )
    arguments = parser.parse_args()
    if not arguments.database.is_file():
        parser.error("--database must name an existing SQLite file")
    if arguments.through_seq < 0:
        parser.error("--through-seq must be non-negative")
    if arguments.samples < 1:
        parser.error("--samples must be positive")

    scope = AccessScope(tenant_id=arguments.tenant_id, user_id=arguments.user_id)
    report: dict[str, object] = {
        "database": str(arguments.database.resolve()),
        "source_read_only": True,
    }
    if not arguments.checkpoint_replay_only:
        report["single_tick_write"] = _write_comparison(
            arguments.database, scope, arguments.world_id, arguments.branch_id,
        )
    if not arguments.write_only and not arguments.checkpoint_replay_only:
        report["replay"] = _replay_comparison(
            arguments.database, scope, arguments.world_id, arguments.branch_id,
            arguments.through_seq, arguments.samples,
        )
    if not arguments.write_only:
        report["checkpoint_replay"] = _checkpoint_replay_comparison(
            arguments.database, scope, arguments.world_id, arguments.branch_id,
            arguments.through_seq, arguments.samples,
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
