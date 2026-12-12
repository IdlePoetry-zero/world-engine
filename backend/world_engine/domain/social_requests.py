"""Private, consent-preserving NPC requests with verifiable follow-through."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, StrictBool, StrictInt, model_validator

from .components import (
    ComponentModel, DailyRoutineComponent, DecisionAvailabilityComponent, GoalCondition, GoalRecord,
    RelationRecord, ResourceName, SkillsComponent, VisibilityScope,
)
from .errors import InvalidEvent
from .investigation import entity_visible_to_actor
from .decision_availability import next_decision_available_tick
from .relationship_policy import INITIAL_RELATIONSHIP_SCORE, settle_relationship_change
if TYPE_CHECKING:
    from .models import WorldEntity, WorldState

MAX_SOCIAL_REQUEST_HORIZON_DAYS = 366
QUESTION_RESPONSE_WINDOW_DAYS = 7
SOCIAL_REQUEST_RESPONSE_GRACE_DAYS = 1
_MAX_TICK = 2**63 - 1


class VisitLocationRequest(ComponentModel):
    kind: Literal["visit_location"] = "visit_location"
    place_id: UUID


class PracticeSkillRequest(ComponentModel):
    kind: Literal["practice_skill"] = "practice_skill"
    skill_id: ResourceName
    practice_ticks: StrictInt = Field(gt=0, le=10_000_000)


class InspectAndReportRequest(ComponentModel):
    """Ask for a fresh check of a topic both participants already know."""

    kind: Literal["inspect_and_report"] = "inspect_and_report"
    # This is the requester's local record ID. The rule resolves the matching
    # observation held by the recipient before persisting the request.
    topic_record_id: UUID
    recipient_topic_record_id: UUID | None = Field(
        default=None,
        description="Internal normalized ID for the recipient's matching observation; do not supply in a new request.",
    )


class CollaborativeActivityRequest(ComponentModel):
    """An agreed human activity whose completion is not implied by a reply or arrival.

    ``terms_quote`` and its optional place/time quotes are copied from the exact
    private utterance. The database stores no invented task deadline: a time is
    present only when the speaker supplied one.
    """

    kind: Literal["collaborative_activity"] = "collaborative_activity"
    performer: Literal["speaker", "recipient"]
    terms_quote: str = Field(min_length=1, max_length=400)
    source_memory_id: UUID | None = None
    place_id: UUID | None = None
    place_quote: str | None = Field(default=None, min_length=1, max_length=160)
    time_quote: str | None = Field(default=None, min_length=1, max_length=160)
    scheduled_tick: StrictInt | None = None

    @model_validator(mode="after")
    def quotes_and_times_are_paired(self) -> CollaborativeActivityRequest:
        if (self.place_id is None) != (self.place_quote is None):
            raise ValueError("a collaborative place requires its exact phrase from the utterance")
        if (self.time_quote is None) != (self.scheduled_tick is None):
            raise ValueError("a collaborative time requires its exact phrase and a resolved world tick")
        if self.place_quote is not None and self.place_quote not in self.terms_quote:
            raise ValueError("the place phrase must be an exact substring of the undertaking quote")
        return self


DialogueRequestTask = Annotated[
    VisitLocationRequest | PracticeSkillRequest | InspectAndReportRequest | CollaborativeActivityRequest,
    Field(discriminator="kind"),
]


class SocialRequestRecord(ComponentModel):
    """A private request and its current explicit answer state.

    Request text stays in the two participants' private speech memories. This
    record carries only typed task terms and lifecycle receipts.
    """

    request_id: UUID
    requester_id: UUID
    recipient_id: UUID
    dialogue_kind: Literal["request", "question", "commitment"] = Field(
        default="request", exclude_if=lambda value: value == "request",
    )
    task: DialogueRequestTask | None = Field(default=None, exclude_if=lambda value: value is None)
    question_memory_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    response_anchor_memory_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    status: Literal[
        "pending", "countered", "deferred", "accepted", "fulfilled", "failed", "refused",
        "answered", "unable_to_reply",
    ]
    unavailable_reason: Literal["no_available_window", "no_response_decision", "recipient_unavailable", "response_expired"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    proposed_tick: StrictInt
    updated_tick: StrictInt
    due_tick: StrictInt
    response_opportunity_tick: StrictInt | None = Field(default=None, exclude_if=lambda value: value is None)
    response_owner_id: UUID | None = None
    deferred_until_tick: StrictInt | None = None
    latest_memory_id: UUID
    revision: StrictInt = Field(ge=1, le=2**63 - 1)
    retry_policy_version: StrictInt | None = Field(default=None, ge=1, le=1, exclude_if=lambda value: value is None)
    technical_retry_exhausted: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    technical_retry_count: StrictInt = Field(default=0, ge=0, le=5, exclude_if=lambda value: value == 0)
    goal_id: UUID | None = None
    requester_saw_outcome: bool | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def lifecycle_is_coherent(self) -> SocialRequestRecord:
        if self.requester_saw_outcome is not None and self.status not in {"fulfilled", "failed"}:
            raise ValueError("Only a settled request may record who observed its outcome.")
        if (self.technical_retry_count > 0) != (self.retry_policy_version is not None):
            raise ValueError("Technical response retries require their explicit policy version.")
        if self.technical_retry_exhausted and (
            not self.technical_retry_count
            or self.response_owner_id is not None and self.response_opportunity_tick != self.due_tick
        ):
            raise ValueError("An exhausted retry may only be held until the request deadline.")
        if self.requester_id == self.recipient_id:
            raise ValueError("a social request requires two distinct participants")
        self_commitment_without_response = (
            isinstance(self.task, CollaborativeActivityRequest)
            and self.task.performer == "speaker" and self.status in {"accepted", "fulfilled", "failed"}
            and self.response_owner_id is None and self.goal_id is not None
        )
        if (self.updated_tick < self.proposed_tick or self.due_tick < self.proposed_tick
                or self.due_tick == self.proposed_tick and not self_commitment_without_response):
            raise ValueError("a social request requires an ordered proposal, update, and future deadline")
        if self.dialogue_kind == "request":
            if self.task is None or self.question_memory_id is not None:
                raise ValueError("a task request requires typed task terms and cannot name a question memory")
        elif self.dialogue_kind == "question":
            if self.task is not None or self.question_memory_id is None:
                raise ValueError("a question record requires its original private memory and no task terms")
        elif (not isinstance(self.task, CollaborativeActivityRequest)
              or self.task.performer != "speaker" or self.question_memory_id is not None):
            raise ValueError("a commitment record must be a speaker-owned activity pledge")
        if self.dialogue_kind == "question" and self.question_memory_id is None:
            raise ValueError("a question record requires its original private memory and no task terms")
        if self.dialogue_kind == "question" and self.response_anchor_memory_id != self.question_memory_id:
            raise ValueError("a question response must remain anchored to its original incoming utterance")
        response_pending = self.status in {"pending", "countered"} or (
            self.status == "deferred" and self.response_owner_id is not None
        )
        if response_pending:
            if self.response_owner_id not in {self.requester_id, self.recipient_id} or self.goal_id is not None:
                raise ValueError("an unresolved request requires a participant who owes the next answer")
        elif self.response_owner_id is not None:
            raise ValueError("a resolved request cannot retain a pending answer")
        if (self.status == "deferred") != (self.deferred_until_tick is not None):
            raise ValueError("only a deferred request may carry a deferral time")
        if self.deferred_until_tick is not None and not self.updated_tick < self.deferred_until_tick <= self.due_tick:
            raise ValueError("a deferral must fall after the proposal and no later than its deadline")
        if (self.status in {"accepted", "fulfilled", "failed"}) != (self.goal_id is not None):
            raise ValueError("an accepted or settled request must identify its follow-through goal")
        if self.status == "answered" and (self.dialogue_kind != "question" or self.goal_id is not None):
            raise ValueError("only a question can settle as answered")
        if self.dialogue_kind == "question" and self.status in {"accepted", "fulfilled", "failed"}:
            raise ValueError("a question cannot create or settle a follow-through goal")
        if self.status == "unable_to_reply" and (self.response_owner_id is not None or self.goal_id is not None):
            raise ValueError("an unavailable response window cannot leave an answer owner or follow-through goal")
        if (self.status == "unable_to_reply") != (self.unavailable_reason is not None):
            raise ValueError("an unavailable response requires one explicit reason")
        if response_pending:
            if self.response_opportunity_tick is None:
                # Old published v1 request rows predate recipient scheduling.
                # Missing stays legacy; an explicitly null field on a new row
                # is malformed and must not silently remove its opportunity.
                if "response_opportunity_tick" in self.model_fields_set:
                    raise ValueError("an actionable social message cannot explicitly omit its response opportunity")
            elif self.response_opportunity_tick > self.due_tick:
                raise ValueError("an actionable social message requires an available response tick before its deadline")
        elif self.response_opportunity_tick is not None:
            raise ValueError("a settled social message cannot retain a future response tick")
        return self


def normalize_request_task(
    state: WorldState,
    requester: WorldEntity,
    recipient: WorldEntity,
    task: DialogueRequestTask,
) -> DialogueRequestTask:
    """Validate references and normalize an inspection topic to the recipient's record."""
    if isinstance(task, CollaborativeActivityRequest):
        if task.place_id is None:
            return task
        place = state.entities.get(task.place_id)
        if (place is None or place.kind not in {"place", "location"} or place.status != "active"
                or not entity_visible_to_actor(state, requester.id, place.id)
                or not entity_visible_to_actor(state, recipient.id, place.id)):
            raise InvalidEvent("The collaborative activity's named place is unavailable to both participants.")
        place_name = (place.name or "").strip()
        if not place_name or place_name.casefold() not in (task.place_quote or "").casefold():
            raise InvalidEvent("The collaborative place must be named in its quoted source phrase.")
        return task
    if isinstance(task, VisitLocationRequest):
        place = state.entities.get(task.place_id)
        if (place is None or place.kind not in {"place", "location"} or place.status != "active"
                or not entity_visible_to_actor(state, requester.id, place.id)
                or not entity_visible_to_actor(state, recipient.id, place.id)):
            raise InvalidEvent("The requested destination is unavailable.")
        return task
    if isinstance(task, PracticeSkillRequest):
        try:
            skills = SkillsComponent.model_validate(recipient.components.get("skills"))
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("The recipient has no registered skill record for this request.") from exc
        skill = skills.skills.get(task.skill_id)
        if skill is None or skill.trained_ticks + task.practice_ticks > 10_000_000_000:
            raise InvalidEvent("The requested skill practice is unavailable.")
        return task

    requested = next((row for row in state.knowledge if row.id == task.topic_record_id), None)
    if (
        requested is None or requested.holder_id != requester.id or requested.kind != "observation"
        or requested.subject_id is None or requested.source_event_id is None
        or requested.received_tick > state.current_tick
    ):
        raise InvalidEvent("The requested inspection topic is unavailable to the requester.")
    recipient_copy = next((
        row for row in state.knowledge
        if row.holder_id == recipient.id and row.kind == "observation"
        and row.subject_id == requested.subject_id and row.source_event_id == requested.source_event_id
        and row.received_tick <= state.current_tick
    ), None)
    if recipient_copy is None:
        raise InvalidEvent("The recipient does not share this inspection topic.")
    if task.recipient_topic_record_id is not None and task.recipient_topic_record_id != recipient_copy.id:
        raise InvalidEvent("The recipient's inspection record does not match the shared topic.")
    return InspectAndReportRequest(
        topic_record_id=requested.id,
        recipient_topic_record_id=recipient_copy.id,
    )


