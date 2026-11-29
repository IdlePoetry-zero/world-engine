from __future__ import annotations

from uuid import uuid4

from world_engine.domain.components import GoalRecord, DecisionAvailabilityComponent
from world_engine.domain.decision_availability import next_decision_available_tick
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plan_review import build_npc_plan_review_schedule

_DAY = 86_400


def _night_actor():
    actor_id = uuid4()
    actor = WorldEntity(
        id=actor_id,
        kind="character",
        name="Mystia",
        components={
            "decision_availability": {
                "version": "decision_availability.v1",
                "windows": [
                    {"start_second": 0, "duration_seconds": 6 * 3_600},
                    {"start_second": 18 * 3_600, "duration_seconds": 6 * 3_600},
                ],
            },
        },
    )
    state = WorldState(
        entities={actor_id: actor},
        goals=[GoalRecord(id=uuid4(), owner_id=actor_id, title="Explore after dusk")],
    )
    return actor_id, state


def test_night_availability_moves_a_0645_review_to_evening():
    actor_id, state = _night_actor()
    world_id = uuid4()
    schedule = build_npc_plan_review_schedule(state, world_id, actor_id, 6 * 3_600 + 45 * 60)

    assert schedule.due_tick == 18 * 3_600


def test_recurring_night_reviews_preserve_the_allowed_time_and_legacy_time():
    actor_id, state = _night_actor()
    world_id = uuid4()
    schedule = build_npc_plan_review_schedule(
        state, world_id, actor_id, 6 * 3_600 + 45 * 60,
        repeat_ticks=14 * _DAY, max_runs=3,
    )
    legacy_actor_id = uuid4()
    legacy_state = WorldState(
        entities={legacy_actor_id: WorldEntity(id=legacy_actor_id, kind="character", name="Ari")},
        goals=[GoalRecord(id=uuid4(), owner_id=legacy_actor_id, title="A legacy review")],
    )
    legacy_schedule = build_npc_plan_review_schedule(
        legacy_state, world_id, legacy_actor_id, 6 * 3_600 + 45 * 60,
    )

    assert schedule.due_tick == 18 * 3_600
    assert schedule.repeat_ticks == 14 * _DAY
    assert legacy_schedule.due_tick == 6 * 3_600 + 45 * 60


def test_decision_availability_keeps_an_in_window_due_tick():
    component = DecisionAvailabilityComponent.model_validate({
        "windows": [
            {"start_second": 0, "duration_seconds": 6 * 3_600},
            {"start_second": 18 * 3_600, "duration_seconds": 6 * 3_600},
        ],
    })

    assert next_decision_available_tick(component, 21 * 3_600, _DAY) == 21 * 3_600
