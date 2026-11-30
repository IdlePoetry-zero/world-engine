"""Bounded synthetic planner objectives for answering one private message."""

from __future__ import annotations

import re
from decimal import Decimal
from uuid import UUID, uuid5

from .components import GoalCondition, GoalRecord, InventoryComponent
from .investigation import entity_visible_to_actor
from .models import WorldState
from .social_requests import (
    SocialRequestRecord,
    private_speech_utterance,
    social_response_anchor_id,
)


NPC_SINGLE_ACTIVE_RESPONSE_POLICY = "npc_single_active_response_v1"
NPC_REMOTE_SOCIAL_RESPONSE_POLICY = "npc_remote_social_response_v1"
NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON = "npc_response_plan_already_active"
NPC_SOCIAL_RESPONSE_RETRY_PENDING_REASON = "npc_response_retry_pending"
NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON = "npc_response_same_tick_retry_pending"
NPC_SOCIAL_RESPONSE_PLAN_DEFER_REASONS = frozenset({
    NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON,
    NPC_SOCIAL_RESPONSE_RETRY_PENDING_REASON,
    NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON,
})


def npc_social_response_goal_ids(
    state: WorldState, actor_id: UUID, request_id: UUID, expected_revision: int,
) -> frozenset[UUID]:
    """Return every choice ID that can answer this exact live request revision.

    Choice IDs share one request/revision namespace. This intentionally includes
    alternatives that are not currently selectable (for example, a gift after
    inventory changed), so an answer plan and a gift plan still count as the
    same outstanding response decision.
    """
    if type(expected_revision) is not int or expected_revision < 1:
        return frozenset()
    request = next((row for row in state.social_requests if row.request_id == request_id), None)
    if (
        request is None or request.revision != expected_revision
        or request.response_owner_id != actor_id
        or request.status not in {"pending", "countered", "deferred"}
    ):
        return frozenset()
    choices = ("answer", "defer", "offer_private_gift") if request.dialogue_kind == "question" else (
        "request_response",
    )
    return frozenset(
        uuid5(request_id, f"npc.social_response_goal.v1:{expected_revision}:{choice}")
        for choice in choices
    )


def npc_social_response_plans(
    state: WorldState, actor_id: UUID, request_id: UUID, expected_revision: int,
):
    """Find persisted plans for any choice of the exact same private response."""
    goal_ids = npc_social_response_goal_ids(state, actor_id, request_id, expected_revision)
    if not goal_ids:
        return ()
    return tuple(
        plan for plan in state.npc_plans
        if plan.actor_id == actor_id and goal_ids.intersection(plan.goal_ids)
    )


def npc_social_response_plan_block_reason(
    state: WorldState, actor_id: UUID, request_id: UUID, expected_revision: int,
) -> str | None:
    """Keep one live decision per exact request while allowing due retries."""
    if state.metadata.get(NPC_SINGLE_ACTIVE_RESPONSE_POLICY) is not True:
        return None
    plans = npc_social_response_plans(state, actor_id, request_id, expected_revision)
    if any(plan.status in {"ready", "running"} for plan in plans):
        return NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON
    if any(
        plan.status == "blocked" and plan.next_review_tick is not None
        and plan.next_review_tick > state.current_tick
        for plan in plans
    ):
        return NPC_SOCIAL_RESPONSE_RETRY_PENDING_REASON
    return None


def npc_social_response_same_tick_cancelled_plan(
    state: WorldState,
    actor_id: UUID,
    request_id: UUID,
    expected_revision: int,
    *,
    goal_ids=None,
    steps=None,
):
    """Find an identical response plan cancelled by the same scene obstacle this tick."""
    if state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is not True:
        return None
    for plan in state.npc_plans:
        if (
            plan.actor_id != actor_id
            or plan.social_response_request_id != request_id
            or plan.social_response_revision != expected_revision
            or plan.status != "cancelled"
            or plan.updated_tick != state.current_tick
            or not plan.last_failure
            or not plan.last_failure.startswith("npc_social_response_counterpart_unavailable:")
            or goal_ids is not None and plan.goal_ids != list(goal_ids)
            or steps is not None and plan.steps != list(steps)
        ):
            continue
        return plan
    return None


