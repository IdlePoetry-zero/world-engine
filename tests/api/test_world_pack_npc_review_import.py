from __future__ import annotations

from hashlib import sha256
from uuid import uuid4

from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.world_packs import WorldPackManifest, write_world_pack
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    NPC_PLAN_REVIEW_HANDLER_ID,
    NPC_REVIEW_DISPATCH_POLICY,
    NPC_STANDING_REVIEW_POLICY,
    build_npc_plan_review_schedule,
)
from world_engine.domain.models import AccessScope, WorldEntity, WorldState
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_world_pack_import_binds_existing_reviews_and_adds_v1_standing_reviews(tmp_path):
    world_id = uuid4()
    player_id, authored_id, unindexed_id = uuid4(), uuid4(), uuid4()
    player = WorldEntity(id=player_id, kind="character", name="Traveler")
    authored = WorldEntity(id=authored_id, kind="character", name="Scheduled resident")
    unindexed = WorldEntity(id=unindexed_id, kind="character", name="Unindexed resident")
    metadata = {
        NPC_STANDING_REVIEW_POLICY: True,
        NPC_GOAL_CHOICE_IGNITION_POLICY: True,
        "content_index": {"key_npc_ids": [str(authored_id)], "other_resident_ids": []},
    }
    state = WorldState(
        player_id=player_id,
        entities={player_id: player, authored_id: authored, unindexed_id: unindexed},
        metadata=metadata,
    )
    authored_schedule = build_npc_plan_review_schedule(
        state, world_id, authored_id, 10 * state.calendar.day_seconds, allow_goal_less=True,
    )
    state = state.model_copy(update={"scheduled_events": [authored_schedule]})
    package = write_world_pack(
        manifest=WorldPackManifest(pack_id="test.standing-review", version="1.0.0", title="Standing review test"),
        template={"scenario": state.model_dump(mode="json")},
    )
    database = Database(f"sqlite:///{(tmp_path / 'worlds.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    application = WorldPackApplication(WorldApplication(repository, ContentCatalog()))
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    try:
        created = application.import_world(scope, package, sha256(package).hexdigest(), "standing-review")
        view = repository.read_world(scope, created["world_id"])
    finally:
        database.dispose()

    schedules = [row for row in view.state.scheduled_events if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID]
    authored_rows = [row for row in schedules if row.payload["actor_id"] == str(authored_id)]
    unindexed_rows = [row for row in schedules if row.payload["actor_id"] == str(unindexed_id)]
    assert len(authored_rows) == 1
    assert authored_rows[0].due_tick == 10 * view.state.calendar.day_seconds
    assert len(unindexed_rows) == 1
    assert unindexed_rows[0].payload["allow_goal_less"] is True
    assert view.state.metadata[NPC_REVIEW_DISPATCH_POLICY]["version"] == 1
