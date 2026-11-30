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
    VisibilityScope,
)
from world_engine.domain.models import AccessScope, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_goal_candidates import merge_generated_goal_candidates
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.npc_plan_review import (
    NPC_CURRENT_RESPONSE_SCHEDULE_POLICY,
    reconcile_npc_social_request_reviews,
    schedule_npc_social_request_response,
    validate_npc_plan_review_schedule,
)
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.npc_social_response import (
    build_npc_social_response_goals,
    npc_social_response_plan_matches,
)
from world_engine.domain.social_requests import SocialRequestRecord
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
