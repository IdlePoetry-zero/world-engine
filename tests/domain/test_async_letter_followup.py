from __future__ import annotations

from uuid import uuid4

from world_engine.domain.async_letters import (
    ASYNC_LETTER_FOLLOWUP_HANDLER,
    AsyncLetterRecord,
    async_letter_followup_schedule_id,
    dialogue_correspondence,
    metadata_with_async_letters,
    plan_async_letter_followup_opportunity,
    project_async_letters_for_actor,
)
from world_engine.application.mail_context import npc_private_letter_context
from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    PlaceComponent,
    PlaceRoute,
    RoutineMobilityCadence,
    RoutineMobilityComponent,
    ScheduledEventRecord,
)
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.models import TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import AsyncLetterIntent, MoveIntent, RuleContext
from world_engine.rules.engine import RuleEngine


def _world(*, living: bool = True, recipient_is_player: bool = False):
    world_id, branch_id = uuid4(), uuid4()
    place_a, place_b, sender_id, recipient_id, player_id = (uuid4() for _ in range(5))
    route_id, delivery_id, letter_id = uuid4(), uuid4(), uuid4()
    entities = {
        str(place_a): {
            "id": str(place_a), "kind": "place", "name": "修理棚",
            "components": {"place": PlaceComponent().model_dump(mode="json")},
        },
        str(place_b): {
            "id": str(place_b), "kind": "place", "name": "照相館",
            "components": {"place": PlaceComponent(routes=[PlaceRoute(
                route_id=route_id, from_place_id=place_b, to_place_id=place_a, travel_ticks=600,
            )]).model_dump(mode="json")},
        },
        str(sender_id): {"id": str(sender_id), "kind": "character", "name": "邵文", "location_id": str(place_a)},
        str(recipient_id): {
            "id": str(recipient_id), "kind": "character", "name": "安寧", "location_id": str(place_b),
            "components": {"capabilities": {"grants": ["world.travel"], "restrictions": []}},
        },
        str(player_id): {"id": str(player_id), "kind": "character", "name": "玩家", "location_id": str(place_b)},
    }
    if recipient_is_player:
        player_id = recipient_id
    metadata = {"living_world_tier_promotion_policy": "living_world_tiers.v1"} if living else {}
    letter = AsyncLetterRecord(
        letter_id=letter_id,
        sender_id=sender_id,
        sender_name="邵文",
        recipient_id=recipient_id,
        origin_place_id=place_b,
        delivery_method="local_pickup",
        delivery_place_id=place_a,
        text="到了修理棚請來找我。",
        sent_tick=900,
        last_event_id=delivery_id,
    )
    state = WorldState.model_validate({
        "player_id": str(player_id),
        "current_tick": 1_000,
        "entities": entities,
        "metadata": metadata_with_async_letters(metadata, [letter]),
    })
    return world_id, branch_id, state, recipient_id, place_a, route_id, delivery_id, letter_id


def test_dialogue_recalls_only_own_outgoing_or_read_letters_with_the_other_speaker():
    _, _, state, recipient, *_ = _world()
    letter, = state.async_letters
    sender = letter.sender_id
    assert dialogue_correspondence(state, sender, recipient) == [{"direction": "sent", "text": letter.text}]
    assert not dialogue_correspondence(state, recipient, sender)
    assert not dialogue_correspondence(state, sender, state.player_id)
    for read_tick in (None, state.current_tick):
        delivered = letter.model_copy(update={"delivered_tick": state.current_tick, "read_tick": read_tick})
        updated = state.model_copy(update={"metadata": metadata_with_async_letters(state.metadata, [delivered])})
        expected = [] if read_tick is None else [{"direction": "received_and_read", "text": letter.text}]
        assert dialogue_correspondence(updated, recipient, sender) == expected