def _same_task_terms(existing: DialogueRequestTask | None, proposed: DialogueRequestTask | None) -> bool:
    if existing is None or proposed is None or type(existing) is not type(proposed):
        return False
    if isinstance(existing, CollaborativeActivityRequest) and isinstance(proposed, CollaborativeActivityRequest):
        return (
            existing.performer == proposed.performer
            and " ".join(existing.terms_quote.casefold().split())
            == " ".join(proposed.terms_quote.casefold().split())
            and existing.place_id == proposed.place_id
        )
    return existing.model_dump(mode="json", exclude={"recipient_topic_record_id"}) == proposed.model_dump(
        mode="json", exclude={"recipient_topic_record_id"},
    )


def _same_social_intent(
    state: WorldState,
    existing: SocialRequestRecord,
    operation: str,
    proposed_task: DialogueRequestTask | None,
    proposed_memory_claim: str,
) -> bool:
    if operation == "question":
        if existing.dialogue_kind != "question" or existing.question_memory_id is None:
            return False
        old_memory = next((row for row in state.knowledge if row.id == existing.question_memory_id), None)
        return old_memory is not None and old_memory.claim == proposed_memory_claim
    return _same_task_terms(existing.task, proposed_task)


def private_speech_utterance(state: WorldState, memory) -> str | None:
    """Return only the authored body from our canonical pair-private memory wrapper."""
    if memory.owner_id is None or memory.holder_id is None:
        return None
    speaker = state.entities.get(memory.owner_id)
    recipient = state.entities.get(memory.holder_id)
    if speaker is None or recipient is None:
        return None
    prefix = f'{speaker.name or "A person"} privately said to {recipient.name or "another person"}: 「'
    if not memory.claim.startswith(prefix) or not memory.claim.endswith("」"):
        return None
    return memory.claim[len(prefix):-1]


