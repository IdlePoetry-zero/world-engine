"""New arrivals share the opening policy without converting legacy or passive packs."""

from uuid import UUID, uuid4

import pytest
from world_engine.content.npc_autonomy_opening import add_standing_npc_reviews
from world_engine.domain.components import GoalRecord, ScheduledEventRecord
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import (
    CalendarConfig,
    StoryArrival,
    WorldEntity,
    WorldState,
)
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    NPC_PLAN_REVIEW_HANDLER_ID,
    NPC_RECURRENT_ARRIVAL_REVIEW_POLICY,
    NPC_REVIEW_DISPATCH_POLICY,
    NPC_STANDING_REVIEW_POLICY,
    npc_plan_review_schedule_id,
    schedule_npc_commitment_review,
)
from world_engine.domain.npc_plan_review_events import NpcPlanReviewResolvedEvent
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.story_nodes import (
    STORY_NODE_HANDLER,
    STORY_NODE_VERSION,
    StoryNode,
    settle_story_milestone,
)
from world_engine.rules import RuleContext, RuleEngine
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import SimulationContext


def _arrival_world(day, *, delay=None, key=False, availability=True):
    trigger, place, player = uuid4(), uuid4(), uuid4()
    actor_id = UUID("476e6342-c533-47aa-b609-33f510c33dec")
    actor = WorldEntity(
        id=actor_id,
        kind="person",
        location_id=place,
        name="Visiting restorer",
        components={
            "decision_availability": {
                "version": "decision_availability.v1",
                "windows": [{"start_second": day // 6, "duration_seconds": day // 24}],
            }
        }
        if availability
        else {},
    )
    now = 20 * day
    schedule = ScheduledEventRecord(
        id=trigger,
        due_tick=now,
        phase="observation",
        handler_id=STORY_NODE_HANDLER,
        handler_version=STORY_NODE_VERSION,
        payload=StoryNode.model_validate(
            {
                "title": "Visit",
                "visibility": "author_only",
                "fallback": {
                    "key": "welcome",
                    "effect": "occurred",
                    "summary": "A visitor arrives.",
                },
            }
        ).model_dump(mode="json"),
    )
    arrival = StoryArrival(
        trigger_id=trigger,
        actor=actor,
        goals=(GoalRecord(id=uuid4(), owner_id=actor_id, title="Restore an artifact"),)
        if delay
        else (),
        review_delay_ticks=delay,
    )
    state = WorldState(
        player_id=player,
        current_tick=now,
        calendar=CalendarConfig(day_seconds=day),
        entities={
            place: WorldEntity(id=place, name="Exhibition hall", kind="place"),
            player: WorldEntity(
                id=player, name="Visitor", kind="character", location_id=place
            ),
        },
        metadata={
            NPC_REVIEW_DISPATCH_POLICY: {
                "version": 1,
                "first_review_days": 1,
                "ordinary_interval_days": 9,
                "important_interval_days": 4,
            },
            NPC_STANDING_REVIEW_POLICY: True,
            NPC_GOAL_CHOICE_IGNITION_POLICY: True,
            "content_index": {"key_npc_ids": [str(actor.id)] if key else []},
        },
        scheduled_events=[schedule],
        story_arrivals=[arrival],
    )
    context = RuleContext(
        world_id=uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=player,
        ruleset_version="test.v1",
    )
    return state, actor, context


def _delivered(state, actor, context):
    assert actor.id not in state.entities
    (schedule,) = state.scheduled_events
    (event,) = RuleEngine().resolve_scheduled(state, schedule, context).events
    assert event.milestone.arrival_actor_ids == (actor.id,)
    after = apply_event(state, event)
    assert actor.id in after.entities
    assert state_hash(after) == state_hash(
        apply_event(WorldState.model_validate_json(state.model_dump_json()), event)
    )
    return event, after


@pytest.mark.parametrize("day", [43_200, 86_400, 108_000])
@pytest.mark.parametrize("key", [False, True])
def test_unplanned_late_arrivals_get_one_role_specific_review_in_their_local_first_day(
    day, key
):
    state, actor, context = _arrival_world(day, key=key)
    assert (
        add_standing_npc_reviews(state, world_id=context.world_id).scheduled_events
        == state.scheduled_events
    )
    with pytest.raises(InvalidEvent, match="must identify its world"):
        settle_story_milestone(state, state.scheduled_events[0], uuid4())
    event, after = _delivered(state, actor, context)
    assert event.arrival_world_id == context.world_id
    (review,) = [
        row
        for row in after.scheduled_events
        if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    ]
    assert review.id == npc_plan_review_schedule_id(context.world_id, actor.id)
    assert review.due_tick == state.current_tick + day // 6
    assert review.repeat_ticks == (4 if key else 9) * day
    assert review.payload == {"actor_id": str(actor.id), "allow_goal_less": True}
    assert not after.goals and not after.npc_plans

    present = WorldState(
        entities=state.entities | {actor.id: actor},
        player_id=state.player_id,
        metadata=state.metadata,
        calendar=state.calendar,
        current_tick=state.current_tick,
    )
    (opening,) = add_standing_npc_reviews(
        present, world_id=context.world_id
    ).scheduled_events
    assert (opening.id, opening.due_tick, opening.repeat_ticks) == (
        review.id,
        review.due_tick,
        review.repeat_ticks,
    )
    assert (
        add_standing_npc_reviews(after, world_id=context.world_id).scheduled_events
        == after.scheduled_events
    )


@pytest.mark.parametrize(
    "flag",
    [
        NPC_GOAL_CHOICE_IGNITION_POLICY,
        NPC_REVIEW_DISPATCH_POLICY,
        NPC_STANDING_REVIEW_POLICY,
        NPC_RECURRENT_ARRIVAL_REVIEW_POLICY,
    ],
)
def test_no_implicit_arrival_review_if_author_did_not_enable_personal_initiative(flag):
    state, actor, context = _arrival_world(86_400)
    passive = state.model_copy(update={"metadata": state.metadata | {flag: False}})
    event, after = _delivered(passive, actor, context)
    assert event.arrival_world_id is None
    assert not any(
        row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID for row in after.scheduled_events
    )


def test_authored_delay_precedes_dispatch_and_legacy_one_shot_replays_without_new_cadence():
    day = 54_000
    delay = 11 * day + 700
    state, actor, context = _arrival_world(day, delay=delay, availability=False)
    _, enrolled = _delivered(state, actor, context)
    _, legacy = _delivered(state.model_copy(update={"metadata": {}}), actor, context)
    (current,) = [
        row
        for row in enrolled.scheduled_events
        if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    ]
    (historic,) = [
        row
        for row in legacy.scheduled_events
        if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    ]
    assert current.due_tick == historic.due_tick == state.current_tick + delay
    assert historic.repeat_ticks is None and historic.max_runs == 1
    assert current.repeat_ticks == 9 * day


@pytest.mark.parametrize("day", [43_200, 64_800, 86_400])
def test_short_and_long_world_advances_find_the_same_local_checks_and_scheduled_fallback(
    day,
):
    base, actor, context = _arrival_world(day)
    base = base.model_copy(
        update={
            "metadata": base.metadata
            | {
                NPC_REVIEW_DISPATCH_POLICY: {
                    "version": 1,
                    "first_review_days": 1,
                    "interval_days": 2,
                    "no_candidate_fallback_every": 4,
                }
            }
        }
    )
    sim = SimulationEngine()
    through = base.current_tick + 7 * day

    def advance(span):
        state, reviews = base, []
        for version in range(48):
            target = min(through, state.current_tick + span)
            ctx = SimulationContext(
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=uuid4(),
                state_version=version,
                world_seed="late-arrival",
            )
            plan = WorldAdvancePlan(started_tick=state.current_tick, target_tick=target)
            frame = sim.plan_window(state, plan, ctx)
            for event in frame.events:
                state = apply_event(state, event)
                if isinstance(event, NpcPlanReviewResolvedEvent):
                    assert event.actor_id == actor.id and event.outcome == "skipped"
                    assert event.reason == "npc_review_no_actionable_opportunity"
                    assert event.opportunity_candidate_count == 0
                    reviews.append(event.at_tick)
            if frame.decision_requests:
                (decision,) = frame.decision_requests
                assert (
                    decision.kind == "npc.plan_review" and decision.actor_id == actor.id
                )
                return reviews, decision.at_tick, state_hash(state)
            assert state.current_tick < through
        raise AssertionError("The bounded review opportunity never arrived.")

    short = advance(day // 2)
    assert short == advance(7 * day)
    first = base.current_tick + day // 6
    assert short[0] == [first, first + 2 * day, first + 4 * day]
    assert short[1] == first + 6 * day


@pytest.mark.parametrize("delay", [None, 1])
@pytest.mark.parametrize("window", [False, True])
def test_clock_end_only_enrolls_a_visitor_if_there_is_a_real_remaining_window(
    delay, window
):
    state, actor, context = _arrival_world(86_400, delay=delay, availability=window)
    last = 2**63 - 1
    at_end = state.model_copy(
        update={
            "current_tick": last - 1,
            "scheduled_events": [
                state.scheduled_events[0].model_copy(update={"due_tick": last - 1})
            ],
        }
    )
    _, arrival = _delivered(at_end, actor, context)
    reviews = [
        row
        for row in arrival.scheduled_events
        if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
    ]
    if window:
        assert not reviews
        assert (
            schedule_npc_commitment_review(arrival, context.world_id, actor.id, last)
            is None
        )
    else:
        (review,) = reviews
        assert (
            review.due_tick == last
            and review.max_runs == 1
            and review.repeat_ticks is None
        )
    assert (
        add_standing_npc_reviews(arrival, world_id=context.world_id).scheduled_events
        == arrival.scheduled_events
    )