def test_npc_arrival_schedules_one_private_followup_at_normal_tier_cadence():
    world_id, branch_id, state, recipient_id, place_a, route_id, _, letter_id = _world()
    result = RuleEngine().evaluate(
        state,
        MoveIntent(destination_id=place_a, route_id=route_id),
        RuleContext(
            world_id=world_id, branch_id=branch_id, actor_id=recipient_id,
            command_id=uuid4(), ruleset_version="1.0.0",
        ),
    )

    opportunity_events = [
        event for event in result.events
        if event.type == "core.async_letter_followup_opportunity_scheduled.v1"
    ]
    assert len(opportunity_events) == 1, (result.outcome, [event.type for event in result.events])
    assert result.events.index(opportunity_events[0]) > next(
        index for index, event in enumerate(result.events)
        if isinstance(event, MovementCompletedEvent)
    )

    replayed = state
    for event in result.events:
        replayed = apply_event(replayed, event)
    schedule = next(row for row in replayed.scheduled_events if row.id == async_letter_followup_schedule_id(letter_id))
    assert schedule.handler_id == ASYNC_LETTER_FOLLOWUP_HANDLER
    assert schedule.payload == {"actor_id": str(recipient_id), "allow_group_scene": False}
    assert schedule.due_tick == replayed.current_tick + replayed.calendar.day_seconds * 30
    assert schedule.due_tick > replayed.current_tick
    assert state_hash(replayed) == state_hash(_replay(state, result.events))


def test_player_reply_schedules_the_letter_author_for_a_later_normal_beat():
    world_id, branch_id, state, _, place_a, _, _, _ = _world()
    player_id = state.player_id
    assert player_id is not None
    parent = state.async_letters[0].model_copy(update={
        "recipient_id": player_id,
        "delivery_place_id": place_a,
        "delivered_tick": state.current_tick,
    })
    entities = dict(state.entities)
    entities[player_id] = entities[player_id].model_copy(update={"location_id": place_a})
    state = WorldState.model_validate({
        **state.model_dump(mode="json"),
        "entities": {str(key): value.model_dump(mode="json") for key, value in entities.items()},
        "metadata": metadata_with_async_letters(state.metadata, [parent]),
    })

    result = RuleEngine().evaluate(
        state,
        AsyncLetterIntent(operation="reply", letter_id=parent.letter_id, reply_text="我收到了，稍后到修理棚找你。"),
        RuleContext(
            world_id=world_id, branch_id=branch_id, actor_id=player_id,
            command_id=uuid4(), ruleset_version="1.0.0",
        ),
    )
    assert result.outcome.status == "succeeded"
    followup, = [event for event in result.events if event.type == "core.async_letter_followup_opportunity_scheduled.v1"]
    assert followup.actor_id == parent.sender_id

    replayed = _replay(state, result.events)
    schedule = next(row for row in replayed.scheduled_events if row.id == followup.schedule.id)
    assert schedule.due_tick == state.current_tick + state.calendar.day_seconds * 30
    assert schedule.due_tick > state.current_tick
    reply, = [row for row in replayed.async_letters if row.reply_to_letter_id == parent.letter_id]
    assert reply.origin_place_id == place_a
    assert reply.delivery_place_id == place_a
    assert reply.delivered_tick == state.current_tick


def test_pending_letter_is_a_sealed_pickup_notice_only_at_its_real_place():
    _, _, state, recipient_id, place_a, *_ = _world()
    assert project_async_letters_for_actor(state, recipient_id) == []

    entities = dict(state.entities)
    entities[recipient_id] = entities[recipient_id].model_copy(update={"location_id": place_a})
    present = state.model_copy(update={"entities": entities})
    envelope, = project_async_letters_for_actor(present, recipient_id)
    assert envelope["delivery_status"] == "available_for_pickup"
    assert envelope["can_pickup"] is True
    assert envelope["can_read"] is False
    assert "text" not in envelope

    context, = build_open_action_context(present, recipient_id)["private_letters"]
    assert context["letter_id"] == envelope["letter_id"]
    assert context["sealed"] is True
    assert "text" not in context


