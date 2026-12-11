"""Conservative eligibility checks for living NPC model prefetch."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from world_engine.domain import WorldState
from world_engine.domain.components import ScheduledEventRecord
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, LIVING_NPC_BEAT_VERSION

from ..contracts import DecisionRequest, SimulationContext
from .shared import _PHASE_ORDER


def living_npc_prefetch_requests(
    state: WorldState,
    context: SimulationContext,
    first_request: DecisionRequest,
    make_request: Callable[[WorldState, SimulationContext, ScheduledEventRecord], DecisionRequest],
) -> tuple[DecisionRequest, ...]:
    """Return consecutive queued living beats with disjoint actors and places.

    The candidate state advances only the world clock to the candidate's due
    tick. No future events or entity changes are invented. Runtime checks the
    exact actor-visible context digest again at the real boundary before it can
    bind or consume a prefetched answer.
    """

    horizon = context.living_npc_prefetch_horizon_tick
    limit = context.living_npc_prefetch_limit
    if (
        limit < 2
        or first_request.kind != LIVING_NPC_BEAT_HANDLER
        or first_request.decision_owner != "model"
        or first_request.state_version != context.state_version
        or first_request.at_tick != state.current_tick
        or first_request.causal_subject_id is None
    ):
        return ()

    first = next((row for row in state.scheduled_events if row.id == first_request.causal_subject_id), None)
    if not _eligible_schedule(state, context, first, state.current_tick):
        return ()

    boundary_events = sorted(
        (
            row for row in state.scheduled_events
            if row.status == "queued"
            and state.current_tick <= row.due_tick <= (horizon if horizon is not None else state.current_tick)
        ),
        key=lambda row: (
            row.due_tick,
            _PHASE_ORDER[row.phase],
            row.priority,
            str(row.id),
        ),
    )
    if not boundary_events or boundary_events[0].id != first.id:
        return ()

    first_actor = _actor_for(state, first)
    if first_actor is None or first_actor.location_id is None:
        return ()
    seen_actors = {first_actor.id}
    seen_places = {first_actor.location_id}
    requests: list[DecisionRequest] = []

    for scheduled in boundary_events[1:]:
        if len(requests) >= limit - 1:
            break
        # Never jump over another event: it may pause the job or change the
        # prompt context before this beat becomes due.
        if not _eligible_schedule(state, context, scheduled, scheduled.due_tick):
            break
        actor = _actor_for(state, scheduled)
        if actor is None or actor.location_id is None:
            break
        place = state.entities.get(actor.location_id)
        if (
            actor.id in seen_actors
            or actor.location_id in seen_places
            or place is None
            or place.kind not in {"place", "location"}
            or place.status != "active"
        ):
            break
        seen_actors.add(actor.id)
        seen_places.add(actor.location_id)

        projected_state = state.model_copy(update={"current_tick": scheduled.due_tick})
        request = make_request(projected_state, context, scheduled).model_copy(
            update={"is_living_npc_prefetch": True},
        )
        if (
            request.kind != LIVING_NPC_BEAT_HANDLER
            or request.actor_id != actor.id
            or request.state_version != first_request.state_version
            or request.at_tick != scheduled.due_tick
        ):
            break
        requests.append(request)
    return tuple(requests)


def _eligible_schedule(
    state: WorldState,
    context: SimulationContext,
    scheduled: ScheduledEventRecord | None,
    at_tick: int,
) -> bool:
    if (
        scheduled is None
        or scheduled.status != "queued"
        or scheduled.handler_id != LIVING_NPC_BEAT_HANDLER
        or scheduled.handler_version != LIVING_NPC_BEAT_VERSION
        or scheduled.phase != "decision"
        or scheduled.dependencies
        or scheduled.due_tick != at_tick
    ):
        return False
    actor = _actor_for(state, scheduled)
    if (
        actor is None
        or actor.kind not in {"character", "person"}
        or actor.status != "active"
        or actor.id == state.player_id
        or actor.id in context.externally_controlled_actor_ids
        or actor.location_id is None
    ):
        return False
    place = state.entities.get(actor.location_id)
    if place is None or place.kind not in {"place", "location"} or place.status != "active":
        return False
    # A future response must never be sent for an actor whose known lifespan
    # ends before that scheduled decision boundary.
    raw_life = actor.components.get("life")
    if isinstance(raw_life, dict) and raw_life.get("lifespan_ticks") is not None:
        try:
            expires_tick = int(raw_life["birth_tick"]) + int(raw_life["lifespan_ticks"])
        except (KeyError, TypeError, ValueError):
            return False
        if expires_tick < at_tick:
            return False
    return True


def _actor_for(state: WorldState, scheduled: ScheduledEventRecord) -> object | None:
    try:
        actor_id = UUID(str(scheduled.payload["actor_id"]))
    except (KeyError, TypeError, ValueError):
        return None
    return state.entities.get(actor_id)
