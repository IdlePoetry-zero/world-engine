from __future__ import annotations

import json
from decimal import Decimal
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4, uuid5

import pytest

from world_engine.application.npc_planning import NpcPlanningApplication, _semantic_review_steps
from world_engine.domain.components import (
    InventoryComponent,
    InventoryLot,
    KnowledgeRecord,
    PlaceComponent,
    PlaceRoute,
    VisibilityScope,
)
from world_engine.domain.models import AccessScope, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_goal_candidates import merge_generated_goal_candidates
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.npc_plan_events import NpcPlanCreatedEvent, npc_plan_event_id
from world_engine.domain.npc_plan_review import (
    NPC_CURRENT_RESPONSE_SCHEDULE_POLICY,
    NPC_REVIEW_DISPATCH_POLICY,
    NPC_SOCIAL_RESPONSE_RETRY_POLICY,
    NPC_MODEL_UNAVAILABLE_REASON,
    NPC_RECORD_PREFLIGHT_FAILURE_POLICY,
    build_npc_plan_review_schedule,
    reconcile_npc_social_request_reviews,
    schedule_npc_social_request_response,
    npc_plan_review_request_id,
    npc_social_request_review_schedule_id,
    validate_npc_plan_review_schedule,
)
from world_engine.domain.npc_plan_review_events import (
    NpcPlanReviewResolvedEvent,
    apply_npc_plan_review_resolved,
    npc_plan_review_event_id,
)
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.npc_social_response import (
    NPC_SINGLE_ACTIVE_RESPONSE_POLICY,
    NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON,
    NPC_SOCIAL_RESPONSE_RETRY_PENDING_REASON,
    NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON,
    build_npc_social_response_goals,
    npc_social_response_plan_matches,
    npc_social_response_plan_block_reason,
    npc_social_response_recent_cancelled_plans,
)
from world_engine.domain.social_requests import SocialRequestRecord
from world_engine.domain.private_gifts import plan_private_gift_resolution
from world_engine.rules.contracts import RuleContext
from world_engine.simulation.npc_plan_execution import build_npc_plan_execution_transition
from world_engine.simulation.npc_capabilities import build_default_npc_capability_registry, preflight_npc_plan_step
from world_engine.adapters.models import RoleTask
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse, SimulationContext


def _question_state(message: str, *, gifts_enabled: bool = True, stock: Decimal = Decimal("2")):
    player_id, responder_id, requester_id, place_id = (uuid4() for _ in range(4))
    account_id, lot_id, request_id, memory_id = (uuid4() for _ in range(4))
    actor = WorldEntity(
        id=responder_id,
        kind="character",
        name="Rin",
        location_id=place_id,
        components={
            "inventory": InventoryComponent(lots=[InventoryLot(
                lot_id=lot_id,
                account_id=account_id,
                resource_id="core.book",
                quantity=stock if stock > 0 else Decimal("1"),
            )]).model_dump(mode="json") if stock > 0 else {},
        },
    )
    counterpart = WorldEntity(id=requester_id, kind="character", name="Mika", location_id=place_id)
    place = WorldEntity(
        id=place_id,
        kind="place",
        name="Workshop",
        components={"place": PlaceComponent(place_type="building").model_dump(mode="json")},
    )
    memory = KnowledgeRecord(
        id=memory_id,
        owner_id=requester_id,
        holder_id=responder_id,
        subject_id=requester_id,
        claim=f"Mika privately said to Rin: 「{message}」",
        received_tick=0,
        kind="memory",
        speech_act="question",
        visibility=VisibilityScope(policy="subject_ids", subject_ids=[requester_id, responder_id]),
    )
    request = SocialRequestRecord(
        request_id=request_id,
        requester_id=requester_id,
        recipient_id=responder_id,
        dialogue_kind="question",
        question_memory_id=memory_id,
        response_anchor_memory_id=memory_id,
        status="pending",
        proposed_tick=0,
        updated_tick=0,
        due_tick=7 * 86_400,
        response_opportunity_tick=0,
        response_owner_id=responder_id,
        deferred_until_tick=None,
        latest_memory_id=memory_id,
        revision=1,
    )
    state = WorldState(
        player_id=player_id,
        metadata={
            "resource_catalog": {"core.book": "handbook"},
            **({"npc_private_gift_choices_v1": True} if gifts_enabled else {}),
        },
        entities={
            player_id: WorldEntity(id=player_id, kind="character", name="Traveler"),
            responder_id: actor,
            requester_id: counterpart,
            place_id: place,
        },
        resources={account_id: ResourceAccount(
            resource_id="core.book",
            balance=stock,
            owner_id=responder_id,
        )},
        knowledge=[memory],
        social_requests=[request],
    )
    return state, responder_id, requester_id, request


def _add_question(state, responder_id, *, message="Could you answer my question?"):
    requester_id = uuid4()
    request_id, memory_id = uuid4(), uuid4()
    actor = state.entities[responder_id]
    requester_name = f"Contact {str(requester_id)[:8]}"
    memory = KnowledgeRecord(
        id=memory_id,
        owner_id=requester_id,
        holder_id=responder_id,
        subject_id=requester_id,
        claim=f"{requester_name} privately said to {actor.name}: 「{message}」",
        received_tick=state.current_tick,
        kind="memory",
        speech_act="question",
        visibility=VisibilityScope(policy="subject_ids", subject_ids=[requester_id, responder_id]),
    )
    request = SocialRequestRecord(
        request_id=request_id,
        requester_id=requester_id,
        recipient_id=responder_id,
        dialogue_kind="question",
        question_memory_id=memory_id,
        response_anchor_memory_id=memory_id,
        status="pending",
        proposed_tick=state.current_tick,
        updated_tick=state.current_tick,
        due_tick=state.current_tick + 7 * state.calendar.day_seconds,
        response_opportunity_tick=state.current_tick,
        response_owner_id=responder_id,
        deferred_until_tick=None,
        latest_memory_id=memory_id,
        revision=1,
    )
    entities = dict(state.entities)
    entities[requester_id] = WorldEntity(
        id=requester_id, kind="character", name=requester_name,
        location_id=actor.location_id,
    )
    return state.model_copy(update={
        "entities": entities,
        "knowledge": [*state.knowledge, memory],
        "social_requests": [*state.social_requests, request],
    }), requester_id, request


