from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from world_engine.application.visibility import project_player_state
from world_engine.domain.components import GoalRecord, KnowledgeRecord, SkillValue
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import GoalUpdatedEvent, KnowledgeAcquiredEvent, RelationDimensionChangedEvent
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_CURRENT_RESPONSE_SCHEDULE_POLICY,
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    build_npc_plan_review_schedule,
    npc_plan_review_schedule_id,
    npc_social_request_review_schedule_id,
    validate_npc_plan_review_schedule,
)
from world_engine.domain.social_request_events import SocialRequestChangedEvent
from world_engine.domain.social_requests import (
    SocialRequestRecord,
    private_speech_utterance,
    social_response_anchor_id,
    social_response_opportunity_tick,
)
from world_engine.rules.contracts import RuleContext, SpeakIntent
from world_engine.rules.engine import RuleEngine
from world_engine.domain.reducers import apply_event
from world_engine.rules.speech import SpeechActionError, build_private_speech_events


def _context(actor_id: UUID, *, command_id: UUID | None = None) -> RuleContext:
    return RuleContext(
        world_id=UUID("10000000-0000-0000-0000-000000000001"),
        branch_id=UUID("20000000-0000-0000-0000-000000000002"),
        command_id=command_id or uuid4(),
        actor_id=actor_id,
        ruleset_version="1.0.0",
    )


def _state(*, observations: bool = False) -> tuple[WorldState, UUID, UUID, UUID, UUID, UUID | None]:
    place_id, other_place_id, requester_id, recipient_id = [uuid4() for _ in range(4)]
    source_id = uuid4() if observations else None
    entities = {
        place_id: WorldEntity(id=place_id, kind="place", name="Workshop"),
        other_place_id: WorldEntity(id=other_place_id, kind="place", name="Archive"),
        requester_id: WorldEntity(
            id=requester_id, kind="character", name="Requester", location_id=place_id,
        ),
        recipient_id: WorldEntity(
            id=recipient_id, kind="character", name="Recipient", location_id=place_id,
            components={"skills": {"skills": {"skill.craft": {"level": "0", "trained_ticks": 0}}}},
        ),
    }
    knowledge = []
    if source_id is not None:
        knowledge = [
            KnowledgeRecord(
                id=uuid4(), holder_id=person_id, subject_id=place_id,
                claim="A shared observation of the workshop shelves.", received_tick=0,
                kind="observation", source_event_id=source_id,
                visibility={"policy": "subject_ids", "subject_ids": [str(person_id)]},
            )
            for person_id in (requester_id, recipient_id)
        ]
    return WorldState(current_tick=0, entities=entities, knowledge=knowledge), place_id, other_place_id, requester_id, recipient_id, source_id


def _exchange(
    state: WorldState,
    speaker_id: UUID,
    target_id: UUID,
    *,
    command_id: UUID | None = None,
    utterance: str = "Could we agree on the next step?",
    **dialogue: object,
) -> tuple[WorldState, tuple[object, ...]]:
    result = RuleEngine().evaluate(
        state,
        SpeakIntent(target_ids=[target_id], utterance=utterance, **dialogue),
        _context(speaker_id, command_id=command_id),
    )
    assert result.outcome.status == "succeeded", result.outcome
    updated = state
    for event in result.events:
        updated = apply_event(updated, event)
    return updated, tuple(result.events)