def test_pickup_on_an_existing_place_delivers_without_reading_or_moving_and_replays():
    world_id, branch_id, state, recipient_id, place_a, _, _, letter_id = _world()
    entities = dict(state.entities)
    entities[recipient_id] = entities[recipient_id].model_copy(update={"location_id": place_a})
    present = state.model_copy(update={"entities": entities})

    result = RuleEngine().evaluate(
        present,
        AsyncLetterIntent(operation="pickup", letter_id=letter_id),
        RuleContext(
            world_id=world_id, branch_id=branch_id, actor_id=recipient_id,
            command_id=uuid4(), ruleset_version="1.0.0",
        ),
    )
    assert result.outcome.status == "succeeded"
    assert result.events[0].operation == "pickup"
    replayed = _replay(present, result.events)
    letter, = replayed.async_letters
    assert letter.delivered_tick == replayed.current_tick
    assert letter.read_tick is None and letter.reply_letter_id is None
    assert replayed.entities[recipient_id].location_id == place_a

    npc_letter, = build_open_action_context(replayed, recipient_id)["private_letters"]
    assert npc_letter["can_read"] is True
    assert npc_letter["sealed"] is True
    assert "text" not in npc_letter

    read = RuleEngine().evaluate(
        replayed,
        AsyncLetterIntent(operation="read", letter_id=letter_id),
        RuleContext(
            world_id=world_id, branch_id=branch_id, actor_id=recipient_id,
            command_id=uuid4(), ruleset_version="1.0.0",
        ),
    )
    after_read = _replay(replayed, read.events)
    read_context, = build_open_action_context(after_read, recipient_id)["private_letters"]
    assert read_context["text"] == letter.text
    assert read_context["read_tick"] == str(after_read.current_tick)


def test_sent_letter_offers_an_optional_return_address_check_without_revealing_reply():
    world_id, branch_id, state, recipient_id, place_a, _, _, letter_id = _world()
    letter = state.async_letters[0].model_copy(update={
        "origin_place_id": place_a,
        "delivery_place_id": state.entities[recipient_id].location_id,
        "delivered_tick": state.current_tick,
        "read_tick": state.current_tick,
        "revision": 2,
    })
    pickup_place_id = letter.delivery_place_id
    sender_id = letter.sender_id
    intermediate_id = uuid4()
    first_route_id, second_route_id = uuid4(), uuid4()
    routine_window = DailyRoutineWindow(
        window_id=uuid4(), start_second=3600, duration_seconds=1800,
        activity="socialize", place_id=pickup_place_id,
    )
    entities = dict(state.entities)
    entities[place_a] = entities[place_a].model_copy(update={
        "components": {
            **entities[place_a].components,
            "place": PlaceComponent(routes=[PlaceRoute(
                route_id=first_route_id, from_place_id=place_a,
                to_place_id=intermediate_id, travel_ticks=300,
            )]).model_dump(mode="json"),
        },
    })
    entities[intermediate_id] = WorldEntity(
        id=intermediate_id, kind="place", name="中继站",
        components={"place": PlaceComponent(routes=[PlaceRoute(
            route_id=second_route_id, from_place_id=intermediate_id,
            to_place_id=pickup_place_id, travel_ticks=300,
        )]).model_dump(mode="json")},
    )
    sender = entities[sender_id]
    entities[sender_id] = sender.model_copy(update={
        "components": {
            **sender.components,
            "capabilities": {"grants": ["world.travel"], "restrictions": []},
            "daily_routine": DailyRoutineComponent(windows=[routine_window]).model_dump(mode="json"),
            "routine_mobility": RoutineMobilityComponent(
                cadences={routine_window.window_id: RoutineMobilityCadence(every_days=4)},
            ).model_dump(mode="json"),
        },
    })
    reply_id = uuid4()
    pending_reply = AsyncLetterRecord(
        letter_id=reply_id, sender_id=recipient_id, sender_name="安宁",
        recipient_id=sender_id, origin_place_id=pickup_place_id, delivery_method="local_pickup",
        delivery_place_id=pickup_place_id, text="私密回信正文不能被寄信人提前看到。",
        sent_tick=state.current_tick, reply_to_letter_id=letter_id, last_event_id=uuid4(),
    )
    parent = letter.model_copy(update={
        "reply_letter_id": reply_id,
        "revision": letter.revision + 1,
    })
    state = state.model_copy(update={
        "entities": entities,
        "metadata": metadata_with_async_letters(state.metadata, [parent, pending_reply]),
    })

    context = build_open_action_context(state, sender_id)
    opportunity, = context["mail_check_opportunities"]
    assert opportunity["known_pickup_place_id"] == str(pickup_place_id)
    assert opportunity["reply_status"] == "unknown_until_checked"
    assert opportunity["next_step"]["to_place_id"] == str(intermediate_id)
    assert [segment["to_place_id"] for segment in opportunity["route_plan"]] == [
        str(intermediate_id), str(pickup_place_id),
    ]
    assert opportunity["routine_visits"] == [{
        "activity": "socialize", "every_days": 4, "phase_day": 0,
    }]
    assert "私密回信正文不能被寄信人提前看到" not in str(context)
    own_letter, = context["private_letters"]
    assert own_letter["reply_received"] is False
    assert "reply_text" not in own_letter


