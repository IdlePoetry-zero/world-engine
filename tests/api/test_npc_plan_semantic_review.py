import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from world_engine.adapters.models.contracts import (
    ChatMessage,
    DataPolicy,
    DepthProfile,
    GenerationProfile,
    ModelRequest,
    RoleTask,
    SpeedProfile,
    TimeoutPolicy,
    TraceContext,
)
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode
from world_engine.application.errors import ApplicationFailure
from world_engine.application.npc_planning import _semantic_review_steps
from world_engine.application.npc_plan_semantic_review import review_npc_plan
from world_engine.domain.errors import NotFound
from world_engine.domain.models import AccessScope
from world_engine.domain.npc_plans import NpcPlanStep


def _scope() -> AccessScope:
    return AccessScope(tenant_id=uuid4(), user_id=uuid4())


def _proposal_request(*, max_output_tokens: int | None = 2048) -> ModelRequest:
    return ModelRequest(
        role_task=RoleTask.NPC_DECISION,
        messages=(ChatMessage("system", "original proposer instructions"), ChatMessage("user", "private proposer context")),
        schema_ref="npc_plan_v1",
        profile=GenerationProfile(
            speed=SpeedProfile.FAST,
            depth=DepthProfile.EXHAUSTIVE,
            max_output_tokens=max_output_tokens,
        ),
        timeout_policy=TimeoutPolicy(read_seconds=90, deadline_seconds=120),
        trace_context=TraceContext(
            request_id="proposal-request-id",
            parent_trace="proposal-parent-id",
            world_id="world-id",
            branch_id="branch-id",
            job_id="job-id",
            correlation_id="correlation-id",
        ),
        data_policy=DataPolicy.LOCAL_ONLY,
    )


def _plan_data():
    goals = [{"id": "goal-market", "label": "Open a market stall"}]
    steps = [
        {"capability": "travel", "target": "market square", "purpose": "reach the market"},
        {"capability": "trade", "target": "market square", "purpose": "open a stall"},
    ]
    rationale = "Travel to the square first, then set up the stall."
    return goals, steps, rationale


class StubModels:
    def __init__(self, outputs=None, *, error: Exception | None = None):
        self.outputs = list(outputs or [])
        self.error = error
        self.requests: list[ModelRequest] = []

    async def generate(self, scope, request):
        assert isinstance(scope, AccessScope)
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return SimpleNamespace(normalized_output=output)


@pytest.mark.asyncio
async def test_single_round_uses_only_safe_payload_and_bounded_request_context():
    models = StubModels([{"verdict": "approve"}])
    goals, steps, rationale = _plan_data()
    prior_progress = [{
        "goal_id": "goal-market",
        "current_conditions": [{"condition": {"kind": "npc_action_completed"}, "satisfied_now": False}],
        "verified_substantive_conditions_satisfied": 0,
        "prior_plan_attempts": [{
            "steps_already_taken": [{"capability_id": "world.action.move.v1"}],
            "next_step_not_yet_taken": {"capability_id": "world.action.speak.v1"},
        }],
    }]

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        prior_progress=prior_progress,
        rounds=1,
        timeout_seconds=2,
    )

    assert result == "approved"
    assert len(models.requests) == 1
    request = models.requests[0]
    assert request.role_task is RoleTask.NPC_PLAN_REVIEW
    assert request.schema_ref == "npc_plan_semantic_review_goal_step_alignment_v1"
    assert request.output_schema == {
        "type": "object",
        "properties": {"verdict": {"type": "string", "enum": ["approve", "reject", "uncertain"]}},
        "required": ["verdict"],
        "additionalProperties": False,
    }
    assert request.profile == GenerationProfile(
        speed=SpeedProfile.FAST,
        depth=DepthProfile.EXHAUSTIVE,
        max_output_tokens=1024,
    )
    assert request.timeout_policy == _proposal_request().timeout_policy
    assert request.data_policy is DataPolicy.LOCAL_ONLY
    assert request.temperature == 0
    assert request.trace_context.request_id != "proposal-request-id"
    assert request.trace_context.parent_trace == "proposal-parent-id"
    assert request.trace_context.world_id == "world-id"
    assert request.trace_context.branch_id == "branch-id"
    assert request.trace_context.job_id == "job-id"
    assert request.trace_context.correlation_id == "correlation-id"

    assert len(request.messages) == 2
    payload = json.loads(request.messages[1].content)
    assert payload == {
        "selected_goals": goals, "steps": steps, "rationale": rationale,
        "prior_progress": prior_progress,
    }
    assert "steps_already_taken" in request.messages[0].content
    assert "does not prove a substantive goal condition" in request.messages[0].content
    full_prompt = "\n".join(message.content for message in request.messages)
    assert "private proposer context" not in full_prompt
    assert "original proposer instructions" not in full_prompt