def test_collaborative_invitation_keeps_exact_terms_and_requires_explicit_acceptance():
    state, place_id, _other, requester_id, recipient_id, _source_id = _state()
    day = state.calendar.day_seconds
    activity_time = 2 * day
    utterance = "Would you rehearse this song with me at Workshop tomorrow?"
    state, events = _exchange(
        state, requester_id, recipient_id,
        utterance=utterance,
        dialogue_action="request",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "recipient",
            "terms_quote": "rehearse this song with me at Workshop tomorrow",
            "place_id": str(place_id), "place_quote": "Workshop",
            "time_quote": "tomorrow", "scheduled_tick": activity_time,
        },
    )
    proposal = next(event for event in events if isinstance(event, SocialRequestChangedEvent))
    memory = next(event for event in events if isinstance(event, KnowledgeAcquiredEvent))
    invitation = proposal.resulting_request
    assert proposal.protocol_version == "social_request.v3"
    assert invitation.status == "pending" and invitation.response_owner_id == recipient_id
    assert invitation.task.source_memory_id == memory.record.id
    assert invitation.task.terms_quote in memory.record.claim
    assert invitation.task.scheduled_tick == activity_time
    # The row's due tick is only a response window; it is not the activity date.
    assert invitation.due_tick > activity_time
    assert not state.goals
    assert not any(row.id == npc_social_request_review_schedule_id(
        _context(requester_id).world_id, recipient_id,
    ) for row in state.scheduled_events)

    from world_engine.application.visibility import _participant_social_requests

    raw = state.model_dump(mode="json")
    requester_view, = _participant_social_requests(raw, str(requester_id))
    recipient_view, = _participant_social_requests(raw, str(recipient_id))
    assert requester_view["task"]["terms_quote"] == recipient_view["task"]["terms_quote"]
    assert requester_view["response_deadline_tick"] == recipient_view["response_deadline_tick"]
    assert requester_view["task_deadline_tick"] == recipient_view["task_deadline_tick"] == activity_time
    assert "source_memory_id" not in requester_view["task"]

    # A response can counter the activity time without changing the separate response window.
    revised_time = 8 * day
    state, counter_events = _exchange(
        state, recipient_id, requester_id,
        utterance="Could we rehearse next week instead?",
        reply_to_memory_id=memory.record.id,
        dialogue_action="counter", dialogue_request_id=invitation.request_id,
        dialogue_task_time_tick=revised_time,
        dialogue_task_time_quote="next week",
    )
    counter = next(event for event in counter_events if isinstance(event, SocialRequestChangedEvent))
    counter_memory = next(event for event in counter_events if isinstance(event, KnowledgeAcquiredEvent))
    assert counter.protocol_version == "social_request.v3"
    assert counter.resulting_request.status == "countered"
    assert counter.resulting_request.due_tick == invitation.due_tick
    assert counter.resulting_request.task.scheduled_tick == revised_time
    assert counter.resulting_request.task.time_quote == "next week"
    assert counter.task_time_tick == revised_time
    assert counter.task_time_quote in counter_memory.record.claim
    assert not state.goals

    state, accepted_events = _exchange(
        state, requester_id, recipient_id,
        utterance="Yes, next week works for me.",
        reply_to_memory_id=counter_memory.record.id,
        dialogue_action="accept", dialogue_request_id=invitation.request_id,
    )
    accepted = next(event for event in accepted_events if isinstance(event, SocialRequestChangedEvent))
    assert accepted.protocol_version == "social_request.v3"
    assert accepted.resulting_request.status == "accepted"
    goal, = [row for row in state.goals if row.id == accepted.resulting_request.goal_id]
    assert goal.owner_id == recipient_id and goal.counterpart_id == requester_id
    assert goal.deadline == revised_time
    assert goal.conditions == [] and goal.auto_complete is False

    # Accepting the invite and arriving at the named venue cannot satisfy the activity.
    premature = GoalUpdatedEvent(
        goal_id=goal.id, expected_revision=goal.revision, status="succeeded", evidence_refs=[uuid4()],
    )
    with pytest.raises(InvalidEvent):
        apply_event(state, premature)
    assert state.social_requests[-1].status == "accepted"