def test_npc_mail_context_does_not_leak_delivered_unread_reply_through_parent_letter():
    _, _, state, recipient_id, place_a, _, _, letter_id = _world()
    parent = state.async_letters[0].model_copy(update={
        "delivered_tick": state.current_tick,
        "read_tick": state.current_tick,
        "reply_letter_id": uuid4(),
        "revision": 4,
    })
    reply = AsyncLetterRecord(
        letter_id=parent.reply_letter_id,
        sender_id=recipient_id,
        sender_name="安宁",
        recipient_id=parent.sender_id,
        origin_place_id=place_a,
        delivery_method="registered_contact",
        delivery_channel="local-post",
        text="DELIVERED_UNREAD_REPLY_BODY_SENTINEL",
        sent_tick=state.current_tick,
        delivered_tick=state.current_tick,
        reply_to_letter_id=letter_id,
        last_event_id=uuid4(),
    )
    state = state.model_copy(update={
        "metadata": metadata_with_async_letters(state.metadata, [parent, reply]),
    })

    context = npc_private_letter_context(state, parent.sender_id)

    parent_row = next(row for row in context if row["letter_id"] == str(parent.letter_id))
    reply_row = next(row for row in context if row["letter_id"] == str(reply.letter_id))
    assert parent_row["reply_received"] is True
    assert "reply_text" not in parent_row
    assert reply_row["sealed"] is True and reply_row["can_read"] is True
    assert "text" not in reply_row
    assert reply.text not in str(context)


def test_followup_is_not_scheduled_for_nonliving_world_player_or_existing_beat():
    world_id, branch_id, state, recipient_id, _, _, delivery_id, letter_id = _world(living=False)
    letter = state.async_letters[0].model_copy(update={"delivered_tick": state.current_tick})
    args = dict(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(), ruleset_version="1.0.0",
        delivery_event_id=delivery_id,
    )
    assert plan_async_letter_followup_opportunity(state, letter, **args) is None

    live = state.model_copy(update={
        "metadata": {"living_world_tier_promotion_policy": "living_world_tiers.v1"},
        "player_id": recipient_id,
    })
    assert plan_async_letter_followup_opportunity(live, letter, **args) is None

    _, _, live, recipient_id, _, _, _, _ = _world()
    current_beat = ScheduledEventRecord(
        id=uuid4(), due_tick=live.current_tick + 10, phase="decision",
        handler_id=ASYNC_LETTER_FOLLOWUP_HANDLER, handler_version="1.0.0",
        payload={"actor_id": str(recipient_id), "allow_group_scene": False},
    )
    live = live.model_copy(update={"scheduled_events": [current_beat]})
    delivered_letter = live.async_letters[0].model_copy(update={"delivered_tick": live.current_tick})
    assert plan_async_letter_followup_opportunity(live, delivered_letter, **args) is None


def test_historical_movement_replay_keeps_old_delivery_behavior_without_new_wake_event():
    world_id, branch_id, state, recipient_id, place_a, route_id, delivery_id, _ = _world()
    arrived_tick = state.current_tick + 600
    movement = MovementCompletedEvent(
        event_id=delivery_id,
        actor_id=recipient_id,
        route_id=route_id,
        from_place_id=state.entities[recipient_id].location_id,
        to_place_id=place_a,
        started_tick=state.current_tick,
        arrived_tick=arrived_tick,
    )
    at_arrival = apply_event(state, TimeAdvancedEvent(to_tick=arrived_tick))
    legacy = apply_event(at_arrival, movement)
    assert legacy.async_letters[0].delivered_tick == arrived_tick
    assert not any(row.handler_id == ASYNC_LETTER_FOLLOWUP_HANDLER for row in legacy.scheduled_events)


def _replay(state: WorldState, events):
    replayed = state
    for event in events:
        replayed = apply_event(replayed, event)
    return replayed
