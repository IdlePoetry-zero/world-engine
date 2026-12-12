from __future__ import annotations

from uuid import UUID, uuid4

from world_engine.domain.models import WorldState
from world_engine.domain.components import ScheduledEventRecord
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, build_living_npc_beat_schedule
from world_engine.simulation.contracts import DecisionRequest, SimulationContext
from world_engine.simulation.windows.parallel import living_npc_prefetch_requests


def _case(*, second_same_place: bool = False):
    player_id, first_id, second_id, first_place_id, second_place_id = (uuid4() for _ in range(5))
    second_place = first_place_id if second_same_place else second_place_id
    state = WorldState.model_validate({
        "player_id": str(player_id),
        "entities": {
            str(first_place_id): {
                "id": str(first_place_id), "kind": "place", "name": "North",
                "components": {"place": {"place_type": "site", "routes": []}},
            },
            str(second_place_id): {
                "id": str(second_place_id), "kind": "place", "name": "South",
                "components": {"place": {"place_type": "site", "routes": []}},
            },
            str(player_id): {
                "id": str(player_id), "kind": "character", "name": "Player",
                "location_id": str(first_place_id),
            },
            str(first_id): {
                "id": str(first_id), "kind": "character", "name": "First",
                "location_id": str(first_place_id),
            },
            str(second_id): {
                "id": str(second_id), "kind": "character", "name": "Second",
                "location_id": str(second_place),
            },
        },
    })
    tick = state.calendar.day_seconds
    schedules = (
        build_living_npc_beat_schedule(state, first_id, first_tick=tick, check_every_days=1),
        build_living_npc_beat_schedule(state, second_id, first_tick=tick, check_every_days=1),
    )
    state = state.model_copy(update={"current_tick": tick, "scheduled_events": list(schedules)})
    context = SimulationContext(
        world_id=UUID(int=1), branch_id=UUID(int=2), command_id=UUID(int=3),
        ruleset_version="1.0.0", state_version=8, world_seed="prefetch-test",
        living_npc_prefetch_limit=4,
    )
    first_schedule = min(schedules, key=lambda row: str(row.id))
    actor_id = UUID(str(first_schedule.payload["actor_id"]))
    request = DecisionRequest(
        request_id=UUID(int=4), kind=LIVING_NPC_BEAT_HANDLER, actor_id=actor_id,
        causal_subject_id=first_schedule.id, at_tick=tick, state_version=context.state_version,
        title="Living NPC beat", reason_code="living_npc_beat_due",
    )

    def make_request(_state, _context, schedule):
        return DecisionRequest(
            request_id=UUID(int=schedule.id.int % ((1 << 128) - 1)),
            kind=LIVING_NPC_BEAT_HANDLER,
            actor_id=UUID(str(schedule.payload["actor_id"])),
            causal_subject_id=schedule.id,
            at_tick=tick,
            state_version=context.state_version,
            title="Living NPC beat",
            reason_code="living_npc_beat_due",
        )

    return state, context, request, make_request, schedules


def test_prefetch_includes_only_disjoint_places_in_schedule_order():
    state, context, first, make_request, schedules = _case()

    prefetch = living_npc_prefetch_requests(state, context, first, make_request)

    assert len(prefetch) == 1
    assert prefetch[0].causal_subject_id == next(row for row in schedules if row.id != first.causal_subject_id).id
    assert prefetch[0].state_version == context.state_version
    assert prefetch[0].at_tick == state.current_tick


def test_prefetch_projects_staggered_beats_with_only_the_clock_advanced():
    state, context, _first, _old_make_request, schedules = _case()
    tick = state.current_tick
    first_schedule = min(schedules, key=lambda row: str(row.id))
    later_schedule = next(row for row in schedules if row.id != first_schedule.id).model_copy(
        update={"due_tick": tick + 3600},
    )
    state = state.model_copy(update={"scheduled_events": [first_schedule, later_schedule]})
    context = context.model_copy(update={"living_npc_prefetch_horizon_tick": tick + 7200})
    actor_id = UUID(str(later_schedule.payload["actor_id"]))

    def make_request(projected_state, projected_context, scheduled):
        return DecisionRequest(
            request_id=UUID(int=scheduled.id.int % ((1 << 128) - 1)),
            kind=LIVING_NPC_BEAT_HANDLER,
            actor_id=UUID(str(scheduled.payload["actor_id"])),
            causal_subject_id=scheduled.id,
            at_tick=projected_state.current_tick,
            state_version=projected_context.state_version,
            title="Living NPC beat",
            reason_code="living_npc_beat_due",
        )

    first = make_request(state, context, first_schedule)
    prefetch = living_npc_prefetch_requests(state, context, first, make_request)

    assert len(prefetch) == 1
    assert prefetch[0].actor_id == actor_id
    assert prefetch[0].at_tick == tick + 3600
    assert prefetch[0].is_living_npc_prefetch is True
    assert "is_living_npc_prefetch" not in prefetch[0].model_dump(mode="json")