def test_self_commitment_tracks_only_the_speaker_and_does_not_infer_recipient_consent():
    state, place_id, _other, speaker_id, recipient_id, _source_id = _state()
    day = state.calendar.day_seconds
    planned_time = 4 * day
    utterance = "I will put up the signs at Workshop next Tuesday."
    state, events = _exchange(
        state, speaker_id, recipient_id,
        utterance=utterance,
        dialogue_action="commitment",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "speaker",
            "terms_quote": "put up the signs at Workshop next Tuesday",
            "place_id": str(place_id), "place_quote": "Workshop",
            "time_quote": "next Tuesday", "scheduled_tick": planned_time,
        },
    )
    commitment = next(event for event in events if isinstance(event, SocialRequestChangedEvent))
    assert commitment.protocol_version == "social_request.v3"
    assert commitment.operation == "commitment"
    assert commitment.resulting_request.status == "accepted"
    assert commitment.resulting_request.response_owner_id is None
    assert commitment.resulting_request.due_tick == state.current_tick
    goal, = [row for row in state.goals if row.id == commitment.resulting_request.goal_id]
    assert goal.owner_id == speaker_id and goal.counterpart_id == recipient_id
    assert goal.deadline == planned_time and goal.conditions == []

    from world_engine.application.visibility import _participant_social_requests

    raw = state.model_dump(mode="json")
    speaker_view, = _participant_social_requests(raw, str(speaker_id))
    recipient_view, = _participant_social_requests(raw, str(recipient_id))
    assert speaker_view["status"] == recipient_view["status"] == "accepted"
    assert speaker_view["task"]["performer"] == recipient_view["task"]["performer"] == "speaker"
    assert speaker_view["task"]["terms_quote"] == recipient_view["task"]["terms_quote"]
    assert not any(row.owner_id == recipient_id for row in state.goals)

    repeated = SpeakIntent(
        target_ids=[recipient_id], utterance=utterance, dialogue_action="commitment",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "speaker",
            "terms_quote": "put up the signs at Workshop next Tuesday",
            "place_id": str(place_id), "place_quote": "Workshop",
            "time_quote": "next Tuesday", "scheduled_tick": planned_time,
        },
    )
    with pytest.raises(SpeechActionError, match="cannot be recorded safely"):
        build_private_speech_events(state, state.entities[speaker_id], repeated, _context(speaker_id))

    # The outstanding pledge suppresses an exact duplicate only. It does not
    # make this pair unable to raise an unrelated question.
    state, question_events = _exchange(
        state, speaker_id, recipient_id, utterance="When is the archive open?", dialogue_action="question",
    )
    assert any(row.dialogue_kind == "commitment" for row in state.social_requests)
    assert any(row.dialogue_kind == "question" and row.task is None for row in state.social_requests)
    assert len(state.goals) == 1 and state.goals[0].owner_id == speaker_id


def test_self_commitment_can_answer_a_question_without_turning_the_questioner_into_a_performer():
    state, place_id, _other, asker_id, answerer_id, _source_id = _state()
    state, question_events = _exchange(
        state, asker_id, answerer_id, utterance="When are you free to prepare the visitor path?",
        dialogue_action="question",
    )
    question = next(event for event in question_events if isinstance(event, SocialRequestChangedEvent))
    question_memory = next(event for event in question_events if isinstance(event, KnowledgeAcquiredEvent))
    quoted = "I will clear the path at Workshop next week"
    state, answer_events = _exchange(
        state, answerer_id, asker_id,
        utterance=f"{quoted}.",
        reply_to_memory_id=question_memory.record.id,
        dialogue_action="commitment",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "speaker", "terms_quote": quoted,
            "place_id": str(place_id), "place_quote": "Workshop",
            "time_quote": "next week", "scheduled_tick": state.calendar.day_seconds * 7,
        },
    )
    receipts = [event for event in answer_events if isinstance(event, SocialRequestChangedEvent)]
    answered = next(row for row in receipts if row.operation == "answer_question")
    committed = next(row for row in receipts if row.operation == "commitment")
    assert answered.resulting_request.request_id == question.resulting_request.request_id
    assert answered.resulting_request.status == "answered"
    assert answered.resulting_request.dialogue_kind == "question"
    assert answered.resulting_request.task is None
    assert committed.resulting_request.dialogue_kind == "commitment"
    assert committed.resulting_request.status == "accepted"
    goal = next(row for row in state.goals if row.id == committed.resulting_request.goal_id)
    assert goal.owner_id == answerer_id and goal.counterpart_id == asker_id
    assert not any(row.owner_id == asker_id for row in state.goals)


def test_untimed_self_commitment_has_no_invented_deadline_and_gets_a_later_routine_review():
    state, _place, _other, speaker_id, recipient_id, _source_id = _state()
    unsupported_claim = SpeakIntent(
        target_ids=[recipient_id], utterance="Maybe we could look at that someday.",
        dialogue_action="commitment",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "speaker",
            "terms_quote": "I will review the old route notes myself",
        },
    )
    with pytest.raises(SpeechActionError, match="cannot be recorded safely"):
        build_private_speech_events(state, state.entities[speaker_id], unsupported_claim, _context(speaker_id))

    state, events = _exchange(
        state, speaker_id, recipient_id,
        utterance="I will review the old route notes myself.",
        dialogue_action="commitment",
        dialogue_task={
            "kind": "collaborative_activity", "performer": "speaker",
            "terms_quote": "review the old route notes myself",
        },
    )
    receipt = next(event for event in events if isinstance(event, SocialRequestChangedEvent))
    goal = next(row for row in state.goals if row.id == receipt.resulting_request.goal_id)
    assert goal.deadline is None and goal.conditions == [] and not goal.auto_complete
    assert receipt.resulting_request.due_tick == state.current_tick
    review, = [row for row in state.scheduled_events if row.payload.get("actor_id") == str(speaker_id)]
    assert review.due_tick >= state.current_tick + state.calendar.day_seconds