def npc_social_response_recent_cancelled_plans(
    state: WorldState,
    actor_id: UUID,
    request_id: UUID,
    expected_revision: int,
    *,
    goal_ids=None,
    steps=None,
):
    """Return matching counterpart-obstructed response plans, newest first."""
    if state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is not True:
        return ()
    matches = [
        plan for plan in state.npc_plans
        if plan.actor_id == actor_id
        and plan.social_response_request_id == request_id
        and plan.social_response_revision == expected_revision
        and plan.status == "cancelled"
        and plan.last_failure
        and plan.last_failure.startswith("npc_social_response_counterpart_unavailable:")
        and (goal_ids is None or plan.goal_ids == list(goal_ids))
        and (steps is None or plan.steps == list(steps))
    ]
    return tuple(sorted(
        matches, key=lambda plan: (plan.updated_tick, plan.created_tick, str(plan.plan_id)), reverse=True,
    ))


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
    """Build short-lived, bounded choices for one visible private message.

    Answer and defer goals do not contain or imply acceptance of requested
    work. An optional gift goal is available only when a question mentions a
    material the responder actually holds. Independent semantic review decides
    whether the exact question requests it; separate acceptance is required
    before any inventory is transferred.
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
        if (
            state.metadata.get("npc_private_gift_choices_v1") is True
            and _question_referenced_stock_resources(state, actor_id, anchor_id)
            and _co_located_visible_people(state, actor_id, counterpart_id)
        ):
            options += ((
                "offer_private_gift", None, None,
                "Consider a voluntary material offer in response to the private question",
            ),)
    else:
        options = (("request_response", "dialogue_request_id", request.request_id, "Respond to the private request"),)

    goals = []
    for option, argument_key, argument_value, title in options:
        if argument_value is None and option != "offer_private_gift":
            continue
        goals.append(GoalRecord(
            id=uuid5(request.request_id, f"npc.social_response_goal.v1:{request.revision}:{option}"),
            owner_id=actor_id,
            title=f"{title} from {counterpart_name}",
            description=(
                f"This is a short-term chance to reply to {counterpart_name}'s currently visible private message "
                f"before tick {request.due_tick}. It is not agreement to perform any task. Choose a reply, "
                "decline, or explicitly defer according to the message and your own intentions."
                if option != "offer_private_gift" else
                f"{counterpart_name}'s question refers to a material in your current inventory. This goal is only "
                "an optional alternative: consider a specific, voluntary gift offer only if the exact words request "
                "that material and you independently wish to offer it. A question about advice, prices, information, "
                "or where to find the item is not a gift request. This is not a promise or transfer; the other person "
                "can accept, decline, or wait."
            ),
            priority=99,
            deadline=request.due_tick,
            auto_complete=True,
            conditions=[GoalCondition(
                kind="npc_action_completed",
                subject_id=actor_id,
                target_id=counterpart_id,
                capability_id=(
                    "world.action.offer_private_gift.v1"
                    if option == "offer_private_gift" else "world.action.speak.v1"
                ),
                argument_key=argument_key,
                **({"argument_value": str(argument_value)} if argument_value is not None else {}),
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
    if goal is None:
        return False
    condition = goal.conditions[0]
    arguments = step.arguments
    if condition.capability_id == "world.action.offer_private_gift.v1":
        return (
            request.dialogue_kind == "question"
            and state.metadata.get("npc_private_gift_choices_v1") is True
            and step.capability_id == "world.action.offer_private_gift.v1"
            and arguments.get("recipient_id") == str(counterpart_id)
            and arguments.get("resource_id") in _question_referenced_stock_resources(state, actor_id, anchor_id)
            and _co_located_visible_people(state, actor_id, counterpart_id)
        )
    if step.capability_id != "world.action.speak.v1":
        return False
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


def _co_located_visible_people(state: WorldState, actor_id: UUID, counterpart_id: UUID) -> bool:
    actor = state.entities.get(actor_id)
    counterpart = state.entities.get(counterpart_id)
    place = state.entities.get(actor.location_id) if actor is not None and actor.location_id else None
    return bool(
        actor is not None and actor.status == "active" and actor.kind in {"character", "person"}
        and counterpart is not None and counterpart.status == "active"
        and counterpart.kind in {"character", "person"}
        and place is not None and place.status == "active" and place.kind in {"place", "location"}
        and counterpart.location_id == actor.location_id
        and entity_visible_to_actor(state, actor_id, counterpart_id)
        and entity_visible_to_actor(state, counterpart_id, actor_id)
    )


def _question_referenced_stock_resources(state: WorldState, actor_id: UUID, anchor_id: UUID) -> set[str]:
    """Return actor-owned stock named in a question; semantics are reviewed separately."""
    actor = state.entities.get(actor_id)
    memory = next((row for row in state.knowledge if row.id == anchor_id), None)
    message = private_speech_utterance(state, memory) if memory is not None else None
    if actor is None or not isinstance(message, str):
        return set()
    try:
        inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
    except (TypeError, ValueError):
        return set()

    stock_by_resource: dict[str, Decimal] = {}
    account_remaining = {}
    for lot in inventory.lots:
        if lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick:
            continue
        account = state.resources.get(lot.account_id)
        if (
            account is None or account.account_type != "holder" or account.owner_id != actor_id
            or account.resource_id != lot.resource_id
        ):
            continue
        remaining = account_remaining.setdefault(lot.account_id, account.balance)
        available = min(lot.quantity, remaining)
        if available <= 0:
            continue
        stock_by_resource[lot.resource_id] = stock_by_resource.get(lot.resource_id, Decimal("0")) + available
        account_remaining[lot.account_id] = remaining - available

    catalog = state.metadata.get("resource_catalog")
    catalog = catalog if isinstance(catalog, dict) else {}
    asked = set()
    normalized_message = " ".join(message.casefold().split())
    for resource_id, quantity in stock_by_resource.items():
        if quantity <= 0:
            continue
        label = catalog.get(resource_id)
        terms = {resource_id, resource_id.rsplit(".", 1)[-1]}
        if isinstance(label, str) and label.strip():
            terms.add(label.strip())
        if any(_contains_resource_phrase(normalized_message, term) for term in terms):
            asked.add(resource_id)
    return asked


def _contains_resource_phrase(message: str, phrase: str) -> bool:
    normalized = " ".join(phrase.casefold().replace("_", " ").replace(".", " ").split())
    if not normalized:
        return False
    if any(ord(character) > 127 for character in normalized):
        return normalized in message
    variants = {normalized}
    if normalized.endswith("s") and len(normalized) > 3:
        variants.add(normalized[:-1])
    elif len(normalized) > 3:
        variants.add(normalized + "s")
    return any(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", message) for term in variants)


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
