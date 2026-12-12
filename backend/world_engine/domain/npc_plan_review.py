"""Registered scheduled-review policy for persistent NPC plans.

The schedule carries only its actor reference. A host may ask for a new,
version-bound plan proposal at an exact due tick; this module never infers
actions from authored titles and never advances the simulation clock.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal, get_args
from uuid import UUID, uuid5

from .components import ScheduledEventRecord
from .errors import InvalidEvent
from .npc_goal_completion import npc_goal_conditions_met

if TYPE_CHECKING:
    from .models import WorldState
    from .npc_plan_events import NpcPlanRevisedEvent
    from .npc_plans import NpcPlan
    from .private_gifts import PrivateGiftChangedEvent

NPC_PLAN_REVIEW_HANDLER_ID = "npc.goal_review"
NPC_PLAN_REVIEW_HANDLER_VERSION = "1.0.0"
NPC_PLAN_REVIEW_PHASE = "decision"
_CHARACTER_KINDS = frozenset({"character", "person"})
_MIN_TICK = -(2**63)
_MAX_TICK = 2**63 - 1
_MAX_RUNS = 1_000_000
NPC_FAILURE_REVIEW_POLICY = "npc_failure_review_v1"
NPC_GOAL_FOLLOWUP_REVIEW_POLICY = "npc_goal_followup_review_v1"
NPC_STANDING_REVIEW_POLICY = "npc_standing_reviews_v1"
NPC_REVIEW_DISPATCH_POLICY = "npc_review_dispatch_v1"
NPC_REVIEW_NO_ACTIONABLE_OPPORTUNITY_REASON = "npc_review_no_actionable_opportunity"
NPC_RECURRENT_ARRIVAL_REVIEW_POLICY = "npc_recurrent_arrival_reviews_v1"
NPC_GOAL_CHOICE_IGNITION_POLICY = "npc_goal_choice_ignition_v1"
_DEFAULT_NPC_REVIEW_DISPATCH_CONFIG = {
    "version": 1,
    "first_review_days": 7,
    "ordinary_interval_days": 14,
    "important_interval_days": 7,
    "no_candidate_fallback_every": 2,
}
NPC_GOAL_MILESTONE_POLICY = "npc_goal_milestones_v1"
NPC_CURRENT_RESPONSE_SCHEDULE_POLICY = "npc_current_response_schedule_v1"
NPC_SOCIAL_REQUEST_REVIEW_NAMESPACE = "npc.social_request_response_review.v1"
NPC_NO_SAME_PLAN_RETRY_POLICY = "npc_no_same_plan_retry_v1"
NPC_RECORD_PREFLIGHT_FAILURE_POLICY = "npc_record_preflight_failures_v1"
NPC_MODEL_UNAVAILABLE_REASON = "npc_model_unavailable"
# These completed model calls did not produce an acceptable plan review. They
# are recorded as model-sourced deferrals and rearmed through the same bounded,
# registered schedule as a provider-unavailable result.
NPC_MODEL_OUTPUT_DEFER_REASONS = frozenset({
    "invalid_npc_plan_output",
    "npc_plan_semantic_unavailable",
})
_AUTOMATIC_REVIEW_RUN_LIMIT = 13
_PROVIDER_RETRY_DELAY_TICKS = 3_600
NPC_SOCIAL_RESPONSE_RETRY_POLICY = "npc_social_response_retry_v1"
NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON = "npc_social_response_retry_exhausted"
_DEFAULT_SOCIAL_RESPONSE_MAX_RETRIES = 2
_MAX_SOCIAL_RESPONSE_RETRIES = 4

NpcPlanningRejection = Literal[
    "invalid_state_version",
    "invalid_ruleset_version",
    "npc_actor_request_mismatch",
    "stale_state_version",
    "npc_actor_unavailable",
    "npc_actor_is_player",
    "npc_actor_externally_controlled",
    "npc_knowledge_unavailable",
    "npc_capabilities_unavailable",
    "npc_context_invalid",
    "invalid_npc_plan_output",
    "npc_plan_goal_not_available",
    "invalid_npc_plan_steps",
    "npc_plan_first_step_unavailable",
    "npc_plan_repeated_unproductive_step",
    "npc_plan_semantic_rejected",
    "npc_plan_semantic_unavailable",
]
NPC_PLANNING_REJECTIONS = frozenset(get_args(NpcPlanningRejection))
NpcPlanningPolicyReason = Literal["npc_model_unavailable", "npc_review_no_known_goal", "npc_review_no_actionable_opportunity"]
NPC_PLANNING_POLICY_REASONS = frozenset(get_args(NpcPlanningPolicyReason))


def npc_review_dispatch_settings(state: WorldState) -> tuple[int, int, int, int] | None:
    """Return the explicitly versioned low-cost NPC review policy.

    Missing metadata preserves pre-v1 review and wake behavior in existing saves.
    A fresh opening with standing reviews records a registered v1 configuration.
    An explicit ``interval_days`` (or its ``review_interval_days`` alias) keeps
    authority over both role classes; otherwise important and ordinary cadence
    defaults are applied separately.
    """
    raw = state.metadata.get(NPC_REVIEW_DISPATCH_POLICY)
    if raw is None or raw is False:
        return None
    if raw is True:
        raw = _DEFAULT_NPC_REVIEW_DISPATCH_CONFIG
    if not isinstance(raw, dict) or type(raw.get("version")) is not int or raw.get("version") != 1:
        raise InvalidEvent("NPC review dispatch must use the registered v1 configuration.")
    first_days = raw.get("first_review_days", _DEFAULT_NPC_REVIEW_DISPATCH_CONFIG["first_review_days"])
    explicit_interval = raw.get("interval_days", raw.get("review_interval_days"))
    ordinary_days = raw.get(
        "ordinary_interval_days",
        explicit_interval if explicit_interval is not None else _DEFAULT_NPC_REVIEW_DISPATCH_CONFIG["ordinary_interval_days"],
    )
    important_days = raw.get(
        "important_interval_days",
        explicit_interval if explicit_interval is not None else _DEFAULT_NPC_REVIEW_DISPATCH_CONFIG["important_interval_days"],
    )
    fallback_every = raw.get(
        "no_candidate_fallback_every",
        _DEFAULT_NPC_REVIEW_DISPATCH_CONFIG["no_candidate_fallback_every"],
    )
    allowed = {
        "version", "first_review_days", "interval_days", "review_interval_days",
        "ordinary_interval_days", "important_interval_days", "no_candidate_fallback_every",
    }
    if (type(first_days) is not int or not 1 <= first_days <= 30
            or type(ordinary_days) is not int or not 1 <= ordinary_days <= 30
            or type(important_days) is not int or not 1 <= important_days <= 30
            or type(fallback_every) is not int or not 1 <= fallback_every <= 12
            or set(raw) - allowed):
        raise InvalidEvent("NPC review dispatch settings are outside their registered v1 bounds.")
    if "interval_days" in raw and "review_interval_days" in raw and raw["interval_days"] != raw["review_interval_days"]:
        raise InvalidEvent("NPC review dispatch interval aliases must agree when both are declared.")
    return first_days, ordinary_days, important_days, fallback_every


def npc_review_dispatch_enabled(state: WorldState) -> bool:
    return npc_review_dispatch_settings(state) is not None


def npc_plan_review_schedule_id(namespace_id: UUID, actor_id: UUID) -> UUID:
    """Return the stable per-world (or registered catalog) actor schedule ID."""
    if not isinstance(namespace_id, UUID) or not isinstance(actor_id, UUID):
        raise ValueError("NPC plan review schedule IDs require UUID namespace and actor IDs")
    return uuid5(namespace_id, f"npc.goal_review.v1:{actor_id}")


def npc_social_request_review_schedule_id(namespace_id: UUID, actor_id: UUID) -> UUID:
    """Return a stable per-actor wake ID kept separate from standing plan reviews."""
    if not isinstance(namespace_id, UUID) or not isinstance(actor_id, UUID):
        raise ValueError("social response schedule IDs require UUID namespace and actor IDs")
    return uuid5(namespace_id, f"{NPC_SOCIAL_REQUEST_REVIEW_NAMESPACE}:{actor_id}")


def _npc_social_response_retry_not_before_tick(state: WorldState, request, namespace_id: UUID) -> int | None:
    """Bound retries after a cancelled response whose counterpart was unavailable."""
    from .npc_social_response import (
        NPC_REMOTE_SOCIAL_RESPONSE_POLICY,
        _co_located_visible_people,
        npc_social_response_recent_cancelled_plans,
    )

    if request.technical_retry_exhausted:
        return request.due_tick
    if state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is not True:
        return None
    actor_id = request.response_owner_id
    if actor_id is None:
        return None
    counterpart_id = request.requester_id if request.recipient_id == actor_id else request.recipient_id
    cancelled = npc_social_response_recent_cancelled_plans(
        state, actor_id, request.request_id, request.revision,
    )
    if not cancelled:
        return None

    latest = cancelled[0]
    if latest.current_step >= len(latest.steps):
        return None
    latest_step = latest.steps[latest.current_step]
    if _co_located_visible_people(state, actor_id, counterpart_id):
        return state.current_tick
    if latest_step.capability_id == "world.action.speak.v1" and latest_step.arguments.get("channel") == "remote":
        from .remote_contact import remote_contacts

        if counterpart_id in remote_contacts(state, actor_id):
            # A previous execution could only have been cancelled by the old
            # co-location guard; the marker-gated remote path can now proceed.
            return state.current_tick

    same_choice = [
        plan for plan in cancelled
        if plan.goal_ids == latest.goal_ids and plan.steps == latest.steps
    ]
    delay_days = min(1 << max(0, len(same_choice) - 1), 4)
    retry_tick = latest.updated_tick + delay_days * state.calendar.day_seconds
    retry_tick = max(retry_tick, state.current_tick + 1)

    # Prefer a concrete return to the shared scene, if an already registered
    # journey gives one. Hazardous routes are not assumed to complete.
    responder = state.entities.get(actor_id)
    counterpart = state.entities.get(counterpart_id)
    recovery_ticks = []
    if responder is not None and counterpart is not None:
        for journey in state.travel_journeys:
            if journey.status != "in_transit" or journey.hazard_tick is not None:
                continue
            destination_matches = (
                journey.actor_id == actor_id and journey.to_place_id == counterpart.location_id
                or journey.actor_id == counterpart_id and journey.to_place_id == responder.location_id
            )
            if destination_matches and journey.arrival_tick > state.current_tick:
                from .social_requests import social_response_opportunity_tick

                recovery_ticks.append(social_response_opportunity_tick(
                    state, actor_id, journey.arrival_tick,
                ))

    # An already queued standing review is a known decision opportunity and
    # can safely supersede the generic calendar backoff.
    standing_id = npc_plan_review_schedule_id(namespace_id, actor_id)
    standing_review = next((row for row in state.scheduled_events
                            if row.id == standing_id and row.status == "queued"
                            and "social_request_id" not in row.payload
                            and row.due_tick > state.current_tick), None)
    if standing_review is not None:
        recovery_ticks.append(standing_review.due_tick)

    if recovery_ticks:
        retry_tick = min(retry_tick, *recovery_ticks)
    return min(retry_tick, request.due_tick)


def npc_social_response_retry_settings(state: WorldState) -> tuple[int, int]:
    """Return the v1 bounded retry count and first backoff in world ticks.

    Worlds may opt out with ``False`` or supply ``{"version": 1,
    "max_retries": N, "initial_delay_ticks": N}``. Missing retry settings inherit
    defaults only from the v1 review-dispatch marker; unmarked saves use zero
    retries. No provider call is initiated by this policy itself.
    """
    raw = state.metadata.get(NPC_SOCIAL_RESPONSE_RETRY_POLICY)
    default_delay = max(1, min(_PROVIDER_RETRY_DELAY_TICKS, state.calendar.day_seconds // 24))
    if raw is None:
        # Retry semantics are enabled only alongside the opt-in v1 dispatch
        # policy. Historical worlds without it keep their recorded closure path.
        if not npc_review_dispatch_enabled(state):
            return 0, default_delay
        return _DEFAULT_SOCIAL_RESPONSE_MAX_RETRIES, default_delay
    if raw is True:
        return _DEFAULT_SOCIAL_RESPONSE_MAX_RETRIES, default_delay
    if raw is False:
        return 0, default_delay
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise InvalidEvent("NPC social-response retry policy must use the registered v1 configuration.")
    max_retries = raw.get("max_retries", _DEFAULT_SOCIAL_RESPONSE_MAX_RETRIES)
    delay = raw.get("initial_delay_ticks", default_delay)
    if (type(max_retries) is not int or not 0 <= max_retries <= _MAX_SOCIAL_RESPONSE_RETRIES
            or type(delay) is not int or not 1 <= delay <= _MAX_TICK):
        raise InvalidEvent("NPC social-response retry limits must be bounded positive world-clock values.")
    if set(raw) - {"version", "max_retries", "initial_delay_ticks"}:
        raise InvalidEvent("NPC social-response retry policy contains an unsupported setting.")
    return max_retries, delay


def build_npc_social_response_retry_review(
    state: WorldState,
    namespace_id: UUID,
    completed_schedule: ScheduledEventRecord,
) -> ScheduledEventRecord | None:
    """Rearm a technical response failure without changing the private request.

    Retries bind to the request's current revision, have an exponential but
    bounded backoff, and never pass the request deadline. Once the budget or
    remaining opportunity is exhausted, a local-only policy wake closes the
    request at its deadline without another model call.
    """
    actor_id = validate_npc_plan_review_schedule(state, completed_schedule, namespace_id)
    if completed_schedule.status not in {"completed", "queued"} or "social_request_id" not in completed_schedule.payload:
        return None
    try:
        request_id = UUID(str(completed_schedule.payload["social_request_id"]))
        request_revision = completed_schedule.payload["social_request_revision"]
    except (KeyError, TypeError, ValueError):
        return None
    request = next((row for row in state.social_requests if row.request_id == request_id), None)
    if (request is None or request.revision != request_revision
            or request.response_owner_id != actor_id
            or request.status not in {"pending", "countered", "deferred"}):
        return None
    retries, initial_delay = npc_social_response_retry_settings(state)
    attempt_count = request.technical_retry_count + 1
    next_tick = None
    if (actor_id != state.player_id and state.entities[actor_id].status == "active"
            and attempt_count <= retries):
        from .social_requests import social_response_opportunity_tick

        backoff = initial_delay * (1 << min(max(0, attempt_count - 1), 4))
        try:
            candidate = social_response_opportunity_tick(
                state, actor_id, min(_MAX_TICK, state.current_tick + backoff),
            )
        except InvalidEvent:
            candidate = _MAX_TICK
        if candidate > state.current_tick and candidate <= request.due_tick:
            next_tick = candidate
    exhausted = next_tick is None
    due_tick = next_tick if next_tick is not None else max(state.current_tick, request.due_tick)
    if due_tick > _MAX_TICK:
        return None
    payload = {
        "actor_id": str(actor_id),
        "social_request_id": str(request.request_id),
        "social_request_revision": request.revision,
        "retry_policy_version": 1,
        "retry_count": attempt_count,
    }
    if exhausted:
        payload["retry_exhausted"] = True
    completed_runs = completed_schedule.completed_runs
    next_runs = completed_runs + 1
    return completed_schedule.model_copy(update={
        "revision": completed_schedule.revision + 1,
        "status": "queued",
        "due_tick": due_tick,
        "repeat_ticks": completed_schedule.repeat_ticks or 1,
        "max_runs": next_runs,
        "completed_runs": completed_runs,
        "payload": payload,
    })


def schedule_npc_social_request_response(
    state: WorldState, namespace_id: UUID, request,
) -> ScheduledEventRecord | None:
    """Queue one bounded, deduplicated planner wake for an actor's next private response.

    A per-actor queue coalesces simultaneous contacts into one wake. The
    earliest due, currently actionable request owns that wake; completing or
    revising it will enqueue the next pending request deterministically.
    """
    if (request.response_owner_id is None or request.status not in {"pending", "countered", "deferred"}
            or request.response_owner_id == state.player_id or request.due_tick < state.current_tick):
        return None
    from .npc_social_response import npc_social_response_plan_block_reason

    if npc_social_response_plan_block_reason(
        state, request.response_owner_id, request.request_id, request.revision,
    ) is not None:
        return None
    from .social_requests import social_response_opportunity_tick

    due_tick = request.response_opportunity_tick
    if due_tick is None or (
        state.metadata.get(NPC_CURRENT_RESPONSE_SCHEDULE_POLICY) is True
        and due_tick < state.current_tick
    ):
        due_tick = social_response_opportunity_tick(state, request.response_owner_id, state.current_tick)
    retry_not_before = _npc_social_response_retry_not_before_tick(state, request, namespace_id)
    if retry_not_before is not None:
        due_tick = max(due_tick, retry_not_before)
    if due_tick > request.due_tick or due_tick > _MAX_TICK:
        return None
    actor = state.entities.get(request.response_owner_id)
    if actor is None or actor.kind not in _CHARACTER_KINDS or actor.status != "active":
        return None
    schedule_id = npc_social_request_review_schedule_id(namespace_id, actor.id)
    payload = {
        "actor_id": str(actor.id), "social_request_id": str(request.request_id),
        "social_request_revision": request.revision,
    }
    if request.retry_policy_version is not None and request.technical_retry_count > 0:
        payload.update({
            "retry_policy_version": request.retry_policy_version,
            "retry_count": request.technical_retry_count,
        })
        if request.technical_retry_exhausted:
            payload["retry_exhausted"] = True
    existing = next((row for row in state.scheduled_events if row.id == schedule_id), None)
    if existing is None:
        return ScheduledEventRecord(
            id=schedule_id, due_tick=due_tick, phase=NPC_PLAN_REVIEW_PHASE,
            handler_id=NPC_PLAN_REVIEW_HANDLER_ID, handler_version=NPC_PLAN_REVIEW_HANDLER_VERSION,
            payload=payload,
        )
    if existing.status == "queued":
        old_id = existing.payload.get("social_request_id")
        old_request = next((row for row in state.social_requests if str(row.request_id) == old_id), None)
        old_revision = existing.payload.get("social_request_revision")
        old_request_is_current = bool(
            old_request is not None
            and old_request.revision == old_revision
            and old_request.response_owner_id == actor.id
            and old_request.status in {"pending", "countered", "deferred"}
            and old_request.due_tick >= state.current_tick
        )
        if old_request_is_current:
            validate_npc_plan_review_schedule(state, existing, namespace_id)
            if (existing.payload.get("retry_exhausted") is True
                    and old_request.request_id == request.request_id
                    and old_request.revision == request.revision):
                return None
            if (existing.payload.get("retry_policy_version") == 1
                    and old_request.request_id == request.request_id
                    and old_request.revision == request.revision):
                return None if existing.payload == payload else existing.model_copy(update={
                    "revision": existing.revision + 1, "due_tick": max(existing.due_tick, due_tick),
                    "payload": payload,
                })
            old_plan_block_reason = npc_social_response_plan_block_reason(
                state, actor.id, old_request.request_id, old_revision,
            )
            old_due = existing.due_tick
            if old_plan_block_reason is None and (
                old_request.request_id == request.request_id and old_request.revision == request.revision
            ):
                return None if (old_due == due_tick and existing.payload == payload) else existing.model_copy(update={
                    "revision": existing.revision + 1, "due_tick": due_tick, "payload": payload,
                })
            if old_plan_block_reason is None and old_due <= due_tick:
                return None
    completed_runs = existing.completed_runs if existing is not None else 0
    max_runs = completed_runs + 1
    return ScheduledEventRecord(
        id=schedule_id,
        revision=getattr(existing, "revision", 0) + 1 if hasattr(existing, "revision") else 1,
        due_tick=due_tick, phase=NPC_PLAN_REVIEW_PHASE,
        handler_id=NPC_PLAN_REVIEW_HANDLER_ID, handler_version=NPC_PLAN_REVIEW_HANDLER_VERSION,
        status="queued", repeat_ticks=1 if max_runs > 1 else None,
        max_runs=max_runs, completed_runs=completed_runs, payload=payload,
    )


def reconcile_npc_social_request_reviews(state: WorldState, namespace_id: UUID) -> list[ScheduledEventRecord]:
    """Keep one earliest, current response review queued per NPC, without waking in a loop."""
    schedules = list(state.scheduled_events)
    relevant_actors = {
        actor_id for actor_id in (
            *(row.response_owner_id for row in state.social_requests),
            *(UUID(str(row.payload["actor_id"])) for row in schedules
              if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
              and isinstance(row.payload, dict) and "social_request_id" in row.payload
              and row.payload.get("actor_id") is not None),
        ) if isinstance(actor_id, UUID) and actor_id != state.player_id
    }
    from .npc_social_response import npc_social_response_plan_block_reason

    for actor_id in sorted(relevant_actors, key=str):
        candidates = [
            row for row in state.social_requests
            if row.response_owner_id == actor_id and row.status in {"pending", "countered", "deferred"}
            and row.due_tick >= state.current_tick
            and npc_social_response_plan_block_reason(
                state, actor_id, row.request_id, row.revision,
            ) is None
        ]
        ranked = []
        for request in candidates:
            response_tick = request.response_opportunity_tick
            if response_tick is None or (
                state.metadata.get(NPC_CURRENT_RESPONSE_SCHEDULE_POLICY) is True
                and response_tick < state.current_tick
            ):
                from .social_requests import social_response_opportunity_tick
                response_tick = social_response_opportunity_tick(state, actor_id, state.current_tick)
            retry_not_before = _npc_social_response_retry_not_before_tick(state, request, namespace_id)
            if retry_not_before is not None:
                response_tick = max(response_tick, retry_not_before)
            if response_tick <= request.due_tick:
                ranked.append((response_tick, request.due_tick, str(request.request_id), request))
        selected = min(ranked, default=None)
        schedule_id = npc_social_request_review_schedule_id(namespace_id, actor_id)
        index = next((i for i, row in enumerate(schedules) if row.id == schedule_id), None)
        existing = schedules[index] if index is not None else None
        if selected is None:
            if existing is not None and existing.status == "queued":
                schedules[index] = existing.model_copy(update={
                    "revision": existing.revision + 1, "status": "cancelled",
                })
            continue
        _, _, _, request = selected
        revised = schedule_npc_social_request_response(state, namespace_id, request)
        if revised is None:
            continue
        if (existing is not None and existing.status == "completed"
                and str(existing.payload.get("social_request_id")) != str(request.request_id)):
            from .social_requests import social_response_opportunity_tick

            cooldown_tick = state.current_tick + max(1, state.calendar.day_seconds // 24)
            if cooldown_tick <= request.due_tick:
                cooldown_tick = social_response_opportunity_tick(state, actor_id, cooldown_tick)
                if cooldown_tick <= request.due_tick:
                    revised = revised.model_copy(update={"due_tick": max(revised.due_tick, cooldown_tick)})
        if index is None:
            schedules.append(revised)
        else:
            schedules[index] = revised
    return schedules


def wake_npc_social_response_after_scene_change(state: WorldState, moved_actor_id: UUID) -> WorldState:
    """Bring forward a deferred private response after its counterpart becomes reachable."""
    from .npc_social_response import (
        NPC_REMOTE_SOCIAL_RESPONSE_POLICY,
        _co_located_visible_people,
        npc_social_response_plan_block_reason,
        npc_social_response_recent_cancelled_plans,
    )

    if state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is not True:
        return state
    from .social_requests import social_response_opportunity_tick

    schedules = list(state.scheduled_events)
    changed = False
    for request in state.social_requests:
        actor_id = request.response_owner_id
        if (actor_id is None or actor_id == state.player_id
                or request.status not in {"pending", "countered", "deferred"}
                or request.due_tick < state.current_tick):
            continue
        counterpart_id = request.requester_id if request.recipient_id == actor_id else request.recipient_id
        if moved_actor_id not in {actor_id, counterpart_id}:
            continue
        if not npc_social_response_recent_cancelled_plans(
            state, actor_id, request.request_id, request.revision,
        ):
            continue
        if npc_social_response_plan_block_reason(state, actor_id, request.request_id, request.revision) is not None:
            continue
        cancelled = npc_social_response_recent_cancelled_plans(
            state, actor_id, request.request_id, request.revision,
        )
        if cancelled[0].current_step >= len(cancelled[0].steps):
            continue
        latest_step = cancelled[0].steps[cancelled[0].current_step]
        reachable = _co_located_visible_people(state, actor_id, counterpart_id)
        if not reachable and latest_step.capability_id == "world.action.speak.v1" \
                and latest_step.arguments.get("channel") == "remote":
            from .remote_contact import remote_contacts

            reachable = counterpart_id in remote_contacts(state, actor_id)
        if not reachable:
            continue
        due_tick = social_response_opportunity_tick(state, actor_id, state.current_tick)
        if due_tick > request.due_tick:
            continue
        schedule_index = next((i for i, row in enumerate(schedules)
                               if row.payload.get("social_request_id") == str(request.request_id)
                               and row.payload.get("social_request_revision") == request.revision
                               and row.payload.get("actor_id") == str(actor_id)
                               and row.status == "queued"), None)
        if schedule_index is None:
            continue
        scheduled = schedules[schedule_index]
        if request.technical_retry_count and request.response_opportunity_tick is not None:
            due_tick = max(due_tick, request.response_opportunity_tick)
        if scheduled.due_tick <= due_tick:
            continue
        schedules[schedule_index] = scheduled.model_copy(update={
            "revision": scheduled.revision + 1,
            "due_tick": due_tick,
        })
        changed = True
    if not changed:
        return state
    return type(state).model_validate(state.model_dump(mode="python") | {"scheduled_events": schedules})


def npc_plan_review_request_id(
    command_id: UUID,
    ruleset_version: str,
    schedule: ScheduledEventRecord,
) -> UUID:
    """Return the stable model request ID for one scheduled occurrence."""
    if not isinstance(schedule, ScheduledEventRecord):
        raise ValueError("NPC plan review request ID requires a scheduled event record")
    return _npc_plan_review_request_id_for_occurrence(
        command_id,
        ruleset_version,
        schedule.id,
        schedule.revision,
    )


def _npc_plan_review_request_id_for_occurrence(
    command_id: UUID,
    ruleset_version: str,
    scheduled_event_id: UUID,
    expected_schedule_revision: int,
) -> UUID:
    if not isinstance(command_id, UUID) or not isinstance(scheduled_event_id, UUID):
        raise ValueError("NPC plan review request IDs require command and schedule UUIDs")
    if not isinstance(ruleset_version, str) or not ruleset_version.strip():
        raise ValueError("NPC plan review request IDs require a ruleset version")
    if type(expected_schedule_revision) is not int or expected_schedule_revision < 1:
        raise ValueError("NPC plan review request IDs require a positive schedule revision")
    return uuid5(
        command_id,
        f"{ruleset_version}:npc_plan_review.request:{scheduled_event_id}:{expected_schedule_revision}",
    )


def _has_active_owned_goal(state: WorldState, actor_id: UUID) -> bool:
    return any(
        goal.owner_id == actor_id
        and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= state.current_tick)
        for goal in state.goals
    )


def build_npc_plan_review_schedule(
    state: WorldState,
    namespace_id: UUID,
    actor_id: UUID,
    due_tick: int,
    *,
    repeat_ticks: int | None = None,
    max_runs: int = 1,
    excluded_actor_ids: Iterable[UUID] = (),
    allow_goal_less: bool = False,
) -> ScheduledEventRecord:
    """Build the sole registered review schedule after current eligibility checks.

    The schedule is finite. By default it runs once; recurring reviews require
    an explicit positive interval and bounded run count. The host supplies
    account-controlled actors through ``excluded_actor_ids``.
    """
    excluded = set(excluded_actor_ids)
    actor = state.entities.get(actor_id)
    if (
        actor is None
        or actor.kind not in _CHARACTER_KINDS
        or actor.status != "active"
        or actor_id == state.player_id
        or actor_id in excluded
    ):
        raise InvalidEvent("NPC plan review requires an active, uncontrolled, non-player person.")
    if type(allow_goal_less) is not bool:
        raise InvalidEvent("NPC plan review allow_goal_less must be boolean.")
    if not _has_active_owned_goal(state, actor_id) and not (
        allow_goal_less is True and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True
    ):
        raise InvalidEvent("NPC plan review requires at least one active goal owned by the actor.")
    if type(due_tick) is not int or not state.current_tick <= due_tick <= _MAX_TICK:
        raise InvalidEvent("NPC plan review due_tick must be at or after the current tick.")
    raw_availability = actor.components.get("decision_availability")
    if raw_availability is not None:
        from .components import DecisionAvailabilityComponent
        from .decision_availability import next_decision_available_tick

        try:
            availability = DecisionAvailabilityComponent.model_validate(raw_availability)
            due_tick = next_decision_available_tick(availability, due_tick, state.calendar.day_seconds)
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("NPC plan review decision availability is invalid.") from exc
        if due_tick > _MAX_TICK:
            raise InvalidEvent("NPC plan review availability exceeds the signed world-clock range.")
    if type(max_runs) is not int or not 1 <= max_runs <= _MAX_RUNS:
        raise InvalidEvent("NPC plan review max_runs must be a bounded positive integer.")
    if repeat_ticks is not None and (
        type(repeat_ticks) is not int or not 1 <= repeat_ticks <= _MAX_TICK
    ):
        raise InvalidEvent("NPC plan review repeat_ticks must be a bounded positive integer.")
    if max_runs > 1 and repeat_ticks is None:
        raise InvalidEvent("A recurring NPC plan review requires repeat_ticks.")
    if raw_availability is not None and repeat_ticks is not None and repeat_ticks % state.calendar.day_seconds:
        raise InvalidEvent("Recurring reviews with daily decision windows require a whole-day cadence.")
    if repeat_ticks is not None and due_tick + repeat_ticks * (max_runs - 1) > _MAX_TICK:
        raise InvalidEvent("NPC plan review repeats exceed the signed world-clock range.")
    try:
        return ScheduledEventRecord(
            id=npc_plan_review_schedule_id(namespace_id, actor_id),
            due_tick=due_tick,
            phase=NPC_PLAN_REVIEW_PHASE,
            handler_id=NPC_PLAN_REVIEW_HANDLER_ID,
            handler_version=NPC_PLAN_REVIEW_HANDLER_VERSION,
            repeat_ticks=repeat_ticks,
            max_runs=max_runs,
            payload={"actor_id": str(actor_id), **({"allow_goal_less": True} if allow_goal_less else {})},
        )
    except Exception as exc:
        raise InvalidEvent("NPC plan review schedule configuration is invalid.") from exc


def standing_arrival_reviews_enabled(state: WorldState) -> bool:
    """New arrivals may join the standing pool only in autonomous worlds."""
    return (
        state.metadata.get(NPC_STANDING_REVIEW_POLICY) is True
        and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True
        and state.metadata.get(NPC_RECURRENT_ARRIVAL_REVIEW_POLICY, True) is True
        and npc_review_dispatch_enabled(state)
    )


def first_standing_review_tick(state: WorldState, actor_id: UUID, first_days: int) -> int:
    """Stagger fresh opportunities from admission, inside a real local window."""
    day = state.calendar.day_seconds
    phase = uuid5(actor_id, NPC_STANDING_REVIEW_POLICY).int
    first_day = 1 + phase % (first_days - 1) if first_days > 1 else 0
    offset = max(1, first_day * day + (8 + phase % 11) * day // 24)
    candidate = state.current_tick + offset
    # Use the final day's earlier window if the nominal hour would roll
    # over the configured maximum. Never wake before admission.
    deadline = min(_MAX_TICK, state.current_tick + first_days * day)
    if candidate <= deadline:
        permitted = npc_decision_window_tick(state, actor_id, candidate)
        if permitted <= deadline:
            return permitted
    return npc_decision_window_tick(state, actor_id, max(state.current_tick + 1, deadline - day + 1))


def build_npc_recurrent_arrival_review_schedule(
    state: WorldState,
    namespace_id: UUID,
    actor_id: UUID,
    due_tick: int,
) -> ScheduledEventRecord:
    """Enroll an arriving person in the opted-in, finite NPC review cadence.

    Keep authored delays, including those longer than the default first
    opportunity. Only enrolled, versioned worlds use the role-based cadence.
    Unmarked worlds keep their historic one-shot or 14/90-day schedule.
    """
    if (state.metadata.get(NPC_RECURRENT_ARRIVAL_REVIEW_POLICY) is not True
            and not standing_arrival_reviews_enabled(state)):
        return build_npc_plan_review_schedule(
            state, namespace_id, actor_id, due_tick,
            allow_goal_less=state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True,
        )

    social = state.metadata.get("social_world_v1") is True
    interval = state.calendar.day_seconds * (14 if social else 90)
    max_runs = 20_000 if social else 241
    dispatch = npc_review_dispatch_settings(state)
    if dispatch is not None:
        _, ordinary_days, important_days, _ = dispatch
        keys = state.metadata.get("content_index", {}).get("key_npc_ids", ())
        interval_days = important_days if str(actor_id) in keys else ordinary_days
        from .npc_personal_initiative import npc_need_supply_review_interval

        interval = interval_days * state.calendar.day_seconds
        risk = npc_need_supply_review_interval(state, actor_id)
        if risk is not None:
            interval = min(interval, max(1, risk // state.calendar.day_seconds) * state.calendar.day_seconds)
        due_tick = npc_decision_window_tick(state, actor_id, due_tick)
        max_runs = 20_000
    available_runs = 1 + (_MAX_TICK - due_tick) // interval
    max_runs = min(max_runs, available_runs)
    if max_runs <= 1:
        return build_npc_plan_review_schedule(
            state, namespace_id, actor_id, due_tick,
            allow_goal_less=state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True,
        )
    return build_npc_plan_review_schedule(
        state, namespace_id, actor_id, due_tick,
        repeat_ticks=interval,
        max_runs=max_runs,
        allow_goal_less=state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True,
    )


def validate_npc_plan_review_schedule(
    state: WorldState,
    schedule: ScheduledEventRecord,
    namespace_id: UUID,
    *,
    require_eligible: bool = False,
) -> UUID:
    """Validate the registered schedule envelope and return its actor ID.

    ``require_eligible=False`` intentionally permits an existing schedule to
    be cleaned up after actor death, player assignment, or goal expiry.
    """
    try:
        if not isinstance(namespace_id, UUID):
            raise ValueError("schedule namespace must be a UUID")
        parsed = ScheduledEventRecord.model_validate(schedule.model_dump(mode="python"))
        social_response_base = {"actor_id", "social_request_id", "social_request_revision"}
        social_response = frozenset(parsed.payload) in {
            frozenset(social_response_base),
            frozenset(social_response_base | {"retry_policy_version", "retry_count"}),
            frozenset(social_response_base | {"retry_policy_version", "retry_count", "retry_exhausted"}),
        }
        payload_keys = set(parsed.payload)
        goal_less = "allow_goal_less" in payload_keys
        commitment_resume = parsed.payload.get("commitment_resume")
        base_keys = {"actor_id"} | ({"allow_goal_less"} if goal_less else set())
        legacy_shape = payload_keys == base_keys
        if commitment_resume is not None:
            if npc_review_dispatch_settings(state) is None:
                raise ValueError("commitment resume receipts require the v1 review-dispatch policy")
            legacy_shape = payload_keys == (base_keys | {"commitment_resume"})
            if not isinstance(commitment_resume, dict) or set(commitment_resume) != {
                "due_tick", "repeat_ticks", "max_runs", "completed_runs",
            }:
                raise ValueError("commitment review resume receipt is malformed")
            resume_due = commitment_resume.get("due_tick")
            resume_repeat = commitment_resume.get("repeat_ticks")
            resume_runs = commitment_resume.get("max_runs")
            resume_completed = commitment_resume.get("completed_runs")
            if (type(resume_due) is not int or not -(2**63) <= resume_due <= _MAX_TICK
                    or resume_repeat is not None and (type(resume_repeat) is not int or resume_repeat < 1)
                    or type(resume_runs) is not int or not 1 <= resume_runs <= 1_000_000
                    or type(resume_completed) is not int or not 0 <= resume_completed < resume_runs):
                raise ValueError("commitment review resume values are outside their bounds")
        if (
            parsed.handler_id != NPC_PLAN_REVIEW_HANDLER_ID
            or parsed.handler_version != NPC_PLAN_REVIEW_HANDLER_VERSION
            or parsed.phase != NPC_PLAN_REVIEW_PHASE
            or not (legacy_shape or social_response)
            or legacy_shape and parsed.payload.get("allow_goal_less", False) is not True
            and "allow_goal_less" in parsed.payload
            or "allow_goal_less" in parsed.payload
            and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is not True
        ):
            raise ValueError("unregistered NPC goal-review schedule shape")
        actor_id = UUID(str(parsed.payload["actor_id"]))
        actor = state.entities.get(actor_id)
        if actor is None or actor.kind not in _CHARACTER_KINDS:
            raise ValueError("review actor is missing or is not a person")
        if social_response:
            if parsed.id != npc_social_request_review_schedule_id(namespace_id, actor_id):
                raise ValueError("social response schedule ID is not stable for this world and actor")
            request_id = UUID(str(parsed.payload["social_request_id"]))
            expected_revision = parsed.payload["social_request_revision"]
            if type(expected_revision) is not int or expected_revision < 1:
                raise ValueError("social response schedule requires a positive request revision")
            request = next((row for row in state.social_requests if row.request_id == request_id), None)
            if request is None or request.revision != expected_revision or request.response_owner_id != actor_id or request.status not in {"pending", "countered", "deferred"}:
                raise ValueError("social response schedule no longer matches its current private request")
            retry_policy_version = parsed.payload.get("retry_policy_version")
            retry_count = parsed.payload.get("retry_count")
            retry_exhausted = parsed.payload.get("retry_exhausted", False)
            if retry_policy_version is None:
                if request.retry_policy_version is not None:
                    raise ValueError("A retrying response cannot drop its technical receipt.")
                if request.due_tick < parsed.due_tick:
                    raise ValueError("social response schedule exceeds its request deadline")
            elif (retry_policy_version != 1 or type(retry_count) is not int or retry_count < 1
                    or request.retry_policy_version != 1 or request.technical_retry_count != retry_count
                    or type(retry_exhausted) is not bool
                    or retry_exhausted != request.technical_retry_exhausted):
                raise ValueError("social response retry schedule does not match its versioned request receipt")
            elif retry_exhausted:
                if parsed.due_tick != max(state.current_tick, request.due_tick):
                    raise ValueError("an exhausted social response retry must wake at the request deadline")
            elif request.due_tick < parsed.due_tick:
                raise ValueError("social response retry schedule exceeds its request deadline")
            if (state.metadata.get(NPC_CURRENT_RESPONSE_SCHEDULE_POLICY) is True
                    and parsed.due_tick < state.current_tick):
                raise ValueError("social response schedule is overdue")
            if (not retry_exhausted and request.response_opportunity_tick is not None
                    and parsed.due_tick < request.response_opportunity_tick):
                raise ValueError("social response schedule precedes its recorded available window")
            if require_eligible and (actor.status != "active" or actor_id == state.player_id):
                raise ValueError("social response actor has no current eligibility")
        else:
            if parsed.id != npc_plan_review_schedule_id(namespace_id, actor_id):
                raise ValueError("review schedule ID is not stable for this namespace and actor")
            if require_eligible and (
                actor.status != "active"
                or actor_id == state.player_id
                or not _has_active_owned_goal(state, actor_id)
                and not (parsed.payload.get("allow_goal_less") is True
                         and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True)
            ):
                raise ValueError("review actor has no current eligibility")
        return actor_id
    except InvalidEvent:
        raise
    except Exception as exc:
        raise InvalidEvent("NPC plan review schedule is malformed or unregistered.") from exc


def npc_planning_preflight_state(state: WorldState, namespace_id: UUID) -> WorldState:
    """Model only the clearing of current zero-time NPC review barriers.

    This is a hypothetical capability-preflight snapshot, never a committed
    review or evidence that a decision occurred. Environment, delivery and
    other world schedules are retained. The original state and proposal hash
    remain authoritative and execution must be checked again after review.
    """
    from .reducers import _validated_state

    due = {schedule.id for schedule in queued_npc_plan_reviews(state, namespace_id)}
    if not due:
        return state
    schedules = []
    for schedule in state.scheduled_events:
        if schedule.id not in due:
            schedules.append(schedule)
            continue
        runs = schedule.completed_runs + 1
        repeats = schedule.repeat_ticks is not None and runs < schedule.max_runs
        next_tick = schedule.due_tick + schedule.repeat_ticks if repeats else schedule.due_tick
        if next_tick > 2**63 - 1:
            raise InvalidEvent("NPC review preflight exceeds the world-clock range.")
        schedules.append(schedule.model_copy(update={
            "revision": schedule.revision + 1, "completed_runs": runs,
            "status": "queued" if repeats else "completed", "due_tick": next_tick,
        }))
    return _validated_state(state, {"scheduled_events": schedules})


def build_npc_failure_review(state: WorldState, world_id: UUID, plan: NpcPlan) -> ScheduledEventRecord | None:
    """Rearm the original, exhausted review with an individually bounded occurrence."""
    if (
        state.metadata.get(NPC_FAILURE_REVIEW_POLICY) is not True
        or plan.status != "blocked" or not plan.last_failure
        or plan.next_review_tick is None or plan.next_review_tick <= state.current_tick
    ):
        return None
    old = _exhausted_npc_review(state, world_id, plan.actor_id)
    schedule_id = npc_plan_review_schedule_id(world_id, plan.actor_id)
    queued = next((row for row in state.scheduled_events if row.id == schedule_id and row.status == "queued"), None)
    if queued is not None:
        validate_npc_plan_review_schedule(state, queued, world_id)
        if state.metadata.get(NPC_NO_SAME_PLAN_RETRY_POLICY) is True:
            cooldown = max(120, state.calendar.day_seconds)
            due_tick = min(queued.due_tick, max(plan.next_review_tick, state.current_tick + cooldown))
            if due_tick < queued.due_tick:
                return queued.model_copy(update={"due_tick": due_tick, "revision": queued.revision + 1})
        return None
    if old is None:
        return None
    due_tick = plan.next_review_tick
    if old.completed_runs > 1:
        due_tick = max(due_tick, old.due_tick + max(120, state.calendar.day_seconds // 24))
    if due_tick > _MAX_TICK or not any(
        goal.id in plan.goal_ids and goal.owner_id == plan.actor_id and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= due_tick) for goal in state.goals
    ):
        return None
    return _rearm_npc_review(old, due_tick)


def build_npc_provider_unavailable_review(
    state: WorldState, world_id: UUID, actor_id: UUID,
) -> ScheduledEventRecord | None:
    """Schedule one bounded retry after a planner cannot produce a decision.

    Keep the next authored occurrence at its original time. After the authored
    schedule is exhausted, add one occurrence at a time with increasing delays
    up to the shared automatic-review cap. Unusable structured output uses the
    same registered cooldown and run limit as provider unavailability.
    """
    exhausted = _exhausted_npc_review(state, world_id, actor_id)
    if exhausted is None:
        return None
    interval = max(_PROVIDER_RETRY_DELAY_TICKS, state.calendar.day_seconds // 24)
    backoff = 2 ** min(exhausted.completed_runs - 1, 5)
    due_tick = state.current_tick + interval * backoff
    if due_tick > _MAX_TICK:
        return None
    if not any(
        goal.owner_id == actor_id and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= due_tick)
        for goal in state.goals
    ):
        return None

    return _rearm_npc_review(exhausted, due_tick)


def npc_decision_window_tick(state: WorldState, actor_id: UUID, not_before_tick: int) -> int:
    """Compute the next daily phase. A value beyond the clock means no usable window."""
    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in _CHARACTER_KINDS or actor.status != "active":
        return _MAX_TICK + 1
    try:
        raw = actor.components.get("decision_availability")
        availability = None
        if raw is not None:
            from .components import DecisionAvailabilityComponent

            availability = DecisionAvailabilityComponent.model_validate(raw)
        from .decision_availability import next_decision_available_tick

        day = state.calendar.day_seconds
        midnight, phase = divmod(not_before_tick, day)
        return midnight * day + next_decision_available_tick(availability, phase, day)
    except (TypeError, ValueError) as exc:
        raise InvalidEvent("NPC decision availability is invalid.") from exc


def _commitment_review_series(state: WorldState, actor_id: UUID, first_tick: int, deadline: int):
    """Choose at most three whole-day opportunities inside the live deadline."""
    day = state.calendar.day_seconds
    remaining_days = max(0, (deadline - first_tick) // day)
    if remaining_days == 0:
        return first_tick, None, 1
    interval_days = max(1, min(14, remaining_days // 2))
    runs = min(3, remaining_days // interval_days + 1)
    return first_tick, interval_days * day if runs > 1 else None, runs


def schedule_npc_commitment_review(
    state: WorldState, world_id: UUID, actor_id: UUID, deadline: int,
) -> ScheduledEventRecord | None:
    """Wake a person in a real decision window without shifting their normal cadence.

    Unmarked saves use the exact pre-v1 deadline-derived wake so historical
    command replays retain the original due ticks.
    """
    if npc_review_dispatch_settings(state) is None:
        # Frozen v0 derivation: retain the historical deadline arithmetic and
        # in-place early wake. Do not reinterpret its old event windows.
        remaining = deadline - state.current_tick
        if remaining < 0:
            return None
        interval = max(1, (remaining - 1) // 2)
        runs = min(3, remaining + 1)
        due_tick = deadline - (runs - 1) * interval
        schedule_id = npc_plan_review_schedule_id(world_id, actor_id)
        existing = next((row for row in state.scheduled_events if row.id == schedule_id), None)
        if existing is None:
            return build_npc_plan_review_schedule(
                state, world_id, actor_id, due_tick,
                repeat_ticks=interval if runs > 1 else None, max_runs=runs,
            )
        if existing.status == "queued":
            validate_npc_plan_review_schedule(state, existing, world_id)
            if existing.due_tick > due_tick:
                return existing.model_copy(update={"due_tick": due_tick, "revision": existing.revision + 1})
            return None
        exhausted = _exhausted_npc_review(state, world_id, actor_id)
        return _rearm_npc_review(exhausted, due_tick) if exhausted is not None else None
    if state.current_tick >= deadline or state.current_tick == _MAX_TICK:
        return None
    first_tick = npc_decision_window_tick(state, actor_id, state.current_tick + 1)
    if first_tick > min(deadline, _MAX_TICK):
        return None
    first_tick, repeat_ticks, runs = _commitment_review_series(state, actor_id, first_tick, deadline)
    schedule_id = npc_plan_review_schedule_id(world_id, actor_id)
    existing = next((row for row in state.scheduled_events if row.id == schedule_id), None)
    if existing is None:
        return build_npc_plan_review_schedule(
            state, world_id, actor_id, first_tick,
            repeat_ticks=repeat_ticks, max_runs=runs,
        )
    if existing.status == "queued":
        validate_npc_plan_review_schedule(state, existing, world_id)
        if existing.due_tick <= first_tick:
            return None
        if existing.max_runs >= _MAX_RUNS or existing.completed_runs >= _MAX_RUNS - 1:
            return None
        resume = existing.payload.get("commitment_resume")
        if resume is None:
            resume = {
                "due_tick": existing.due_tick,
                "repeat_ticks": existing.repeat_ticks,
                "max_runs": existing.max_runs,
                "completed_runs": existing.completed_runs,
            }
        return existing.model_copy(update={
            "due_tick": first_tick,
            "revision": existing.revision + 1,
            "payload": {**existing.payload, "commitment_resume": resume},
        })
    # A new commitment grants one consideration even after an earlier
    # proposal used all its automatic retries. It does not reset their cap.
    exhausted = _exhausted_npc_review(state, world_id, actor_id, new_commitment=True)
    return _rearm_npc_review(exhausted, first_tick) if exhausted is not None else None


def _exhausted_npc_review(
    state: WorldState, world_id: UUID, actor_id: UUID, *, new_commitment: bool = False,
) -> ScheduledEventRecord | None:
    schedule_id = npc_plan_review_schedule_id(world_id, actor_id)
    old = next((row for row in state.scheduled_events if row.id == schedule_id), None)
    if (
        old is None or old.status != "completed" or old.completed_runs != old.max_runs
        or old.completed_runs >= (_MAX_RUNS if new_commitment else _AUTOMATIC_REVIEW_RUN_LIMIT)
    ):
        return None
    validate_npc_plan_review_schedule(state, old, world_id)
    if state.entities[actor_id].status != "active" or actor_id == state.player_id:
        return None
    return old


def review_on_received_gift(state: WorldState, event: PrivateGiftChangedEvent) -> ScheduledEventRecord | None:
    """Make the recipient's own review available before an offer expires, when possible."""
    if (event.operation != "offer" or state.metadata.get("npc_private_gift_choices_v1") is not True
            or state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is not True):
        return None
    from .social_requests import social_response_opportunity_tick

    recipient = event.offer.recipient_id
    actor = state.entities.get(recipient)
    if actor is None or actor.status != "active" or recipient == state.player_id:
        return None
    due = social_response_opportunity_tick(state, recipient, state.current_tick)
    if due >= event.offer.expires_at_tick:
        return None
    schedule = build_npc_plan_review_schedule(state, event.world_id, recipient, due, allow_goal_less=True)
    existing = next((row for row in state.scheduled_events if row.id == schedule.id), None)
    if existing is None:
        return schedule
    if existing.status == "queued":
        if existing.due_tick <= schedule.due_tick and existing.payload.get("allow_goal_less") is True:
            return None
        return existing.model_copy(update={
            "due_tick": min(existing.due_tick, schedule.due_tick),
            "payload": schedule.payload, "revision": existing.revision + 1,
        })
    if existing.status == "completed" and existing.max_runs < _MAX_RUNS:
        return _rearm_npc_review(existing, schedule.due_tick).model_copy(update={"payload": schedule.payload})
    return None