def plan_social_request_transition(
    state: WorldState,
    *,
    operation: Literal[
        "propose", "question", "commitment", "accept", "counter", "defer", "refuse", "answer_question", "defer_question",
    ],
    request_id: UUID,
    actor_id: UUID,
    memory_id: UUID,
    request_task: DialogueRequestTask | None = None,
    due_tick: int | None = None,
    deferred_until_tick: int | None = None,
    response_to_memory_id: UUID | None = None,
    expected_revision: int = 0,
    question_memory_id: UUID | None = None,
    task_time_tick: int | None = None,
    task_time_quote: str | None = None,
    protocol_version: Literal["social_request.v1", "social_request.v2", "social_request.v3"] = "social_request.v2",
) -> SocialRequestRecord:
    """Recompute one social request snapshot from an explicit speech receipt."""
    if protocol_version == "social_request.v1":
        return _plan_legacy_social_request_transition(
            state, operation=operation, request_id=request_id, actor_id=actor_id, memory_id=memory_id,
            request_task=request_task, due_tick=due_tick, deferred_until_tick=deferred_until_tick,
            expected_revision=expected_revision,
        )
    if protocol_version not in {"social_request.v2", "social_request.v3"}:
        raise InvalidEvent("Unsupported social request transition protocol.")
    memory = next((row for row in state.knowledge if row.id == memory_id), None)
    if memory is None or memory.kind != "memory" or memory.owner_id != actor_id or memory.received_tick != state.current_tick:
        raise InvalidEvent("A social request action must reference the actor's current private speech memory.")
    if memory.holder_id is None or memory.holder_id == actor_id or memory.visibility.policy != "subject_ids":
        raise InvalidEvent("A social request action needs one distinct private recipient.")
    pair = {actor_id, memory.holder_id}
    if set(memory.visibility.subject_ids) != pair:
        raise InvalidEvent("A social request action must remain private to its two participants.")

    if operation in {"propose", "question", "commitment"}:
        is_collaborative = isinstance(request_task, CollaborativeActivityRequest)
        if protocol_version == "social_request.v3" and operation not in {"propose", "commitment"} and is_collaborative:
            raise InvalidEvent("The collaborative protocol cannot create a plain question.")
        if protocol_version == "social_request.v3" and not is_collaborative and operation != "question":
            raise InvalidEvent("The collaborative protocol requires quoted activity terms.")
        if protocol_version == "social_request.v2" and is_collaborative:
            raise InvalidEvent("Collaborative activity terms require social_request.v3.")
        if operation == "commitment" and (
            protocol_version != "social_request.v3" or not is_collaborative
            or request_task.performer != "speaker" or due_tick is not None
            or expected_revision != 0 or deferred_until_tick is not None
            or response_to_memory_id is not None
        ):
            raise InvalidEvent("A self-commitment must be a new speaker-owned collaborative activity.")
        if operation == "question":
            if (request_task is not None or expected_revision != 0 or due_tick is not None
                    or deferred_until_tick is not None or question_memory_id is not None
                    or response_to_memory_id is not None):
                raise InvalidEvent("A private question carries no task commitment or model-chosen deadline.")
            expected_request_id = uuid5(memory.id, "social-question.v1")
            if request_id != expected_request_id or request_id in {row.request_id for row in state.social_requests}:
                raise InvalidEvent("A private question ID must be derived from its exact utterance memory.")
        elif operation == "propose":
            if is_collaborative:
                if (expected_revision != 0 or due_tick is not None
                        or deferred_until_tick is not None or response_to_memory_id is not None
                        or request_task.performer != "recipient"):
                    raise InvalidEvent("An invitation needs a recipient-owned activity and no invented task deadline.")
            elif (request_task is None or expected_revision != 0 or due_tick is None
                    or deferred_until_tick is not None or response_to_memory_id is not None):
                raise InvalidEvent("A new social request requires explicit typed terms and a future deadline.")
            if request_id in {row.request_id for row in state.social_requests}:
                raise InvalidEvent("The social request ID already exists.")
            if not is_collaborative and due_tick is not None and (
                due_tick <= state.current_tick or due_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds
            ):
                raise InvalidEvent("A social request deadline must be within the next 366 world days.")
        else:
            if (not is_collaborative or request_task.performer != "speaker"
                    or due_tick is not None or expected_revision != 0
                    or deferred_until_tick is not None or response_to_memory_id is not None):
                raise InvalidEvent("A self-commitment requires explicit speaker-owned collaborative terms.")
            if request_id in {row.request_id for row in state.social_requests}:
                raise InvalidEvent("The social commitment ID already exists.")
            if task_time_tick is not None or task_time_quote is not None:
                raise InvalidEvent("A new self-commitment carries its time only in the source task terms.")
        requester = state.entities.get(actor_id)
        recipient = state.entities.get(memory.holder_id)
        if (requester is None or recipient is None or requester.status != "active" or recipient.status != "active"
                or requester.kind not in {"character", "person"} or recipient.kind not in {"character", "person"}):
            raise InvalidEvent("A social message needs two active characters.")
        if operation in {"propose", "commitment"}:
            normalized_task = normalize_request_task(state, requester, recipient, request_task)
            if isinstance(normalized_task, CollaborativeActivityRequest):
                speech_body = private_speech_utterance(state, memory)
                if (normalized_task.source_memory_id not in {None, memory.id}
                        or speech_body is None or normalized_task.terms_quote not in speech_body
                        or normalized_task.place_quote is not None and normalized_task.place_quote not in speech_body
                        or normalized_task.time_quote is not None and normalized_task.time_quote not in speech_body):
                    raise InvalidEvent("Collaborative task terms must quote this exact private utterance.")
                normalized_task = normalized_task.model_copy(update={"source_memory_id": memory.id})
                if (normalized_task.scheduled_tick is not None
                        and (normalized_task.scheduled_tick <= state.current_tick
                             or normalized_task.scheduled_tick - state.current_tick
                             > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds)):
                    raise InvalidEvent("A quoted collaborative time must resolve to a future tick within one year.")
        else:
            normalized_task = None
        prior_open_same_intent = any(
            {row.requester_id, row.recipient_id} == pair
            and (row.status in {"pending", "countered"}
                 or row.status == "deferred" and row.response_owner_id is not None)
            and row.due_tick >= state.current_tick
            and _same_social_intent(state, row, operation, normalized_task, memory.claim)
            for row in state.social_requests
        )
        prior_active_same_commitment = any(
            {row.requester_id, row.recipient_id} == pair and row.status == "accepted"
            and isinstance(row.task, CollaborativeActivityRequest)
            and row.goal_id is not None
            and any(goal.id == row.goal_id and goal.status == "active" for goal in state.goals)
            and _same_task_terms(row.task, normalized_task)
            for row in state.social_requests
        )
        prior_closed_deferral = any(
            {row.requester_id, row.recipient_id} == pair and row.status == "deferred"
            and row.deferred_until_tick is not None and state.current_tick < row.deferred_until_tick
            and row.response_owner_id is None
            and _same_social_intent(state, row, operation, normalized_task, memory.claim)
            for row in state.social_requests
        )
        if prior_open_same_intent or prior_active_same_commitment:
            raise InvalidEvent("The same undertaking is already awaiting a response or remains active.")
        if prior_closed_deferral:
            raise InvalidEvent("Wait until the stated revisit time before repeating this exact question or undertaking.")
        if operation == "propose" and any(
            {row.requester_id, row.recipient_id} == pair and row.status == "fulfilled"
            and row.task is not None and normalized_task is not None
            and row.task.model_dump(exclude={"recipient_topic_record_id"}) == normalized_task.model_dump(
                exclude={"recipient_topic_record_id"},
            )
            and state.current_tick - row.updated_tick < state.calendar.day_seconds
            for row in state.social_requests
        ):
            raise InvalidEvent("The same pair just completed this exact request.")
        response_tick = social_response_opportunity_tick(state, recipient.id, state.current_tick)
        if operation == "question":
            horizon = MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds
            response_tick = min(response_tick, _MAX_TICK)
            due = max(
                state.current_tick + QUESTION_RESPONSE_WINDOW_DAYS * state.calendar.day_seconds,
                response_tick + QUESTION_RESPONSE_WINDOW_DAYS * state.calendar.day_seconds,
            )
            due = min(due, state.current_tick + horizon)
            status = "pending" if response_tick <= due else "unable_to_reply"
            response_owner_id = recipient.id if status == "pending" else None
            return SocialRequestRecord(
                request_id=request_id, requester_id=requester.id, recipient_id=recipient.id,
                dialogue_kind="question", task=None, question_memory_id=memory.id,
                response_anchor_memory_id=memory.id, status=status, proposed_tick=state.current_tick,
                updated_tick=state.current_tick, due_tick=due,
                response_opportunity_tick=response_tick if status == "pending" else None,
                response_owner_id=response_owner_id,
                unavailable_reason="no_available_window" if status == "unable_to_reply" else None,
                latest_memory_id=memory.id, revision=1,
            )
        response_tick = min(response_tick, _MAX_TICK)
        if operation == "commitment":
            commitment_id = uuid5(request_id, "social-request:follow-through")
            return SocialRequestRecord(
                request_id=request_id, requester_id=requester.id, recipient_id=recipient.id,
                dialogue_kind="commitment", task=normalized_task, response_anchor_memory_id=memory.id,
                status="accepted", proposed_tick=state.current_tick, updated_tick=state.current_tick,
                due_tick=state.current_tick, response_owner_id=None, response_opportunity_tick=None,
                latest_memory_id=memory.id, revision=1, goal_id=commitment_id,
            )
        if isinstance(normalized_task, CollaborativeActivityRequest):
            response_due = min(
                state.current_tick + max(state.calendar.day_seconds * QUESTION_RESPONSE_WINDOW_DAYS,
                                         response_tick - state.current_tick + state.calendar.day_seconds * QUESTION_RESPONSE_WINDOW_DAYS),
                state.current_tick + MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds,
            )
            status = "pending" if response_tick <= response_due else "unable_to_reply"
            return SocialRequestRecord(
                request_id=request_id, requester_id=requester.id, recipient_id=recipient.id,
                dialogue_kind="request", task=normalized_task, response_anchor_memory_id=memory.id,
                status=status, proposed_tick=state.current_tick, updated_tick=state.current_tick,
                due_tick=response_due, response_opportunity_tick=response_tick if status == "pending" else None,
                response_owner_id=recipient.id if status == "pending" else None,
                unavailable_reason="no_available_window" if status == "unable_to_reply" else None,
                latest_memory_id=memory.id, revision=1,
            )
        status = "pending" if response_tick <= due_tick else "unable_to_reply"
        return SocialRequestRecord(
            request_id=request_id, requester_id=requester.id, recipient_id=recipient.id,
            dialogue_kind="request", task=normalized_task, response_anchor_memory_id=memory.id,
            status=status, proposed_tick=state.current_tick, updated_tick=state.current_tick,
            due_tick=due_tick, response_opportunity_tick=response_tick if status == "pending" else None,
            response_owner_id=recipient.id if status == "pending" else None,
            unavailable_reason="no_available_window" if status == "unable_to_reply" else None,
            latest_memory_id=memory.id, revision=1,
        )

    if operation == "answer_question":
        request = next((row for row in state.social_requests if row.request_id == request_id), None)
        if (request is None or request.dialogue_kind != "question" or request.revision != expected_revision
                or actor_id != request.response_owner_id or request.status not in {"pending", "deferred"}
                or request.question_memory_id != question_memory_id
                or response_to_memory_id != request.question_memory_id
                or request.deferred_until_tick is not None and state.current_tick < request.deferred_until_tick):
            raise InvalidEvent("The actor cannot answer this question or its current revision is stale.")
        if state.current_tick > request.due_tick:
            raise InvalidEvent("The question's private response window has passed.")
        expected_counterpart = request.requester_id if actor_id == request.recipient_id else request.recipient_id
        if (memory.holder_id != expected_counterpart or set(memory.visibility.subject_ids) != pair
                or memory.speech_reply_to != request.question_memory_id):
            raise InvalidEvent("A question answer must privately reply to its original question memory.")
        return request.model_copy(update={
            "updated_tick": state.current_tick,
            "latest_memory_id": memory.id,
            "status": "answered",
            "response_owner_id": None,
            "response_opportunity_tick": None,
            "deferred_until_tick": None,
            "unavailable_reason": None,
            "revision": request.revision + 1,
        })

    request = next((row for row in state.social_requests if row.request_id == request_id), None)
    request_is_collaborative = bool(
        request is not None and isinstance(request.task, CollaborativeActivityRequest)
    )
    if operation != "defer_question" and (
        request_is_collaborative and protocol_version != "social_request.v3"
        or not request_is_collaborative and protocol_version == "social_request.v3"
    ):
        raise InvalidEvent("A social response must use the protocol version bound to its task terms.")
    is_question_defer = operation == "defer_question"
    allowed_statuses = {"pending", "countered", "deferred"}
    if (request is None or request.revision != expected_revision or actor_id != request.response_owner_id
            or request.status not in allowed_statuses
            or request.deferred_until_tick is not None and state.current_tick < request.deferred_until_tick
            or request.dialogue_kind == "question" and not is_question_defer
            or request.dialogue_kind == "request" and is_question_defer
            or request.dialogue_kind == "question" and request.question_memory_id != question_memory_id
            or request.dialogue_kind == "request" and question_memory_id is not None):
        raise InvalidEvent("The actor cannot answer this request or its current revision is stale.")
    if state.current_tick > request.due_tick:
        raise InvalidEvent("The social message's response window has passed.")
    expected_counterpart = request.recipient_id if actor_id == request.requester_id else request.requester_id
    if (memory.holder_id != expected_counterpart or set(memory.visibility.subject_ids) != pair):
        raise InvalidEvent("The request response must privately address the other participant.")
    previous_anchor = request.response_anchor_memory_id or request.latest_memory_id
    if response_to_memory_id != previous_anchor:
        raise InvalidEvent("The response receipt must retain the exact current incoming memory anchor.")
    if is_question_defer:
        if memory.speech_reply_to is not None:
            raise InvalidEvent("A question deferral is not an answer and must leave the original question open.")
    elif operation == "defer":
        if memory.speech_reply_to is not None:
            raise InvalidEvent("A request deferral is not an answer and must leave the original request open.")
    elif memory.speech_reply_to != previous_anchor:
        raise InvalidEvent("The request response must cite its current incoming private memory.")
    common = {
        "updated_tick": state.current_tick,
        "latest_memory_id": memory.id,
        "revision": request.revision + 1,
        "deferred_until_tick": None,
        # An explicit response creates a new revision. Do not transfer the
        # previous responder's technical backoff to a new negotiation.
        "retry_policy_version": None,
        "technical_retry_count": 0,
        "technical_retry_exhausted": False,
    }
    if operation == "accept":
        if request.dialogue_kind != "request" or due_tick is not None or deferred_until_tick is not None:
            raise InvalidEvent("Acceptance cannot change request terms.")
        if (isinstance(request.task, CollaborativeActivityRequest)
                and request.task.scheduled_tick is not None
                and request.task.scheduled_tick <= state.current_tick):
            raise InvalidEvent("The proposed activity time has passed; counter with a new time or refuse it.")
        return request.model_copy(update={
            **common, "status": "accepted", "response_owner_id": None,
            "response_opportunity_tick": None,
            "goal_id": uuid5(request.request_id, "social-request:follow-through"),
        })
    if operation == "refuse":
        if request.dialogue_kind != "request" or due_tick is not None or deferred_until_tick is not None:
            raise InvalidEvent("Refusal cannot change request terms.")
        return request.model_copy(update={
            **common, "status": "refused", "response_owner_id": None,
            "response_opportunity_tick": None, "goal_id": None,
        })
    if operation == "counter":
        if isinstance(request.task, CollaborativeActivityRequest):
            if (due_tick is not None or deferred_until_tick is not None or task_time_tick is None
                    or not task_time_quote or task_time_quote not in (private_speech_utterance(state, memory) or "")
                    or task_time_tick <= state.current_tick
                    or task_time_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds):
                raise InvalidEvent("A collaborative counter must quote a new future time within one year.")
            revised_task = request.task.model_copy(update={
                "scheduled_tick": task_time_tick, "time_quote": task_time_quote,
            })
            response_tick = social_response_opportunity_tick(state, expected_counterpart, state.current_tick)
            if response_tick > request.due_tick:
                return request.model_copy(update={
                    **common, "status": "unable_to_reply", "response_owner_id": None,
                    "response_opportunity_tick": None, "response_anchor_memory_id": memory.id,
                    "task": revised_task, "goal_id": None, "unavailable_reason": "no_available_window",
                })
            return request.model_copy(update={
                **common, "status": "countered", "response_owner_id": expected_counterpart,
                "response_opportunity_tick": response_tick, "response_anchor_memory_id": memory.id,
                "task": revised_task, "goal_id": None,
            })
        if (request.dialogue_kind != "request" or due_tick is None or deferred_until_tick is not None
                or due_tick <= state.current_tick
                or due_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds):
            raise InvalidEvent("A counter deadline must fall within the next 366 world days.")
        response_tick = social_response_opportunity_tick(state, expected_counterpart, state.current_tick)
        if response_tick > due_tick:
            return request.model_copy(update={
                **common, "status": "unable_to_reply", "due_tick": due_tick,
                "response_owner_id": None, "response_opportunity_tick": None,
                "response_anchor_memory_id": memory.id, "goal_id": None,
                "unavailable_reason": "no_available_window",
            })
        return request.model_copy(update={
            **common, "status": "countered", "due_tick": due_tick,
            "response_owner_id": expected_counterpart, "response_opportunity_tick": response_tick,
            "response_anchor_memory_id": memory.id, "goal_id": None,
        })
    if operation in {"defer", "defer_question"}:
        if (due_tick is not None or deferred_until_tick is None or deferred_until_tick <= state.current_tick
                or deferred_until_tick > request.due_tick):
            raise InvalidEvent("A deferral must set a future answer time no later than its response deadline.")
        response_tick = social_response_opportunity_tick(state, actor_id, deferred_until_tick)
        if response_tick > request.due_tick:
            return request.model_copy(update={
                **common, "status": "unable_to_reply", "response_owner_id": None,
                "response_opportunity_tick": None, "deferred_until_tick": None,
                "goal_id": None, "unavailable_reason": "no_available_window",
            })
        return request.model_copy(update={
            **common, "status": "deferred", "response_owner_id": actor_id,
            "response_opportunity_tick": response_tick,
            "deferred_until_tick": deferred_until_tick, "goal_id": None, "unavailable_reason": None,
        })
    raise InvalidEvent("Unsupported social request transition.")