def test_collaborative_quote_matches_only_the_exact_private_utterance_body():
    state, _place, _other, speaker_id, recipient_id, _source_id = _state()
    body = "I will bring the route notes tomorrow."
    state, events = _exchange(state, speaker_id, recipient_id, utterance=body)
    memory_event = next(event for event in events if isinstance(event, KnowledgeAcquiredEvent))
    memory = memory_event.record

    # The current speech writer's exact wrapper is retained in the memory,
    # while quote validation sees only the body between its verified markers.
    assert memory.claim == f"Requester privately said to Recipient: 「{body}」"
    assert private_speech_utterance(state, memory) == body

    # Neither a participant prefix nor a wrapper delimiter is evidence that
    # the speaker actually said those task terms.
    for wrapper_only_quote in ("Requester privately said to Recipient", "」"):
        intent = SpeakIntent(
            target_ids=[recipient_id],
            utterance=body,
            dialogue_action="commitment",
            dialogue_task={
                "kind": "collaborative_activity",
                "performer": "speaker",
                "terms_quote": wrapper_only_quote,
            },
        )
        with pytest.raises(SpeechActionError, match="cannot be recorded safely"):
            build_private_speech_events(state, state.entities[speaker_id], intent, _context(speaker_id))

    assert private_speech_utterance(
        state, memory.model_copy(update={"claim": f"Other person privately said to Recipient: 「{body}」"}),
    ) is None
    assert private_speech_utterance(
        state, memory.model_copy(update={"claim": f"Requester privately said to Recipient: 「{body}\""}),
    ) is None


def _propose(
    state: WorldState,
    requester_id: UUID,
    recipient_id: UUID,
    *,
    task: dict[str, object] | None = None,
    deadline: int = 20_000,
) -> tuple[WorldState, SocialRequestChangedEvent, KnowledgeAcquiredEvent]:
    state, events = _exchange(
        state, requester_id, recipient_id,
        dialogue_action="request",
        dialogue_task=task or {"kind": "practice_skill", "skill_id": "skill.craft", "practice_ticks": 4},
        dialogue_due_tick=deadline,
    )
    memory = next(event for event in events if isinstance(event, KnowledgeAcquiredEvent))
    request = next(event for event in events if isinstance(event, SocialRequestChangedEvent))
    return state, request, memory


