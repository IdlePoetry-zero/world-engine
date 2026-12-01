from uuid import uuid4

from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.worlds import WorldApplication
from world_engine.domain.models import AccessScope, NewWorld, WorldEntity, WorldState
from world_engine.domain.occupations import WorkPosting
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.rules.engine import RuleEngine
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


async def test_job_button_preview_confirm_replay_without_model(tmp_path):
    actor, site, org, posting = (uuid4() for _ in range(4))
    state = WorldState(player_id=actor, entities={
        actor: WorldEntity(id=actor, kind="character", name="旅人", location_id=site),
        site: WorldEntity(id=site, kind="place", name="镇所"),
        org: WorldEntity(id=org, kind="organization", name="工会", location_id=site),
    }, work_postings=[WorkPosting(posting_id=posting, employer_id=org, location_id=site, title="修缮员", slots=1, valid_from_tick=0)])
    database = Database(f"sqlite:///{(tmp_path / 'world.db').as_posix()}")
    try:
        database.create_schema()
        repo = WorldRepository(database)
        access = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        world = NewWorld(title="招聘", state=state)
        repo.create_world(access, world)
        service = ConversationApplication(WorldApplication(repo, None), None, ConversationStore(OperationsStore(tmp_path / "ops.db")))
        service.actions = RulesActionDispatcher(repo, None, RuleEngine(), ACTION_INTENT_ADAPTER, RuleContext)
        base = dict(world_id=world.world_id, branch_id=world.branch_id, session_id=uuid4(), actor_id=actor,
                    expected_state_version="0", mode="action", text="申请入职")
        def preview(key):
            return MessageRequest(**base, request_id=uuid4(), draft={"operation": "prepare"},
                                  scene_action={"kind": "take_job", "posting_id": key})
        hidden = await service.send(access, preview(uuid4()))
        assert "action_draft" not in hidden
        prepared = await service.send(access, preview(posting))
        draft = prepared["action_draft"]
        assert draft["can_confirm"] and "修缮员" in draft["review"] and not prepared["world_effect"]
        confirm = MessageRequest(**base, request_id=uuid4(), draft={
            "operation": "confirm", "draft_id": draft["draft_id"], "revision": draft["revision"],
        })
        result = await service.send(access, confirm)
        assert result["world_effect"]
        await service.send(access, confirm)
        replay = repo.replay(access, world.world_id, world.branch_id, from_genesis=True)
        assert len(replay.state.work_assignments) == 1
        assert replay.state.work_assignments[0].posting_id == posting
    finally:
        database.dispose()
