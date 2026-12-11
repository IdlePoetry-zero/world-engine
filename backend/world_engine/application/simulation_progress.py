"""Durable, privacy-safe progress for long world advancement jobs."""

from __future__ import annotations

from typing import Mapping

from world_engine.domain import WorldState
from world_engine.domain.components import ScheduledEventRecord
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.simulation.contracts import SimulationJobProgress


def initial_living_beat_run_baseline(state: WorldState) -> dict[str, int]:
    return {
        str(row.id): row.completed_runs
        for row in state.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER
    }


def build_simulation_job_progress_for_target(
    state: WorldState,
    *,
    target_tick: int,
    stage: str,
    baseline: Mapping[str, object] | None = None,
) -> SimulationJobProgress:
    processed = 0
    for row in state.scheduled_events:
        if row.handler_id != LIVING_NPC_BEAT_HANDLER:
            continue
        raw_start = (baseline or {}).get(str(row.id))
        if type(raw_start) is not int or raw_start < 0:
            continue
        start_runs = raw_start
        processed += max(0, row.completed_runs - start_runs)
    pending = sum(
        _scheduled_runs_through(row, target_tick)
        for row in state.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER and row.status == "queued"
    )
    return SimulationJobProgress(
        current_tick=str(state.current_tick),
        current_date=_world_calendar_date(state.current_tick, state.calendar.day_seconds, state.calendar.year_days),
        processed_beats=processed,
        pending_beats=pending,
        stage=stage,
    )


def _scheduled_runs_through(row: ScheduledEventRecord, target_tick: int) -> int:
    remaining = max(0, row.max_runs - row.completed_runs)
    if remaining == 0 or row.due_tick > target_tick:
        return 0
    if row.repeat_ticks is None:
        return 1
    return min(remaining, 1 + (target_tick - row.due_tick) // row.repeat_ticks)


def _world_calendar_date(tick: int, day_seconds: int, year_days: int) -> str:
    day_index, second_of_day = divmod(tick, day_seconds)
    hours, second_of_day = divmod(second_of_day, 3_600)
    minutes, seconds = divmod(second_of_day, 60)
    clock = f"{hours:02}:{minutes:02}:{seconds:02}"
    if year_days > 0:
        year_index, day_of_year = divmod(day_index, year_days)
        return f"世界历第 {year_index + 1:,} 年第 {day_of_year + 1:,} 日 {clock}"
    return f"世界第 {day_index + 1:,} 日 {clock}"
