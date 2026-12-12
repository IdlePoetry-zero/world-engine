"""Private-response failures must survive restart, preemption and recovery."""

from uuid import uuid4, uuid5

import pytest
from test_npc_social_response import _add_question, _question_state
from world_engine.application.model_decisions import (
    _npc_model_output_deferred_decision,
    _npc_model_unavailable_decision,
)
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import TimeAdvancedEvent, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_CURRENT_RESPONSE_SCHEDULE_POLICY,
    NPC_REVIEW_DISPATCH_POLICY,
    NPC_SOCIAL_RESPONSE_RETRY_POLICY,
    reconcile_npc_social_request_reviews,
    schedule_npc_social_request_response,
)
from world_engine.domain.npc_plan_review_events import NpcPlanReviewResolvedEvent
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.npc_social_response import build_npc_social_response_goals
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse, SimulationContext
from world_engine.simulation.npc_plan_validation import validate_npc_plan_simulation_batch


def _opening(retries):
    state, actor, _, message = _question_state("Can we meet to discuss this?")
    world = uuid4()
    policy = {
        NPC_REVIEW_DISPATCH_POLICY: True,
        NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True,
    }
    if retries is not None:
        policy[NPC_SOCIAL_RESPONSE_RETRY_POLICY] = {
            "version": 1,
            "max_retries": retries,
        }
    state = state.model_copy(update={"metadata": state.metadata | policy})
    wake = schedule_npc_social_request_response(state, world, message)
    assert wake is not None
    state = state.model_copy(update={"scheduled_events": [wake]})
    return state, world, actor, message


def _resolve(state, world, kind):
    (wake,) = [row for row in state.scheduled_events if row.status == "queued"]
    assert wake.due_tick >= state.current_tick
    state = WorldState.model_validate_json(
        state.model_copy(update={"current_tick": wake.due_tick}).model_dump_json()
    )
    ctx = SimulationContext(
        world_id=world,
        branch_id=uuid4(),
        command_id=uuid4(),
        world_seed="private-retry",
        state_version=wake.revision,
        externally_controlled_actor_ids=(state.social_requests[0].recipient_id,)
        if kind == "controlled"
        else (),
    )
    engine = SimulationEngine()
    plan = WorldAdvancePlan(
        started_tick=state.current_tick, target_tick=state.current_tick
    )
    frame = engine.plan_window(state, plan, ctx)
    if kind in {"expiry", "controlled", "player", "unavailable_person"}:
        assert not frame.decision_requests
    else:
        (decision,) = frame.decision_requests
        if kind == "unavailable":
            response = _npc_model_unavailable_decision(decision, state)
        elif kind == "malformed":
            response = _npc_model_output_deferred_decision(
                decision,
                state,
                call_id="invalid-format",
                rejection="invalid_npc_plan_output",
            )
        else:
            assert kind in {"invalid", "voluntary"}
            response = DecisionResponse(
                request_id=decision.request_id,
                state_version=decision.state_version,
                at_tick=decision.at_tick,
                source="model",
                option_id="plan",
                npc_plan_state_hash=state_hash(state),
                npc_model_call_id="controlled-output",
                npc_planning_status="invalid" if kind == "invalid" else "defer",
                npc_retryable_failure=kind == "invalid",
                npc_planning_rejection="invalid_npc_plan_steps"
                if kind == "invalid"
                else None,
                npc_planning_defer_reason="I do not want to discuss this."
                if kind == "voluntary"
                else None,
            )
        frame = engine.plan_window(
            state, plan, ctx.model_copy(update={"decision_responses": (response,)})
        )
    (event,) = frame.events
    assert isinstance(event, NpcPlanReviewResolvedEvent)
    # Cross the same exact recomputation boundary as a real repository commit,
    # with and without an independently available decision response.
    validate_npc_plan_simulation_batch(state, frame.events, plan, ctx)
    if frame.events[0].retryable_failure:
        supplied = ctx.model_copy(update={"decision_responses": (response,)})
        validate_npc_plan_simulation_batch(state, frame.events, plan, supplied)
        forged = response.model_copy(update={"npc_retryable_failure": False})
        with pytest.raises(InvalidEvent):
            validate_npc_plan_simulation_batch(
                state, frame.events, plan, ctx.model_copy(update={"decision_responses": (forged,)})
            )
    result = apply_event(state, event)
    assert state_hash(apply_event(state, event)) == state_hash(result)
    with pytest.raises(InvalidEvent):
        apply_event(result, event)
    assert result.knowledge == state.knowledge
    assert result.resources == state.resources and result.relations == state.relations
    assert result.npc_plans == state.npc_plans and result.goals == state.goals
    return result, event