@pytest.mark.asyncio
async def test_exhaustive_rounds_are_distinct_and_any_uncertain_verdict_rejects():
    models = StubModels([{"verdict": "approve"}, {"verdict": "uncertain"}])
    goals, steps, rationale = _plan_data()

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=2,
        timeout_seconds=2,
    )

    assert result == "rejected"
    assert len(models.requests) == 2
    first, second = models.requests
    assert first.trace_context.request_id != second.trace_context.request_id
    assert first.schema_ref != second.schema_ref
    assert first.trace_context.parent_trace == second.trace_context.parent_trace == "proposal-parent-id"
    assert first.messages[0].content != second.messages[0].content
    assert first.messages[1].content == second.messages[1].content
    assert "approve" not in second.messages[1].content
    assert "uncertain" not in second.messages[1].content
    assert "preparatory" in first.messages[0].content.lower()
    assert "preparatory" in second.messages[0].content.lower()
    for prompt in (first.messages[0].content, second.messages[0].content):
        assert "Do not assume a planned step has already happened" in prompt
        assert "Ignore" in prompt or "ignore" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        None,
        "{\"verdict\":\"approve\"}",
        {},
        {"verdict": "unknown"},
        {"verdict": ["approve"]},
        {"verdict": "approve", "extra": True},
    ],
)
async def test_malformed_or_unknown_outputs_are_unavailable(output):
    models = StubModels([output])
    goals, steps, rationale = _plan_data()

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=1,
        timeout_seconds=2,
    )

    assert result == "unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ProviderError(ProviderErrorCode.UNAVAILABLE, "provider offline"),
        ApplicationFailure("MODEL_ROUTE_REQUIRED", "No route"),
        NotFound("configured provider missing"),
        TimeoutError("adapter deadline"),
    ],
)
async def test_provider_and_application_failures_are_unavailable(error):
    models = StubModels(error=error)
    goals, steps, rationale = _plan_data()

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=1,
        timeout_seconds=2,
    )

    assert result == "unavailable"


@pytest.mark.asyncio
async def test_unexpected_programming_failure_propagates():
    models = StubModels(error=RuntimeError("unexpected adapter bug"))
    goals, steps, rationale = _plan_data()

    with pytest.raises(RuntimeError, match="unexpected adapter bug"):
        await review_npc_plan(
            models,
            _scope(),
            proposal_request=_proposal_request(),
            selected_goals=goals,
            steps=steps,
            rationale=rationale,
            rounds=1,
            timeout_seconds=2,
        )


@pytest.mark.asyncio
async def test_unexpected_failure_cancels_sibling_and_keeps_original_exception_type():
    started = 0
    both_started = asyncio.Event()
    sibling_cancelled = asyncio.Event()

    class BrokenAndBlockingModels:
        async def generate(self, _scope, request):
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await both_started.wait()
            if "goal_step_alignment" in request.schema_ref:
                raise RuntimeError("unexpected reviewer bug")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                sibling_cancelled.set()
                raise

    goals, steps, rationale = _plan_data()
    with pytest.raises(RuntimeError, match="unexpected reviewer bug"):
        await review_npc_plan(
            BrokenAndBlockingModels(),
            _scope(),
            proposal_request=_proposal_request(),
            selected_goals=goals,
            steps=steps,
            rationale=rationale,
            rounds=2,
            timeout_seconds=2,
        )

    assert sibling_cancelled.is_set()


