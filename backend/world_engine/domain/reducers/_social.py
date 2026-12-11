"""Social."""

from __future__ import annotations

from ..ambient_events import AmbientEventResolvedEvent, resolve_ambient_event_state
from ..social_contact_settlement import SocialContactSettledEvent, resolve_social_contact_state
from ..social_request_events import SocialRequestChangedEvent
from ..social_requests import build_social_request_goal, plan_social_request_transition
from ..errors import InvalidEvent
from ..leadership_ballot_events import LeadershipBallotChangedEvent
from ..leadership_ballot_state import apply_leadership_ballot
from ..autonomous_vacancy_events import LeadershipVacancyReviewRecordedEvent
from ..organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from ..models import DomainEvent, WorldState
from ._governance import _apply_leadership_vacancy_review, _apply_organization_strategy_review
from . import _validated_state

def reduce_social(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, LeadershipBallotChangedEvent):
        return _validated_state(state, apply_leadership_ballot(state, event))
    if isinstance(event, LeadershipVacancyReviewRecordedEvent):
        return _apply_leadership_vacancy_review(state, event)
    if isinstance(event, OrganizationStrategyReviewResolvedEvent):
        return _apply_organization_strategy_review(state, event)
    if isinstance(event, AmbientEventResolvedEvent):
        try:
            updates = resolve_ambient_event_state(state, event)
        except ValueError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, updates)
    if isinstance(event, SocialContactSettledEvent):
        try:
            updates = resolve_social_contact_state(state, event)
        except ValueError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, updates)
    if isinstance(event, SocialRequestChangedEvent):
        try:
            expected = plan_social_request_transition(
                state,
                operation=event.operation,
                request_id=event.resulting_request.request_id,
                actor_id=event.actor_id,
                memory_id=event.memory_id,
                request_task=event.request_task,
                due_tick=event.due_tick,
                deferred_until_tick=event.deferred_until_tick,
                response_to_memory_id=event.response_to_memory_id,
                expected_revision=event.expected_revision,
                question_memory_id=(
                    event.resulting_request.question_memory_id
                    if event.operation in {"answer_question", "defer_question"} else None
                ),
                task_time_tick=event.task_time_tick,
                task_time_quote=event.task_time_quote,
                protocol_version=event.protocol_version,
            )
            if expected != event.resulting_request:
                raise InvalidEvent("Social request result does not match its explicit private response.")
            requests = list(state.social_requests)
            existing_index = next((index for index, row in enumerate(requests)
                                   if row.request_id == expected.request_id), None)
            if event.operation in {"propose", "question", "commitment"}:
                if existing_index is not None:
                    raise InvalidEvent("Social request ID already exists.")
                requests.append(expected)
            else:
                if existing_index is None:
                    raise InvalidEvent("Social request response refers to a missing request.")
                requests[existing_index] = expected
            updates: dict[str, object] = {"social_requests": requests}
            scheduled_rows = list(state.scheduled_events)
            if event.operation in {"accept", "commitment"}:
                goal = build_social_request_goal(state, expected)
                if any(row.id == goal.id for row in state.goals):
                    raise InvalidEvent("Accepted social request goal ID already exists.")
                updates["goals"] = [*state.goals, goal]
                from ..npc_plan_review import (
                    build_npc_plan_review_schedule, npc_plan_review_schedule_id,
                    schedule_npc_commitment_review,
                )

                scheduling_state = state.model_copy(update={"goals": [*state.goals, goal]})
                collaborative = expected.task is not None and expected.task.kind == "collaborative_activity"
                existing_review = next((row for row in scheduled_rows
                    if row.id == npc_plan_review_schedule_id(event.world_id, goal.owner_id)), None)
                if collaborative and existing_review is not None and existing_review.status == "queued" and (
                    goal.deadline is None or existing_review.due_tick <= goal.deadline
                ):
                    # Keep an earlier authored routine occurrence. The new
                    # agreement will be available to that review without
                    # accelerating a second decision into the same turn.
                    scheduled = None
                elif collaborative and goal.deadline is None:
                    from ..social_requests import social_response_opportunity_tick

                    first_routine_tick = social_response_opportunity_tick(
                        scheduling_state, goal.owner_id,
                        state.current_tick + max(1, state.calendar.day_seconds),
                    )
                    scheduled = build_npc_plan_review_schedule(
                        scheduling_state, event.world_id, goal.owner_id, first_routine_tick,
                    )
                    if existing_review is not None:
                        scheduled = scheduled.model_copy(update={
                            "revision": existing_review.revision + 1,
                            "completed_runs": existing_review.completed_runs,
                            "max_runs": max(existing_review.completed_runs + 1, 1),
                            "repeat_ticks": (
                                existing_review.repeat_ticks or state.calendar.day_seconds
                                if existing_review.completed_runs > 0 else None
                            ),
                        })
                else:
                    scheduled = schedule_npc_commitment_review(
                        scheduling_state, event.world_id, goal.owner_id,
                        goal.deadline if goal.deadline is not None else state.current_tick,
                    )
                if scheduled is not None:
                    index = next((i for i, row in enumerate(scheduled_rows) if row.id == scheduled.id), None)
                    if index is None:
                        scheduled_rows.append(scheduled)
                    else:
                        scheduled_rows[index] = scheduled
            from ..npc_plan_review import NPC_CURRENT_RESPONSE_SCHEDULE_POLICY
            if (event.protocol_version == "social_request.v2"
                    or event.protocol_version == "social_request.v3"
                    and state.metadata.get(NPC_CURRENT_RESPONSE_SCHEDULE_POLICY) is True):
                from ..npc_plan_review import reconcile_npc_social_request_reviews
                scheduling_state = state.model_copy(update={
                    "social_requests": requests, "scheduled_events": scheduled_rows,
                })
                scheduled_rows = reconcile_npc_social_request_reviews(scheduling_state, event.world_id)
            if scheduled_rows != state.scheduled_events:
                updates["scheduled_events"] = scheduled_rows
        except InvalidEvent:
            raise
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("Social request transition could not be recomputed from current state.") from exc
        return _validated_state(state, updates)
    raise InvalidEvent(f"Unexpected event {event.type!r} in social reducer.")