@pytest.mark.parametrize("retries", [None, 0, 4])
def test_sequential_faults_back_off_through_the_exact_cap_then_expire_locally(retries):
    state, world, actor, original = _opening(retries)
    retries = 2 if retries is None else retries
    for slot in range(retries + 1):
        state, event = _resolve(
            state, world, ("unavailable", "malformed", "invalid")[slot % 3]
        )
        assert event.retryable_failure
        (message,) = state.social_requests
        assert message.request_id == original.request_id
        assert message.technical_retry_count == slot + 1
        assert (
            message.revision == original.revision
            and message.due_tick == original.due_tick
        )
        assert message.response_owner_id == actor and message.status == "pending"
        (wake,) = [row for row in state.scheduled_events if row.status == "queued"]
        assert wake.payload["retry_count"] == slot + 1
        if slot < retries:
            assert wake.due_tick == state.current_tick + 3600 * 2**slot
        else:
            assert wake.due_tick == message.due_tick and wake.payload["retry_exhausted"]
        assert (
            reconcile_npc_social_request_reviews(state, world) == state.scheduled_events
        )
    expired, event = _resolve(state, world, "expiry")
    assert event.reason == "npc_social_response_retry_exhausted"
    assert expired.social_requests[0].unavailable_reason == "response_expired"
    assert not [row for row in expired.scheduled_events if row.status == "queued"]


@pytest.mark.parametrize("retries", [0, 2])
def test_a_different_incoming_question_cannot_reset_the_prior_backoff_or_spent_allowance(
    retries,
):
    state, world, actor, original = _opening(retries)
    waiting, _ = _resolve(state, world, "invalid")
    (old_wake,) = waiting.scheduled_events
    resumed, _, second = _add_question(waiting, actor)
    wake = schedule_npc_social_request_response(resumed, world, second)
    assert wake is not None and wake.payload["social_request_id"] == str(
        second.request_id
    )
    chosen, event = _resolve(
        resumed.model_copy(update={"scheduled_events": [wake]}), world, "voluntary"
    )
    assert not event.retryable_failure
    assert chosen.social_requests[1].unavailable_reason == "no_response_decision"
    (original_wake,) = [
        row for row in chosen.scheduled_events if row.status == "queued"
    ]
    assert original_wake.payload["social_request_id"] == str(original.request_id)
    assert original_wake.due_tick == old_wake.due_tick
    assert original_wake.payload == old_wake.payload
    if retries:
        chosen, event = _resolve(chosen, world, "voluntary")
        assert not event.retryable_failure
        assert chosen.social_requests[0].unavailable_reason == "no_response_decision"
    else:
        chosen, _ = _resolve(chosen, world, "expiry")
        assert chosen.social_requests[0].unavailable_reason == "response_expired"


@pytest.mark.parametrize("control", ["controlled", "player"])
def test_handoff_to_an_account_during_backoff_does_not_let_the_model_answer_for_it(
    control,
):
    state, world, actor, original = _opening(None)
    waiting, _ = _resolve(state, world, "malformed")
    if control == "player":
        waiting = waiting.model_copy(update={"player_id": actor})
    manual, event = _resolve(waiting, world, control)
    assert (
        event.reason == "npc_review_actor_user_controlled"
        and not event.retryable_failure
    )
    (pending,) = manual.social_requests
    assert pending.status == "pending" and pending.response_owner_id == actor
    assert (
        pending.request_id == original.request_id and pending.technical_retry_count == 1
    )
    assert not [row for row in manual.scheduled_events if row.status == "queued"]


def test_inactive_responder_does_not_qualify_for_manual_control_or_another_retry():
    state, world, actor, _ = _opening(None)
    waiting, _ = _resolve(state, world, "unavailable")
    gone = waiting.entities[actor].model_copy(update={"status": "dead"})
    changed = waiting.model_copy(update={"entities": waiting.entities | {actor: gone}})
    closed, event = _resolve(changed, world, "unavailable_person")
    assert event.reason == "npc_review_actor_unavailable"
    assert closed.social_requests[0].unavailable_reason == "recipient_unavailable"


def test_pre_dispatch_player_handoff_retains_its_legacy_resolution_for_replay():
    state, world, actor, _ = _opening(None)
    legacy = state.model_copy(update={"metadata": {}, "player_id": actor})
    closed, event = _resolve(legacy, world, "player")
    assert event.reason == "npc_review_actor_unavailable"
    assert closed.social_requests[0].unavailable_reason == "recipient_unavailable"