def _rearm_npc_review(old: ScheduledEventRecord, due_tick: int) -> ScheduledEventRecord:
    return ScheduledEventRecord.model_validate(old.model_dump(mode="python") | {
        "revision": old.revision + 1,
        "status": "queued",
        "due_tick": due_tick,
        "max_runs": old.max_runs + 1,
        # Exactly one run remains after a rearm. The repeat field is required
        # by the existing schedule contract when the total run cap exceeds one.
        "repeat_ticks": old.repeat_ticks or 1,
    })


def build_npc_goal_followup_review(
    state: WorldState, world_id: UUID, plan: NpcPlan, fulfilled_ids: tuple[UUID, ...],
) -> ScheduledEventRecord | None:
    """Give a newly available goal a timely decision opportunity."""
    if state.metadata.get(NPC_GOAL_FOLLOWUP_REVIEW_POLICY) is not True or plan.status != "completed":
        return None
    old = _exhausted_npc_review(state, world_id, plan.actor_id)
    from .ambient_events import AMBIENT_FOLLOWUP_POLICY

    pending = None
    if old is None and state.metadata.get(AMBIENT_FOLLOWUP_POLICY) is True:
        schedule_id = npc_plan_review_schedule_id(world_id, plan.actor_id)
        pending = next((row for row in state.scheduled_events if row.id == schedule_id and row.status == "queued"), None)
        if pending is not None:
            validate_npc_plan_review_schedule(state, pending, world_id)
    if old is None and pending is None:
        return None
    due_tick = state.current_tick + 120
    if old is not None and old.completed_runs > 1:
        due_tick = max(due_tick, old.due_tick + max(120, state.calendar.day_seconds // 24))
    if due_tick > _MAX_TICK:
        return None

    owned = [goal for goal in state.goals if goal.owner_id == plan.actor_id]
    newly_fulfilled = frozenset(fulfilled_ids)
    receipts = set(plan.evidence_refs)
    completed_by_plan = newly_fulfilled | {
        goal.id for goal in owned if goal.id in plan.goal_ids and goal.status == "succeeded"
        and receipts.intersection(goal.evidence_refs)
    }
    if not completed_by_plan:
        return None
    completed = newly_fulfilled | {goal.id for goal in owned if goal.status == "succeeded"}
    for goal in owned:
        if goal.id in completed or goal.status != "active" or (goal.deadline is not None and goal.deadline < due_tick):
            continue
        prerequisites = {condition.target_id for condition in goal.conditions if condition.kind == "goal_completed"}
        if (
            prerequisites & completed_by_plan and prerequisites <= completed
            and not npc_goal_conditions_met(state, goal, fulfilled=newly_fulfilled)
        ):
            if old is not None:
                return _rearm_npc_review(old, due_tick)
            if (
                pending.due_tick > due_tick
                and any(condition.kind == "report_topic_inspection" for condition in goal.conditions)
            ):
                return pending.model_copy(update={"due_tick": due_tick, "revision": pending.revision + 1})
    return None


def with_npc_failure_review(state: WorldState, event: NpcPlanRevisedEvent) -> NpcPlanRevisedEvent:
    schedule = build_npc_failure_review(state, event.world_id, event.plan)
    if schedule is None:
        return event
    return event.model_copy(update={
        "automatic_review_tick": schedule.due_tick,
        "plan": event.plan.model_copy(update={"next_review_tick": schedule.due_tick}),
    })


def queued_npc_plan_reviews(
    state: WorldState,
    namespace_id: UUID,
    *,
    due_only: bool = True,
) -> list[ScheduledEventRecord]:
    """Enumerate registered queued reviews in stable due order.

    With ``due_only=True`` only an exact current-tick match is returned, and
    an overdue schedule is an error so the host cannot silently skip a review.
    """
    rows: list[ScheduledEventRecord] = []
    for schedule in state.scheduled_events:
        if schedule.handler_id != NPC_PLAN_REVIEW_HANDLER_ID or schedule.status != "queued":
            continue
        validate_npc_plan_review_schedule(state, schedule, namespace_id)
        if due_only:
            if schedule.due_tick < state.current_tick:
                raise InvalidEvent("NPC plan review schedule is overdue and must be handled explicitly.")
            if schedule.due_tick == state.current_tick:
                rows.append(schedule)
        else:
            rows.append(schedule)
    return sorted(rows, key=lambda item: (item.due_tick, item.priority, str(item.id)))
