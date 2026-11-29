"""Deterministic scheduling against an actor's optional daily availability."""

from __future__ import annotations

from .components import DecisionAvailabilityComponent

_MAX_TICK = 2**63 - 1


def next_decision_available_tick(
    component: DecisionAvailabilityComponent | None,
    due_tick: int,
    day_seconds: int,
) -> int:
    """Return the first permitted decision tick at or after ``due_tick``.

    A missing component deliberately preserves legacy schedules byte for byte.
    Window bounds are checked here as well as against ``WorldState`` so direct
    callers cannot accidentally schedule through an invalid profile.
    """

    if type(due_tick) is not int or not -(2**63) <= due_tick <= _MAX_TICK:
        raise ValueError("decision due tick must be a signed 64-bit integer")
    if type(day_seconds) is not int or day_seconds <= 0:
        raise ValueError("decision availability requires a positive calendar day")
    if component is None:
        return due_tick
    component = DecisionAvailabilityComponent.model_validate(component.model_dump(mode="python"))
    windows = sorted(component.windows, key=lambda window: window.start_second)
    for window in windows:
        if window.start_second + window.duration_seconds > day_seconds:
            raise ValueError("decision availability window must fit within one calendar day")

    phase = due_tick % day_seconds
    for window in windows:
        end = window.start_second + window.duration_seconds
        if window.start_second <= phase < end:
            return due_tick
        if phase < window.start_second:
            shifted = due_tick + window.start_second - phase
            if shifted > _MAX_TICK:
                raise ValueError("next decision availability exceeds the signed world clock")
            return shifted

    first = windows[0]
    shifted = due_tick + day_seconds - phase + first.start_second
    if shifted > _MAX_TICK:
        raise ValueError("next decision availability exceeds the signed world clock")
    return shifted