def _plan_legacy_social_request_transition(
    state: WorldState,
    *,
    operation: Literal["propose", "accept", "counter", "defer", "refuse"],
    request_id: UUID,
    actor_id: UUID,
    memory_id: UUID,
    request_task: DialogueRequestTask | None,
    due_tick: int | None,
    deferred_until_tick: int | None,
    expected_revision: int,
) -> SocialRequestRecord:
    """Preserve v1 reducer semantics for rows and receipts already on disk."""
    memory = next((row for row in state.knowledge if row.id == memory_id), None)
    if memory is None or memory.kind != "memory" or memory.owner_id != actor_id or memory.received_tick != state.current_tick:
        raise InvalidEvent("A social request action must reference the actor's current private speech memory.")
    if memory.holder_id is None or memory.holder_id == actor_id or memory.visibility.policy != "subject_ids":
        raise InvalidEvent("A social request action needs one distinct private recipient.")
    pair = {actor_id, memory.holder_id}
    if set(memory.visibility.subject_ids) != pair:
        raise InvalidEvent("A social request action must remain private to its two participants.")
    if operation == "propose":
        if request_task is None or expected_revision != 0 or due_tick is None or deferred_until_tick is not None:
            raise InvalidEvent("A new social request requires explicit typed terms and a future deadline.")
        if request_id in {row.request_id for row in state.social_requests}:
            raise InvalidEvent("The social request ID already exists.")
        if due_tick <= state.current_tick or due_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds:
            raise InvalidEvent("A social request deadline must be within the next 366 world days.")
        prior_open = any(
            {row.requester_id, row.recipient_id} == pair
            and row.status in {"pending", "countered"} and row.due_tick >= state.current_tick
            for row in state.social_requests
        )
        prior_accepted = any(
            {row.requester_id, row.recipient_id} == pair and row.status == "accepted"
            and row.due_tick >= state.current_tick
            and row.goal_id is not None and any(goal.id == row.goal_id and goal.status == "active" for goal in state.goals)
            for row in state.social_requests
        )
        if prior_open or prior_accepted:
            raise InvalidEvent("This pair already has an unresolved request or active follow-through goal.")
        if any(
            {row.requester_id, row.recipient_id} == pair and row.status == "deferred"
            and row.deferred_until_tick is not None and state.current_tick < row.deferred_until_tick
            for row in state.social_requests
        ):
            raise InvalidEvent("A deferred request should wait until its stated revisit time before a fresh proposal.")
        if any(
            {row.requester_id, row.recipient_id} == pair and row.status == "fulfilled"
            and row.task is not None and request_task is not None
            and row.task.model_dump(exclude={"recipient_topic_record_id"}) == request_task.model_dump(
                exclude={"recipient_topic_record_id"},
            )
            and state.current_tick - row.updated_tick < state.calendar.day_seconds
            for row in state.social_requests
        ):
            raise InvalidEvent("The same pair just completed this exact request.")
        requester = state.entities.get(actor_id)
        recipient = state.entities.get(memory.holder_id)
        if (requester is None or recipient is None or requester.status != "active" or recipient.status != "active"
                or requester.kind not in {"character", "person"} or recipient.kind not in {"character", "person"}):
            raise InvalidEvent("A social request needs two active characters.")
        normalized_task = normalize_request_task(state, requester, recipient, request_task)
        return SocialRequestRecord(
            request_id=request_id, requester_id=requester.id, recipient_id=recipient.id,
            task=normalized_task, status="pending", proposed_tick=state.current_tick,
            updated_tick=state.current_tick, due_tick=due_tick, response_owner_id=recipient.id,
            latest_memory_id=memory.id, revision=1,
        )
    request = next((row for row in state.social_requests if row.request_id == request_id), None)
    if (request is None or request.revision != expected_revision or actor_id != request.response_owner_id
            or request.status not in {"pending", "countered"}
            or request.latest_memory_id != memory.speech_reply_to):
        raise InvalidEvent("The actor cannot answer this request or its current revision is stale.")
    if state.current_tick > request.due_tick:
        raise InvalidEvent("The social request has passed its action deadline.")
    expected_counterpart = request.recipient_id if actor_id == request.requester_id else request.requester_id
    if memory.holder_id != expected_counterpart or set(memory.visibility.subject_ids) != pair:
        raise InvalidEvent("The request response must privately address the other participant.")
    common = {
        "updated_tick": state.current_tick, "latest_memory_id": memory.id,
        "revision": request.revision + 1, "deferred_until_tick": None,
    }
    if operation == "accept":
        if due_tick is not None or deferred_until_tick is not None:
            raise InvalidEvent("Acceptance cannot change request terms.")
        return request.model_copy(update={
            **common, "status": "accepted", "response_owner_id": None,
            "goal_id": uuid5(request.request_id, "social-request:follow-through"),
        })
    if operation == "refuse":
        if due_tick is not None or deferred_until_tick is not None:
            raise InvalidEvent("Refusal cannot change request terms.")
        return request.model_copy(update={**common, "status": "refused", "response_owner_id": None, "goal_id": None})
    if operation == "counter":
        if (due_tick is None or deferred_until_tick is not None or due_tick <= state.current_tick
                or due_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds):
            raise InvalidEvent("A counter deadline must fall within the next 366 world days.")
        return request.model_copy(update={
            **common, "status": "countered", "due_tick": due_tick,
            "response_owner_id": expected_counterpart, "goal_id": None,
        })
    if operation == "defer":
        if (due_tick is not None or deferred_until_tick is None or deferred_until_tick <= state.current_tick
                or deferred_until_tick > request.due_tick):
            raise InvalidEvent("A deferral must set a future answer time no later than the task deadline.")
        return request.model_copy(update={
            **common, "status": "deferred", "response_owner_id": None,
            "deferred_until_tick": deferred_until_tick, "goal_id": None,
        })
    raise InvalidEvent("Unsupported legacy social request transition.")