def _response_plan(
    state, actor_id, request, goal_id, step, *, bind=True, plan_id=None,
):
    return NpcPlan(
        plan_id=plan_id or uuid4(),
        actor_id=actor_id,
        goal_ids=[goal_id],
        revision=1,
        status="ready",
        created_tick=state.current_tick,
        updated_tick=state.current_tick,
        next_review_tick=state.current_tick,
        social_response_request_id=request.request_id if bind else None,
        social_response_revision=request.revision if bind else None,
        steps=[step],
        current_step=0,
        reason="A bounded private response.",
    )


def _create_plan_event(plan, *, world_id=None, branch_id=None):
    command_id = uuid4()
    return NpcPlanCreatedEvent(
        event_id=npc_plan_event_id(command_id, "test.rules.1", "created", plan.plan_id, 1),
        world_id=world_id or uuid4(),
        branch_id=branch_id or uuid4(),
        command_id=command_id,
        actor_id=plan.actor_id,
        ruleset_version="test.rules.1",
        plan=plan,
    )


def _modern_food_response_state():
    state, responder_id, requester_id, request = _question_state(
        "Could you give me 15 units of food?", stock=Decimal("40"),
    )
    current_tick = 1_000_800
    actor = state.entities[responder_id]
    inventory = InventoryComponent.model_validate(actor.components["inventory"])
    source_lot = inventory.lots[0]
    food_lot = source_lot.model_copy(update={
        "resource_id": "modern.food", "quantity": Decimal("40"),
    })
    food_account = state.resources[source_lot.account_id].model_copy(update={
        "resource_id": "modern.food", "balance": Decimal("40"),
    })
    actor = actor.model_copy(update={
        "components": {
            **actor.components,
            "inventory": inventory.model_copy(update={"lots": [food_lot]}).model_dump(mode="json"),
        },
    })
    request = request.model_copy(update={
        "proposed_tick": current_tick,
        "updated_tick": current_tick,
        "due_tick": 1_605_600,
        "response_opportunity_tick": current_tick,
    })
    memory = next(row for row in state.knowledge if row.id == request.question_memory_id).model_copy(update={
        "received_tick": current_tick,
    })
    state = state.model_copy(update={
        "current_tick": current_tick,
        "metadata": {
            **state.metadata,
            "resource_catalog": {"modern.food": "food"},
            "npc_private_gift_choices_v1": True,
            NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY: True,
        },
        "entities": {**state.entities, responder_id: actor},
        "resources": {**state.resources, source_lot.account_id: food_account},
        "knowledge": [memory],
        "social_requests": [request],
    })
    return state, responder_id, requester_id, request, source_lot.account_id


def test_material_question_can_offer_only_matching_owned_stock_voluntarily():
    state, responder_id, requester_id, request = _question_state("Could you give me your handbook?")
    goals = build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
    gift_goal, = [
        goal for goal in goals
        if goal.conditions[0].capability_id == "world.action.offer_private_gift.v1"
    ]
    assert len(goals) == 3
    assert all("not agreement" in goal.description for goal in goals if goal.id != gift_goal.id)
    assert "voluntary gift offer" in gift_goal.description
    assert gift_goal.conditions[0].target_id == requester_id
    assert gift_goal.conditions[0].argument_key is None

    valid = NpcPlanStep(
        capability_id="world.action.offer_private_gift.v1",
        arguments={
            "recipient_id": str(requester_id),
            "resource_id": "core.book",
            "quantity": "1",
        },
    )
    wrong_item = NpcPlanStep(
        capability_id="world.action.offer_private_gift.v1",
        arguments={
            "recipient_id": str(requester_id),
            "resource_id": "core.water",
            "quantity": "1",
        },
    )
    assert npc_social_response_plan_matches(
        state, responder_id, request.request_id, request.revision, {gift_goal.id}, [valid],
    )
    assert not npc_social_response_plan_matches(
        state, responder_id, request.request_id, request.revision, {gift_goal.id}, [wrong_item],
    )


def test_completed_optional_gift_goal_is_not_regenerated_and_reply_choices_remain_available():
    state, responder_id, requester_id, request = _question_state("Could you give me your handbook?")
    initial_goals = build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
    gift_goal = next(
        goal for goal in initial_goals
        if goal.conditions[0].capability_id == "world.action.offer_private_gift.v1"
    )
    original_answer_goal = next(
        goal for goal in initial_goals if goal.conditions[0].argument_key == "reply_to_memory_id"
    ).model_copy(update={
        "revision": 3, "progress": 40, "evidence_refs": [uuid4()],
        "created_tick": 10, "updated_tick": 10,
    })
    completed_gift_goal = gift_goal.model_copy(update={
        "revision": 2,
        "status": "succeeded",
        "progress": 100,
        "evidence_refs": [uuid4()],
        "created_tick": 10,
        "updated_tick": 10,
    })
    request = request.model_copy(update={"updated_tick": 20, "response_opportunity_tick": 20})
    state = state.model_copy(update={
        "current_tick": 20,
        "goals": [completed_gift_goal, original_answer_goal],
        "social_requests": [request],
    })

    regenerated = build_npc_social_response_goals(
        state, responder_id, request.request_id, request.revision,
    )
    merged, additions = merge_generated_goal_candidates(state, regenerated)
    assert {goal.id for goal in merged} == {goal.id for goal in regenerated if goal.id != gift_goal.id}
    assert {goal.conditions[0].capability_id for goal in merged} == {"world.action.speak.v1"}
    assert {goal.id for goal in additions} == {goal.id for goal in merged} - {original_answer_goal.id}
    assert next(goal for goal in merged if goal.id == original_answer_goal.id) == original_answer_goal
    assert all(goal.id != gift_goal.id for goal in merged)

    answer_goal = next(
        goal for goal in merged if goal.conditions[0].argument_key == "reply_to_memory_id"
    )
    defer_goal = next(
        goal for goal in merged if goal.conditions[0].argument_key == "dialogue_question_memory_id"
    )
    answer = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [str(requester_id)],
            "reply_to_memory_id": str(request.question_memory_id),
            "utterance": "I can tell you about it.",
        },
    )
    wait = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [str(requester_id)],
            "dialogue_action": "defer_question",
            "dialogue_question_memory_id": str(request.question_memory_id),
            "dialogue_defer_until_tick": state.current_tick + 1,
        },
    )
    assert npc_social_response_plan_matches(
        state, responder_id, request.request_id, request.revision, {answer_goal.id}, [answer],
    )
    assert npc_social_response_plan_matches(
        state, responder_id, request.request_id, request.revision, {defer_goal.id}, [wait],
    )

    world_id, branch_id = uuid4(), uuid4()
    schedule = schedule_npc_social_request_response(state, world_id, request)
    assert schedule is not None and schedule.due_tick == state.current_tick
    scheduled_state = state.model_copy(update={"scheduled_events": [schedule]})
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        state_version=4, world_seed="completed-social-choice",
    )
    engine = SimulationEngine()
    pending = engine.plan_window(
        scheduled_state, WorldAdvancePlan(started_tick=20, target_tick=21), context,
    )
    decision_request, = [row for row in pending.decision_requests if row.actor_id == responder_id]
    accepted_answer = NpcPlan(
        plan_id=uuid5(
            decision_request.request_id,
            f"npc.plan.v1:{responder_id}:{decision_request.state_version}",
        ),
        actor_id=responder_id, goal_ids=[original_answer_goal.id], revision=1, status="ready",
        created_tick=20, updated_tick=20, next_review_tick=20, steps=[answer], current_step=0,
        reason="Answer the still-pending private question.",
    )
    response = DecisionResponse(
        request_id=decision_request.request_id, state_version=decision_request.state_version,
        at_tick=decision_request.at_tick, source="model", option_id="plan",
        npc_planning_status="ready", npc_plan=accepted_answer,
        npc_plan_state_hash=state_hash(scheduled_state), npc_model_call_id="completed-choice-regression",
    )
    resolution = engine.plan_window(
        scheduled_state, WorldAdvancePlan(started_tick=20, target_tick=21),
        context.model_copy(update={"decision_responses": (response,)}),
    )
    assert {event.type for event in resolution.events} >= {
        "core.npc_plan_created.v1", "core.npc_plan_review_resolved.v1",
    }
    assert any(
        event.type == "core.npc_plan_created.v1" and event.plan.goal_ids == [original_answer_goal.id]
        for event in resolution.events
    )
    committed = scheduled_state
    for event in resolution.events:
        committed = apply_event(committed, event)
    assert next(plan for plan in committed.npc_plans if plan.actor_id == responder_id) == accepted_answer
    assert next(goal for goal in committed.goals if goal.id == gift_goal.id).status == "succeeded"

    for changed_terminal_goal in (
        completed_gift_goal.model_copy(update={"title": "A different goal"}),
        completed_gift_goal.model_copy(update={"owner_id": uuid4()}),
        completed_gift_goal.model_copy(update={
            "conditions": [completed_gift_goal.conditions[0].model_copy(update={"target_id": uuid4()})],
        }),
    ):
        changed_state = state.model_copy(update={"goals": [changed_terminal_goal]})
        with pytest.raises(ValueError, match="collides with a different stored goal"):
            merge_generated_goal_candidates(
                changed_state,
                build_npc_social_response_goals(
                    changed_state, responder_id, request.request_id, request.revision,
                ),
            )


