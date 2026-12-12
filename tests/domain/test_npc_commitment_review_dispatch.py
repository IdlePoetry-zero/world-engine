from __future__ import annotations

from uuid import uuid4

from world_engine.domain.components import GoalRecord, ScheduledEventRecord
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_PLAN_REVIEW_HANDLER_ID,
    NPC_REVIEW_DISPATCH_POLICY,
    build_npc_plan_review_schedule,
    npc_plan_review_request_id,
    npc_review_dispatch_settings,
    schedule_npc_commitment_review,
    validate_npc_plan_review_schedule,
)
from world_engine.domain.npc_plan_review_events import (
    NpcPlanReviewResolvedEvent,
    apply_npc_plan_review_resolved,
    npc_plan_review_event_id,
)

_DAY = 86_400


def _state(*, dispatch: bool, availability: bool = False):
    actor_id, player_id = uuid4(), uuid4()
    components = {}
    if availability:
        components["decision_availability"] = {
            "version": "decision_availability.v1",
            "windows": [{"start_second": 8 * 3_600, "duration_seconds": 3_600}],
        }
    actor = WorldEntity(
        id=actor_id, kind="character", name="Rin", status="active", components=components,
    )
    goal = GoalRecord(id=uuid4(), owner_id=actor_id, title="Keep the workshop running")
    metadata = {NPC_REVIEW_DISPATCH_POLICY: {"version": 1}} if dispatch else {}
    player = WorldEntity(id=player_id, kind="character", name="Traveler")
    state = WorldState(
        player_id=player_id, entities={actor_id: actor, player_id: player}, goals=[goal], metadata=metadata,
    )
    return state, actor_id


def _skipped_review_event(state: WorldState, world_id, actor_id, schedule: ScheduledEventRecord):
    command_id = uuid4()
    ruleset = "test.rules.1"
    return NpcPlanReviewResolvedEvent(
        event_id=npc_plan_review_event_id(command_id, ruleset, schedule.id, schedule.revision),
        world_id=world_id, branch_id=uuid4(), command_id=command_id, ruleset_version=ruleset,
        scheduled_event_id=schedule.id, expected_schedule_revision=schedule.revision,
        actor_id=actor_id, at_tick=state.current_tick,
        decision_request_id=npc_plan_review_request_id(command_id, ruleset, schedule),
        based_on_state_version=0, source="policy", outcome="skipped", reason="test_policy_skip",
    )


def test_unmarked_commitment_wake_keeps_the_legacy_deadline_derived_tick():
    state, actor_id = _state(dispatch=False)
    world_id = uuid4()

    wake = schedule_npc_commitment_review(state, world_id, actor_id, 30 * _DAY)

    assert wake is not None
    assert wake.due_tick == 2
    assert wake.repeat_ticks == 1_295_999
    assert wake.max_runs == 3
    assert "commitment_resume" not in wake.payload


def test_v1_commitment_wake_uses_the_next_daily_availability_and_whole_day_interval():
    state, actor_id = _state(dispatch=True, availability=True)
    world_id = uuid4()

    wake = schedule_npc_commitment_review(state, world_id, actor_id, 30 * _DAY)

    assert wake is not None
    assert wake.due_tick == 8 * 3_600
    assert wake.repeat_ticks == 14 * _DAY
    assert wake.max_runs == 3
    assert wake.due_tick + 2 * wake.repeat_ticks <= 30 * _DAY
    assert wake.due_tick % _DAY == 8 * 3_600


def test_v1_early_commitment_wake_restores_the_original_review_series_after_resolution():
    state, actor_id = _state(dispatch=True, availability=True)
    world_id = uuid4()
    original = build_npc_plan_review_schedule(
        state, world_id, actor_id, 10 * _DAY + 8 * 3_600,
        repeat_ticks=7 * _DAY, max_runs=100,
    )
    state = state.model_copy(update={"scheduled_events": [original]})

    wake = schedule_npc_commitment_review(state, world_id, actor_id, 30 * _DAY)
    assert wake is not None and wake.id == original.id
    assert wake.due_tick == 8 * 3_600
    assert wake.payload["commitment_resume"] == {
        "due_tick": original.due_tick,
        "repeat_ticks": original.repeat_ticks,
        "max_runs": original.max_runs,
        "completed_runs": original.completed_runs,
    }
    state = state.model_copy(update={"current_tick": wake.due_tick, "scheduled_events": [wake]})
    resolved = apply_npc_plan_review_resolved(
        state, _skipped_review_event(state, world_id, actor_id, wake),
    )

    restored = next(row for row in resolved.scheduled_events if row.id == original.id)
    assert restored.status == "queued"
    assert restored.due_tick == original.due_tick
    assert restored.repeat_ticks == original.repeat_ticks
    assert restored.max_runs == original.max_runs
    assert restored.completed_runs == original.completed_runs
    assert restored.payload == original.payload
    assert restored.revision == wake.revision + 2
    assert validate_npc_plan_review_schedule(resolved, restored, world_id) == actor_id


def test_dispatch_defaults_are_role_specific_and_explicit_interval_keeps_authority():
    default_state, _actor_id = _state(dispatch=True)
    exact_state = default_state.model_copy(update={
        "metadata": {NPC_REVIEW_DISPATCH_POLICY: {"version": 1, "interval_days": 7}},
    })

    assert npc_review_dispatch_settings(default_state) == (7, 14, 7, 2)
    assert npc_review_dispatch_settings(exact_state) == (7, 7, 7, 2)
