"""Safely merge deterministic generated NPC goal choices into a snapshot."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from .components import GoalRecord

if TYPE_CHECKING:
    from .models import WorldState


def merge_generated_goal_candidates(
    state: WorldState,
    candidates: Iterable[GoalRecord],
) -> tuple[tuple[GoalRecord, ...], tuple[GoalRecord, ...]]:
    """Return canonical candidate goals and only the records absent from state.

    Some short-lived choices, such as replying to a private message, have IDs
    stable for one evidence/revision window. A retried review can therefore
    rediscover a goal already persisted by an earlier accepted review. Reuse
    that exact active record rather than placing a duplicate ID in a scratch
    ``WorldState`` or emitting a second creation event.

    An existing ID is reusable only when every field except the creation and
    update ticks matches the freshly derived candidate. This keeps deterministic
    IDs from turning into aliases for an unrelated or modified goal.
    """
    existing_by_id = {goal.id: goal for goal in state.goals}
    merged: list[GoalRecord] = []
    additions: list[GoalRecord] = []
    seen: set[UUID] = set()
    for candidate in candidates:
        if candidate.id in seen:
            raise ValueError("generated NPC goal candidates must have unique IDs")
        seen.add(candidate.id)
        existing = existing_by_id.get(candidate.id)
        if existing is None:
            merged.append(candidate)
            additions.append(candidate)
            continue
        if (
            existing.status != "active"
            or existing.model_copy(update={
                "created_tick": candidate.created_tick,
                "updated_tick": candidate.updated_tick,
            }) != candidate
        ):
            raise ValueError("a generated NPC goal ID collides with a different stored goal")
        merged.append(existing)
    return tuple(merged), tuple(additions)
