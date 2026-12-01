from uuid import uuid4

import pytest
from sqlalchemy import delete, event, func, select

from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, TimeAdvancedEvent, WorldState
from world_engine.domain.reducers import state_json
from world_engine.storage import repository as repository_module
from world_engine.storage.database import Database
from world_engine.storage.models import BranchRow, CommandRow, EventRow, SnapshotRow
from world_engine.storage.repository import DEFAULT_AUTOMATIC_SNAPSHOT_INTERVAL, WorldRepository


def _world(*, snapshot_interval=200):
    database = Database("sqlite:///:memory:")
    database.create_schema()
    repository = WorldRepository(database, snapshot_interval=snapshot_interval)
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    created = repository.create_world(
        scope,
        NewWorld(title="Periodic snapshots", state=WorldState(metadata={"fixture": "snapshot"})),
    )
    return database, repository, scope, created


def _advance(repository, scope, created, to_tick, *, branch_id=None, key=None, events=None):
    target_branch_id = branch_id or created.branch.branch_id
    current = repository.read_world(scope, created.world.world_id, target_branch_id)
    return repository.commit_command(
        scope,
        created.world.world_id,
        target_branch_id,
        CommandEnvelope(
            actor_id=scope.user_id,
            idempotency_key=key or f"tick-{target_branch_id}-{to_tick}",
            expected_state_version=current.branch.state_version,
            command_type="core.tick",
        ),
        events if events is not None else [TimeAdvancedEvent(to_tick=to_tick)],
    )


def test_snapshot_interval_configuration_defaults_to_200_and_supports_zero(monkeypatch):
    monkeypatch.delenv("WORLD_ENGINE_SNAPSHOT_INTERVAL", raising=False)
    database = Database("sqlite:///:memory:")
    try:
        assert WorldRepository(database)._snapshot_interval == DEFAULT_AUTOMATIC_SNAPSHOT_INTERVAL == 200
        monkeypatch.setenv("WORLD_ENGINE_SNAPSHOT_INTERVAL", "0")
        assert WorldRepository(database)._snapshot_interval == 0
        monkeypatch.setenv("WORLD_ENGINE_SNAPSHOT_INTERVAL", "not-an-integer")
        with pytest.raises(ValueError, match="WORLD_ENGINE_SNAPSHOT_INTERVAL"):
            WorldRepository(database)
    finally:
        database.dispose()


def test_zero_snapshot_interval_disables_automatic_checkpoints():
    database, repository, scope, created = _world(snapshot_interval=0)
    try:
        _advance(repository, scope, created, 1)
        with repository._transaction() as session:
            assert session.scalar(select(func.count()).select_from(SnapshotRow)) == 0
    finally:
        database.dispose()


def test_non_due_snapshot_check_does_not_materialize_state_json(monkeypatch):
    database, repository, scope, created = _world(snapshot_interval=200)
    try:
        def unexpected_materialization(_state):
            raise AssertionError("state JSON must be materialized only when a snapshot is due")

        monkeypatch.setattr(repository_module, "state_json", unexpected_materialization)
        with repository._transaction() as session:
            branch = session.get(BranchRow, created.branch.branch_id)
            assert branch is not None
            inserted = repository._add_periodic_snapshot_if_due(
                session,
                branch=branch,
                world_id=created.world.world_id,
                branch_id=created.branch.branch_id,
                last_seq=1,
                state_version=1,
                current_tick=1,
                state_hash_value="0" * 64,
                state=WorldState(current_tick=1),
                state_payload=None,
                created_at=branch.created_at,
            )
        assert inserted is False
    finally:
        database.dispose()