def social_response_opportunity_tick(state: WorldState, actor_id: UUID, not_before_tick: int) -> int:
    """Return the next tick the recipient is free to consider a private message.

    The result respects explicit decision windows and current durable work:
    an in-flight journey, a timed NPC plan action, registered shift attendance,
    or a current rest/work/study routine block. A same-tick answer is legal when
    no such constraint applies.
    """
    if type(not_before_tick) is not int or not -(2**63) <= not_before_tick <= _MAX_TICK:
        raise InvalidEvent("A social response request tick must fit the world clock.")
    actor = state.entities.get(actor_id)
    if actor is None or actor.status != "active":
        return _MAX_TICK
    tick = max(state.current_tick, not_before_tick)
    day_seconds = state.calendar.day_seconds
    try:
        raw_availability = actor.components.get("decision_availability")
        availability = (
            DecisionAvailabilityComponent.model_validate(raw_availability)
            if raw_availability is not None else None
        )
        routine = DailyRoutineComponent.model_validate(actor.components.get("daily_routine", {}))
    except (TypeError, ValueError) as exc:
        raise InvalidEvent("The responder's availability profile is invalid.") from exc
    for _ in range(64):
        try:
            scheduled_tick = next_decision_available_tick(availability, tick, day_seconds)
        except ValueError as exc:
            raise InvalidEvent("The responder's decision window is invalid.") from exc
        busy_until = scheduled_tick
        for plan in state.npc_plans:
            if plan.actor_id != actor_id or plan.status not in {"ready", "running"}:
                continue
            active = plan.active_execution
            if active is not None and active.started_tick <= scheduled_tick < active.due_tick:
                busy_until = max(busy_until, active.due_tick)
        for journey in state.travel_journeys:
            if journey.actor_id != actor_id or journey.status != "in_transit":
                continue
            journey_end = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
            if journey.departed_tick <= scheduled_tick < journey_end:
                busy_until = max(busy_until, journey_end)
        for attendance in state.npc_attendance:
            if (attendance.actor_id == actor_id and attendance.starts_at_tick <= scheduled_tick
                    <= attendance.ends_at_tick):
                busy_until = max(busy_until, attendance.ends_at_tick + 1)
        phase = scheduled_tick % day_seconds
        for window in routine.windows:
            if window.activity not in {"rest", "work", "study"}:
                continue
            end_second = window.start_second + window.duration_seconds
            if end_second > day_seconds:
                continue
            if window.start_second <= phase < end_second:
                busy_until = max(busy_until, scheduled_tick + end_second - phase)
        if busy_until == scheduled_tick:
            return scheduled_tick
        if busy_until > _MAX_TICK:
            return _MAX_TICK
        tick = busy_until
    raise InvalidEvent("The responder's availability profile does not produce a bounded response opportunity.")


