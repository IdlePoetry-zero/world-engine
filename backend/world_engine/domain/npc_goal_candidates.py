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
    an exact active record, and omit an exact record that has since left the
    active state, rather than placing a duplicate ID in a scratch ``WorldState``
    or emitting a second creation event.

    Records may differ from the freshly derived candidate only in lifecycle
    fields (revision, status, progress, evidence, and timestamps). An exact
    active record is returned unchanged so its progress is retained; a matching
    paused or terminal record is omitted. Immutable goal content is still
    checked for every status, so deterministic IDs cannot alias another
    person's or another opportunity's goal.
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
        same_immutable_goal = existing.model_copy(update={
            "revision": candidate.revision,
            "status": candidate.status,
            "progress": candidate.progress,
            "evidence_refs": candidate.evidence_refs,
            "created_tick": candidate.created_tick,
            "updated_tick": candidate.updated_tick,
        })
        if same_immutable_goal != candidate:
            raise ValueError("a generated NPC goal ID collides with a different stored goal")
        if existing.status == "active":
            merged.append(existing)
            continue
        # A terminal or paused choice must not be revived by regenerating its
        # deterministic ID. Other choices from the same opportunity remain
        # eligible and can still be answered, deferred, or rejected.
    return tuple(merged), tuple(additions)