@pytest.mark.parametrize("defer", [False, True])
def test_recovery_can_answer_once_or_explicitly_postpone_the_same_question(defer):
    initial, world, actor, question = _opening(None)
    waiting, _ = _resolve(initial, world, "invalid")
    (wake,) = waiting.scheduled_events
    restored = WorldState.model_validate_json(waiting.model_dump_json())
    due = apply_event(restored, TimeAdvancedEvent(to_tick=wake.due_tick))
    sim = SimulationEngine()
    ctx = SimulationContext(
        world_id=world,
        branch_id=uuid4(),
        command_id=uuid4(),
        state_version=2,
        world_seed="retry-recovery",
    )
    plan = WorldAdvancePlan(started_tick=due.current_tick, target_tick=due.current_tick)
    (decision,) = sim.plan_window(due, plan, ctx).decision_requests
    goals = build_npc_social_response_goals(
        due, actor, question.request_id, question.revision
    )
    argument = "dialogue_question_memory_id" if defer else "reply_to_memory_id"
    choice = next(g for g in goals if g.conditions[0].argument_key == argument)
    next_tick = due.current_tick + 3600
    step = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [str(question.requester_id)],
            argument: str(question.question_memory_id),
            "utterance": "I need more time." if defer else "I can discuss it now.",
            **(
                {
                    "dialogue_action": "defer_question",
                    "dialogue_defer_until_tick": next_tick,
                }
                if defer
                else {}
            ),
        },
    )
    proposal = NpcPlan(
        plan_id=uuid5(
            decision.request_id, f"npc.plan.v1:{actor}:{decision.state_version}"
        ),
        actor_id=actor,
        goal_ids=[choice.id],
        reason="Respond to the pending question.",
        steps=[step],
        current_step=0,
        revision=1,
        status="ready",
        created_tick=decision.at_tick,
        updated_tick=decision.at_tick,
        next_review_tick=decision.at_tick,
    )
    response = DecisionResponse(
        request_id=decision.request_id,
        state_version=decision.state_version,
        at_tick=decision.at_tick,
        source="model",
        option_id="plan",
        npc_planning_status="ready",
        npc_plan=proposal,
        npc_plan_state_hash=state_hash(due),
        npc_model_call_id="fixed-reply",
    )
    review = sim.plan_window(
        due, plan, ctx.model_copy(update={"decision_responses": (response,)})
    )
    for event in review.events:
        due = apply_event(due, event)
    assert due.social_requests[0].status == "pending"
    delivery = sim.plan_window(
        due, plan, ctx.model_copy(update={"state_version": 3, "command_id": uuid4()})
    )
    assert not delivery.decision_requests
    for event in delivery.events:
        due = apply_event(due, event)
    (receipt,) = [
        e for e in delivery.events if e.type == "core.social_request_changed.v1"
    ]
    with pytest.raises(InvalidEvent):
        apply_event(due, receipt)
    (result,) = due.social_requests
    assert (
        result.request_id == question.request_id
        and result.revision == question.revision + 1
    )
    assert (
        result.question_memory_id == question.question_memory_id
        and result.due_tick == question.due_tick
    )
    queued = [row for row in due.scheduled_events if row.status == "queued"]
    if defer:
        (followup,) = queued
        assert result.status == "deferred" and result.response_owner_id == actor
        assert (
            result.technical_retry_count == 0
            and result.deferred_until_tick == next_tick
        )
        assert (
            followup.due_tick == next_tick
            and followup.payload["social_request_revision"] == result.revision
        )
        assert "retry_count" not in followup.payload
    else:
        assert result.status == "answered" and result.response_owner_id is None
        assert not queued


def test_retry_reaches_application_as_the_same_private_question_only():
    from types import SimpleNamespace

    from world_engine.application.npc_planning import _social_response_for_review

    state, world, actor, message = _opening(3)
    waiting, _ = _resolve(state, world, "invalid")
    wake, = waiting.scheduled_events
    due = apply_event(waiting, TimeAdvancedEvent(to_tick=wake.due_tick))
    request = SimpleNamespace(world_id=world, causal_subject_id=wake.id)
    bound = _social_response_for_review(due, request, actor)
    assert bound and bound[1].request_id == message.request_id
    assert bound[2] == message.question_memory_id
    for patch in ({"retry_count": 2}, {"extra": 1}, {"social_request_revision": 99}):
        forged = wake.model_copy(update={"payload": wake.payload | patch})
        bad = due.model_copy(update={"scheduled_events": [forged]})
        assert _social_response_for_review(bad, request, actor) is None