def test_private_request_counter_accept_creates_a_verifiable_goal_and_nonfarmable_effect():
    state, _place, _other, requester_id, recipient_id, _source_id = _state()
    state, proposed, proposal_memory = _propose(state, requester_id, recipient_id)
    assert proposed.operation == "propose"
    assert proposed.resulting_request.status == "pending"
    assert proposed.resulting_request.response_owner_id == recipient_id
    assert len(state.relations) == 0

    # Only the recipient may answer an initial request.
    rejected = RuleEngine().evaluate(
        state,
        SpeakIntent(
            target_ids=[recipient_id], utterance="I accept my own request.",
            reply_to_memory_id=proposal_memory.record.id,
            dialogue_action="accept", dialogue_request_id=proposed.resulting_request.request_id,
        ),
        _context(requester_id),
    )
    assert rejected.outcome.status == "rejected"
    assert rejected.outcome.code == "speech_reply_unavailable"

    state, counter_events = _exchange(
        state, recipient_id, requester_id,
        reply_to_memory_id=proposal_memory.record.id,
        dialogue_action="counter", dialogue_request_id=proposed.resulting_request.request_id,
        dialogue_due_tick=30_000,
    )
    counter = next(event for event in counter_events if isinstance(event, SocialRequestChangedEvent))
    assert counter.operation == "counter"
    assert counter.resulting_request.status == "countered"
    assert counter.resulting_request.response_owner_id == requester_id
    counter_memory = next(event for event in counter_events if isinstance(event, KnowledgeAcquiredEvent))

    state, accepted_events = _exchange(
        state, requester_id, recipient_id,
        reply_to_memory_id=counter_memory.record.id,
        dialogue_action="accept", dialogue_request_id=counter.resulting_request.request_id,
    )
    accepted = next(event for event in accepted_events if isinstance(event, SocialRequestChangedEvent))
    assert accepted.resulting_request.status == "accepted"
    goal = next(row for row in state.goals if row.id == accepted.resulting_request.goal_id)
    assert goal.owner_id == recipient_id and goal.counterpart_id == requester_id
    assert goal.deadline == 30_000
    condition, = goal.conditions
    assert condition.kind == "skill_practice_minimum"
    assert condition.subject_id == recipient_id and condition.skill_id == "skill.craft"
    assert condition.quantity == 4

    # Agreement wording alone cannot complete the task or grant familiarity.
    premature = GoalUpdatedEvent(
        goal_id=goal.id, expected_revision=goal.revision, status="succeeded", evidence_refs=[uuid4()],
    )
    with pytest.raises(InvalidEvent, match="observable task condition"):
        apply_event(state, premature)
    assert not any(isinstance(event, RelationDimensionChangedEvent) for event in accepted_events)

    raw = state.model_dump(mode="json")
    recipient_raw = raw["entities"][str(recipient_id)]
    recipient_raw["components"]["skills"]["skills"]["skill.craft"]["trained_ticks"] = 4
    recipient_raw["components"]["skills"]["skills"]["skill.craft"]["last_practiced_tick"] = 0
    practiced = WorldState.model_validate(raw)
    completed = apply_event(practiced, premature)
    settled_request = next(row for row in completed.social_requests if row.request_id == accepted.resulting_request.request_id)
    assert settled_request.status == "fulfilled"
    assert next(row for row in completed.goals if row.id == goal.id).status == "succeeded"
    assert len(completed.relations) == 2
    assert all(row.dimensions["familiarity"] == 1 for row in completed.relations)
    assert all(premature.event_id in row.evidence_refs for row in completed.relations)

    assert next(r for r in completed.relations if r.from_id == requester_id).dimensions["trust"] > 0
    # Completing a private task out of sight gives the requester no new information.
    remote_raw = practiced.model_dump(mode="json")
    remote_raw["entities"][str(requester_id)]["location_id"] = str(_other)
    remote = apply_event(WorldState.model_validate(remote_raw), premature)
    assert not remote.relations
    assert remote.social_requests[-1].requester_saw_outcome is False
    from world_engine.application.visibility import _participant_social_requests
    remote_view = remote.model_dump(mode="json")
    assert _participant_social_requests(remote_view, str(requester_id))[0]["status"] == "accepted"
    assert _participant_social_requests(remote_view, str(recipient_id))[0]["status"] == "fulfilled"
    # The pair can work together again after a day. Finishing never earns an unbounded routine bonus.
    later = completed.model_copy(update={"current_tick": completed.current_tick + completed.calendar.day_seconds})
    _, next_request, _ = _propose(later, requester_id, recipient_id, deadline=later.current_tick + 20_000)
    assert next_request.resulting_request.status == "pending"

    # The same pair cannot immediately farm the same work.
    with pytest.raises(SpeechActionError, match="cannot be recorded safely"):
        build_private_speech_events(
            completed, completed.entities[requester_id],
            SpeakIntent(
                target_ids=[recipient_id], utterance="Do the same practice again.",
                dialogue_action="request",
                dialogue_task={"kind": "practice_skill", "skill_id": "skill.craft", "practice_ticks": 4},
                dialogue_due_tick=40_000,
            ),
            _context(requester_id),
        )