def test_stale_social_opportunity_is_recomputed_only_under_current_response_policy():
    base, responder_id, _, request = _question_state("Could you answer my question?")
    world_id = uuid4()
    current_tick = base.calendar.day_seconds
    legacy = base.model_copy(update={"current_tick": current_tick})
    legacy_schedule, = reconcile_npc_social_request_reviews(legacy, world_id)
    assert legacy_schedule.due_tick == request.response_opportunity_tick
    assert legacy_schedule.due_tick < legacy.current_tick

    current = legacy.model_copy(update={
        "metadata": {NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True},
    })
    current_schedule, = reconcile_npc_social_request_reviews(current, world_id)
    assert current_schedule.due_tick == current_tick
    assert current_schedule.due_tick >= current.current_tick
    assert current_schedule.payload["actor_id"] == str(responder_id)
    stale = current_schedule.model_copy(update={"due_tick": current.current_tick - 1})
    with pytest.raises(InvalidEvent, match="malformed or unregistered"):
        validate_npc_plan_review_schedule(current, stale, world_id)

    pending_state = current.model_copy(update={"scheduled_events": [current_schedule]})
    context = SimulationContext(
        world_id=world_id, branch_id=uuid4(), command_id=uuid4(), state_version=0, world_seed="social-wake",
    )
    resolution = SimulationEngine().plan_window(
        pending_state, WorldAdvancePlan(target_tick=current_tick + 1), context,
    )
    assert resolution.outcome == "decision_required"
    assert resolution.decision_requests[0].kind == "npc.plan_review"


def test_one_active_response_plan_does_not_rearm_for_the_same_request_or_hide_another_request():
    state, responder_id, requester_a, request_a = _question_state("Could you answer my first question?")
    state, requester_b, request_b = _add_question(state, responder_id)
    world_id, branch_id = uuid4(), uuid4()
    state = state.model_copy(update={
        "metadata": {
            **state.metadata,
            NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY: True,
        },
    })
    wake_a = schedule_npc_social_request_response(state, world_id, request_a)
    assert wake_a is not None
    goals_a = build_npc_social_response_goals(state, responder_id, request_a.request_id, request_a.revision)
    answer_a = next(goal for goal in goals_a if goal.conditions[0].argument_key == "reply_to_memory_id")
    answer_step_a = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_a)],
        "reply_to_memory_id": str(request_a.question_memory_id),
        "utterance": "I can answer your first question.",
    })
    active_plan = _response_plan(state, responder_id, request_a, answer_a.id, answer_step_a)
    state = state.model_copy(update={
        "goals": [answer_a], "npc_plans": [active_plan], "scheduled_events": [wake_a],
    })

    scheduled = reconcile_npc_social_request_reviews(state, world_id)
    wake, = scheduled
    assert wake.payload["social_request_id"] == str(request_b.request_id)
    assert npc_social_response_plan_block_reason(
        state, responder_id, request_a.request_id, request_a.revision,
    ) == NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON
    assert schedule_npc_social_request_response(state, world_id, request_a) is None
    replacement = schedule_npc_social_request_response(state, world_id, request_b)
    assert replacement is not None
    assert replacement.payload["social_request_id"] == str(request_b.request_id)
    assert requester_b != requester_a

    blocked = active_plan.model_copy(update={
        "revision": 2, "status": "blocked", "attempts": 1,
        "last_failure": "npc_reference_not_known: the contact moved.",
        "next_review_tick": state.current_tick + 120,
    })
    blocked_state = state.model_copy(update={"npc_plans": [blocked]})
    assert npc_social_response_plan_block_reason(
        blocked_state, responder_id, request_a.request_id, request_a.revision,
    ) == NPC_SOCIAL_RESPONSE_RETRY_PENDING_REASON
    due_state = blocked_state.model_copy(update={
        "current_tick": blocked.next_review_tick,
        "social_requests": [request_a],
        "scheduled_events": [],
    })
    assert npc_social_response_plan_block_reason(
        due_state, responder_id, request_a.request_id, request_a.revision,
    ) is None
    rearmed, = reconcile_npc_social_request_reviews(due_state, world_id)
    assert rearmed.payload["social_request_id"] == str(request_a.request_id)
    assert rearmed.due_tick >= due_state.current_tick