def test_prefetch_stops_at_an_intervening_nonliving_boundary():
    state, context, first, make_request, schedules = _case()
    tick = state.current_tick
    later = next(row for row in schedules if row.id != first.causal_subject_id).model_copy(
        update={"due_tick": tick + 3600},
    )
    interleaved = ScheduledEventRecord(
        id=UUID(int=99), due_tick=tick + 1800, phase="environment",
        handler_id="fixture.environment", handler_version="1.0.0",
    )
    state = state.model_copy(update={"scheduled_events": [
        next(row for row in schedules if row.id == first.causal_subject_id), interleaved, later,
    ]})
    context = context.model_copy(update={"living_npc_prefetch_horizon_tick": tick + 7200})

    assert living_npc_prefetch_requests(state, context, first, make_request) == ()


def test_prefetch_stops_when_a_later_npc_shares_the_same_place():
    state, context, first, make_request, _ = _case(second_same_place=True)

    assert living_npc_prefetch_requests(state, context, first, make_request) == ()


def test_prefetch_stops_at_controlled_npc_and_is_opt_in_by_context():
    state, context, first, make_request, schedules = _case()
    second_actor = UUID(str(next(row for row in schedules if row.id != first.causal_subject_id).payload["actor_id"]))
    controlled_context = context.model_copy(update={
        "externally_controlled_actor_ids": frozenset({second_actor}),
    })
    disabled_context = context.model_copy(update={"living_npc_prefetch_limit": 0})

    assert living_npc_prefetch_requests(state, controlled_context, first, make_request) == ()
    assert living_npc_prefetch_requests(state, disabled_context, first, make_request) == ()


def test_progress_counts_only_this_job_and_calendar_without_disclosing_actors():
    from world_engine.application.simulation_progress import (
        build_simulation_job_progress_for_target, initial_living_beat_run_baseline,
    )

    state, _, _, _, schedules = _case()
    baseline = initial_living_beat_run_baseline(state)
    now = 2 * 10_000 + 61
    done = schedules[0].model_copy(update={"completed_runs": 1, "max_runs": 1, "status": "completed"})
    waiting = schedules[1].model_copy(update={
        "due_tick": now + 10, "repeat_ticks": 10, "max_runs": 3, "completed_runs": 0,
    })
    state = state.model_copy(update={
        "calendar": state.calendar.model_copy(update={"day_seconds": 10_000, "year_days": 2}),
        "current_tick": now, "scheduled_events": [done, waiting],
    })
    for stage in ("waiting_model_decision", "replaying", "waiting_player_authorization"):
        progress = build_simulation_job_progress_for_target(
            state, target_tick=now + 20, stage=stage, baseline=baseline,
        )
        assert progress.model_dump() == {
            "current_date": "世界历第 2 年第 1 日 00:01:01", "current_tick": str(now),
            "stage": stage, "processed_beats": 1, "pending_beats": 2,
        }


def test_defaults_admit_one_whole_batch_but_obey_lower_operator_bound(monkeypatch):
    from world_engine.simulation.prefetch import NpcBeatPrefetchPolicy

    for field in ("CONCURRENCY", "BATCH_SIZE", "TOTAL_BUDGET"):
        monkeypatch.delenv(f"WORLD_ENGINE_LIVING_NPC_PREFETCH_{field}", raising=False)
    default = NpcBeatPrefetchPolicy.from_environment()
    assert default.max_concurrency == default.max_batch_size == 4
    assert default.max_total_prefetch_calls == 12
    monkeypatch.setenv("WORLD_ENGINE_LIVING_NPC_PREFETCH_CONCURRENCY", "1")
    assert NpcBeatPrefetchPolicy.from_environment().max_concurrency == 1