@pytest.mark.asyncio
async def test_reviewer_does_not_recursively_review_review_requests():
    models = StubModels([{"verdict": "approve"}])
    goals, steps, rationale = _plan_data()
    nested_request = replace(_proposal_request(), role_task=RoleTask.NPC_PLAN_REVIEW)

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=nested_request,
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=1,
        timeout_seconds=2,
    )

    assert result == "unavailable"
    assert models.requests == []


@pytest.mark.asyncio
async def test_two_rounds_share_one_wall_deadline_and_cancel_both_calls():
    started = 0
    cancelled = 0
    both_started = asyncio.Event()

    class SlowModels:
        async def generate(self, _scope, _request):
            nonlocal started, cancelled
            started += 1
            if started == 2:
                both_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled += 1
                raise

    goals, steps, rationale = _plan_data()
    result = await review_npc_plan(
        SlowModels(),
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=2,
        timeout_seconds=0.03,
    )

    assert result == "unavailable"
    assert both_started.is_set()
    assert cancelled == 2


@pytest.mark.asyncio
async def test_external_cancellation_propagates_to_review_call():
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class BlockingModels:
        async def generate(self, _scope, _request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    goals, steps, rationale = _plan_data()
    task = asyncio.create_task(
        review_npc_plan(
            BlockingModels(),
            _scope(),
            proposal_request=_proposal_request(),
            selected_goals=goals,
            steps=steps,
            rationale=rationale,
            rounds=1,
            timeout_seconds=5,
        )
    )
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("goals", "steps", "rationale", "rounds", "timeout_seconds"),
    [
        ([], [{"capability": "trade"}], "ok", 1, 1),
        ([{"id": "g"}], [], "ok", 1, 1),
        ([{"id": "g"}], [{"capability": "trade"}], " ", 1, 1),
        ([{"id": "g"}], [{"capability": "trade"}], "ok", 0, 1),
        ([{"id": "g"}], [{"capability": "trade"}], "ok", 2, float("inf")),
        ([{"id": "g"}], [{"capability": "trade"}], "ok", 1, 0),
    ],
)
async def test_invalid_review_input_fails_closed_without_model_calls(goals, steps, rationale, rounds, timeout_seconds):
    models = StubModels([{"verdict": "approve"}])

    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=goals,
        steps=steps,
        rationale=rationale,
        rounds=rounds,
        timeout_seconds=timeout_seconds,
    )

    assert result == "unavailable"
    assert models.requests == []


@pytest.mark.asyncio
async def test_large_original_output_budget_is_still_capped_and_none_uses_reviewer_default():
    goals, steps, rationale = _plan_data()
    for proposal_limit, expected in ((4096, 1024), (None, 1024), (128, 128)):
        models = StubModels([{"verdict": "approve"}])
        result = await review_npc_plan(
            models,
            _scope(),
            proposal_request=_proposal_request(max_output_tokens=proposal_limit),
            selected_goals=goals,
            steps=steps,
            rationale=rationale,
            rounds=1,
            timeout_seconds=2,
        )
        assert result == "approved"
        assert models.requests[0].profile.max_output_tokens == expected