def test_social_response_review_defers_while_its_plan_is_active_and_rearms_an_interleaved_request():
    state, responder_id, requester_a, request_a = _question_state("Could you answer my first question?")
    state, _requester_b, request_b = _add_question(state, responder_id)
    world_id, branch_id = uuid4(), uuid4()
    state = state.model_copy(update={
        "metadata": {
            **state.metadata,
            NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY: True,
        },
    })
    wake_a = schedule_npc_social_request_response(state, world_id, request_a)
    assert wake_a is not None
    goals_a = build_npc_social_response_goals(state, responder_id, request_a.request_id, request_a.revision)
    answer_a = next(goal for goal in goals_a if goal.conditions[0].argument_key == "reply_to_memory_id")
    answer_step_a = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_a)],
        "reply_to_memory_id": str(request_a.question_memory_id),
        "utterance": "I can answer your first question.",
    })
    state = state.model_copy(update={"goals": [answer_a], "scheduled_events": [wake_a]})
    state = apply_event(state, _create_plan_event(
        _response_plan(state, responder_id, request_a, answer_a.id, answer_step_a), world_id=world_id,
    ))
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        state_version=0, world_seed="active-social-response-review",
    )
    resolution = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick + 1), context,
    )
    review, = [event for event in resolution.events if event.type == "core.npc_plan_review_resolved.v1"]
    assert review.outcome == "defer"
    assert review.reason == NPC_SOCIAL_RESPONSE_ACTIVE_PLAN_REASON
    assert not any(event.type == "core.npc_plan_created.v1" for event in resolution.events)

    committed = state
    for event in resolution.events:
        committed = apply_event(committed, event)
    assert next(row for row in committed.social_requests if row.request_id == request_a.request_id).status == "pending"
    next_schedule = reconcile_npc_social_request_reviews(committed, world_id)
    queued, = [row for row in next_schedule if row.status == "queued"]
    assert queued.payload["social_request_id"] == str(request_b.request_id)


@pytest.mark.parametrize("targeted_review", [True, False])
def test_same_tick_cancelled_response_defers_to_calendar_backoff_then_wakes_when_scene_changes(targeted_review):
    state, responder_id, requester_id, request = _question_state("Could you answer my question?")
    world_id, branch_id = uuid4(), uuid4()
    far_place_id = uuid4()
    route_id = uuid4()
    entities = dict(state.entities)
    entities[requester_id] = entities[requester_id].model_copy(update={"location_id": far_place_id})
    responder_place_id = entities[responder_id].location_id
    assert responder_place_id is not None
    entities[far_place_id] = WorldEntity(
        id=far_place_id, kind="place", name="Riverside", components={
            "place": PlaceComponent(place_type="building", routes=[PlaceRoute(
                route_id=route_id, from_place_id=far_place_id,
                to_place_id=responder_place_id, travel_ticks=10,
            )]).model_dump(mode="json"),
        },
    )
    state = state.model_copy(update={
        "metadata": {
            **state.metadata,
            NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY: True,
            NPC_RECORD_PREFLIGHT_FAILURE_POLICY: True,
            "npc_remote_social_response_v1": True,
        },
        "entities": entities,
    })
    answer_goal, = [
        goal for goal in build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
        if goal.conditions[0].argument_key == "reply_to_memory_id"
    ]
    answer_step = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_id)],
        "reply_to_memory_id": str(request.question_memory_id),
        "utterance": "I can answer your question.",
    })
    cancelled = _response_plan(state, responder_id, request, answer_goal.id, answer_step).model_copy(update={
        "status": "cancelled",
        "next_review_tick": None,
        "last_failure": "npc_social_response_counterpart_unavailable: the other person is not in the visible scene.",
        "reason": "The other person left before the response could be delivered.",
    })
    state = state.model_copy(update={"goals": [answer_goal]})
    schedule = (
        schedule_npc_social_request_response(state, world_id, request)
        if targeted_review else
        build_npc_plan_review_schedule(state, world_id, responder_id, state.current_tick)
    )
    assert schedule is not None and schedule.due_tick == state.current_tick
    state = state.model_copy(update={"npc_plans": [cancelled], "scheduled_events": [schedule]})
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        state_version=9, world_seed="social-response-unavailable-retry",
    )
    engine = SimulationEngine()
    request_to_model, = engine.plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick + 1), context,
    ).decision_requests
    plan_id = uuid5(
        request_to_model.request_id,
        f"npc.plan.v1:{responder_id}:{request_to_model.state_version}",
    )
    proposed = NpcPlan(
        plan_id=plan_id, actor_id=responder_id, goal_ids=[answer_goal.id], revision=1,
        status="ready", created_tick=state.current_tick, updated_tick=state.current_tick,
        next_review_tick=state.current_tick, steps=[answer_step], current_step=0,
        reason="Try the same private response.",
    )
    model_response = DecisionResponse(
        request_id=request_to_model.request_id, state_version=request_to_model.state_version,
        at_tick=request_to_model.at_tick, source="model", option_id="plan",
        npc_planning_status="ready", npc_plan=proposed,
        npc_plan_state_hash=state_hash(state), npc_model_call_id="same-tick-response-retry",
    )
    postponed = engine.plan_window(
        state, WorldAdvancePlan(started_tick=state.current_tick, target_tick=state.current_tick + 1),
        context.model_copy(update={"decision_responses": (model_response,)}),
    )
    review, = [event for event in postponed.events if event.type == "core.npc_plan_review_resolved.v1"]
    assert review.outcome == "defer" and review.source == "model"
    assert review.reason == NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON
    assert not any(event.type == "core.npc_plan_created.v1" for event in postponed.events)
    deferred = apply_event(state, review)
    retry_id = schedule.id if targeted_review else npc_social_request_review_schedule_id(world_id, responder_id)
    retry, = [row for row in deferred.scheduled_events if row.id == retry_id]
    assert retry.status == "queued"
    assert retry.due_tick == state.current_tick + state.calendar.day_seconds
    assert retry.due_tick != state.current_tick + 60
    assert next(row for row in deferred.social_requests if row.request_id == request.request_id).status == "pending"

    second_failure_tick = retry.due_tick
    second_cancelled = cancelled.model_copy(update={
        "plan_id": uuid4(), "created_tick": second_failure_tick,
        "updated_tick": second_failure_tick,
    })
    repeated_failure = deferred.model_copy(update={
        "current_tick": second_failure_tick,
        "npc_plans": [*deferred.npc_plans, second_cancelled],
    })
    recent = npc_social_response_recent_cancelled_plans(
        repeated_failure, responder_id, request.request_id, request.revision,
    )
    assert len(recent) == 2
    assert recent[0].updated_tick == second_failure_tick
    next_backoff = schedule_npc_social_request_response(repeated_failure, world_id, request)
    assert next_backoff is not None
    assert next_backoff.due_tick == second_failure_tick + 2 * state.calendar.day_seconds

    deferred = deferred.model_copy(update={"current_tick": 10})
    visible = apply_event(deferred, MovementCompletedEvent(
        actor_id=requester_id, route_id=route_id, from_place_id=far_place_id,
        to_place_id=responder_place_id, started_tick=0, arrived_tick=10,
    ))
    woken, = [row for row in visible.scheduled_events if row.id == retry_id]
    assert woken.due_tick == visible.current_tick
    retry_context = context.model_copy(update={
        "command_id": uuid4(), "state_version": context.state_version + 1,
    })
    next_request, = engine.plan_window(
        visible, WorldAdvancePlan(started_tick=visible.current_tick, target_tick=visible.current_tick + 1),
        retry_context,
    ).decision_requests
    retried_plan = proposed.model_copy(update={
        "plan_id": uuid5(next_request.request_id, f"npc.plan.v1:{responder_id}:{next_request.state_version}"),
        "created_tick": visible.current_tick,
        "updated_tick": visible.current_tick,
        "next_review_tick": visible.current_tick,
    })
    retry_response = model_response.model_copy(update={
        "request_id": next_request.request_id,
        "state_version": next_request.state_version,
        "at_tick": next_request.at_tick,
        "npc_plan": retried_plan,
        "npc_plan_state_hash": state_hash(visible),
        "npc_model_call_id": "recovered-scene-response",
    })
    resumed = engine.plan_window(
        visible, WorldAdvancePlan(started_tick=visible.current_tick, target_tick=visible.current_tick + 1),
        retry_context.model_copy(update={"decision_responses": (retry_response,)}),
    )
    assert any(event.type == "core.npc_plan_created.v1" for event in resumed.events)
    assert next(event for event in resumed.events if event.type == "core.npc_plan_review_resolved.v1").reason == "npc_planning_ready"


