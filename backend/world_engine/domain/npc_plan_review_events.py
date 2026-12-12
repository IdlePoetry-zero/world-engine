"""Author-only event for one exact, scheduled NPC plan review occurrence."""

from __future__ import annotations

from typing import Annotated, Literal, TYPE_CHECKING
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, TypeAdapter, field_validator, model_validator

from .components import GoalRecord, ScheduledEventRecord
from .errors import InvalidEvent
from .relationship_promises import PromiseReviewChoice
from .npc_personal_initiative import work_application_posting_id
from .npc_plan_review import (
    NPC_PLAN_REVIEW_HANDLER_ID,
    NPC_PLAN_REVIEW_HANDLER_VERSION,
    NPC_PLAN_REVIEW_PHASE,
    NPC_MODEL_UNAVAILABLE_REASON,
    NPC_MODEL_OUTPUT_DEFER_REASONS,
    NPC_PLANNING_REJECTIONS,
    NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON,
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    build_npc_plan_review_schedule,
    build_npc_provider_unavailable_review,
    npc_plan_review_schedule_id,
    _npc_plan_review_request_id_for_occurrence,
    validate_npc_plan_review_schedule,
)

if TYPE_CHECKING:
    from .models import WorldState

NPC_PLAN_REVIEW_RESOLVED_EVENT_TYPE = "core.npc_plan_review_resolved.v1"
NPC_PLAN_REVIEW_OUTCOMES = frozenset({"ready", "defer", "declined", "invalid", "skipped"})
_AUTHOR_ONLY = {"policy": "author_only"}
_MIN_TICK = -(2**63)
_MAX_TICK = 2**63 - 1
_MAX_REVISION = 2**63 - 1
_REASON_PATTERN = r"^[a-z][a-z0-9_.-]{0,79}$"
_CHARACTER_KINDS = frozenset({"character", "person"})


def npc_plan_review_event_id(
    command_id: UUID,
    ruleset_version: str,
    scheduled_event_id: UUID,
    expected_schedule_revision: int,
) -> UUID:
    """Return the deterministic event ID for one command-bound occurrence."""
    if not isinstance(command_id, UUID) or not isinstance(scheduled_event_id, UUID):
        raise ValueError("NPC plan review event IDs require command and schedule UUIDs")
    if not isinstance(ruleset_version, str) or not ruleset_version.strip():
        raise ValueError("NPC plan review event IDs require a ruleset version")
    if (
        type(expected_schedule_revision) is not int
        or not 1 <= expected_schedule_revision <= _MAX_REVISION
    ):
        raise ValueError("NPC plan review event revision must be a positive signed 64-bit integer")
    return uuid5(
        command_id,
        f"{ruleset_version}:npc_plan_review:{scheduled_event_id}:{expected_schedule_revision}",
    )


class NpcPlanReviewEventModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        validate_assignment=True,
        allow_inf_nan=False,
    )


class NpcPlanReviewScheduledEvent(NpcPlanReviewEventModel):
    """Record an explicit, bounded author enrollment for an existing goal."""

    type: Literal["core.npc_plan_review_scheduled.v1"] = "core.npc_plan_review_scheduled.v1"
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    author_id: UUID
    actor_id: UUID
    expected_previous_revision: StrictInt | None = Field(default=None, ge=1)
    schedule: ScheduledEventRecord
    visibility: dict[str, str] = Field(default_factory=lambda: dict(_AUTHOR_ONLY))

    @model_validator(mode="after")
    def validate_binding(self):
        if self.event_id != uuid5(self.command_id, f"schedule-npc-review:{self.actor_id}"):
            raise ValueError("NPC review enrollment must use a command-bound event ID")
        if self.visibility != _AUTHOR_ONLY:
            raise ValueError("NPC review enrollment is author-only")
        return self


