from uuid import uuid4

import pytest

from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.worlds import WorldApplication
from world_engine.domain.async_letters import AsyncLetterRecord, metadata_with_async_letters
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


@pytest.mark.parametrize("already_delivered", [False, True])
async def test_private_letter_read_and_reply_scene_actions_preview_confirm_replay_without_model(tmp_path, already_delivered):
    sender, recipient, observer, place, sender_place = (uuid4() for _ in range(5))
    letter_id = uuid4()
    original = AsyncLetterRecord(
        letter_id=letter_id,
        sender_id=sender,
        sender_name="邵文",
        recipient_id=recipient,
        origin_place_id=place,
        delivery_method="local_pickup",
        delivery_place_id=place,
        text="底片已经显影完成，请你到修理棚取走。",
        sent_tick=100,
        delivered_tick=100 if already_delivered else None,
        last_event_id=uuid4(),
    )
    state = WorldState(
        player_id=recipient,
        current_tick=120,
        entities={
            sender: WorldEntity(id=sender, kind="character", name="邵文", location_id=sender_place),
            recipient: WorldEntity(id=recipient, kind="character", name="安宁", location_id=place),
            observer: WorldEntity(id=observer, kind="character", name="唐梨", location_id=place),
            place: WorldEntity(id=place, kind="place", name="修理棚"),
            sender_place: WorldEntity(id=sender_place, kind="place", name="照相馆"),
        },
        metadata=metadata_with_async_letters({}, [original]),
    )
    database = Database(f"sqlite:///{(tmp_path / 'letters.db').as_posix()}")
    try:
        database.create_schema()
        repo = WorldRepository(database)
        access = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        world = NewWorld(title="私人信件场景动作", state=state)
        repo.create_world(access, world)
        service = ConversationApplication(
            WorldApplication(repo, None), None,
            ConversationStore(OperationsStore(tmp_path / "letter-ops.db")),
        )
        service.actions = RulesActionDispatcher(repo, None, RuleEngine(), ACTION_INTENT_ADAPTER, RuleContext)

        def request(action, operation, version, text):
            return MessageRequest(
                world_id=world.world_id,
                branch_id=world.branch_id,
                session_id=session_id,
                actor_id=recipient,
                expected_state_version=str(version),
                mode="action",
                text=text,
                request_id=uuid4(),
                draft={"operation": operation},
                **({"scene_action": action} if action is not None else {}),
            )

        session_id = uuid4()

        async def confirm_scene_action(action, version, text):
            prepared = await service.send(access, request(action, "prepare", version, text))
            draft = prepared["action_draft"]
            assert draft["can_confirm"] and not prepared["world_effect"]
            confirmation = MessageRequest(
                world_id=world.world_id,
                branch_id=world.branch_id,
                session_id=session_id,
                actor_id=recipient,
                expected_state_version=str(version),
                mode="action",
                text="确认",
                request_id=uuid4(),
                draft={"operation": "confirm", "draft_id": draft["draft_id"], "revision": draft["revision"]},
            )
            return await service.send(access, confirmation)

        version = 0
        if not already_delivered:
            pickup = await confirm_scene_action({
                "kind": "async_letter", "letter_id": str(letter_id), "operation": "pickup",
            }, version, "领取来信")
            assert pickup["world_effect"] and "尚未阅读" in pickup["content"]
            collected = repo.read_world(access, world.world_id, world.branch_id)
            envelope = collected.state.async_letters[0]
            assert envelope.delivered_tick == 120 and envelope.read_tick is None
            assert envelope.reply_letter_id is None
            version = collected.branch.state_version

        read = await confirm_scene_action({
            "kind": "async_letter", "letter_id": str(letter_id), "operation": "read",
        }, version, "阅读这封信")
        assert read["world_effect"]
        assert "已读" in read["content"]
        after_read = repo.read_world(access, world.world_id, world.branch_id)
        read_letter = after_read.state.async_letters[0]
        assert read_letter.read_tick == 120
        assert read_letter.reply_letter_id is None

        reply = await confirm_scene_action({
            "kind": "async_letter", "letter_id": str(letter_id), "operation": "reply",
            "reply_text": "我收到信了，马上过去。",
        }, after_read.branch.state_version, "回信")
        assert reply["world_effect"]
        assert "回信" in reply["content"]
        replay = repo.replay(access, world.world_id, world.branch_id, from_genesis=True)
        parent = next(row for row in replay.state.async_letters if row.letter_id == letter_id)
        reply_letter = next(row for row in replay.state.async_letters if row.reply_to_letter_id == letter_id)
        assert parent.read_tick == 120 and parent.reply_letter_id == reply_letter.letter_id
        assert reply_letter.text == "我收到信了，马上过去。"
        assert reply_letter.delivered_tick is None
    finally:
        database.dispose()
