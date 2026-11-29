from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4, uuid5

import pytest

from world_engine.domain.ambient_events import (
    AMBIENT_EVENT_HANDLER,
    AMBIENT_EVENT_RESOLVED,
    AmbientEventProposal,
    AmbientEventResolvedEvent,
    ambient_event_id,
)
from world_engine.domain.events import event_payload
from world_engine.domain.errors import AccessDenied
from world_engine.domain.models import AccessScope, NewWorld, WorldEntity, WorldState
from world_engine.storage.database import Database
from world_engine.storage.models import BranchRow, EventRow, MembershipRow
from world_engine.storage.repository import WorldRepository


def test_ambient_history_is_bounded_by_checkpoint_scope_and_author_role(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'ambient-history.sqlite').as_posix()}")
    database.create_schema()
    try:
        scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        repository = WorldRepository(database)
        player_id, region_id, npc_id = uuid4(), uuid4(), uuid4()
        created = repository.create_world(scope, NewWorld(
            title="Ambient history lookup",
            state=WorldState(player_id=player_id, entities={
                player_id: WorldEntity(id=player_id, kind="character", name="Player"),
                region_id: WorldEntity(id=region_id, kind="place", name="Hillview"),
                npc_id: WorldEntity(id=npc_id, kind="character", name="Courier Lin", location_id=region_id),
            }),
        ))
        world_id, branch_id = created.world.world_id, created.branch.branch_id
        schedule_id = uuid5(region_id, f"{AMBIENT_EVENT_HANDLER}:region")
        other_schedule_id = uuid5(uuid4(), f"{AMBIENT_EVENT_HANDLER}:region")

        def receipt(schedule, occurrence, *, outcome="accepted", title="Loose handrail"):
            proposal = AmbientEventProposal(
                kind="local_observation", place_id=region_id, initiator_id=npc_id,
                title=title, description="A handrail near the path feels loose.",
            ) if outcome == "accepted" else None
            return AmbientEventResolvedEvent(
                event_id=ambient_event_id(schedule, branch_id, occurrence),
                world_id=world_id, branch_id=branch_id, schedule_id=schedule, occurrence=occurrence,
                checked_tick=occurrence + 5, roll=0, outcome=outcome,
                model_call_id="history-model-call" if outcome == "accepted" else None,
                proposal=proposal,
            )

        events = [
            receipt(schedule_id, 0),
            receipt(other_schedule_id, 1, title="Other region issue"),
            receipt(schedule_id, 2, outcome="deferred"),
            receipt(schedule_id, 3, title="Beyond checkpoint"),
        ]
        with database.session_factory() as session:
            branch = session.get(BranchRow, branch_id)
            branch.head_seq = len(events)
            branch.state_version = len(events)
            branch.current_tick = 8
            for sequence, event in enumerate(events, 1):
                session.add(EventRow(
                    branch_id=branch_id, sequence=sequence, event_id=event.event_id,
                    world_id=world_id, tick=event.checked_tick, event_type=AMBIENT_EVENT_RESOLVED,
                    command_id=uuid4(), actor_id=scope.user_id, causation_json=[], correlation_id=None,
                    ruleset_version=created.world.ruleset_version, payload_json=event_payload(event),
                    visibility_json=event.visibility, state_version_after=sequence, commit_boundary=True,
                    committed_at=datetime.now(timezone.utc),
                ))
            observer_id = uuid4()
            session.add(MembershipRow(
                world_id=world_id, user_id=observer_id, tenant_id=scope.tenant_id,
                role="observer", created_at=datetime.now(timezone.utc),
            ))
            session.commit()

        records = repository.list_ambient_event_history(
            scope, world_id, branch_id, schedule_id, through_seq=3, limit=8,
        )

        assert [record.sequence for record in records] == [1]
        assert records[0].payload["proposal"]["title"] == "Loose handrail"
        with pytest.raises(AccessDenied):
            repository.list_ambient_event_history(
                AccessScope(tenant_id=scope.tenant_id, user_id=observer_id),
                world_id, branch_id, schedule_id, through_seq=3,
            )
    finally:
        database.dispose()