def test_unstructured_reply_cannot_consume_a_pending_request_and_defer_requires_waiting():
    state, _place, _other, requester_id, recipient_id, _source_id = _state()
    state, proposal, proposal_memory = _propose(state, requester_id, recipient_id, deadline=500)
    plain_reply = RuleEngine().evaluate(
        state,
        SpeakIntent(target_ids=[requester_id], utterance="Sure, sounds good.", reply_to_memory_id=proposal_memory.record.id),
        _context(recipient_id),
    )
    assert plain_reply.outcome.status == "rejected"
    assert plain_reply.outcome.code == "social_request_response_required"
    assert not plain_reply.events

    state, deferred_events = _exchange(
        state, recipient_id, requester_id,
        reply_to_memory_id=proposal_memory.record.id,
        dialogue_action="defer", dialogue_request_id=proposal.resulting_request.request_id,
        dialogue_defer_until_tick=100,
    )
    deferred = next(event for event in deferred_events if isinstance(event, SocialRequestChangedEvent))
    assert deferred.resulting_request.status == "deferred"
    assert deferred.resulting_request.response_owner_id == recipient_id
    assert deferred.resulting_request.goal_id is None
    assert deferred.resulting_request.deferred_until_tick == 100
    assert deferred.resulting_request.response_anchor_memory_id == proposal_memory.record.id

    premature, *_ = _state()
    premature = WorldState.model_validate(state.model_dump(mode="json") | {"current_tick": 99})
    with pytest.raises(SpeechActionError, match="cannot be recorded safely"):
        build_private_speech_events(
            premature, premature.entities[requester_id],
            SpeakIntent(
                target_ids=[recipient_id], utterance="A fresh request too soon.", dialogue_action="request",
                dialogue_task={"kind": "practice_skill", "skill_id": "skill.craft", "practice_ticks": 4},
                dialogue_due_tick=400,
            ),
            _context(requester_id),
        )

    ready = WorldState.model_validate(state.model_dump(mode="json") | {"current_tick": 100})
    answered, answer_events = _exchange(
        ready, recipient_id, requester_id,
        reply_to_memory_id=proposal_memory.record.id,
        dialogue_action="refuse", dialogue_request_id=proposal.resulting_request.request_id,
    )
    refused = next(event for event in answer_events if isinstance(event, SocialRequestChangedEvent))
    assert refused.resulting_request.status == "refused"
    assert refused.resulting_request.response_owner_id is None
    assert answered.social_requests[-1].status == "refused"


def test_inspect_and_report_request_resolves_each_participants_local_topic_record():
    state, _place, _other, requester_id, recipient_id, _source_id = _state(observations=True)
    requester_topic = next(row for row in state.knowledge if row.holder_id == requester_id)
    recipient_topic = next(row for row in state.knowledge if row.holder_id == recipient_id)
    state, proposed, _memory = _propose(
        state, requester_id, recipient_id,
        task={"kind": "inspect_and_report", "topic_record_id": str(requester_topic.id)},
    )
    assert proposed.resulting_request.task.topic_record_id == requester_topic.id
    assert proposed.resulting_request.task.recipient_topic_record_id == recipient_topic.id

    state, accept_events = _exchange(
        state, recipient_id, requester_id,
        reply_to_memory_id=proposed.resulting_request.latest_memory_id,
        dialogue_action="accept", dialogue_request_id=proposed.resulting_request.request_id,
    )
    accepted = next(event for event in accept_events if isinstance(event, SocialRequestChangedEvent))
    goal = next(row for row in state.goals if row.id == accepted.resulting_request.goal_id)
    condition, = goal.conditions
    assert condition.kind == "report_topic_inspection"
    assert condition.subject_id == recipient_id and condition.target_id == requester_id
    assert condition.evidence_id == recipient_topic.id


def test_private_inspection_request_projects_only_each_actors_local_topic_id():
    state, _place, _other, requester_id, recipient_id, _source_id = _state(observations=True)
    requester_topic = next(row for row in state.knowledge if row.holder_id == requester_id)
    recipient_topic = next(row for row in state.knowledge if row.holder_id == recipient_id)
    state, proposal, _memory = _propose(
        state, requester_id, recipient_id,
        task={"kind": "inspect_and_report", "topic_record_id": str(requester_topic.id)},
    )

    snapshot = state.model_dump(mode="json")
    requester_view = project_player_state(snapshot, str(requester_id))
    recipient_view = project_player_state(snapshot, str(recipient_id))
    requester_request, = requester_view["social_requests"]
    recipient_request, = recipient_view["social_requests"]

    assert requester_request["request_id"] == recipient_request["request_id"] == str(proposal.resulting_request.request_id)
    assert requester_request["task"]["topic_record_id"] == str(requester_topic.id)
    assert recipient_request["task"]["topic_record_id"] == str(recipient_topic.id)
    assert "recipient_topic_record_id" not in str(requester_view)
    assert str(requester_topic.id) not in str(recipient_request["task"])