def test_remote_response_still_requires_the_registered_contact_channel():
    state, responder_id, requester_id, request = _question_state("Could you answer my question?")
    state = state.model_copy(update={
        "metadata": {**state.metadata, "npc_remote_social_response_v1": True,
                     "remote_contact_channel": "telephone", "remote_contact_pairs": []},
    })
    goal, = [
        item for item in build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
        if item.conditions[0].argument_key == "reply_to_memory_id"
    ]
    step = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_id)],
        "reply_to_memory_id": str(request.question_memory_id),
        "utterance": "I can answer you by telephone.",
        "channel": "remote",
    })
    assert npc_social_response_plan_matches(
        state, responder_id, request.request_id, request.revision, {goal.id}, [step],
    )
    context = RuleContext(
        world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(),
        actor_id=responder_id, ruleset_version="remote-social-preflight.v1",
    )
    registry = build_default_npc_capability_registry()
    unavailable = preflight_npc_plan_step(state, responder_id, step, context, registry=registry)
    assert unavailable.status == "rejected"
    assert unavailable.resolution.outcome.code == "npc_reference_not_known"

    state = state.model_copy(update={
        "metadata": {**state.metadata, "remote_contact_pairs": [[str(responder_id), str(requester_id)]]},
    })
    available = preflight_npc_plan_step(state, responder_id, step, context, registry=registry)
    assert available.status == "instant"


def test_plan_creation_serializes_one_request_revision_and_blocks_alternative_choices_only():
    state, responder_id, requester_a, request_a = _question_state("Could you give me your handbook?")
    state, requester_b, request_b = _add_question(state, responder_id)
    world_id = uuid4()
    state = state.model_copy(update={
        "metadata": {
            **state.metadata,
            NPC_SINGLE_ACTIVE_RESPONSE_POLICY: True,
        },
    })
    goals_a = build_npc_social_response_goals(state, responder_id, request_a.request_id, request_a.revision)
    answer_a = next(goal for goal in goals_a if goal.conditions[0].argument_key == "reply_to_memory_id")
    gift_a = next(goal for goal in goals_a if goal.conditions[0].capability_id == "world.action.offer_private_gift.v1")
    goals_b = build_npc_social_response_goals(state, responder_id, request_b.request_id, request_b.revision)
    answer_b = next(goal for goal in goals_b if goal.conditions[0].argument_key == "reply_to_memory_id")
    state = state.model_copy(update={"goals": [answer_a, gift_a, answer_b]})

    answer_step_a = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_a)],
        "reply_to_memory_id": str(request_a.question_memory_id),
        "utterance": "I can answer your question.",
    })
    plan_a = _response_plan(state, responder_id, request_a, answer_a.id, answer_step_a)
    state = apply_event(state, _create_plan_event(plan_a, world_id=world_id))

    answer_step_b = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [str(requester_b)],
        "reply_to_memory_id": str(request_b.question_memory_id),
        "utterance": "I can answer your other question.",
    })
    plan_b = _response_plan(state, responder_id, request_b, answer_b.id, answer_step_b)
    state = apply_event(state, _create_plan_event(plan_b, world_id=world_id))
    assert {plan.social_response_request_id for plan in state.npc_plans} == {
        request_a.request_id, request_b.request_id,
    }

    gift_step = NpcPlanStep(capability_id="world.action.offer_private_gift.v1", arguments={
        "recipient_id": str(requester_a), "resource_id": "core.book", "quantity": "1",
    })
    alternative_plan = _response_plan(state, responder_id, request_a, gift_a.id, gift_step)
    with pytest.raises(InvalidEvent, match="same private response already has a ready or running plan"):
        apply_event(state, _create_plan_event(alternative_plan, world_id=world_id))


