"""Replay-safe receipts for private social request transitions."""

from __future__ import annotations

from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, StrictInt, model_validator

from .components import ComponentModel
from .json_types import JsonObject
from .social_requests import DialogueRequestTask, SocialRequestRecord


SOCIAL_REQUEST_CHANGED_EVENT_TYPE = "core.social_request_changed.v1"
SocialRequestOperation = Literal[
    "propose", "question", "commitment", "accept", "counter", "defer", "refuse", "answer_question", "defer_question",
]


def social_request_event_id(
    command_id: UUID, ruleset_version: str, operation: SocialRequestOperation,
    request_id: UUID, expected_revision: int,
) -> UUID:
    if not isinstance(command_id, UUID) or not isinstance(request_id, UUID):
        raise ValueError("social request event IDs require UUID identifiers")
    if not isinstance(ruleset_version, str) or not ruleset_version.strip():
        raise ValueError("social request event IDs require a ruleset version")
    if operation not in {
        "propose", "question", "commitment", "accept", "counter", "defer", "refuse", "answer_question", "defer_question",
    }:
        raise ValueError("social request operation is unsupported")
    return uuid5(command_id, f"{ruleset_version}:social_request.{operation}:{request_id}:{expected_revision}")


def social_request_visibility(request: SocialRequestRecord) -> JsonObject:
    return {"policy": "subject_ids", "subject_ids": sorted((str(request.requester_id), str(request.recipient_id)))}


