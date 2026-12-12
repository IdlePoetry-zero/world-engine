from __future__ import annotations

from uuid import uuid4

from world_engine.domain.components import ScheduledEventRecord
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    NPC_REVIEW_DISPATCH_POLICY,
    NPC_REVIEW_NO_ACTIONABLE_OPPORTUNITY_REASON,
    build_npc_plan_review_schedule,
)
from world_engine.domain.npc_plan_review_events import NpcPlanReviewResolvedEvent
from world_engine.domain.reducers import apply_event
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import SimulationContext

_DAY = 86_400


def _empty_opportunity_state(*, completed_runs: int = 0, dispatch_config=None):
    world_id, branch_id, player_id, actor_id = (uuid4() for _ in range(4))
    player = WorldEntity(id=player_id, kind="character", name="Traveler")
    actor = WorldEntity(id=actor_id, kind="character", name="Quiet resident", status="active")
    config = dispatch_config or {"version": 1}
    state = WorldState(
        player_id=player_id,
        entities={player_id: player, actor_id: actor},
        metadata={
            NPC_GOAL_CHOICE_IGNITION_POLICY: True,
            NPC_REVIEW_DISPATCH_POLICY: config,
        },
    )
    schedule = build_npc_plan_review_schedule(
        state, world_id, actor_id, state.current_tick,
        repeat_ticks=7 * _DAY, max_runs=12, allow_goal_less=True,
    ).model_copy(update={"completed_runs": completed_runs})
    state = state.model_copy(update={"scheduled_events": [schedule]})
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        state_version=completed_runs, world_seed="cheap-npc-review", ruleset_version="1.0.0",
    )
    return state, context, schedule, actor_id


def test_no_candidate_review_is_local_and_records_zero_candidates_and_reason():
    state, context, _schedule, _actor_id = _empty_opportunity_state(completed_runs=0)

    resolution = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick), context,
    )

    assert resolution.decision_requests == ()
    review = next(event for event in resolution.events if isinstance(event, NpcPlanReviewResolvedEvent))
    assert review.outcome == "skipped"
    assert review.reason == NPC_REVIEW_NO_ACTIONABLE_OPPORTUNITY_REASON
    assert review.opportunity_candidate_count == 0
    updated = apply_event(state, review)
    schedule = updated.scheduled_events[0]
    assert schedule.completed_runs == 1
    assert schedule.status == "queued"
    assert schedule.due_tick == 7 * _DAY


def test_goal_suggestion_fallback_reaches_model_after_bounded_local_checks():
    state, context, _schedule, _actor_id = _empty_opportunity_state(completed_runs=1)

    resolution = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick), context,
    )

    assert resolution.outcome == "decision_required"
    request, = resolution.decision_requests
    assert request.kind == "npc.plan_review"
    assert request.actor_id is not None
    assert resolution.events == ()


def test_shortage_review_bypasses_empty_opportunity_filter(monkeypatch):
    state, context, _schedule, actor_id = _empty_opportunity_state(completed_runs=0)
    monkeypatch.setattr(
        "world_engine.domain.npc_personal_initiative.npc_need_supply_review_interval",
        lambda _state, _actor_id: _DAY,
    )

    resolution = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick), context,
    )

    assert resolution.outcome == "decision_required"
    assert resolution.decision_requests[0].actor_id == actor_id
    assert resolution.events == ()