def test_modern_food_gift_payload_creates_one_offer_and_preserves_inventory_through_acceptance():
    state, responder_id, requester_id, request, source_account_id = _modern_food_response_state()
    world_id, branch_id = uuid4(), uuid4()
    goals = build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
    gift_goal = next(goal for goal in goals if goal.conditions[0].capability_id == "world.action.offer_private_gift.v1")
    answer_goal = next(goal for goal in goals if goal.conditions[0].argument_key == "reply_to_memory_id")
    state = state.model_copy(update={"goals": [gift_goal, answer_goal]})
    gift_step = NpcPlanStep(capability_id="world.action.offer_private_gift.v1", arguments={
        "recipient_id": str(requester_id), "resource_id": "modern.food", "quantity": "15",
    })
    plan = _response_plan(state, responder_id, request, gift_goal.id, gift_step)
    state = apply_event(state, _create_plan_event(plan, world_id=world_id, branch_id=branch_id))

    duplicate_answer = _response_plan(state, responder_id, request, answer_goal.id, NpcPlanStep(
        capability_id="world.action.speak.v1", arguments={
            "target_ids": [str(requester_id)],
            "reply_to_memory_id": str(request.question_memory_id),
            "utterance": "I can tell you about the food.",
        },
    ))
    with pytest.raises(InvalidEvent, match="same private response already has a ready or running plan"):
        apply_event(state, _create_plan_event(duplicate_answer, world_id=world_id, branch_id=branch_id))

    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        command_actor_id=uuid4(), state_version=7, world_seed="modern-food-response-payload",
        ruleset_version="1.0.0",
    )
    transition = build_npc_plan_execution_transition(state, plan.plan_id, context)
    assert transition.outcome == "step_completed", (transition.reason_code, transition.reason)
    offers = [event for event in transition.events if isinstance(event, PrivateGiftChangedEvent)]
    assert len(offers) == 1
    offer_event, = offers
    assert offer_event.operation == "offer"
    assert offer_event.offer.resource_id == "modern.food"
    assert offer_event.offer.quantity == Decimal("15")
    assert offer_event.offer.giver_id == responder_id and offer_event.offer.recipient_id == requester_id

    offered = state
    for event in transition.events:
        offered = apply_event(offered, event)
    assert len(offered.private_gifts) == 1
    assert offered.resources[source_account_id].balance == Decimal("40")
    assert offered.social_requests[0].status == "pending"
    social_wake, = [row for row in offered.scheduled_events if row.payload.get("social_request_id") == str(request.request_id)]
    assert social_wake.status == "queued"
    merged_goals, _additions = merge_generated_goal_candidates(
        offered,
        build_npc_social_response_goals(offered, responder_id, request.request_id, request.revision),
    )
    assert {goal.id for goal in merged_goals} == {answer_goal.id, next(
        goal.id for goal in goals if goal.conditions[0].argument_key == "dialogue_question_memory_id"
    )}

    stale_repeat = _response_plan(offered, responder_id, request, gift_goal.id, gift_step)
    with pytest.raises(InvalidEvent, match="NPC plan goals must remain active and pursuable"):
        apply_event(offered, _create_plan_event(stale_repeat, world_id=world_id, branch_id=branch_id))

    gift = offered.private_gifts[0]
    accept = plan_private_gift_resolution(
        offered,
        world_id=world_id,
        branch_id=branch_id,
        command_id=uuid4(),
        actor_id=requester_id,
        ruleset_version="1.0.0",
        gift_id=gift.gift_id,
        expected_revision=gift.revision,
        operation="accept",
    )
    received = apply_event(offered, accept)
    assert received.resources[source_account_id].balance == Decimal("25")
    destination_account = received.resources[accept.transfer.to_account_id]
    assert destination_account.balance == Decimal("15")
    assert destination_account.resource_id == "modern.food"
    assert sum(
        account.balance for account in received.resources.values()
        if account.account_type == "holder" and account.resource_id == "modern.food"
        and account.owner_id in {responder_id, requester_id}
    ) == Decimal("40")


def test_bound_gift_plan_is_cancelled_before_offer_if_request_revision_changes():
    state, responder_id, requester_id, request, source_account_id = _modern_food_response_state()
    world_id, branch_id = uuid4(), uuid4()
    goals = build_npc_social_response_goals(state, responder_id, request.request_id, request.revision)
    gift_goal = next(goal for goal in goals if goal.conditions[0].capability_id == "world.action.offer_private_gift.v1")
    state = state.model_copy(update={"goals": [gift_goal]})
    gift_step = NpcPlanStep(capability_id="world.action.offer_private_gift.v1", arguments={
        "recipient_id": str(requester_id), "resource_id": "modern.food", "quantity": "15",
    })
    plan = _response_plan(state, responder_id, request, gift_goal.id, gift_step)
    state = apply_event(state, _create_plan_event(plan, world_id=world_id, branch_id=branch_id))
    changed_request = request.model_copy(update={"revision": request.revision + 1})
    stale = state.model_copy(update={"social_requests": [changed_request]})
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(),
        command_actor_id=uuid4(), state_version=8, world_seed="stale-modern-food-response",
        ruleset_version="1.0.0",
    )

    transition = build_npc_plan_execution_transition(stale, plan.plan_id, context)

    assert transition.outcome == "cancelled"
    assert transition.reason_code == "npc_social_response_request_revision_changed"
    assert not any(isinstance(event, PrivateGiftChangedEvent) for event in transition.events)
    invalidation, = [event for event in transition.events if event.type == "core.npc_plan_revised.v1"]
    assert invalidation.plan.status == "cancelled"
    assert "expected revision 1, found 2" in invalidation.plan.last_failure
    after = stale
    for event in transition.events:
        after = apply_event(after, event)
    assert not after.private_gifts
    assert after.resources[source_account_id].balance == Decimal("40")