def test_question_marks_a_private_memory_without_task_and_schedules_same_tick_answer():
    state, _place, _other, asker_id, recipient_id, _source_id = _state()
    state = state.model_copy(update={"metadata": {NPC_GOAL_CHOICE_IGNITION_POLICY: True}})
    standing = build_npc_plan_review_schedule(
        state, _context(asker_id).world_id, recipient_id, 1000, allow_goal_less=True,
    )
    state = WorldState.model_validate(state.model_dump(mode="json") | {
        "scheduled_events": [standing.model_dump(mode="json")],
    })
    state, events = _exchange(
        state, asker_id, recipient_id,
        dialogue_action="question",
    )
    question_memory = next(event for event in events if isinstance(event, KnowledgeAcquiredEvent))
    question = next(event for event in events if isinstance(event, SocialRequestChangedEvent))

    assert question.operation == "question"
    assert question.resulting_request.dialogue_kind == "question"
    assert question.resulting_request.task is None
    assert question.resulting_request.question_memory_id == question_memory.record.id
    assert question_memory.record.speech_act == "question"
    assert question.resulting_request.response_opportunity_tick == state.current_tick
    assert question.resulting_request.due_tick > question.resulting_request.response_opportunity_tick
    assert question.resulting_request.response_owner_id == recipient_id
    assert not state.goals

    schedule, = [row for row in state.scheduled_events if row.id == npc_social_request_review_schedule_id(
        _context(asker_id).world_id, recipient_id,
    )]
    assert schedule.due_tick == state.current_tick
    assert schedule.payload == {
        "actor_id": str(recipient_id), "social_request_id": str(question.resulting_request.request_id),
        "social_request_revision": question.resulting_request.revision,
    }
    standing_after_question = next(row for row in state.scheduled_events
                                   if row.id == npc_plan_review_schedule_id(_context(asker_id).world_id, recipient_id))
    assert standing_after_question == standing
    assert validate_npc_plan_review_schedule(state, schedule, _context(asker_id).world_id) == recipient_id
    assert social_response_anchor_id(state, question.resulting_request) == question_memory.record.id

    answered, answer_events = _exchange(
        state, recipient_id, asker_id,
        reply_to_memory_id=question_memory.record.id,
        dialogue_action=None,
    )
    receipt = next(event for event in answer_events if isinstance(event, SocialRequestChangedEvent))
    assert receipt.operation == "answer_question"
    assert receipt.resulting_request.status == "answered"
    assert receipt.resulting_request.goal_id is None
    assert answered.social_requests[0].status == "answered"
    assert not answered.goals
    standing_after_answer = next(row for row in answered.scheduled_events
                                 if row.id == npc_plan_review_schedule_id(_context(asker_id).world_id, recipient_id))
    assert standing_after_answer == standing


def test_current_response_policy_schedules_v3_proposals_without_changing_legacy_replay():
    legacy, place_id, _other, requester_id, recipient_id, _source_id = _state()
    utterance = "Could you inspect the archive with me tomorrow?"
    task = {
        "kind": "collaborative_activity", "performer": "recipient",
        "terms_quote": "inspect the archive with me tomorrow",
        "time_quote": "tomorrow", "scheduled_tick": legacy.calendar.day_seconds,
    }
    legacy_after, legacy_events = _exchange(
        legacy, requester_id, recipient_id, utterance=utterance,
        dialogue_action="request", dialogue_task=task,
    )
    assert any(isinstance(row, SocialRequestChangedEvent) and row.protocol_version == "social_request.v3"
               for row in legacy_events)
    schedule_id = npc_social_request_review_schedule_id(_context(requester_id).world_id, recipient_id)
    assert not any(row.id == schedule_id for row in legacy_after.scheduled_events)

    current = legacy.model_copy(update={
        "metadata": {NPC_GOAL_CHOICE_IGNITION_POLICY: True, NPC_CURRENT_RESPONSE_SCHEDULE_POLICY: True},
    })
    current_after, current_events = _exchange(
        current, requester_id, recipient_id, utterance=utterance,
        dialogue_action="request", dialogue_task=task,
    )
    proposal = next(row for row in current_events if isinstance(row, SocialRequestChangedEvent))
    schedule, = [row for row in current_after.scheduled_events if row.id == schedule_id]
    assert schedule.due_tick == current_after.current_tick
    assert schedule.due_tick == proposal.resulting_request.response_opportunity_tick
    assert schedule.payload["social_request_id"] == str(proposal.resulting_request.request_id)


