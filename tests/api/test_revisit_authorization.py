"""Replay actual scene boundaries before making a targeted inquiry."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication
from world_engine.application.worlds import WorldApplication
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.models import (
    AccessScope,
    CommandEnvelope,
    EntityCreatedEvent,
    EntityFieldChangedEvent,
    NewWorld,
    TimeAdvancedEvent,
    WorldEntity,
    WorldState,
)
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RuleContext
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


@pytest.fixture
def repository(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'revisit.db').as_posix()}")
    db.create_schema()
    try:
        yield WorldRepository(db)
    finally:
        db.dispose()


async def test_person_change_must_be_visible_on_this_branch_and_crowds_do_not_hide_the_only_item(
    repository,
):
    user = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    actor, neighbor, home, hill, outbound, inbound = [uuid4() for _ in range(6)]

    def place(origin, dest, route):
        return WorldEntity(
            id=origin,
            name="集散点",
            kind="place",
            components={
                "place": {
                    "routes": [
                        {
                            "route_id": str(route),
                            "from_place_id": str(origin),
                            "to_place_id": str(dest),
                            "travel_ticks": 5,
                        }
                    ]
                }
            },
        )

    state = WorldState(
        player_id=actor,
        entities={
            home: place(home, hill, outbound),
            hill: place(hill, home, inbound),
            actor: WorldEntity(id=actor, kind="character", name="我", location_id=home),
            neighbor: WorldEntity(
                id=neighbor, kind="character", name="旧称", location_id=home
            ),
        },
    )
    initial = repository.create_world(
        user, NewWorld(title="Independent returns", state=state)
    )
    world, branch = initial.world.world_id, initial.branch.branch_id
    worlds = WorldApplication(repository, None)
    service = ConversationApplication(worlds, None, None)

    def head(which):
        return repository.read_world(user, world, which)

    def commit(which, *events):
        repository.commit_command(
            user,
            world,
            which,
            CommandEnvelope(
                command_id=uuid4(),
                actor_id=actor,
                idempotency_key=str(uuid4()),
                command_type="test.visit",
                expected_state_version=head(which).branch.state_version,
            ),
            list(events),
        )

    def travel(which, leaving):
        start = head(which).state.current_tick
        commit(
            which,
            TimeAdvancedEvent(to_tick=start + 5),
            MovementCompletedEvent(
                actor_id=actor,
                route_id=outbound if leaving else inbound,
                from_place_id=home if leaving else hill,
                to_place_id=hill if leaving else home,
                started_tick=start,
                arrived_tick=start + 5,
            ),
        )

    def newcomer(name, kind="character", hidden=False):
        return EntityCreatedEvent(
            entity=WorldEntity(
                id=uuid4(),
                kind=kind,
                name=name,
                location_id=home,
                components={"hidden": hidden},
            )
        )

    travel(branch, True)
    twin = repository.fork(
        user, world, branch, head(branch).last_seq, "同一起点"
    ).branch_id
    commit(
        branch,
        EntityFieldChangedEvent(entity_id=neighbor, field_name="name", value="新称"),
        *(newcomer(f"旅客{n}") for n in range(26)),
        newcomer("一幅画", "item"),
        newcomer("秘密旅人", hidden=True),
        newcomer("秘密物品", "item", True),
    )
    travel(branch, False)
    travel(twin, False)
    calls = []

    class Capture:
        async def generate(self, _scope, request):
            calls.append(json.loads(request.messages[-1].content))
            return SimpleNamespace(
                normalized_output={
                    "target_id": None,
                    "clarification": "控制样本，止于确认。",
                }
            )

    dispatcher = RulesActionDispatcher(
        repository, Capture(), None, ACTION_INTENT_ADAPTER, RuleContext
    )

    def message(view, **fields):
        return MessageRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            actor_id=actor,
            branch_id=view.branch.branch_id,
            expected_state_version=str(view.branch.state_version),
            world_id=world,
            **fields,
        )

    async def ask(which):
        view = head(which)
        req = message(
            view,
            text="你最近过得怎样？",
            mode="roleplay",
            dialogue_target_id=neighbor,
            dialogue_context_kind="continuity",
            dialogue_context_id=str(neighbor),
        )
        answer = await dispatcher._dialogue(user, view, req, view.branch.state_version)
        assert answer["kind"] == "clarification" and not answer["world_effect"]
        assert head(which).state_hash == view.state_hash
        return answer

    changed, unchanged = head(branch), head(twin)
    for view in (changed, unchanged):
        assert (
            repository.replay(
                user, world, view.branch.branch_id, from_genesis=True
            ).state_hash
            == view.state_hash
        )
        current = worlds.player_projection_for_view(user, view, actor)
        comparison = current["scene_continuity"]["scene_comparison"]
        window = current["scene_continuity"]["return_window"]
        assert (window["departure_tick"], window["arrival_tick"]) == ("0", "10")
        assert (
            current["scene_revisit"]["departure_event_id"]
            == window["departure_event_id"]
        )
        request = message(view, mode="ask_gm", scene_observation=True, text="观察")
        seen = service._observe_scene(user, view, request)
        assert seen["world_effect"] is False and seen["context_tick"] == "10"
        assert "秘密" not in seen["content"] and "秘密" not in str(comparison)
        if view is changed:
            assert comparison["omitted_counts"]["newly_visible_people"] == 2
            assert len(comparison["newly_visible_items"]) == 1
            assert (
                "另有 18 条人物变化" in seen["content"]
                and "一幅画，这次能在这里看到" in seen["content"]
            )
            assert str(neighbor) in seen["references"] and "新称" in seen["content"]
        else:
            assert not comparison.get("changes") and not comparison.get(
                "omitted_counts"
            )
            assert "新称" not in seen["content"] and "一幅画" not in seen["content"]
        assert head(view.branch.branch_id).state_hash == view.state_hash

    assert "持续事项已失效" in (await ask(twin))["content"]
    assert not calls
    assert "控制样本" in (await ask(branch))["content"]
    assert len(calls) == 1 and calls[0]["selected_recipient"] == str(neighbor)
    assert [row["id"] for row in calls[0]["present"]] == [str(neighbor)]
    assert "秘密" not in str(calls)

    # The latest departure supersedes the first one. Both visits now see the
    # same name, so replaying the old change link must stop before any model.
    travel(branch, True)
    travel(branch, False)
    assert "持续事项已失效" in (await ask(branch))["content"]
    assert len(calls) == 1
    last = worlds.player_projection_for_view(user, head(branch), actor)[
        "scene_continuity"
    ]
    assert (
        last["return_window"]["departure_tick"],
        last["return_window"]["arrival_tick"],
    ) == ("10", "20")
    assert "changes" not in last["scene_comparison"]


@pytest.mark.parametrize("source", ["continuity", "followup"])
async def test_same_clue_does_not_reach_prior_holder_after_object_transfer_or_loss_of_visibility(
    repository, source
):
    from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION

    user = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    actor, first, second, place, item, creation = [uuid4() for _ in range(6)]
    clue = f"artifact:{item}"
    calls = []

    class Capture:
        async def generate(self, _scope, req):
            calls.append(json.loads(req.messages[-1].content))
            return SimpleNamespace(
                normalized_output={"target_id": None, "clarification": "控制样本。"}
            )

    dispatcher = RulesActionDispatcher(
        repository, Capture(), None, ACTION_INTENT_ADAPTER, RuleContext
    )
    worlds = WorldApplication(repository, None)

    def scenario(holder, hidden=False):
        artifact = {
            "holder_id": str(holder),
            "origin_event_id": str(creation),
            "created_tick": 0,
            "tracking_version": ARTIFACT_TRACKING_VERSION,
        }
        if holder == second:
            artifact.update(last_transfer_event_id=str(uuid4()), updated_tick=5)
        state = WorldState(
            current_tick=10,
            player_id=actor,
            entities={
                place: WorldEntity(id=place, name="茶室", kind="place"),
                actor: WorldEntity(
                    id=actor, name="玩家", kind="character", location_id=place
                ),
                first: WorldEntity(
                    id=first, name="同行者", kind="character", location_id=place
                ),
                second: WorldEntity(
                    id=second, name="同行者", kind="character", location_id=place
                ),
                item: WorldEntity(
                    id=item,
                    name="画",
                    kind="item",
                    location_id=place,
                    components={
                        "hidden": hidden,
                        "narrative_artifact": artifact,
                    },
                ),
            },
        )
        created = repository.create_world(user, NewWorld(title="Custody", state=state))
        return repository.read_world(
            user, created.world.world_id, created.branch.branch_id
        )

    async def ask(view, target):
        req = MessageRequest(
            request_id=uuid4(),
            session_id=uuid4(),
            actor_id=actor,
            branch_id=view.branch.branch_id,
            expected_state_version="0",
            world_id=view.world.world_id,
            mode="roleplay",
            text="能说说那幅画吗？",
            dialogue_target_id=target,
            dialogue_context_kind=source,
            dialogue_context_id=clue,
        )
        answer = await dispatcher._dialogue(user, view, req, 0)
        assert not answer["world_effect"]
        assert (
            repository.read_world(user, req.world_id, req.branch_id).state_hash
            == view.state_hash
        )
        return answer["content"]

    opening = scenario(first)
    after = scenario(second)
    hidden = scenario(second, hidden=True)
    for view, holder in ((opening, first), (after, second)):
        projection = worlds.player_projection_for_view(user, view, actor)
        (followup,) = projection["scene_followups"]
        assert followup["id"] == clue and followup["person_id"] == str(holder)
        (topic,) = projection["scene_continuity"]["continuing_matters"]
        assert topic["id"] == clue and topic["people"][0]["id"] == str(holder)
    assert "失效" in await ask(after, first)
    assert "失效" in await ask(hidden, second)
    assert not calls
    shielded = worlds.player_projection_for_view(user, hidden, actor)
    assert (
        not shielded["scene_followups"]
        and not shielded["scene_continuity"]["continuing_matters"]
    )
    assert str(item) not in str(shielded)
    assert "控制样本" in await ask(after, second)
    assert len(calls) == 1 and calls[0]["selected_recipient"] == str(second)
    assert [row["id"] for row in calls[0]["present"]] == [str(second)]