def test_question_without_owned_resource_reference_empty_stock_and_legacy_pack_do_not_create_gift_choices():
    ordinary, responder_id, _, ordinary_request = _question_state("How do you make a bookshelf?")
    assert all(
        goal.conditions[0].capability_id != "world.action.offer_private_gift.v1"
        for goal in build_npc_social_response_goals(
            ordinary, responder_id, ordinary_request.request_id, ordinary_request.revision,
        )
    )

    information, responder_id, _, information_request = _question_state("Could you tell me about your handbook?")
    assert any(
        goal.conditions[0].capability_id == "world.action.offer_private_gift.v1"
        for goal in build_npc_social_response_goals(
            information, responder_id, information_request.request_id, information_request.revision,
        )
    ), "resource naming narrows candidate generation; semantic review must reject the information question"

    empty, responder_id, _, empty_request = _question_state("Could I borrow your handbook?", stock=Decimal("0"))
    assert all(
        goal.conditions[0].capability_id != "world.action.offer_private_gift.v1"
        for goal in build_npc_social_response_goals(empty, responder_id, empty_request.request_id, empty_request.revision)
    )

    legacy, responder_id, _, legacy_request = _question_state(
        "Could I borrow your handbook?", gifts_enabled=False,
    )
    assert all(
        goal.conditions[0].capability_id != "world.action.offer_private_gift.v1"
        for goal in build_npc_social_response_goals(
            legacy, responder_id, legacy_request.request_id, legacy_request.revision,
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("utterance", "review_verdict"),
    [
        ("Could you give me your handbook?", "approve"),
        ("Could you tell me about your handbook?", "reject"),
    ],
)
async def test_sender_gift_offer_uses_targeted_planning_preflight_and_semantic_review(utterance, review_verdict):
    state, responder_id, requester_id, social_request = _question_state(utterance)
    world_id, branch_id = uuid4(), uuid4()
    schedule = schedule_npc_social_request_response(state, world_id, social_request)
    assert schedule is not None
    state = state.model_copy(update={"scheduled_events": [schedule]})
    request = SimpleNamespace(
        request_id=uuid4(),
        world_id=world_id,
        branch_id=branch_id,
        causal_subject_id=schedule.id,
        actor_id=responder_id,
        expected_state_version=0,
        profile=SimpleNamespace(speed="fast", depth="standard"),
    )

    class Models:
        decision_context = None
        reviewed_payload = None

        async def generate(self, _scope, model_request):
            if model_request.role_task is RoleTask.NPC_PLAN_REVIEW:
                assert "explicitly seeks a concrete material resource" in model_request.messages[0].content
                self.reviewed_payload = json.loads(model_request.messages[1].content)
                return SimpleNamespace(normalized_output={"verdict": review_verdict})
            self.decision_context = json.loads(model_request.messages[1].content)
            social = self.decision_context["known_view"]["targeted_social_response"]
            assert social["incoming_utterance"] == utterance
            assert social["counterpart_id"] == str(requester_id)
            assert any(choice["mode"] == "offer_private_gift" for choice in social["response_goal_choices"])
            assert self.decision_context["known_view"]["own_inventory_labels"]["core.book"] == "handbook"
            goal = next(
                row for row in self.decision_context["active_goals"]
                if row["conditions"][0]["capability_id"] == "world.action.offer_private_gift.v1"
            )
            return SimpleNamespace(normalized_output={
                "kind": "plan",
                "goal_ids": [goal["id"]],
                "steps": [{
                    "capability_id": "world.action.offer_private_gift.v1",
                    "arguments": {
                        "recipient_id": str(requester_id),
                        "resource_id": "core.book",
                        "quantity": "1",
                    },
                }],
                "reason": "I choose to make an unconditional voluntary gift offer.",
            })

    models = Models()
    proposal = await NpcPlanningApplication(models).propose(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()),
        request,
        state,
        responder_id,
        state_version=0,
        semantic_review_deadline=monotonic() + 10,
    )
    assert models.reviewed_payload is not None
    evidence = models.reviewed_payload["steps"][0]["supporting_facts"]
    assert evidence["incoming_material_question"]["verbatim_utterance"] == utterance
    assert evidence["incoming_material_question"]["requester"] == {
        "id": str(requester_id), "name": "Mika",
    }
    assert evidence["offered_resource"]["readable_label"] == "handbook"
    if review_verdict == "reject":
        assert proposal.status == "invalid"
        assert proposal.error_code == "npc_plan_semantic_rejected"
    else:
        assert proposal.status == "ready", (proposal.error_code, proposal.message)
        assert proposal.first_step_preflight is not None
        assert proposal.first_step_preflight.resolution.outcome.code == "private_gift_offered"
        event, = proposal.first_step_preflight.proposed_events
        assert isinstance(event, PrivateGiftChangedEvent)
        assert event.operation == "offer" and event.offer.status == "pending"
        assert event.transfer is None


def test_gift_semantic_review_gets_exact_question_people_and_readable_owned_resource():
    state, responder_id, requester_id, request = _question_state("Could I borrow your handbook?")
    step = NpcPlanStep(
        capability_id="world.action.offer_private_gift.v1",
        arguments={
            "recipient_id": str(requester_id),
            "resource_id": "core.book",
            "quantity": "1",
        },
    )
    context = {
        "actor": {"id": str(responder_id), "name": "Rin"},
        "known_view": {
            "own_inventory": {"core.book": "2"},
            "own_inventory_labels": {"core.book": "handbook"},
            "targeted_social_response": {
                "request_id": str(request.request_id),
                "counterpart_id": str(requester_id),
                "counterpart_name": "Mika",
                "incoming_utterance": "Could I borrow your handbook?",
            },
        },
    }
    reviewed, = _semantic_review_steps([step], context)
    facts = reviewed["supporting_facts"]
    question = facts["incoming_material_question"]
    assert question == {
        "request_id": str(request.request_id),
        "responder_id": str(responder_id),
        "requester": {"id": str(requester_id), "name": "Mika"},
        "verbatim_utterance": "Could I borrow your handbook?",
    }
    assert facts["offered_resource"] == {
        "resource_id": "core.book",
        "readable_label": "handbook",
        "responder_available_quantity": "2",
        "proposed_quantity": "1",
    }



def _technical_response_failure(state, world_id, responder_id, schedule, *, retryable):
    command_id = uuid4()
    ruleset = "1.0.0"
    return NpcPlanReviewResolvedEvent(
        event_id=npc_plan_review_event_id(command_id, ruleset, schedule.id, schedule.revision),
        world_id=world_id, branch_id=uuid4(), command_id=command_id, ruleset_version=ruleset,
        scheduled_event_id=schedule.id, expected_schedule_revision=schedule.revision,
        actor_id=responder_id, at_tick=state.current_tick,
        decision_request_id=npc_plan_review_request_id(command_id, ruleset, schedule),
        based_on_state_version=0, source="policy", outcome="defer",
        reason=NPC_MODEL_UNAVAILABLE_REASON, retryable_failure=retryable,
    )