def test_periodic_checkpoint_is_branch_local_idempotent_and_keeps_genesis_replay():
    database, repository, scope, created = _world(snapshot_interval=2)
    try:
        # An older ledger can have the snapshot table but no rows. The branch's
        # fork checkpoint is the interval origin and remains sufficient for replay.
        with repository._transaction(write=True) as session:
            session.execute(delete(SnapshotRow).where(SnapshotRow.branch_id == created.branch.branch_id))

        first_event = TimeAdvancedEvent(to_tick=1)
        first_command = CommandEnvelope(
            actor_id=scope.user_id,
            idempotency_key="periodic-snapshot-first",
            expected_state_version=0,
            command_type="core.tick",
        )
        first = repository.commit_command(
            scope, created.world.world_id, created.branch.branch_id, first_command, [first_event],
        )
        duplicate = repository.commit_command(
            scope, created.world.world_id, created.branch.branch_id, first_command, [first_event],
        )
        assert duplicate.duplicate is True
        with repository._transaction() as session:
            assert session.scalar(select(func.count()).select_from(SnapshotRow)) == 0

        second = _advance(repository, scope, created, 2)
        assert second.first_seq == 2 and second.last_seq == 2
        with repository._transaction() as session:
            checkpoints = session.scalars(
                select(SnapshotRow).where(SnapshotRow.branch_id == created.branch.branch_id)
            ).all()
        assert len(checkpoints) == 1
        checkpoint = checkpoints[0]
        assert checkpoint.last_seq == 2
        assert checkpoint.state_version == 2
        assert checkpoint.current_tick == 2
        assert checkpoint.state_hash == second.state_hash
        assert checkpoint.state_json == state_json(repository.read_world(
            scope, created.world.world_id, created.branch.branch_id,
        ).state)
        assert repository.replay(
            scope, created.world.world_id, created.branch.branch_id, from_genesis=True,
        ).state_hash == second.state_hash
        pinned = repository.replay_from_checkpoint(
            scope,
            created.world.world_id,
            created.branch.branch_id,
            checkpoint_seq=checkpoint.last_seq,
            through_seq=checkpoint.last_seq,
            checkpoint_hash=checkpoint.state_hash,
        )
        assert pinned.state_hash == second.state_hash
        assert first.last_seq == 1
    finally:
        database.dispose()


def test_periodic_snapshots_follow_each_branch_fork_boundary():
    database, repository, scope, created = _world(snapshot_interval=2)
    try:
        _advance(repository, scope, created, 1)
        _advance(repository, scope, created, 2)
        child = repository.fork(scope, created.world.world_id, created.branch.branch_id, 2, "alternate")

        _advance(repository, scope, created, 5, branch_id=child.branch_id)
        _advance(repository, scope, created, 6, branch_id=child.branch_id)
        _advance(repository, scope, created, 3)
        _advance(repository, scope, created, 4)

        with repository._transaction() as session:
            child_checkpoint = session.scalar(select(SnapshotRow).where(
                SnapshotRow.branch_id == child.branch_id,
                SnapshotRow.last_seq == 4,
            ))
            source_checkpoint = session.scalar(select(SnapshotRow).where(
                SnapshotRow.branch_id == created.branch.branch_id,
                SnapshotRow.last_seq == 4,
            ))
        assert child_checkpoint is not None and child_checkpoint.current_tick == 6
        assert source_checkpoint is not None and source_checkpoint.current_tick == 4
        assert child_checkpoint.state_hash != source_checkpoint.state_hash
    finally:
        database.dispose()


def test_snapshot_and_commit_roll_back_together():
    database, repository, scope, created = _world(snapshot_interval=1)

    def reject_snapshot_insert(_connection, _cursor, statement, _parameters, _context, executemany):
        if not executemany and isinstance(statement, str) and statement.lstrip().lower().startswith(
            "insert into world_snapshots",
        ):
            raise RuntimeError("forced snapshot write failure")

    event.listen(database.engine, "before_cursor_execute", reject_snapshot_insert)
    try:
        with pytest.raises(RuntimeError, match="forced snapshot write failure"):
            _advance(repository, scope, created, 1)
    finally:
        event.remove(database.engine, "before_cursor_execute", reject_snapshot_insert)

    try:
        head = repository.read_world(scope, created.world.world_id, created.branch.branch_id)
        assert head.branch.head_seq == 0
        assert head.branch.state_version == 0
        assert head.state.current_tick == 0
        with repository._transaction() as session:
            assert session.scalar(select(func.count()).select_from(EventRow)) == 0
            assert session.scalar(select(func.count()).select_from(CommandRow)) == 0
            assert session.scalar(select(func.count()).select_from(SnapshotRow)) == 0
    finally:
        database.dispose()