def test_question_deferral_keeps_original_incoming_anchor_for_later_reply():
    state, _place, _other, asker_id, recipient_id, _source_id = _state()
    state, events = _exchange(state, asker_id, recipient_id, dialogue_action="question")
    question_memory = next(event.record for event in events if isinstance(event, KnowledgeAcquiredEvent))
    question = next(event.resulting_request for event in events if isinstance(event, SocialRequestChangedEvent))

    deferred_state, events = _exchange(
        state, recipient_id, asker_id,
        dialogue_action="defer_question",
        dialogue_question_memory_id=question_memory.id,
        dialogue_defer_until_tick=100,
    )
    deferred_memory = next(event.record for event in events if isinstance(event, KnowledgeAcquiredEvent))
    deferred = next(event.resulting_request for event in events if isinstance(event, SocialRequestChangedEvent))
    assert deferred.status == "deferred"
    assert deferred.response_owner_id == recipient_id
    assert deferred.question_memory_id == question_memory.id
    assert deferred.response_anchor_memory_id == question_memory.id
    assert deferred.latest_memory_id == deferred_memory.id
    assert deferred_memory.speech_act == "question_deferral"
    assert deferred_memory.speech_reply_to is None
    assert social_response_anchor_id(deferred_state, deferred) == question_memory.id

    ready = WorldState.model_validate(deferred_state.model_dump(mode="json") | {"current_tick": 100})
    answered, events = _exchange(
        ready, recipient_id, asker_id,
        reply_to_memory_id=question_memory.id,
    )
    receipt = next(event for event in events if isinstance(event, SocialRequestChangedEvent))
    assert receipt.operation == "answer_question"
    assert answered.social_requests[0].status == "answered"


def test_formal_request_deadline_is_not_extended_and_unavailable_recipients_do_not_accept():
    state, _place, _other, requester_id, recipient_id, _source_id = _state()
    recipient = state.entities[recipient_id]
    entities = dict(state.entities)
    entities[recipient_id] = recipient.model_copy(update={
        "components": {"decision_availability": {"windows": [{"start_second": 1000, "duration_seconds": 100}]},
                       **recipient.components},
    })
    state = state.model_copy(update={"entities": entities})

    state, proposal, _memory = _propose(state, requester_id, recipient_id, deadline=500)
    request = proposal.resulting_request
    assert request.status == "unable_to_reply"
    assert request.unavailable_reason == "no_available_window"
    assert request.response_owner_id is None
    assert request.due_tick == 500
    assert not state.scheduled_events


def test_response_opportunity_waits_for_current_occupied_activity_and_free_window():
    from types import SimpleNamespace

    _state_value, _place, _other, _requester_id, recipient_id, _source_id = _state()
    actor = SimpleNamespace(components={
        "decision_availability": {"windows": [{"start_second": 1200, "duration_seconds": 300}]},
    }, status="active")
    state = SimpleNamespace(
        current_tick=0,
        entities={recipient_id: actor},
        calendar=SimpleNamespace(day_seconds=86_400),
        npc_plans=[SimpleNamespace(
            actor_id=recipient_id, status="running",
            active_execution=SimpleNamespace(started_tick=0, due_tick=900),
        )],
        travel_journeys=[],
        npc_attendance=[],
    )
    assert social_response_opportunity_tick(state, recipient_id, 0) == 1200


def test_legacy_pending_request_without_response_tick_still_loads_and_serializes_as_v1():
    state, _place, _other, requester_id, recipient_id, _source_id = _state()
    message_id = uuid4()
    memory = KnowledgeRecord(
        id=message_id, owner_id=requester_id, holder_id=recipient_id, subject_id=requester_id,
        claim="Requester privately said to Recipient: 「Could you practice?」", received_tick=0,
        kind="memory", visibility={"policy": "subject_ids", "subject_ids": [str(requester_id), str(recipient_id)]},
    )
    legacy_request = SocialRequestRecord.model_validate({
        "request_id": str(uuid4()), "requester_id": str(requester_id), "recipient_id": str(recipient_id),
        "task": {"kind": "practice_skill", "skill_id": "skill.craft", "practice_ticks": 2},
        "status": "pending", "proposed_tick": 0, "updated_tick": 0, "due_tick": 10_000,
        "response_owner_id": str(recipient_id), "deferred_until_tick": None,
        "latest_memory_id": str(message_id), "revision": 1,
    })
    loaded = WorldState.model_validate(state.model_dump(mode="json") | {
        "knowledge": [memory.model_dump(mode="json")],
        "social_requests": [legacy_request.model_dump(mode="json")],
    })

    request, = loaded.social_requests
    assert private_speech_utterance(loaded, memory) == "Could you practice?"
    assert request.status == "pending"
    assert request.response_opportunity_tick is None
    assert social_response_anchor_id(loaded, request) == message_id
    serialized = request.model_dump(mode="json")
    assert "dialogue_kind" not in serialized
    assert "response_anchor_memory_id" not in serialized
    assert "response_opportunity_tick" not in serialized