def plan_authored_npc_review(
    state: WorldState, world_id: UUID, actor_id: UUID, *, max_runs: int, repeat_ticks: int | None,
) -> tuple[ScheduledEventRecord, int | None]:
    schedule = build_npc_plan_review_schedule(
        state, world_id, actor_id, state.current_tick + state.calendar.day_seconds,
        max_runs=max_runs, repeat_ticks=repeat_ticks,
    )
    if any(
        row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID and row.status == "queued"
        and row.payload.get("actor_id") == str(actor_id) for row in state.scheduled_events
    ):
        raise InvalidEvent("This NPC already has a queued review series.")
    previous = next((row for row in state.scheduled_events if row.id == schedule.id), None)
    if previous is None:
        return schedule, None
    validate_npc_plan_review_schedule(state, previous, world_id)
    return schedule.model_copy(update={"revision": previous.revision + 1}), previous.revision


def apply_npc_plan_review_scheduled(state: WorldState, event: NpcPlanReviewScheduledEvent) -> list[ScheduledEventRecord]:
    schedule, revision = plan_authored_npc_review(
        state, event.world_id, event.actor_id, max_runs=event.schedule.max_runs,
        repeat_ticks=event.schedule.repeat_ticks,
    )
    if event.schedule != schedule or event.expected_previous_revision != revision:
        raise InvalidEvent("NPC review enrollment does not match its current eligible actor and schedule.")
    return [*[row for row in state.scheduled_events if row.id != schedule.id], schedule]


def validate_authored_npc_review_scope(events, *, world_id, branch_id, command_id, command_actor_id):
    for event in events:
        if isinstance(event, NpcPlanReviewScheduledEvent) and (
            event.world_id, event.branch_id, event.command_id, event.author_id,
        ) != (world_id, branch_id, command_id, command_actor_id):
            raise InvalidEvent("NPC review enrollment does not match the current command scope.")


