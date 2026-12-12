from datetime import datetime, timezone
from uuid import uuid4

import pytest

from world_engine.domain.errors import AccessDenied
from world_engine.domain.models import AccessScope, MembershipRole, NewWorld, WorldEntity, WorldState
from world_engine.storage.database import Database
from world_engine.storage.models import ActorControlRow, BranchRow, EventRow, MembershipRow
from world_engine.storage.repository import WorldRepository


def test_travel_boundary_lookup_is_actor_scoped_and_reports_replay_distance(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'scene-continuity-history.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    actor_id, origin_id, destination_id = uuid4(), uuid4(), uuid4()
    created = repository.create_world(scope, NewWorld(
        title="Scene continuity history",
        state=WorldState(player_id=actor_id, entities={
            actor_id: WorldEntity(id=actor_id, kind="character", name="Mira", location_id=origin_id),
            origin_id: WorldEntity(id=origin_id, kind="place", name="Harbor"),
            destination_id: WorldEntity(id=destination_id, kind="place", name="Hill"),
        }),
    ))
    branch_id, world_id = created.branch.branch_id, created.world.world_id
    side = repository.fork(scope, world_id, branch_id, 0, "Earlier")
    journey_id, command_id = uuid4(), uuid4()
    departure_event_id, arrival_event_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)

    with database.session_factory() as session:
        branch = session.get(BranchRow, branch_id)
        branch.head_seq = 3
        branch.state_version = 2
        branch.current_tick = 20
        session.add_all([
            EventRow(
                branch_id=branch_id, sequence=1, event_id=departure_event_id,
                world_id=world_id, tick=10, event_type="core.travel_journey_changed.v1",
                command_id=command_id, actor_id=actor_id, causation_json=[], correlation_id=None,
                ruleset_version=created.world.ruleset_version,
                payload_json={"operation": "depart", "journey": {"journey_id": str(journey_id)}},
                visibility_json={"policy": "subject_ids", "subject_ids": [str(actor_id)]},
                state_version_after=1, commit_boundary=False, committed_at=now,
            ),
            EventRow(
                branch_id=branch_id, sequence=2, event_id=uuid4(),
                world_id=world_id, tick=10, event_type="core.time_advanced.v1",
                command_id=command_id, actor_id=actor_id, causation_json=[], correlation_id=None,
                ruleset_version=created.world.ruleset_version, payload_json={"to_tick": 10},
                visibility_json={"policy": "author_only"},
                state_version_after=1, commit_boundary=True, committed_at=now,
            ),
            EventRow(
                branch_id=branch_id, sequence=3, event_id=arrival_event_id,
                world_id=world_id, tick=20, event_type="core.travel_journey_changed.v1",
                command_id=uuid4(), actor_id=actor_id, causation_json=[], correlation_id=None,
                ruleset_version=created.world.ruleset_version,
                payload_json={"operation": "arrive", "journey": {"journey_id": str(journey_id)}},
                visibility_json={"policy": "subject_ids", "subject_ids": [str(actor_id)]},
                state_version_after=2, commit_boundary=True, committed_at=now,
            ),
        ])
        reader_id, observer_id = uuid4(), uuid4()
        session.add_all([
            MembershipRow(
                world_id=world_id, user_id=reader_id, tenant_id=scope.tenant_id,
                role=MembershipRole.PLAYER.value, created_at=now,
            ),
            ActorControlRow(
                world_id=world_id, user_id=reader_id, actor_id=actor_id,
                granted_by=scope.user_id, created_at=now,
            ),
            MembershipRow(
                world_id=world_id, user_id=observer_id, tenant_id=scope.tenant_id,
                role=MembershipRole.OBSERVER.value, created_at=now,
            ),
        ])
        session.commit()

    departure = repository.read_actor_travel_boundary_event(
        scope, world_id, branch_id, actor_id, journey_id, "depart", through_seq=3,
    )
    arrival = repository.read_actor_travel_boundary_event(
        AccessScope(tenant_id=scope.tenant_id, user_id=reader_id),
        world_id, branch_id, actor_id, journey_id, "arrive", through_seq=3,
    )
    assert departure == {
        "sequence": 1, "replay_sequence": 0, "event_id": str(departure_event_id),
        "tick": 10, "replay_distance": 0,
    }
    assert arrival == {
        "sequence": 3, "replay_sequence": 2, "event_id": str(arrival_event_id),
        "tick": 20, "replay_distance": 2,
    }
    assert repository.read_actor_travel_boundary_event(
        scope, world_id, branch_id, uuid4(), journey_id, "depart", through_seq=2,
    ) is None
    with pytest.raises(AccessDenied):
        repository.read_actor_travel_boundary_event(
            AccessScope(tenant_id=scope.tenant_id, user_id=observer_id),
            world_id, branch_id, actor_id, journey_id, "depart", through_seq=3,
        )
    assert repository.read_actor_travel_boundary_event(
        scope, world_id, side.branch_id, actor_id, journey_id, "depart", through_seq=0,
    ) is None
    with database.session_factory() as session:
        session.delete(session.get(ActorControlRow, (world_id, reader_id, actor_id)))
        session.commit()
    with pytest.raises(AccessDenied):
        repository.read_actor_travel_boundary_event(
            AccessScope(tenant_id=scope.tenant_id, user_id=reader_id),
            world_id, branch_id, actor_id, journey_id, "depart", through_seq=3,
        )
    database.dispose()