def social_response_anchor_id(state: WorldState, request: SocialRequestRecord) -> UUID | None:
    """Return the current responder's incoming memory anchor, including after defer.

    A counter changes the anchor to the counter message. Deferral keeps the
    last incoming message instead of incorrectly using the responder's own
    deferral utterance as a reply target.
    """
    if request.response_owner_id is None:
        return None
    anchor_id = request.response_anchor_memory_id
    if anchor_id is None:
        anchor_id = request.question_memory_id if request.dialogue_kind == "question" else request.latest_memory_id
    anchor = next((row for row in state.knowledge if row.id == anchor_id), None)
    counterpart_id = request.requester_id if request.response_owner_id == request.recipient_id else request.recipient_id
    if (anchor is None or anchor.kind != "memory" or anchor.owner_id != counterpart_id
            or anchor.holder_id != request.response_owner_id or anchor.received_tick > state.current_tick
            or anchor.visibility.policy != "subject_ids"
            or set(anchor.visibility.subject_ids) != {counterpart_id, request.response_owner_id}):
        return None
    return anchor.id


def build_social_request_goal(state: WorldState, request: SocialRequestRecord) -> GoalRecord:
    """Build a goal whose completion is grounded in state an observer can inspect."""
    if request.goal_id is None:
        raise InvalidEvent("An accepted request needs a follow-through goal.")
    if request.dialogue_kind == "question" or request.task is None:
        raise InvalidEvent("A question cannot create a follow-through goal.")
    if request.dialogue_kind == "commitment" and (
        not isinstance(request.task, CollaborativeActivityRequest) or request.task.performer != "speaker"
    ):
        raise InvalidEvent("A self-commitment can only assign its own speaker as performer.")
    if isinstance(request.task, CollaborativeActivityRequest):
        owner_id = request.requester_id if request.task.performer == "speaker" else request.recipient_id
        counterpart_id = request.recipient_id if owner_id == request.requester_id else request.requester_id
        owner = state.entities.get(owner_id)
        if owner is None or owner.status != "active":
            raise InvalidEvent("A collaborative commitment needs an active named performer.")
        conditions = []
        title = "Follow through on a spoken commitment"
        schedule = (
            f" The stated time is world tick {request.task.scheduled_tick} "
            f"(quoted as: {request.task.time_quote})."
            if request.task.scheduled_tick is not None else
            " No completion date was stated; do not invent one."
        )
        place = (
            f" The quoted location is entity {request.task.place_id} "
            f"(quoted as: {request.task.place_quote})."
            if request.task.place_id is not None else ""
        )
        description = (
            f"The participant's exact undertaking was: {request.task.terms_quote!r}."
            f"{place}{schedule} This remains open until the agreed activity itself has "
            "observable evidence. A reply, accepting the terms, arriving at a place, or "
            "performing an unrelated action does not complete it. Use a real registered "
            "capability for any verifiable substep, or explain the current limitation and "
            "seek clarification, a new time, or release from the commitment."
        )
    elif isinstance(request.task, VisitLocationRequest):
        owner = state.entities.get(request.recipient_id)
        if owner is None or owner.status != "active":
            raise InvalidEvent("An accepted request needs an active recipient and a follow-through goal.")
        owner_id = owner.id
        counterpart_id = request.requester_id
        conditions = [GoalCondition(kind="reach_location", subject_id=owner.id, target_id=request.task.place_id)]
        title = "Follow through on a requested visit"
        description = f"Reach the agreed place {request.task.place_id} by the private request deadline."
    elif isinstance(request.task, PracticeSkillRequest):
        owner = state.entities.get(request.recipient_id)
        if owner is None or owner.status != "active":
            raise InvalidEvent("An accepted request needs an active recipient and a follow-through goal.")
        owner_id = owner.id
        counterpart_id = request.requester_id
        skills = SkillsComponent.model_validate(owner.components.get("skills"))
        skill = skills.skills.get(request.task.skill_id)
        if skill is None:
            raise InvalidEvent("The requested skill no longer exists on the recipient.")
        conditions = [GoalCondition(
            kind="skill_practice_minimum", subject_id=owner.id, skill_id=request.task.skill_id,
            quantity=skill.trained_ticks + request.task.practice_ticks,
        )]
        title = "Complete requested skill practice"
        description = f"Practice {request.task.practice_ticks} additional ticks of {request.task.skill_id}."
    else:
        owner = state.entities.get(request.recipient_id)
        if owner is None or owner.status != "active":
            raise InvalidEvent("An accepted request needs an active recipient and a follow-through goal.")
        owner_id = owner.id
        counterpart_id = request.requester_id
        recipient_topic_id = request.task.recipient_topic_record_id
        topic = next((row for row in state.knowledge if row.id == recipient_topic_id), None)
        if topic is None or topic.holder_id != owner.id or topic.subject_id is None:
            raise InvalidEvent("The requested inspection topic is no longer available to the recipient.")
        conditions = [GoalCondition(
            kind="report_topic_inspection", subject_id=owner.id, target_id=request.requester_id,
            evidence_id=topic.id,
        )]
        title = "Inspect and report on a shared topic"
        description = f"Check the known topic at {topic.subject_id}, then privately report what was found or not found."
    return GoalRecord(
        id=request.goal_id, owner_id=owner_id, title=title, description=description,
        counterpart_id=counterpart_id, priority=85,
        deadline=(request.task.scheduled_tick if isinstance(request.task, CollaborativeActivityRequest)
                  else request.due_tick),
        created_tick=state.current_tick, updated_tick=state.current_tick, conditions=conditions,
    )