@pytest.mark.asyncio
async def test_dialogue_semantic_review_receives_verbatim_text_and_exact_typed_request_terms():
    actor_id, target_id, place_id = (str(uuid4()) for _ in range(3))
    utterance = "Could you tell me whether this old object is safe to dismantle?"
    task_terms = {"kind": "visit_location", "place_id": place_id}
    step = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [target_id],
            "utterance": utterance,
            "dialogue_kind": "request",
            "dialogue_action": "request",
            "dialogue_task": task_terms,
            "dialogue_due_tick": 4_000,
        },
    )
    context = {
        "actor": {"id": actor_id, "name": "Speaker"},
        "known_view": {
            "entities": {target_id: {"name": "Flandre"}},
            "dialogue_clock": {"now": 3_000, "one_day_later": 3_864},
        },
    }
    projected = _semantic_review_steps([step], context)
    semantic = projected[0]["conversation_semantics"]
    assert semantic == {
        "actor": {"id": actor_id, "name": "Speaker"},
        "speech_act": "request",
        "dialogue_action": "request",
        "verbatim_utterance": utterance,
        "recipients": [{"id": target_id, "name": "Flandre"}],
        "executor_id": target_id,
        "task_terms": task_terms,
        "deadline_tick": 4_000,
        "committed_task_terms": task_terms,
        "committed_deadline_tick": 4_000,
        "defer_until_tick": None,
        "reply_to_memory_id": None,
        "dialogue_request_id": None,
        "incoming_request": None,
        "incoming_question": None,
        "incoming_message": None,
        "world_clock": {"now": 3_000, "one_day_later": 3_864},
    }

    models = StubModels([{"verdict": "reject"}, {"verdict": "reject"}])
    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=[{"id": "goal", "title": "Ask about the old object"}],
        steps=projected,
        rationale="Ask whether the old object is safe to dismantle.",
        rounds=2,
        timeout_seconds=2,
    )
    assert result == "rejected"
    assert len(models.requests) == 2
    payload = json.loads(models.requests[0].messages[1].content)
    assert payload["steps"][0]["arguments"]["utterance"] == utterance
    assert payload["steps"][0]["conversation_semantics"] == semantic
    assert "speech act labeled question" in models.requests[0].messages[0].content
    assert "same person, action, place or skill, and time" in models.requests[0].messages[0].content
    assert "recipient, executor, task, place or skill, and world-tick deadline" in models.requests[1].messages[0].content


@pytest.mark.asyncio
async def test_advice_question_stays_plain_speech_without_a_fabricated_task():
    actor_id, target_id = (str(uuid4()) for _ in range(2))
    utterance = "Do you know what might help with this ache?"
    projected = _semantic_review_steps([NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [target_id],
            "utterance": utterance,
            "dialogue_kind": "question",
        },
    )], {
        "actor": {"id": actor_id, "name": "Questioner"},
        "known_view": {"entities": {target_id: {"name": "Healer"}}},
    })
    semantic = projected[0]["conversation_semantics"]
    assert semantic["speech_act"] == "question"
    assert semantic["verbatim_utterance"] == utterance
    assert semantic["recipients"] == [{"id": target_id, "name": "Healer"}]
    assert semantic["task_terms"] is None
    assert semantic["deadline_tick"] is None
    assert semantic["executor_id"] is None

    models = StubModels([{"verdict": "approve"}])
    result = await review_npc_plan(
        models,
        _scope(),
        proposal_request=_proposal_request(),
        selected_goals=[{"id": "goal", "title": "Ask for advice"}],
        steps=projected,
        rationale="Ask a nearby person for advice.",
        rounds=1,
        timeout_seconds=2,
    )
    assert result == "approved"
    payload = json.loads(models.requests[0].messages[1].content)
    assert payload["steps"][0]["conversation_semantics"]["task_terms"] is None