class NpcPlanReviewResolvedEvent(NpcPlanReviewEventModel):
    """Resolve one due review as a proposal result, without executing its plan."""

    type: Literal["core.npc_plan_review_resolved.v1"] = NPC_PLAN_REVIEW_RESOLVED_EVENT_TYPE
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    scheduled_event_id: UUID
    expected_schedule_revision: StrictInt = Field(ge=1, le=_MAX_REVISION)
    actor_id: UUID
    at_tick: StrictInt = Field(ge=_MIN_TICK, le=_MAX_TICK)
    decision_request_id: UUID
    based_on_state_version: StrictInt = Field(ge=0, le=_MAX_REVISION)
    source: Literal["model", "policy"]
    outcome: Literal["ready", "defer", "declined", "invalid", "skipped"]
    plan_id: UUID | None = None
    social_response_request_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    social_response_revision: StrictInt | None = Field(default=None, ge=1, le=_MAX_REVISION, exclude_if=lambda value: value is None)
    promise_choice: PromiseReviewChoice | None = Field(default=None, exclude_if=lambda value: value is None)
    declined_goal_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    decline_reason: Annotated[StrictStr, Field(min_length=1, max_length=1200)] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    model_call_id: Annotated[StrictStr, Field(min_length=1, max_length=128)] | None = None
    reason: Annotated[StrictStr, Field(min_length=1, max_length=80, pattern=_REASON_PATTERN)]
    decision_note: Annotated[StrictStr, Field(min_length=1, max_length=1200)] | None = None
    opportunity_candidate_count: StrictInt | None = Field(
        default=None, ge=0, le=1000, exclude_if=lambda value: value is None,
    )
    retryable_failure: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    visibility: dict[str, str] = Field(default_factory=lambda: dict(_AUTHOR_ONLY))

    def require_author_visibility(self) -> None:
        if self.visibility != _AUTHOR_ONLY:
            raise ValueError("NPC plan review events have fixed author_only visibility")

    @field_validator("model_call_id")
    @classmethod
    def model_call_id_is_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("model_call_id must be a bounded single-line trace identifier")
        return value

    @model_validator(mode="after")
    def review_event_is_bound_and_private(self) -> NpcPlanReviewResolvedEvent:
        if self.event_id != npc_plan_review_event_id(
            self.command_id,
            self.ruleset_version,
            self.scheduled_event_id,
            self.expected_schedule_revision,
        ):
            raise ValueError("NPC plan review event ID must bind command, schedule, and revision")
        if self.decision_request_id != _npc_plan_review_request_id_for_occurrence(
            self.command_id,
            self.ruleset_version,
            self.scheduled_event_id,
            self.expected_schedule_revision,
        ):
            raise ValueError("NPC plan review request ID must bind command, ruleset, schedule, and revision")
        if self.promise_choice is not None and self.outcome != "defer":
            raise ValueError("A recorded promise choice requires a deferred plan review.")
        if self.outcome == "declined":
            if self.source != "model" or self.declined_goal_id is None or self.reason != "npc_planning_declined":
                raise ValueError("An explicit work refusal must be model-sourced and name its own application goal.")
        elif self.declined_goal_id is not None or self.decline_reason is not None:
            raise ValueError("Work refusal details are valid only for an explicit declined review.")
        if (self.outcome == "ready") != (self.plan_id is not None):
            raise ValueError("Only a ready NPC plan review may reference a plan_id")
        if (self.social_response_request_id is None) != (self.social_response_revision is None):
            raise ValueError("A bound social response review requires both request ID and revision")
        if self.source == "model" and self.model_call_id is None:
            raise ValueError("Model-sourced NPC plan review requires a model_call_id")
        if self.source == "policy" and self.model_call_id is not None:
            raise ValueError("Policy-sourced NPC plan review cannot claim a model_call_id")
        if self.outcome == "skipped" and self.source != "policy":
            raise ValueError("A skipped NPC plan review must be resolved by policy")
        if self.reason == NPC_MODEL_UNAVAILABLE_REASON and (
            self.source != "policy" or self.outcome != "defer"
        ):
            raise ValueError("Model unavailability must be recorded as a policy-sourced defer")
        if self.decision_note is not None and self.outcome != "defer":
            raise ValueError("An NPC decision note is valid only for a deferred choice.")
        if self.reason in NPC_MODEL_OUTPUT_DEFER_REASONS and self.outcome == "defer" and (
            self.source != "model" or self.model_call_id is None
        ):
            raise ValueError("An unusable model planning result must retain its model call as a defer")
        if self.retryable_failure:
            provider_failure = (
                self.source == "policy" and self.outcome == "defer"
                and self.reason == NPC_MODEL_UNAVAILABLE_REASON
            )
            unusable_output = (
                self.source == "model" and self.outcome == "defer"
                and self.reason in NPC_MODEL_OUTPUT_DEFER_REASONS and self.model_call_id is not None
            )
            invalid_proposal = (
                self.source == "model" and self.outcome == "invalid"
                and self.reason in NPC_PLANNING_REJECTIONS and self.model_call_id is not None
            )
            if not (provider_failure or unusable_output or invalid_proposal):
                raise ValueError("A retryable NPC failure must name an exact provider or proposal failure.")
        if self.reason == NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON and (
            self.source != "policy" or self.outcome != "skipped" or self.retryable_failure
        ):
            raise ValueError("An exhausted private-response retry must be a local policy skip.")
        self.require_author_visibility()
        return self


NpcPlanReviewEvent = Annotated[NpcPlanReviewResolvedEvent, Field(discriminator="type")]
NPC_PLAN_REVIEW_EVENT_ADAPTER = TypeAdapter(NpcPlanReviewEvent)
NPC_PLAN_REVIEW_EVENTS = (NpcPlanReviewResolvedEvent,)


def parse_npc_plan_review_event(
    value: NpcPlanReviewEvent | dict[str, object],
) -> NpcPlanReviewResolvedEvent:
    """Parse one registered-shape NPC review event."""
    return NPC_PLAN_REVIEW_EVENT_ADAPTER.validate_python(value)


def _actor_has_current_goal(state: WorldState, actor_id: UUID) -> bool:
    return any(
        goal.owner_id == actor_id
        and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= state.current_tick)
        for goal in state.goals
    )


