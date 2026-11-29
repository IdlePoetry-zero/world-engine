"""Bounded synthetic planner objectives for answering one private message."""

from __future__ import annotations

from uuid import UUID, uuid5

from .components import GoalCondition, GoalRecord
from .models import WorldState
from .social_requests import SocialRequestRecord, social_response_anchor_id


def current_social_response_request(
    state: WorldState, actor_id: UUID, request_id: UUID, expected_revision: int,
) -> tuple[SocialRequestRecord, UUID, UUID] | None:
    """Return the exact live request, visible memory anchor, and counterpart.

    The returned request is pair-private, still owned by this responder, and
    tied to the supplied revision. This helper does not expose requests that
    have expired or whose memory is not present in the responder's private
    knowledge.
    """
    if type(expected_revision) is not int or expected_revision < 1:
        return None
    request = next((row for row in state.social_requests if row.request_id == request_id), None)
    if (
        request is None or request.revision != expected_revision
        or request.response_owner_id != actor_id
        or request.status not in {"pending", "countered", "deferred"}
        or request.due_tick < state.current_tick
        or request.response_opportunity_tick is not None
        and request.response_opportunity_tick > state.current_tick
        or request.deferred_until_tick is not None
        and request.deferred_until_tick > state.current_tick
    ):
        return None
    actor = state.entities.get(actor_id)
    if actor is None or actor.kind not in {"character", "person"} or actor.status != "active" or actor_id == state.player_id:
        return None
    anchor_id = social_response_anchor_id(state, request)
    if anchor_id is None:
        return None
    counterpart_id = request.requester_id if request.recipient_id == actor_id else request.recipient_id
    return request, anchor_id, counterpart_id


def build_npc_social_response_goals(
    state: WorldState, actor_id: UUID, request_id: UUID, expected_revision: int,
) -> tuple[GoalRecord, ...]:
    """Build one short-lived reply objective (two choices for answer vs defer).

    These goals record only that the NPC chose to answer this exact visible
    message. They do not contain or imply acceptance of any requested work.
    The caller must persist only the selected candidate on a ready plan.
    """
    current = current_social_response_request(state, actor_id, request_id, expected_revision)
    if current is None:
        return ()
    request, anchor_id, counterpart_id = current
    counterpart = state.entities.get(counterpart_id)
    counterpart_name = counterpart.name if counterpart is not None else "the other participant"

    if request.dialogue_kind == "question":
        options = (
            ("answer", "reply_to_memory_id", anchor_id, "Answer the private question"),
            ("defer", "dialogue_question_memory_id", request.question_memory_id, "Defer the private question"),
        )
    else:
        options = (("request_response", "dialogue_request_id", request.request_id, "Respond to the private request"),)

    goals = []
    for option, argument_key, argument_value, title in options:
        if argument_value is None:
            continue
        goals.append(GoalRecord(
            id=uuid5(request.request_id, f"npc.social_response_goal.v1:{request.revision}:{option}"),
            owner_id=actor_id,
            title=f"{title} from {counterpart_name}",
            description=(
                f"This is a short-term chance to reply to {counterpart_name}'s currently visible private message "
                f"before tick {request.due_tick}. It is not agreement to perform any task. Choose a reply, "
                "decline, or explicitly defer according to the message and your own intentions."
            ),
            priority=99,
            deadline=request.due_tick,
            auto_complete=True,
            conditions=[GoalCondition(
                kind="npc_action_completed",
                subject_id=actor_id,
                target_id=counterpart_id,
                capability_id="world.action.speak.v1",
                argument_key=argument_key,
                argument_value=str(argument_value),
            )],
            created_tick=state.current_tick,
            updated_tick=state.current_tick,
        ))
    return tuple(goals)