@pytest.mark.asyncio
async def test_supply_question_review_keeps_stock_goal_unfulfilled_and_rejects_inferred_debt():
    actor_id, target_id, goal_id = (str(uuid4()) for _ in range(3))
    goal = {
        "id": goal_id,
        "owner_id": actor_id,
        "title": "Consider securing drinking water before the next allotment",
        "description": (
            "Your current usable drinking water stock is 2; your need profile projects 20 units before "
            "the next scheduled personal allotment. You may ask Mika whether they can voluntarily share. "
            "A question creates no task or debt and does not complete this goal."
        ),
        "conditions": [{
            "kind": "resource_balance_minimum", "subject_id": actor_id,
            "resource_id": "item.water", "quantity": "20",
        }],
    }
    step = NpcPlanStep(capability_id="world.action.speak.v1", arguments={
        "target_ids": [target_id],
        "utterance": "Would you be willing to share drinking water if you have any?",
        "dialogue_action": "question",
    })
    projected = _semantic_review_steps([step], {
        "actor": {"id": actor_id, "name": "Rin"},
        "active_goals": [goal],
        "known_view": {
            "entities": {target_id: {"name": "Mika"}},
            "own_inventory": {"item.water": "2"},
            "own_inventory_labels": {"item.water": "drinking water"},
        },
    }, selected_goal_ids={UUID(goal_id)})
    models = StubModels([{"verdict": "approve"}])
    result = await review_npc_plan(
        models, _scope(), proposal_request=_proposal_request(), selected_goals=[goal],
        steps=projected, rationale="Ask once whether voluntary water help is possible.",
        rounds=1, timeout_seconds=2,
    )

    assert result == "approved"
    review_prompt = models.requests[0].messages[0].content
    payload = json.loads(models.requests[0].messages[1].content)
    assert "question creates no task, loan, debt, repayment term, or obligation" in review_prompt
    assert "asking alone" in review_prompt
    assert payload["steps"][0]["conversation_semantics"]["verbatim_utterance"] == step.arguments["utterance"]
    assert payload["steps"][0]["conversation_semantics"]["recipients"] == [
        {"id": target_id, "name": "Mika"},
    ]
    goal_facts, = payload["steps"][0]["supporting_facts"]["selected_need_supply_goals"]
    assert goal_facts["resource"]["required_balance"] == "20"
    assert goal_facts["resource"]["current_usable_inventory"] == "2"


def test_collaboration_semantics_keeps_performer_and_response_window_separate_from_work_deadline():
    speaker, listener, request, anchor = (str(uuid4()) for _ in range(4))
    terms = {'kind': 'collaborative_activity', 'performer': 'speaker', 'terms_quote': 'I will check the signs.'}
    context = {'actor': {'id': speaker, 'name': 'Guide'}, 'known_view': {'entities': {listener: {'name': 'Visitor'}}}}
    pledge = NpcPlanStep(capability_id='world.action.speak.v1', arguments={
        'target_ids': [listener], 'utterance': terms['terms_quote'], 'dialogue_action': 'commitment', 'dialogue_task': terms,
    })
    evidence = _semantic_review_steps([pledge], context)[0]['conversation_semantics']
    assert evidence['executor_id'] == speaker and evidence['committed_task_terms'] == terms
    assert evidence['committed_deadline_tick'] is None
    context['known_view']['own_dialogue_requests'] = [{
        'request_id': request, 'task': dict(terms, performer='recipient'), 'due_tick': 9000,
        'reply_anchor_memory_id': anchor, 'incoming_message': 'Would you check the signs?',
    }]
    answer = NpcPlanStep(capability_id='world.action.speak.v1', arguments={
        'target_ids': [listener], 'utterance': 'Yes.', 'dialogue_action': 'accept', 'dialogue_request_id': request,
    })
    accepted = _semantic_review_steps([answer], context)[0]['conversation_semantics']
    assert accepted['incoming_request']['response_window_ends_tick'] == 9000
    assert accepted['committed_deadline_tick'] is None


def test_incoming_request_semantic_projection_preserves_the_exact_message_and_terms():
    actor_id, requester_id, request_id, memory_id, skill_id = (str(uuid4()) for _ in range(5))
    original = "Would you practice local knowledge before the next market day?"
    step = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [requester_id],
            "utterance": "I accept and will practice it by then.",
            "dialogue_action": "accept",
            "dialogue_request_id": request_id,
            "reply_to_memory_id": memory_id,
        },
    )
    projected = _semantic_review_steps([step], {
        "actor": {"id": actor_id, "name": "Recipient"},
        "known_view": {
            "entities": {requester_id: {"name": "Requester"}},
            "own_dialogue_requests": [{
                "request_id": request_id,
                "status": "pending",
                "counterpart_id": requester_id,
                "counterpart_name": "Requester",
                "task": {"kind": "practice_skill", "skill_id": skill_id, "practice_ticks": 500},
                "due_tick": 9_000,
                "latest_memory_id": memory_id,
                "revision": 2,
            }],
            "dialogue_clock": {"now": 4_000, "one_week_later": 10_048},
        },
        "known_records": [{"id": memory_id, "claim": original}],
    })
    semantic = projected[0]["conversation_semantics"]
    assert semantic["executor_id"] == actor_id
    assert semantic["incoming_request"] == {
        "request_id": request_id,
        "status": "pending",
        "counterpart": {"counterpart_id": requester_id, "counterpart_name": "Requester"},
        "task_terms": {"kind": "practice_skill", "skill_id": skill_id, "practice_ticks": 500},
        "deadline_tick": 9_000,
        "latest_memory_id": memory_id,
        "revision": 2,
        "verbatim_incoming_utterance": original,
    }
    assert semantic["incoming_request"]["task_terms"]["skill_id"] == skill_id
    assert semantic["committed_task_terms"] == semantic["incoming_request"]["task_terms"]
    assert semantic["committed_deadline_tick"] == 9_000