def settle_social_request_for_goal(
    state: WorldState,
    goal: GoalRecord,
    *,
    event_id: UUID,
    goal_status: Literal["succeeded", "failed", "abandoned"],
) -> tuple[list[SocialRequestRecord], list[RelationRecord] | None]:
    """Settle an accepted request against its goal's committed terminal result.

    A pair receives at most one familiarity increase for each task category.
    Repeated wording, counters, and generic replies therefore do not create a
    renewable relationship reward.
    """
    request = next((row for row in state.social_requests if row.goal_id == goal.id), None)
    if request is None or request.status != "accepted":
        return state.social_requests, None
    relations = None
    status: Literal["fulfilled", "failed"]
    requester_is_performer = (
        isinstance(request.task, CollaborativeActivityRequest) and request.task.performer == "speaker"
    )
    requester_saw_outcome = requester_is_performer or entity_visible_to_actor(
        state, request.requester_id, request.recipient_id,
    )
    if goal_status == "succeeded":
        from .npc_goal_completion import npc_goal_conditions_met

        if not npc_goal_conditions_met(state, goal):
            raise InvalidEvent("A social request goal cannot complete before its observable task condition is met.")
        status = "fulfilled"
        if isinstance(request.task, InspectAndReportRequest):
            requester_saw_outcome = True  # The condition includes delivery to this requester.
        if requester_saw_outcome:
            relations = _meaningful_work_familiarity(state, request, event_id)
    else:
        status = "failed"
        requester_saw_outcome = requester_is_performer
    updated = request.model_copy(update={"status": status, "updated_tick": state.current_tick,
                                         "requester_saw_outcome": requester_saw_outcome})
    requests = [updated if row.request_id == request.request_id else row for row in state.social_requests]
    return requests, relations