def test_v1_technical_failure_keeps_same_private_request_and_queues_one_bounded_retry():
    state, responder_id, _requester_id, request = _question_state("Could you answer my question?")
    state = state.model_copy(update={"metadata": state.metadata | {NPC_REVIEW_DISPATCH_POLICY: {"version": 1}}})
    world_id = uuid4()
    schedule = schedule_npc_social_request_response(state, world_id, request)
    assert schedule is not None and schedule.due_tick == state.current_tick
    state = state.model_copy(update={"scheduled_events": [schedule]})

    updated = apply_npc_plan_review_resolved(
        state, _technical_response_failure(state, world_id, responder_id, schedule, retryable=True),
    )
    retried_request, = updated.social_requests
    wake, = [row for row in updated.scheduled_events if row.status == "queued"]

    assert retried_request.request_id == request.request_id
    assert retried_request.revision == request.revision
    assert retried_request.status == "pending"
    assert retried_request.response_owner_id == responder_id
    assert retried_request.due_tick == request.due_tick
    assert retried_request.technical_retry_count == 1
    assert retried_request.retry_policy_version == 1
    assert wake.id == schedule.id
    assert wake.due_tick == state.current_tick + 3_600
    assert wake.payload["social_request_id"] == str(request.request_id)
    assert wake.payload["social_request_revision"] == request.revision
    assert wake.payload["retry_policy_version"] == 1
    assert wake.payload["retry_count"] == 1
    assert len([row for row in updated.scheduled_events if row.status == "queued"]) == 1
    assert updated.resources == state.resources
    assert updated.relations == state.relations
    assert updated.goals == state.goals
    with pytest.raises(InvalidEvent):
        apply_npc_plan_review_resolved(
            updated, _technical_response_failure(state, world_id, responder_id, schedule, retryable=True),
        )


def test_unmarked_legacy_social_failure_keeps_its_historical_terminal_result():
    state, responder_id, _requester_id, request = _question_state("Could you answer my question?")
    world_id = uuid4()
    schedule = schedule_npc_social_request_response(state, world_id, request)
    assert schedule is not None
    state = state.model_copy(update={"scheduled_events": [schedule]})

    updated = apply_npc_plan_review_resolved(
        state, _technical_response_failure(state, world_id, responder_id, schedule, retryable=False),
    )

    result, = updated.social_requests
    assert result.request_id == request.request_id
    assert result.status == "unable_to_reply"
    assert result.unavailable_reason == "no_response_decision"
    assert result.response_owner_id is None
    assert result.technical_retry_count == 0


def test_retry_budget_exhaustion_waits_for_deadline_then_records_expiry_without_a_model_request():
    state, responder_id, _requester_id, request = _question_state("Could you answer my question?")
    state = state.model_copy(update={"metadata": state.metadata | {
        NPC_REVIEW_DISPATCH_POLICY: {"version": 1},
        NPC_SOCIAL_RESPONSE_RETRY_POLICY: {"version": 1, "max_retries": 0},
    }})
    world_id, branch_id = uuid4(), uuid4()
    schedule = schedule_npc_social_request_response(state, world_id, request)
    assert schedule is not None
    state = state.model_copy(update={"scheduled_events": [schedule]})
    waiting = apply_npc_plan_review_resolved(
        state, _technical_response_failure(state, world_id, responder_id, schedule, retryable=True),
    )
    retry_request, = waiting.social_requests
    deadline_wake, = [row for row in waiting.scheduled_events if row.status == "queued"]
    assert retry_request.status == "pending"
    assert deadline_wake.due_tick == request.due_tick
    assert deadline_wake.payload["retry_exhausted"] is True

    expired_state = waiting.model_copy(update={
        "current_tick": request.due_tick,
        "scheduled_events": [deadline_wake.model_copy(update={"due_tick": request.due_tick})],
    })
    context = SimulationContext(
        world_id=world_id, branch_id=branch_id, command_id=uuid4(), state_version=2,
        world_seed="retry-deadline-only",
    )
    result = SimulationEngine().plan_window(
        expired_state,
        WorldAdvancePlan(started_tick=request.due_tick, target_tick=request.due_tick),
        context,
    )
    assert result.decision_requests == ()
    expiry, = [event for event in result.events if isinstance(event, NpcPlanReviewResolvedEvent)]
    assert expiry.reason == "npc_social_response_retry_exhausted"
    closed = apply_event(expired_state, expiry)
    result_request, = closed.social_requests
    assert result_request.status == "unable_to_reply"
    assert result_request.unavailable_reason == "response_expired"
    assert result_request.response_owner_id is None

@pytest.mark.asyncio
@pytest.mark.parametrize("send_remote", [True, False])
async def test_private_question_off_scene_advertises_channel_without_rewriting_proposal(send_remote):
    state, actor, other, message = _question_state("I have 4 of 9 samples. Can we talk?")
    place = uuid4()
    entities = dict(state.entities)
    entities[place] = entities[entities[actor].location_id].model_copy(
        update={"id": place, "name": "Private destination"}
    )
    entities[other] = entities[other].model_copy(update={"location_id": place})
    state = state.model_copy(update={
        "entities": entities,
        "metadata": {
            **state.metadata, "npc_remote_social_response_v1": True,
            "remote_contact_channel": "telephone", "remote_contact_pairs": [[str(actor), str(other)]],
        },
    })
    world = uuid4()
    schedule = schedule_npc_social_request_response(state, world, message)
    assert schedule is not None
    state = state.model_copy(update={"scheduled_events": [schedule]})
    request = SimpleNamespace(
        request_id=uuid4(), world_id=world, branch_id=uuid4(), causal_subject_id=schedule.id,
        actor_id=actor, expected_state_version=0, profile=SimpleNamespace(speed="fast", depth="standard"),
    )

    class Models:
        async def generate(self, _scope, model_request):
            if model_request.role_task is RoleTask.NPC_PLAN_REVIEW:
                assert "inconsistent arithmetic" in model_request.messages[0].content
                assert "I have 4 of 9" in model_request.messages[1].content
                return SimpleNamespace(normalized_output={"verdict": "approve"})
            assert "差额" in model_request.messages[0].content
            assert '"channel":"remote"' in model_request.messages[0].content
            payload = model_request.messages[1].content
            assert "Private destination" not in payload and str(place) not in payload
            target = json.loads(payload)["known_view"]["targeted_social_response"]
            assert target["required_speak_channel"] == "remote"
            choice = next(c for c in target["response_goal_choices"] if c["mode"] == "reply_to_memory_id")
            return SimpleNamespace(normalized_output={
                "kind": "plan", "goal_ids": [choice["goal_id"]], "reason": "Reply privately.",
                "steps": [{"capability_id": "world.action.speak.v1", "arguments": {
                    "target_ids": [str(other)], "reply_to_memory_id": str(message.question_memory_id),
                    "utterance": "You said you had 4 already. I would rather not discuss this.",
                    **({"channel": "remote"} if send_remote else {}),
                }}],
            })

    result = await NpcPlanningApplication(Models()).propose(
        AccessScope(tenant_id=uuid4(), user_id=uuid4()), request, state, actor,
        state_version=0, semantic_review_deadline=monotonic() + 10,
    )
    if send_remote:
        assert result.status == "ready", (result.error_code, result.message)
    else:
        assert result.status == "invalid"
        assert result.error_code == "invalid_npc_plan_steps"