def _validate_ready_plan(state: WorldState, event: NpcPlanReviewResolvedEvent) -> None:
    from .npc_plans import NpcPlan

    if event.plan_id is None:
        raise InvalidEvent("A ready NPC plan review requires a plan ID.")
    plan = next((item for item in state.npc_plans if item.plan_id == event.plan_id), None)
    if plan is None:
        raise InvalidEvent("A ready NPC plan review must include its created plan in the transaction state.")
    if (
        plan.actor_id != event.actor_id
        or plan.status != "ready"
        or plan.revision != 1
        or plan.current_step != 0
        or plan.created_tick != state.current_tick
        or plan.updated_tick != state.current_tick
    ):
        raise InvalidEvent("A ready NPC plan review must reference this actor's new current-tick ready plan.")
    expected_plan_id = uuid5(
        event.decision_request_id,
        f"npc.plan.v1:{event.actor_id}:{event.based_on_state_version}",
    )
    if plan.plan_id != expected_plan_id:
        raise InvalidEvent("Ready NPC plan ID is not bound to the decision request and state version.")
    if event.plan_id != plan.plan_id:
        raise InvalidEvent("Ready NPC plan review references the wrong plan.")
    # The import validates the stored record schema without making this layer
    # responsible for capability registration or execution evidence lookup.
    NpcPlan.model_validate(plan.model_dump(mode="python"))


def _declined_application_goal(state: WorldState, event: NpcPlanReviewResolvedEvent) -> GoalRecord:
    if event.declined_goal_id is None:
        raise InvalidEvent("An explicit work refusal must name its application goal.")
    if "social_request_id" in next(
        (row.payload for row in state.scheduled_events if row.id == event.scheduled_event_id), {},
    ):
        raise InvalidEvent("A private-message response review cannot decline a work application.")
    goal = next((row for row in state.goals if row.id == event.declined_goal_id), None)
    if (
        goal is None or goal.owner_id != event.actor_id or goal.status != "active"
        or goal.created_tick > event.at_tick
        or goal.deadline is not None and goal.deadline < event.at_tick
        or work_application_posting_id(goal) is None
    ):
        raise InvalidEvent("A work refusal must name this actor's own current application goal.")
    return goal