def test_question_reply_projection_uses_owned_record_and_exact_answer_anchor():
    actor_id, speaker_id, question_id = (str(uuid4()) for _ in range(3))
    original = "Do you think I should ask someone to look at this ache?"
    step = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [speaker_id],
            "utterance": "I would ask the local healer for an examination.",
            "reply_to_memory_id": question_id,
        },
    )
    projected = _semantic_review_steps([step], {
        "actor": {"id": actor_id, "name": "Answerer"},
        "known_view": {
            "entities": {speaker_id: {"name": "Questioner"}},
            "own_dialogue_requests": [{
                "dialogue_kind": "question",
                "status": "pending",
                "question_memory_id": question_id,
                "latest_memory_id": question_id,
                "reply_anchor_memory_id": question_id,
                "counterpart_id": speaker_id,
                "counterpart_name": "Questioner",
                "task": None,
                "due_tick": 5_000,
            }],
            "dialogue_clock": {"now": 4_000, "one_day_later": 4_864},
        },
        "known_records": [{"id": question_id, "claim": original}],
        "replyable_private_messages": [{
            "reply_to_message_id": question_id, "sender_id": speaker_id, "sender_name": "Questioner",
        }],
        "own_observations": [],
    })
    semantic = projected[0]["conversation_semantics"]
    assert semantic["incoming_question"] == {
        "memory_id": question_id,
        "speaker_id": speaker_id,
        "speaker_name": "Questioner",
        "verbatim_incoming_utterance": original,
        "dialogue_kind": "question",
        "status": "pending",
        "question_memory_id": question_id,
        "latest_memory_id": question_id,
        "reply_anchor_memory_id": question_id,
        "counterpart_id": speaker_id,
        "counterpart_name": "Questioner",
        "response_deadline_tick": 5_000,
        "task_terms": None,
    }
    assert semantic["incoming_message"] is None
    assert semantic["reply_reference_type"] == "replyable_private_message"


@pytest.mark.asyncio
async def test_own_observation_cannot_be_reviewed_as_a_private_reply_anchor():
    actor_id, speaker_id, observation_id = (str(uuid4()) for _ in range(3))
    observation = {
        "observation_id": observation_id,
        "observer_id": actor_id,
        "claim": "The actor inspected the lock.",
        "observed_at_tick": 100,
        "not_a_private_reply_target": True,
        "reply_to_message_id_allowed": False,
    }
    step = NpcPlanStep(
        capability_id="world.action.speak.v1",
        arguments={
            "target_ids": [speaker_id],
            "utterance": "I inspected the lock.",
            "reply_to_memory_id": observation_id,
        },
    )
    projected = _semantic_review_steps([step], {
        "actor": {"id": actor_id, "name": "Answerer"},
        "known_view": {"entities": {speaker_id: {"name": "Questioner"}}},
        "replyable_private_messages": [],
        "own_observations": [observation],
    })
    models = StubModels([{"verdict": "approve"}])

    result = await review_npc_plan(
        models, _scope(), proposal_request=_proposal_request(),
        selected_goals=[{"id": "goal-1"}], steps=projected, rationale="Reply to the question.",
        replyable_private_messages=[], own_observations=[observation], rounds=1, timeout_seconds=2,
    )

    assert projected[0]["conversation_semantics"]["reply_reference_type"] == (
        "actor_owned_observation_not_a_private_reply_target"
    )
    assert result == "rejected"
    assert models.requests == []