def _meaningful_work_familiarity(
    state: WorldState, request: SocialRequestRecord, event_id: UUID,
) -> list[RelationRecord] | None:
    rows = list(state.relations)
    by_direction: dict[tuple[UUID, UUID], list[int]] = {}
    for index, row in enumerate(rows):
        by_direction.setdefault((row.from_id, row.to_id), []).append(index)
    changed = False
    participants = {request.requester_id, request.recipient_id}
    visibility = VisibilityScope(policy="subject_ids", subject_ids=sorted(participants, key=str))
    for observer, counterpart in (
        (request.requester_id, request.recipient_id),
        (request.recipient_id, request.requester_id),
    ):
        indices = by_direction.get((observer, counterpart), [])
        if len(indices) > 1:
            continue
        if indices:
            index = indices[0]
            previous = rows[index]
            if (previous.visibility.policy not in {"private", "subject_ids"}
                    or not set(previous.visibility.subject_ids).issubset(participants)):
                continue
        else:
            index = -1
            previous = RelationRecord(
                id=uuid5(request.request_id, f"relationship:{observer}:{counterpart}"),
                from_id=observer, to_id=counterpart,
                dimensions={"familiarity": INITIAL_RELATIONSHIP_SCORE},
                updated_tick=state.current_tick, visibility=visibility,
            )
            if any(row.id == previous.id for row in rows):
                continue
        occurrence = 1 + sum(
            row.status == "fulfilled" and row.requester_saw_outcome is not False
            and {row.requester_id, row.recipient_id} == participants
            and row.task.kind == request.task.kind
            for row in state.social_requests
        )
        settlement = settle_relationship_change(
            previous.dimensions.get("familiarity", INITIAL_RELATIONSHIP_SCORE),
            Decimal("1"), routine_occurrence=occurrence,
        )
        dimensions = dict(previous.dimensions)
        if settlement.applied_delta:
            dimensions["familiarity"] = settlement.resulting_score
        if observer == request.requester_id:
            trust = settle_relationship_change(
                dimensions.get("trust", INITIAL_RELATIONSHIP_SCORE), Decimal("0.5"), routine_occurrence=occurrence,
            )
            if trust.applied_delta:
                dimensions["trust"] = trust.resulting_score
        if dimensions == previous.dimensions or event_id in previous.evidence_refs or len(previous.evidence_refs) >= 10_000:
            continue
        updated = RelationRecord.model_validate(previous.model_dump(mode="python") | {
            "updated_tick": state.current_tick,
            "revision": previous.revision + 1 if index >= 0 else previous.revision,
            "dimensions": dimensions,
            "evidence_refs": [*previous.evidence_refs, event_id],
        })
        if index >= 0:
            rows[index] = updated
        else:
            rows.append(updated)
            by_direction[(observer, counterpart)] = [len(rows) - 1]
        changed = True
    return rows if changed else None


def require_social_request_state(state: WorldState, record: SocialRequestRecord) -> None:
    if record.requester_id not in state.entities or record.recipient_id not in state.entities:
        raise InvalidEvent("A social request must refer to registered participants.")
    if record.latest_memory_id not in {row.id for row in state.knowledge}:
        raise InvalidEvent("A social request must point at a committed private speech memory.")
    latest = next(row for row in state.knowledge if row.id == record.latest_memory_id)
    if (
        latest.kind != "memory" or latest.holder_id not in {record.requester_id, record.recipient_id}
        or latest.owner_id not in {record.requester_id, record.recipient_id}
        or latest.holder_id == latest.owner_id
        or set(latest.visibility.subject_ids) != {record.requester_id, record.recipient_id}
    ):
        raise InvalidEvent("A social request must cite a memory visible only to its participants.")
    if record.question_memory_id is not None:
        question = next((row for row in state.knowledge if row.id == record.question_memory_id), None)
        if (question is None or question.kind != "memory" or question.owner_id != record.requester_id
                or question.holder_id != record.recipient_id or question.received_tick > state.current_tick
                or question.visibility.policy != "subject_ids"
                or set(question.visibility.subject_ids) != {record.requester_id, record.recipient_id}):
            raise InvalidEvent("A question record must retain its exact pair-private original question memory.")
    if record.response_owner_id is not None and social_response_anchor_id(state, record) is None:
        raise InvalidEvent("An active social response must point at an incoming private memory for its answer owner.")
    if isinstance(record.task, CollaborativeActivityRequest):
        source = next((row for row in state.knowledge if row.id == record.task.source_memory_id), None)
        source_body = private_speech_utterance(state, source) if source is not None else None
        if (source is None or source.kind != "memory" or source.owner_id != record.requester_id
                or source.holder_id != record.recipient_id or source.received_tick > state.current_tick
                or source.visibility.policy != "subject_ids"
                or set(source.visibility.subject_ids) != {record.requester_id, record.recipient_id}
                or source_body is None or record.task.terms_quote not in source_body
                or record.task.place_quote is not None and record.task.place_quote not in source_body):
            raise InvalidEvent("A collaborative commitment must retain its exact pair-private source utterance.")
        time_memory_ids = {record.task.source_memory_id}
        if record.response_anchor_memory_id is not None:
            time_memory_ids.add(record.response_anchor_memory_id)
        if record.task.time_quote is not None and not any(
            (memory := next((row for row in state.knowledge if row.id == memory_id), None)) is not None
            and memory.kind == "memory" and memory.owner_id in {record.requester_id, record.recipient_id}
            and memory.holder_id in {record.requester_id, record.recipient_id}
            and memory.owner_id != memory.holder_id
            and record.task.time_quote in (private_speech_utterance(state, memory) or "")
            and memory.visibility.policy == "subject_ids"
            and set(memory.visibility.subject_ids) == {record.requester_id, record.recipient_id}
            for memory_id in time_memory_ids
        ):
            raise InvalidEvent("A collaborative activity time must remain tied to a private exact phrase.")