def apply_npc_plan_review_resolved(
    state: WorldState,
    event: NpcPlanReviewResolvedEvent | dict[str, object],
) -> WorldState:
    """Apply a review result and the exact scheduled occurrence completion.

    This pure transition does not advance time and does not execute a plan. A
    trusted host remains responsible for same-batch creation validation,
    branch/version compare-and-swap, external account control, and call trace
    provenance.
    """
    try:
        parsed = parse_npc_plan_review_event(event)
        parsed.require_author_visibility()
        if state.current_tick != parsed.at_tick:
            raise InvalidEvent("NPC plan review must resolve at the current world tick.")
        schedule = next(
            (item for item in state.scheduled_events if item.id == parsed.scheduled_event_id),
            None,
        )
        if schedule is None:
            raise InvalidEvent("NPC plan review schedule does not exist.")
        if schedule.revision != parsed.expected_schedule_revision:
            raise InvalidEvent("NPC plan review schedule revision is stale.")
        actor_id = validate_npc_plan_review_schedule(state, schedule, parsed.world_id)
        if (
            schedule.status != "queued"
            or schedule.due_tick != state.current_tick
            or schedule.phase != NPC_PLAN_REVIEW_PHASE
            or schedule.handler_id != NPC_PLAN_REVIEW_HANDLER_ID
            or schedule.handler_version != NPC_PLAN_REVIEW_HANDLER_VERSION
            or actor_id != parsed.actor_id
            or schedule.payload.get("actor_id") != str(parsed.actor_id)
        ):
            raise InvalidEvent("NPC plan review does not match the exact queued scheduled occurrence.")
        actor = state.entities.get(parsed.actor_id)
        if actor is None or actor.kind not in _CHARACTER_KINDS:
            raise InvalidEvent("NPC plan review actor must be an existing person.")
        social_request_id = schedule.payload.get("social_request_id")
        if parsed.retryable_failure and social_request_id is None:
            raise InvalidEvent("Retryable model failures are valid only for a scheduled private response.")
        if parsed.retryable_failure:
            from .npc_plan_review import npc_review_dispatch_enabled

            if not npc_review_dispatch_enabled(state):
                raise InvalidEvent("Versioned private-response retries require the v1 review-dispatch policy.")
        if (parsed.reason == NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON
                and (social_request_id is None or schedule.payload.get("retry_exhausted") is not True)):
            raise InvalidEvent("A response retry exhaustion must match its exact deadline-only wake.")

        actor_eligible = (
            actor.status == "active"
            and parsed.actor_id != state.player_id
            and (
                _actor_has_current_goal(state, parsed.actor_id)
                or schedule.payload.get("allow_goal_less") is True
                and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True
                or "social_request_id" in schedule.payload
                and any(
                    row.request_id == UUID(str(schedule.payload.get("social_request_id")))
                    and row.revision == schedule.payload.get("social_request_revision")
                    and row.response_owner_id == parsed.actor_id
                    and row.status in {"pending", "countered", "deferred"}
                    and row.due_tick >= state.current_tick
                    for row in state.social_requests
                )
            )
        )
        from .npc_social_response import (
            NPC_REMOTE_SOCIAL_RESPONSE_POLICY,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY,
            NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON,
            NPC_SOCIAL_RESPONSE_PLAN_DEFER_REASONS,
            npc_social_response_plan_block_reason,
            npc_social_response_same_tick_cancelled_plan,
        )

        response_plan_defer = parsed.reason in NPC_SOCIAL_RESPONSE_PLAN_DEFER_REASONS
        if response_plan_defer:
            social_request_id = schedule.payload.get("social_request_id")
            if (state.metadata.get(NPC_SINGLE_ACTIVE_RESPONSE_POLICY) is not True
                    or parsed.outcome != "defer"):
                raise InvalidEvent("A response-plan deferral requires the exact live private response.")
            if parsed.reason == NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON:
                request_id = parsed.social_response_request_id
                request_revision = parsed.social_response_revision
                if (state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is not True
                        or parsed.source != "model"
                        or request_id is None or request_revision is None
                        or social_request_id is not None
                        and (str(request_id) != str(social_request_id)
                             or request_revision != schedule.payload.get("social_request_revision"))
                        or npc_social_response_same_tick_cancelled_plan(
                            state, parsed.actor_id, request_id, request_revision,
                        ) is None):
                    raise InvalidEvent("Same-tick response retry deferral requires a matching cancelled counterpart-obstructed plan.")
            else:
                if (social_request_id is None
                        or parsed.social_response_request_id is not None
                        or parsed.social_response_revision is not None):
                    raise InvalidEvent("A response-plan deferral requires the exact active or not-yet-due response plan.")
                request_id = UUID(str(social_request_id))
                request_revision = schedule.payload.get("social_request_revision")
                if (parsed.source != "policy"
                        or npc_social_response_plan_block_reason(
                            state, parsed.actor_id, request_id, request_revision,
                        ) != parsed.reason):
                    raise InvalidEvent("A response-plan deferral requires the exact active or not-yet-due response plan.")
        if parsed.outcome == "skipped":
            if parsed.plan_id is not None or parsed.source != "policy":
                raise InvalidEvent("A skipped review can only be a policy result without a plan.")
        else:
            if not actor_eligible:
                raise InvalidEvent("An ineligible actor's queued NPC plan review must be skipped.")
            if parsed.outcome == "ready":
                _validate_ready_plan(state, parsed)
            elif parsed.plan_id is not None:
                raise InvalidEvent("Non-ready NPC plan review outcomes cannot reference a plan.")
            if parsed.outcome == "declined":
                _declined_application_goal(state, parsed)

        from .gameplay_events import ScheduledEventCompletedEvent
        from .reducers import _apply_scheduled_event_completion

        completion = ScheduledEventCompletedEvent(
            event_id=uuid5(
                parsed.command_id,
                f"{parsed.ruleset_version}:npc_plan_review.schedule_completed:"
                f"{parsed.scheduled_event_id}:{parsed.expected_schedule_revision}",
            ),
            scheduled_event_id=parsed.scheduled_event_id,
            expected_revision=parsed.expected_schedule_revision,
            visibility=dict(_AUTHOR_ONLY),
        )
        updated = _apply_scheduled_event_completion(state, completion, npc_review_validated=True)
        commitment_resume = schedule.payload.get("commitment_resume")
        if commitment_resume is not None:
            from .models import WorldState as RuntimeWorldState

            completed_review = next((row for row in updated.scheduled_events if row.id == schedule.id), None)
            if completed_review is None:
                raise InvalidEvent("A preempted NPC review lost its regular schedule receipt.")
            resumed_payload = dict(schedule.payload)
            resumed_payload.pop("commitment_resume", None)
            resumed = completed_review.model_copy(update={
                "revision": completed_review.revision + 1,
                "status": "queued",
                "due_tick": commitment_resume["due_tick"],
                "repeat_ticks": commitment_resume["repeat_ticks"],
                "max_runs": commitment_resume["max_runs"],
                "completed_runs": commitment_resume["completed_runs"],
                "payload": resumed_payload,
            })
            schedules = [resumed if row.id == resumed.id else row for row in updated.scheduled_events]
            updated = RuntimeWorldState.model_validate(
                updated.model_dump(mode="python") | {"scheduled_events": schedules},
            )
        if parsed.outcome == "declined":
            goal = _declined_application_goal(updated, parsed)
            if parsed.event_id in goal.evidence_refs:
                raise InvalidEvent("The same work refusal receipt cannot be attached twice.")
            declined = goal.model_copy(update={
                "status": "abandoned",
                "evidence_refs": [*goal.evidence_refs, parsed.event_id],
                "private_closure_kind": "work_application_declined",
                "private_closure_note": parsed.decline_reason,
                "updated_tick": state.current_tick,
                "revision": goal.revision + 1,
            })
            goals = [declined if row.id == goal.id else row for row in updated.goals]
            from .models import WorldState as RuntimeWorldState

            updated = RuntimeWorldState.model_validate(updated.model_dump(mode="python") | {"goals": goals})
        retry_exhausted = parsed.reason == NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON
        if retry_exhausted:
            request = next((row for row in updated.social_requests
                            if str(row.request_id) == str(social_request_id)), None)
            if (request is None or request.revision != schedule.payload.get("social_request_revision")
                    or request.response_owner_id != parsed.actor_id
                    or request.status not in {"pending", "countered", "deferred"}
                    or request.due_tick > state.current_tick):
                raise InvalidEvent("A deadline-only response wake requires the exact expired private request.")
            from .models import WorldState as RuntimeWorldState

            unavailable = request.model_copy(update={
                "status": "unable_to_reply", "updated_tick": state.current_tick,
                "response_owner_id": None, "response_opportunity_tick": None,
                "deferred_until_tick": None, "unavailable_reason": "response_expired",
                "revision": request.revision + 1,
            })
            requests = [unavailable if row.request_id == request.request_id else row
                        for row in updated.social_requests]
            updated = RuntimeWorldState.model_validate(
                updated.model_dump(mode="python") | {"social_requests": requests},
            )
        if (social_request_id is not None and parsed.outcome != "ready" and not response_plan_defer
                and not parsed.retryable_failure and not retry_exhausted):
            request = next((row for row in updated.social_requests
                            if str(row.request_id) == str(social_request_id)), None)
            if (request is not None and request.response_owner_id == parsed.actor_id
                    and request.revision == schedule.payload.get("social_request_revision")
                    and request.status in {"pending", "countered", "deferred"}
                    and parsed.reason != "npc_review_actor_user_controlled"):
                from .models import WorldState as RuntimeWorldState

                reason = "recipient_unavailable" if parsed.outcome == "skipped" else "no_response_decision"
                unavailable = request.model_copy(update={
                    "status": "unable_to_reply", "updated_tick": state.current_tick,
                    "response_owner_id": None, "response_opportunity_tick": None,
                    "deferred_until_tick": None, "unavailable_reason": reason,
                    "revision": request.revision + 1,
                })
                requests = [unavailable if row.request_id == request.request_id else row
                            for row in updated.social_requests]
                intermediate = RuntimeWorldState.model_validate(
                    updated.model_dump(mode="python") | {"social_requests": requests},
                )
                from .npc_plan_review import reconcile_npc_social_request_reviews

                scheduled_events = reconcile_npc_social_request_reviews(intermediate, parsed.world_id)
                updated = RuntimeWorldState.model_validate(
                    intermediate.model_dump(mode="python") | {"scheduled_events": scheduled_events},
                )
        if parsed.retryable_failure:
            from .models import WorldState as RuntimeWorldState
            request = next((row for row in updated.social_requests
                            if str(row.request_id) == str(social_request_id)), None)
            if (request is None or request.revision != schedule.payload.get("social_request_revision")
                    or request.response_owner_id != parsed.actor_id
                    or request.status not in {"pending", "countered", "deferred"}
                    or request.technical_retry_count >= 5):
                raise InvalidEvent("A retryable NPC failure requires the same live private request version.")
            # Validate the consumed schedule against *its* receipt. The next
            # schedule and request must then advance together, including when
            # another request temporarily takes the actor's only queue slot.
            from .npc_plan_review import build_npc_social_response_retry_review

            completed = next((row for row in updated.scheduled_events if row.id == schedule.id), None)
            retry = (build_npc_social_response_retry_review(updated, parsed.world_id, completed)
                     if completed is not None else None)
            if retry is None:
                raise InvalidEvent("A failed response must retain a bounded retry or a deadline wake.")
            retried_request = request.model_copy(update={
                "retry_policy_version": 1,
                "technical_retry_count": request.technical_retry_count + 1,
                "response_opportunity_tick": retry.due_tick,
                "technical_retry_exhausted": retry.payload.get("retry_exhausted", False),
            })
            updated = RuntimeWorldState.model_validate(updated.model_dump(mode="python") | {
                "social_requests": [retried_request if row.request_id == request.request_id else row
                                    for row in updated.social_requests],
                "scheduled_events": [retry if row.id == retry.id else row for row in updated.scheduled_events],
            })
            validate_npc_plan_review_schedule(updated, retry, parsed.world_id)
        if parsed.retryable_failure or parsed.reason in {
            NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON, NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON,
        }:
            from .models import WorldState as RuntimeWorldState
            from .npc_plan_review import reconcile_npc_social_request_reviews

            scheduled_events = reconcile_npc_social_request_reviews(updated, parsed.world_id)
            if scheduled_events != updated.scheduled_events:
                updated = RuntimeWorldState.model_validate(
                    updated.model_dump(mode="python") | {"scheduled_events": scheduled_events},
                )
        if parsed.promise_choice is not None:
            from .npc_commitments import record_return_review

            updated = record_return_review(updated, parsed.actor_id, parsed.promise_choice, parsed.event_id)
        if (
            social_request_id is None
            and (
            parsed.reason == NPC_MODEL_UNAVAILABLE_REASON
            or parsed.outcome == "defer" and parsed.reason in NPC_MODEL_OUTPUT_DEFER_REASONS
            )
        ):
            retry = build_npc_provider_unavailable_review(updated, parsed.world_id, parsed.actor_id)
            if retry is not None:
                from .models import WorldState as RuntimeWorldState

                scheduled_events = [
                    retry if item.id == retry.id else item for item in updated.scheduled_events
                ]
                updated = RuntimeWorldState.model_validate(
                    updated.model_dump(mode="python") | {"scheduled_events": scheduled_events}
                )
        return updated
    except InvalidEvent:
        raise
    except Exception as exc:
        raise InvalidEvent("NPC plan review event is invalid or cannot be applied.") from exc