class SocialRequestChangedEvent(ComponentModel):
    """One explicit, pair-private request or response record."""

    type: Literal["core.social_request_changed.v1"] = SOCIAL_REQUEST_CHANGED_EVENT_TYPE
    event_id: UUID
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    ruleset_version: str = Field(min_length=1, max_length=100)
    protocol_version: Literal["social_request.v1", "social_request.v2", "social_request.v3"] = Field(
        default="social_request.v1", exclude_if=lambda value: value == "social_request.v1",
    )
    operation: SocialRequestOperation
    actor_id: UUID
    expected_revision: StrictInt = Field(ge=0, le=2**63 - 1)
    resulting_request: SocialRequestRecord
    memory_id: UUID
    response_to_memory_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    request_task: DialogueRequestTask | None = None
    due_tick: StrictInt | None = None
    deferred_until_tick: StrictInt | None = None
    task_time_tick: StrictInt | None = None
    task_time_quote: str | None = Field(default=None, min_length=1, max_length=160)
    visibility: JsonObject

    @model_validator(mode="after")
    def transition_is_private_and_coherent(self) -> SocialRequestChangedEvent:
        request = self.resulting_request
        if self.event_id != social_request_event_id(
            self.command_id, self.ruleset_version, self.operation, request.request_id, self.expected_revision,
        ):
            raise ValueError("social request event ID must be bound to its command, operation and revision")
        expected_visibility = social_request_visibility(request)
        if self.visibility != expected_visibility:
            raise ValueError("social request details must be visible only to its two participants")
        if request.latest_memory_id != self.memory_id or self.actor_id not in {
            request.requester_id, request.recipient_id,
        }:
            raise ValueError("a social request transition must cite its actor's pair-private speech memory")
        if self.protocol_version == "social_request.v1":
            if self.task_time_tick is not None or self.task_time_quote is not None:
                raise ValueError("the legacy social request protocol cannot revise collaborative activity terms")
            if self.operation not in {"propose", "accept", "counter", "defer", "refuse"}:
                raise ValueError("the legacy social request protocol cannot encode questions or answer receipts")
            if self.operation == "propose":
                if (
                    self.expected_revision != 0 or self.actor_id != request.requester_id
                    or request.status != "pending" or request.revision != 1
                    or request.response_owner_id != request.recipient_id
                    or self.due_tick != request.due_tick or self.deferred_until_tick is not None
                    or self.request_task is None
                ):
                    raise ValueError("a legacy request must start pending with its recipient responsible for an answer")
            else:
                if self.expected_revision < 1 or request.revision != self.expected_revision + 1 or self.request_task is not None:
                    raise ValueError("a legacy response must advance one request revision without new task terms")
                expected_status = {
                    "accept": "accepted", "counter": "countered", "defer": "deferred", "refuse": "refused",
                }[self.operation]
                if request.status != expected_status:
                    raise ValueError("legacy social request result status must match its operation")
                if self.operation == "counter":
                    if self.due_tick != request.due_tick or self.deferred_until_tick is not None:
                        raise ValueError("a legacy counter must include its revised deadline only")
                elif self.operation == "defer":
                    if self.due_tick is not None or self.deferred_until_tick != request.deferred_until_tick:
                        raise ValueError("a legacy deferral must include its answer time only")
                elif self.due_tick is not None or self.deferred_until_tick is not None:
                    raise ValueError("legacy acceptance and refusal cannot change request terms")
            return self
        if self.protocol_version == "social_request.v3" and self.operation == "commitment":
            if (
                self.expected_revision != 0 or self.actor_id != request.requester_id
                or request.revision != 1 or request.status != "accepted"
                or request.dialogue_kind != "commitment" or request.goal_id is None
                or request.response_owner_id is not None or request.response_opportunity_tick is not None
                or request.due_tick != request.proposed_tick
                or self.request_task != request.task or request_task_kind(request) != "collaborative_activity"
                or request.task.performer != "speaker" or self.due_tick is not None
                or self.deferred_until_tick is not None or self.task_time_tick is not None
                or self.task_time_quote is not None
            ):
                raise ValueError("a direct self-commitment must create only a speaker-owned activity goal")
            return self
        if self.protocol_version == "social_request.v2" and self.operation == "commitment":
            raise ValueError("the legacy social request protocol cannot record direct self-commitments")
        if self.operation in {"propose", "question"}:
            if (
                self.expected_revision != 0 or self.actor_id != request.requester_id
                or request.status not in {"pending", "unable_to_reply"} or request.revision != 1
                or self.deferred_until_tick is not None
            ):
                raise ValueError("a new private message must retain its initial deadline and revision")
            if self.operation == "propose":
                is_collaborative = request_task_kind(request) == "collaborative_activity"
                if (request.dialogue_kind != "request" or request.task is None
                        or request.response_owner_id != (request.recipient_id if request.status == "pending" else None)
                        or self.request_task is None
                        or self.task_time_tick is not None or self.task_time_quote is not None
                        or is_collaborative and (
                            self.protocol_version != "social_request.v3" or self.due_tick is not None
                            or self.request_task != request.task or request.task.performer != "recipient"
                        )
                        or not is_collaborative and (
                            self.protocol_version != "social_request.v2" or self.due_tick != request.due_tick
                        )):
                    raise ValueError("a new task request needs typed terms and its recipient's answer responsibility")
            elif (self.due_tick is not None
                  or request.dialogue_kind != "question" or request.question_memory_id != self.memory_id
                  or request.task is not None or self.request_task is not None
                  or request.response_owner_id != (request.recipient_id if request.status == "pending" else None)):
                raise ValueError("a private question must remain anchored to its original memory without task terms or a contractual deadline")
        else:
            if self.expected_revision < 1 or request.revision != self.expected_revision + 1:
                raise ValueError("a request response must advance exactly one existing revision")
            if self.request_task is not None:
                raise ValueError("a request response cannot introduce new task terms")
            expected_status = {
                "accept": "accepted", "counter": "countered", "defer": "deferred", "refuse": "refused",
                "answer_question": "answered", "defer_question": "deferred",
            }[self.operation]
            if request.status != expected_status and not (
                self.operation in {"counter", "defer", "defer_question"}
                and request.status == "unable_to_reply"
            ):
                raise ValueError("social request result status must match its operation")
            if self.operation == "counter":
                if request_task_kind(request) == "collaborative_activity":
                    if (self.protocol_version != "social_request.v3" or self.due_tick is not None
                            or self.deferred_until_tick is not None or self.task_time_tick is None
                            or self.task_time_quote != request.task.time_quote
                            or self.task_time_tick != request.task.scheduled_tick):
                        raise ValueError("a collaborative counter must preserve the quoted revised activity time")
                elif (self.due_tick != request.due_tick or self.deferred_until_tick is not None
                      or self.task_time_tick is not None or self.task_time_quote is not None):
                    raise ValueError("a counter must include its revised deadline only")
            elif self.operation in {"defer", "defer_question"}:
                if self.due_tick is not None or (
                    request.status == "deferred" and self.deferred_until_tick != request.deferred_until_tick
                    or request.status == "unable_to_reply" and self.deferred_until_tick is None
                ) or self.task_time_tick is not None or self.task_time_quote is not None:
                    raise ValueError("a deferral must include its answer time only")
            elif self.due_tick is not None or self.task_time_tick is not None or self.task_time_quote is not None or (
                self.operation not in {"defer", "defer_question"} and self.deferred_until_tick is not None
            ):
                raise ValueError("acceptance and refusal cannot change request terms")
            if self.operation in {"answer_question", "defer_question"} and (
                request.dialogue_kind != "question" or request.question_memory_id is None
            ):
                raise ValueError("question responses must remain tied to a no-commitment question record")
            if self.operation in {"accept", "counter", "defer", "refuse"} and (
                request.dialogue_kind != "request" or request.task is None
            ):
                raise ValueError("task request actions cannot answer a plain question")
        return self


def request_task_kind(request: SocialRequestRecord) -> str | None:
    return request.task.kind if request.task is not None else None
