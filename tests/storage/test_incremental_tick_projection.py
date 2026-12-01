from uuid import uuid4

from sqlalchemy import Text, cast, event, select, text

from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, TimeAdvancedEvent, WorldState
from world_engine.domain.reducers import state_hash, state_json
from world_engine.storage.database import Database
from world_engine.storage.models import BranchRow
from world_engine.storage.repository import WorldRepository


def _tick_world(repository: WorldRepository, *, metadata=None):
    tenant_id, owner_id = uuid4(), uuid4()
    scope = AccessScope(tenant_id=tenant_id, user_id=owner_id)
    created = repository.create_world(
        scope,
        NewWorld(
            title="Incremental tick projection",
            state=WorldState(metadata=metadata or {"bulk_probe": "x" * 200_000}),
        ),
    )
    return scope, created


def _capture_branch_updates(repository: WorldRepository):
    updates = []

    def capture(_connection, _cursor, statement, parameters, _context, executemany):
        if not isinstance(statement, str) or not statement.lstrip().lower().startswith("update world_branches"):
            return
        updates.append((statement.lower(), parameters, executemany))

    event.listen(repository.database.engine, "before_cursor_execute", capture)
    return updates, capture


def test_single_tick_replaces_only_the_tick_token_and_preserves_the_full_projection():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        scope, created = _tick_world(repository)
        with repository._transaction() as session:
            raw_before = session.scalar(select(cast(BranchRow.state_json, Text)).where(
                BranchRow.branch_id == created.branch.branch_id,
            ))
        updates, capture = _capture_branch_updates(repository)
        try:
            result = repository.commit_command(
                scope,
                created.world.world_id,
                created.branch.branch_id,
                CommandEnvelope(
                    actor_id=scope.user_id,
                    idempotency_key="incremental-single-tick",
                    expected_state_version=0,
                    command_type="core.tick",
                ),
                [TimeAdvancedEvent(to_tick=1)],
            )
        finally:
            event.remove(repository.database.engine, "before_cursor_execute", capture)

        assert result.state_version == 1
        assert result.state_hash == state_hash(WorldState(
            current_tick=1,
            metadata={"bulk_probe": "x" * 200_000},
        ))
        assert len(updates) == 1
        statement, parameters, executemany = updates[0]
        assert not executemany
        assert "replace(world_branches.state_json" in statement
        assert all(not isinstance(value, str) or len(value.encode("utf-8")) < 4096 for value in parameters)

        fresh_view = WorldRepository(database.engine).read_world(
            scope, created.world.world_id, created.branch.branch_id,
        )
        assert fresh_view.state.current_tick == 1
        assert fresh_view.state_hash == result.state_hash
        with repository._transaction() as session:
            stored_projection = session.get(BranchRow, created.branch.branch_id).state_json
            raw_after = session.scalar(select(cast(BranchRow.state_json, Text)).where(
                BranchRow.branch_id == created.branch.branch_id,
            ))
        assert stored_projection == state_json(fresh_view.state)
        assert stored_projection["metadata"] == {"bulk_probe": "x" * 200_000}
        assert raw_before.count('"current_tick": 0') == 1
        assert raw_after == raw_before.replace('"current_tick": 0', '"current_tick": 1', 1)
    finally:
        database.dispose()


def test_multi_event_tick_keeps_full_projection_update():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        scope, created = _tick_world(repository)
        updates, capture = _capture_branch_updates(repository)
        try:
            result = repository.commit_command(
                scope,
                created.world.world_id,
                created.branch.branch_id,
                CommandEnvelope(
                    actor_id=scope.user_id,
                    idempotency_key="incremental-multiple-ticks",
                    expected_state_version=0,
                    command_type="core.tick",
                ),
                [TimeAdvancedEvent(to_tick=1), TimeAdvancedEvent(to_tick=2)],
            )
        finally:
            event.remove(repository.database.engine, "before_cursor_execute", capture)

        assert result.state_version == 1
        assert len(updates) == 1
        statement, parameters, executemany = updates[0]
        assert not executemany
        assert "json_set(world_branches.state_json" not in statement
        assert any(isinstance(value, str) and len(value.encode("utf-8")) > 200_000 for value in parameters)
        assert repository.read_world(scope, created.world.world_id, created.branch.branch_id).state.current_tick == 2
    finally:
        database.dispose()


def test_nested_tick_key_makes_incremental_marker_ambiguous_and_falls_back():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        scope, created = _tick_world(
            repository,
            metadata={"bulk_probe": "x" * 200_000, "nested": {"current_tick": 0}},
        )
        updates, capture = _capture_branch_updates(repository)
        try:
            repository.commit_command(
                scope,
                created.world.world_id,
                created.branch.branch_id,
                CommandEnvelope(
                    actor_id=scope.user_id,
                    idempotency_key="incremental-nested-tick-fallback",
                    expected_state_version=0,
                    command_type="core.tick",
                ),
                [TimeAdvancedEvent(to_tick=1)],
            )
        finally:
            event.remove(repository.database.engine, "before_cursor_execute", capture)

        statement, parameters, executemany = updates[0]
        assert not executemany
        assert "replace(world_branches.state_json" not in statement
        assert any(isinstance(value, str) and len(value.encode("utf-8")) > 200_000 for value in parameters)
    finally:
        database.dispose()


def test_duplicate_top_level_tick_marker_falls_back_to_full_projection_update():
    database = Database("sqlite:///:memory:")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        scope, created = _tick_world(repository)
        with repository._transaction() as session:
            raw_projection = session.scalar(select(cast(BranchRow.state_json, Text)).where(
                BranchRow.branch_id == created.branch.branch_id,
            ))
            duplicated_projection = raw_projection.replace(
                '"current_tick": 0', '"current_tick": 0, "current_tick": 0', 1,
            )
            session.execute(
                text("UPDATE world_branches SET state_json = :payload WHERE branch_id = :branch_id"),
                {"payload": duplicated_projection, "branch_id": created.branch.branch_id.hex},
            )

        updates, capture = _capture_branch_updates(repository)
        try:
            repository.commit_command(
                scope,
                created.world.world_id,
                created.branch.branch_id,
                CommandEnvelope(
                    actor_id=scope.user_id,
                    idempotency_key="incremental-duplicate-tick-fallback",
                    expected_state_version=0,
                    command_type="core.tick",
                ),
                [TimeAdvancedEvent(to_tick=1)],
            )
        finally:
            event.remove(repository.database.engine, "before_cursor_execute", capture)

        statement, parameters, executemany = updates[0]
        assert not executemany
        assert "replace(world_branches.state_json" not in statement
        assert any(isinstance(value, str) and len(value.encode("utf-8")) > 200_000 for value in parameters)
        assert repository.read_world(scope, created.world.world_id, created.branch.branch_id).state.current_tick == 1
    finally:
        database.dispose()