def npc_social_response_plan_matches(
    state: WorldState,
    actor_id: UUID,
    request_id: UUID,
    expected_revision: int,
    selected_goal_ids,
    steps,
) -> bool:
    """Require a targeted review to contain one exact, single-step response."""
    current = current_social_response_request(state, actor_id, request_id, expected_revision)
    if current is None or len(selected_goal_ids) != 1 or len(steps) != 1:
        return False
    request, anchor_id, counterpart_id = current
    goals = build_npc_social_response_goals(state, actor_id, request_id, expected_revision)
    selected_id = next(iter(selected_goal_ids))
    goal = next((row for row in goals if row.id == selected_id), None)
    step = steps[0]
    if goal is None or step.capability_id != "world.action.speak.v1":
        return False
    condition = goal.conditions[0]
    arguments = step.arguments
    if arguments.get("target_ids") != [str(counterpart_id)]:
        return False
    action = arguments.get("dialogue_action")
    if request.dialogue_kind == "question":
        if condition.argument_key == "reply_to_memory_id":
            common_reply = (
                arguments.get("reply_to_memory_id") == str(anchor_id)
                and arguments.get("dialogue_question_memory_id") is None
                and arguments.get("dialogue_due_tick") is None
                and arguments.get("dialogue_defer_until_tick") is None
                and arguments.get("dialogue_request_id") is None
                and arguments.get("dialogue_task_time_tick") is None
                and arguments.get("dialogue_task_time_quote") is None
            )
            if action is None:
                return common_reply and arguments.get("dialogue_task") is None
            if action == "commitment":
                return common_reply and _speaker_commitment_is_grounded(
                    state, actor_id, counterpart_id, arguments,
                )
            return False
        return (
            condition.argument_key == "dialogue_question_memory_id"
            and action == "defer_question"
            and arguments.get("dialogue_question_memory_id") == str(anchor_id)
            and arguments.get("reply_to_memory_id") is None
            and arguments.get("dialogue_task") is None
            and arguments.get("dialogue_defer_until_tick") is not None
            and type(arguments.get("dialogue_defer_until_tick")) is int
            and state.current_tick < arguments["dialogue_defer_until_tick"] <= request.due_tick
        )
    if (
        condition.argument_key != "dialogue_request_id"
        or arguments.get("dialogue_request_id") != str(request.request_id)
        or arguments.get("reply_to_memory_id") != str(anchor_id)
        or action not in {"accept", "counter", "defer", "refuse"}
        or arguments.get("dialogue_task") is not None
    ):
        return False
    if action == "counter":
        return (
            type(arguments.get("dialogue_due_tick")) is int
            and state.current_tick < arguments["dialogue_due_tick"] <= request.due_tick
            and arguments.get("dialogue_defer_until_tick") is None
        )
    if action == "defer":
        return (
            type(arguments.get("dialogue_defer_until_tick")) is int
            and state.current_tick < arguments["dialogue_defer_until_tick"] <= request.due_tick
            and arguments.get("dialogue_due_tick") is None
        )
    return (
        arguments.get("dialogue_due_tick") is None
        and arguments.get("dialogue_defer_until_tick") is None
    )


def _speaker_commitment_is_grounded(
    state: WorldState, actor_id: UUID, counterpart_id: UUID, arguments: dict[str, object],
) -> bool:
    task = arguments.get("dialogue_task")
    utterance = arguments.get("utterance")
    if (
        not isinstance(task, dict) or task.get("kind") != "collaborative_activity"
        or task.get("performer") != "speaker"
        or task.get("source_memory_id") not in {None, ""}
        or not isinstance(utterance, str) or not utterance
    ):
        return False
    terms_quote = task.get("terms_quote")
    if not isinstance(terms_quote, str) or not terms_quote or terms_quote not in utterance:
        return False
    place_id = task.get("place_id")
    place_quote = task.get("place_quote")
    if (place_id is None) != (place_quote is None):
        return False
    if place_id is not None:
        try:
            place = state.entities.get(UUID(str(place_id)))
        except (TypeError, ValueError):
            return False
        if (place is None or place.kind not in {"place", "location"} or place.status != "active"
                or not isinstance(place_quote, str) or place_quote not in utterance
                or place_quote not in terms_quote or not place.name
                or place.name.casefold() not in place_quote.casefold()):
            return False
    time_quote = task.get("time_quote")
    scheduled_tick = task.get("scheduled_tick")
    if (time_quote is None) != (scheduled_tick is None):
        return False
    if time_quote is not None:
        from .social_requests import MAX_SOCIAL_REQUEST_HORIZON_DAYS

        if (not isinstance(time_quote, str) or not time_quote or time_quote not in utterance
                or type(scheduled_tick) is not int or scheduled_tick <= state.current_tick
                or scheduled_tick - state.current_tick > MAX_SOCIAL_REQUEST_HORIZON_DAYS * state.calendar.day_seconds):
            return False
    return True
