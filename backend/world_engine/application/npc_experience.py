"""Disclosure-safe, evidence-grounded experience for NPC dialogue."""

from __future__ import annotations

import re
import unicodedata
from math import fsum, log
from typing import Any
from uuid import UUID

from world_engine.agents.knowledge import action_memory_origin
from world_engine.domain.artifacts import artifact_holder_id, effective_artifact_location_id
from world_engine.domain.components import GoalRecord, KnowledgeRecord, NarrativeArtifactComponent
from world_engine.domain.investigation import entity_visible_to_actor, known_observation
from world_engine.domain.models import WorldEntity, WorldState


_MAX_ACTIONS = 12
_MAX_QUESTION_MATCHED_ACTIONS = 2
_MAX_HEARD_CLAIMS = 12
_MAX_GOALS = 8
_MAX_PLAN_STEPS = 8
_MAX_ARTIFACTS = 16
_CHINESE_SPEECH_FRAME = re.compile(r"(?:私下|悄悄|耳语|低声|告诉|承诺)|(?:对|向)[^，。！？;；:：]{0,24}(?:说|讲|道)")
_QUESTION_NOISE = frozenset({
    "a", "about", "account", "after", "all", "also", "an", "and", "any", "anything",
    "are", "at", "before", "can", "could", "did", "do", "does", "during", "ever",
    "for", "from", "get", "give", "happen", "happened", "have", "help", "how", "i",
    "in", "into", "is", "it", "me", "memory", "my", "of", "on", "or", "our", "please",
    "recently", "remember", "something", "that", "the", "then", "there", "these", "thing",
    "things", "this", "those", "to", "try", "us", "was", "were", "what", "when", "where",
    "which", "who", "why", "with", "would", "you", "your", "yourself", "action", "actions",
    "activity", "personal", "experience", "thing", "went", "go", "make", "made", "done",
    "didn", "didnt", "haven", "havent", "just", "last", "time", "day", "days", "place",
    "town", "village", "city", "world",
})
_CHINESE_QUESTION_NOISE = re.compile(
    r"请问|告诉我|你|我|我们|当时|最近|以前|之前|那次|那件事|什么事情|什么事|做了什么|做过什么|"
    r"干了什么|干过什么|发生了什么|做过|做了|干过|干了|有什么|有没有|是否|怎么|什么|哪天|什么时候|"
    r"事情|的事|然后|曾经|能够|可以|吗|呢|吧|啊|呀|了|在|去|来|跟|和|对|把|的|是|有"
)
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_MAX_QUESTION_TOKENS = 32


def build_npc_experience(
    state: WorldState,
    actor_id: UUID,
    listener_id: UUID,
    *,
    question: str | None = None,
) -> dict[str, Any]:
    """Project one actor's grounded, disclosure-safe experience to a listener.

    This read-only projection separates settled self-actions, shareable eyewitness
    observations, attributed reports, intentions and current artifact custody. It never turns plans or
    claims into world outcomes. Third-party private speech is omitted.
    """
    empty: dict[str, Any] = {
        "settled_actions": [],
        "heard_claims": [],
        "intentions": [],
        "artifacts": [],
    }
    actor = state.entities.get(actor_id)
    listener = state.entities.get(listener_id)
    if (
        actor is None or listener is None
        or actor.kind not in {"character", "person"}
        or listener.kind not in {"character", "person"}
        or actor.status != "active" or listener.status != "active"
        or not entity_visible_to_actor(state, listener_id, actor_id)
    ):
        return empty

    question = _resolve_followup_subject(state, actor_id, listener_id, question)
    actions, witnessed = _action_receipts(state, actor, listener_id, question=question)
    return {
        "settled_actions": actions,
        **({"witnessed_actions": witnessed} if witnessed else {}),
        "heard_claims": _heard_claims(state, actor, listener),
        "intentions": _intentions(state, actor, listener),
        "artifacts": _artifacts(state, actor, listener),
    }


def _last_pair_reply(state: WorldState, speaker_id: UUID, listener_id: UUID) -> str:
    # Pair by explicit reply or a shared exchange reference, never by a name
    # or by concatenating older answers over an intervening non-answer.
    openings = set()
    turns = []
    for record in state.knowledge:
        if not (isinstance(record, KnowledgeRecord) and record.kind == "memory"
                and record.received_tick == state.current_tick
                and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
                and _pair_private_to_actor_and_listener(record, speaker_id, listener_id)):
            continue
        refs = {p.reference_id for p in record.provenance if p.kind == "observation" and p.reference_id}
        if record.holder_id == speaker_id and record.subject_id == listener_id:
            openings.update(refs)
        if record.holder_id == listener_id and record.subject_id == speaker_id:
            turns.append((record, refs))
    if not turns:
        return ""
    last, refs = turns[-1]
    if ((last.owner_id == speaker_id and last.speech_reply_to is not None)
            or (refs & openings and last.owner_id in {None, speaker_id})):
        return last.claim
    return ""


def _resolve_followup_subject(
    state: WorldState, speaker_id: UUID, listener_id: UUID, question: str | None,
) -> str | None:
    """Use direct reply terms for retrieval, never as proof of an action."""
    from .dialogue_references import asks_about_previous_turn, statement_excerpt

    if not asks_about_previous_turn(question):
        return question
    words, _ = statement_excerpt(_last_pair_reply(state, speaker_id, listener_id))
    return f"{question} {words}" if words else question


def _action_receipts(
    state: WorldState, actor: WorldEntity, listener_id: UUID, *, question: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_event: dict[UUID, KnowledgeRecord] = {}
    witnessed_by_event: dict[UUID, KnowledgeRecord] = {}
    for record in state.knowledge:
        if (
            not isinstance(record, KnowledgeRecord)
            or (origin := action_memory_origin(record, actor.id)) not in {"own_action", "witnessed_action"}
            or record.received_tick > state.current_tick
            or not known_observation(record, actor.id, state.current_tick)
            or not _self_action_text_safe(record.claim)
            or not _text_safe_for_listener(state, record.claim, actor.id, listener_id)
        ):
            continue
        event_id = record.source_event_id
        if event_id is None:
            continue
        records = by_event
        if origin == "witnessed_action":
            if (not _record_visible_to_both(record, actor.id, listener_id)
                    or record.subject_id not in state.entities
                    or not _record_subject_safe_for_listener(state, record, actor.id, listener_id)):
                continue
            records = witnessed_by_event
        current = records.get(event_id)
        if current is None or (record.received_tick, str(record.id)) > (current.received_tick, str(current.id)):
            records[event_id] = record

    rows = [
        {
            "evidence_ref": f"event:{event_id}",
            "semantic_type": "settled_action",
            "basis": "actor_action_receipt",
            "event_id": str(event_id),
            "memory_id": str(record.id),
            "at_tick": record.received_tick,
            "outcome": record.action_outcome,
            # `claim` is the realized witness. `summary` is the proposed act and
            # can overstate a failed or partial action, so it is not projected.
            "text": record.claim[:800],
        }
        for event_id, record in by_event.items()
    ]

    for journey in state.travel_journeys:
        if (
            str(journey.actor_id) != str(actor.id)
            or journey.status not in {"arrived", "interrupted"}
            or journey.resolved_tick is None
            or journey.resolved_tick > state.current_tick
            or not _entity_visible_to_both(state, journey.from_place_id, actor.id, listener_id)
            or not _entity_visible_to_both(state, journey.to_place_id, actor.id, listener_id)
        ):
            continue
        origin = state.entities.get(journey.from_place_id)
        destination = state.entities.get(journey.to_place_id)
        if origin is None or destination is None:
            continue
        if journey.status == "arrived":
            outcome = "succeeded"
            text = f"Traveled from {origin.name or 'a known place'} to {destination.name or 'another known place'}."
        else:
            outcome = "partial"
            text = f"Journey from {origin.name or 'a known place'} toward {destination.name or 'another known place'} was interrupted."
        rows.append({
            "evidence_ref": f"journey:{journey.journey_id}",
            "semantic_type": "settled_action",
            "basis": "settled_travel_journey",
            "origin_name": origin.name,
            "destination_name": destination.name,
            "event_id": None,
            "journey_id": str(journey.journey_id),
            "memory_id": None,
            "at_tick": journey.resolved_tick,
            "outcome": outcome,
            "text": text,
        })

    # Attendance is private to the pair. Keep the registrations attached to
    # their own meeting, even when the same pair has several invitations.
    for invitation in state.relationship_invitations:
        if {invitation.proposer_id, invitation.invitee_id} != {actor.id, listener_id}:
            continue
        registrations = {
            entry.actor_id: entry.attended_tick for entry in invitation.meeting_attendance
            if entry.attended_tick <= state.current_tick
        }
        if actor.id not in registrations or invitation.meeting is None:
            continue
        text = f"I registered my attendance for our meeting starting at tick {invitation.meeting.start_tick}."
        if listener_id in registrations:
            text += " You also registered your attendance for that same meeting."
        rows.append({
            "evidence_ref": f"meeting-attendance:{invitation.invitation_id}",
            "semantic_type": "settled_action",
            "basis": "pair_meeting_attendance",
            "meeting_start_tick": invitation.meeting.start_tick,
            "speaker_name": actor.name,
            "listener_name": state.entities[listener_id].name,
            "speaker_id": str(actor.id),
            "listener_id": str(listener_id),
            "invitation_id": str(invitation.invitation_id),
            "event_id": None,
            "at_tick": max(registrations.values()),
            "registrations": {str(person): tick for person, tick in registrations.items()},
            "outcome": "succeeded",
            "text": text,
        })

    rows.sort(key=lambda row: (-row["at_tick"], row["evidence_ref"]))
    witnessed = [
        {
            "evidence_ref": f"witness:{event_id}",
            "semantic_type": "witnessed_action",
            "basis": "witnessed_action_receipt",
            "observer_id": str(actor.id),
            "listener_id": str(listener_id),
            "subject_id": str(record.subject_id),
            "subject_name": state.entities[record.subject_id].name,
            "event_id": str(event_id),
            "at_tick": record.received_tick,
            "outcome": record.action_outcome,
            "text": record.claim[:800],
        }
        for event_id, record in witnessed_by_event.items()
    ]
    witnessed.sort(key=lambda row: (-row["at_tick"], row["evidence_ref"]))
    recent = _select_settled_actions(rows, question)
    observed = witnessed[:_MAX_ACTIONS]
    day_length = state.calendar.day_seconds
    for receipt in (*recent, *observed):
        receipt["days_before_current_date"] = state.current_tick // day_length - receipt["at_tick"] // day_length
    return recent, observed


def _select_settled_actions(rows: list[dict[str, Any]], question: str | None) -> list[dict[str, Any]]:
    """Keep the normal recent window, trading at most two tail slots for strong older matches."""
    recent = rows[:_MAX_ACTIONS]
    if not isinstance(question, str) or not question.strip() or len(rows) <= _MAX_ACTIONS:
        return recent

    own_actions = [row for row in rows if row["basis"] == "actor_action_receipt"]
    question_topics = _question_topic_tokens(question)
    if not question_topics or not own_actions:
        return recent

    action_topics = {row["evidence_ref"]: _question_topic_tokens(row["text"]) for row in own_actions}
    document_frequency: dict[str, int] = {}
    for topics in action_topics.values():
        for topic in topics:
            document_frequency[topic] = document_frequency.get(topic, 0) + 1

    # Terms appearing in most own-action receipts do not narrow a personal
    # question enough to justify evicting a newer receipt.
    max_common_frequency = max(1, len(own_actions) // 2)
    discriminative_topics = {
        topic for topic in question_topics
        if 0 < document_frequency.get(topic, 0) <= max_common_frequency
    }
    if not discriminative_topics:
        return recent

    older_matches: list[tuple[float, dict[str, Any]]] = []
    for row in rows[_MAX_ACTIONS:]:
        if row["basis"] != "actor_action_receipt":
            continue
        matched = action_topics[row["evidence_ref"]] & discriminative_topics
        if not matched:
            continue
        score = fsum(
            1.0 + log((len(own_actions) + 1) / (document_frequency[topic] + 1))
            for topic in sorted(matched)
        )
        older_matches.append((score, row))
    if not older_matches:
        return recent

    older_matches.sort(key=lambda item: (-item[0], -item[1]["at_tick"], item[1]["evidence_ref"]))
    recent_own_actions = [row for row in recent if row["basis"] == "actor_action_receipt"]
    replaceable = min(
        len(recent_own_actions),
        max(0, len(recent) - (_MAX_ACTIONS - _MAX_QUESTION_MATCHED_ACTIONS)),
    )
    recalled = [row for _, row in older_matches[:min(_MAX_QUESTION_MATCHED_ACTIONS, replaceable)]]
    if not recalled:
        return recent

    recalled_count = len(recalled)
    dropped_refs = {
        row["evidence_ref"] for row in recent_own_actions[-recalled_count:]
    }
    selected = [row for row in recent if row["evidence_ref"] not in dropped_refs]
    selected.extend(recalled)
    selected.sort(key=lambda row: (-row["at_tick"], row["evidence_ref"]))
    return selected


def _question_topic_tokens(text: str) -> set[str]:
    """Extract bounded content terms; discard question framing and generic actions."""
    normalized = unicodedata.normalize("NFKC", text).casefold()[:2_000]
    tokens: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        if token and token not in seen and len(seen) < _MAX_QUESTION_TOKENS:
            seen.add(token)
            tokens.append(token)

    for token in re.findall(r"[a-z0-9]{3,}", normalized):
        if token not in _QUESTION_NOISE:
            add(token)
    cleaned = _CHINESE_QUESTION_NOISE.sub(" ", normalized)
    for run in _CJK_RUN.findall(cleaned):
        for width in (2, 3):
            for start in range(len(run) - width + 1):
                add(run[start:start + width])
    return set(tokens)


def _heard_claims(
    state: WorldState, actor: WorldEntity, listener: WorldEntity,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    included_refs: set[str] = set()
    for record in state.knowledge:
        if not isinstance(record, KnowledgeRecord) or record.kind != "memory":
            continue
        if (
            record.subject_id != listener.id
            or record.holder_id != actor.id
            # The record owner is the speaker in the speech writer. Legacy
            # ownerless memories cannot prove whose words they contain.
            or record.owner_id != listener.id
            or record.received_tick > state.current_tick
            or (record.valid_from_tick is not None and record.valid_from_tick > state.current_tick)
            or record.visibility.policy == "author_only"
            or not _pair_private_to_actor_and_listener(record, actor.id, listener.id)
        ):
            continue
        text = _heard_utterance(record)
        # These are the listener's own earlier words, so repeating a reported
        # location or an unverified target back to its source is not a leak.
        if not text:
            continue
        evidence_ref = f"memory:{record.id}"
        rows.append({
            "evidence_ref": evidence_ref,
            "semantic_type": "reported_claim",
            "basis": "heard_from_listener",
            "event_id": str(record.source_event_id) if record.source_event_id else None,
            "memory_id": str(record.id),
            "speaker_id": str(listener.id),
            "speaker_name": (listener.name or "The listener")[:120],
            "at_tick": record.received_tick,
            "text": text[:800],
        })
        included_refs.add(evidence_ref)

    records_by_id = {record.id: record for record in state.knowledge if isinstance(record, KnowledgeRecord)}
    for record in state.knowledge:
        if (
            not isinstance(record, KnowledgeRecord)
            or record.kind not in {"claim", "belief", "rumor"}
            or record.received_tick > state.current_tick
            or (record.valid_from_tick is not None and record.valid_from_tick > state.current_tick)
            or not _record_visible_to_both(record, actor.id, listener.id)
            or not _record_subject_safe_for_listener(state, record, actor.id, listener.id)
            or not _text_safe_for_listener(state, record.claim, actor.id, listener.id)
        ):
            continue
        evidence_ref = f"knowledge:{record.id}"
        if evidence_ref in included_refs:
            continue
        speaker_id = _shared_claim_speaker(
            record, records_by_id, state, actor.id, listener.id, state.current_tick,
        )
        speaker = state.entities.get(speaker_id) if speaker_id is not None else None
        rows.append({
            "evidence_ref": evidence_ref,
            "semantic_type": "reported_claim",
            "basis": "shared_public_report" if record.visibility.policy == "public" else "shared_typed_report",
            "event_id": str(record.source_event_id) if record.source_event_id else None,
            "memory_id": str(record.id),
            "speaker_id": str(speaker_id) if speaker_id is not None else None,
            "speaker_name": (speaker.name[:120] if speaker and speaker.name else "Unknown source"),
            "at_tick": record.received_tick,
            "epistemic_status": record.kind,
            "confidence": str(record.confidence),
            "text": record.claim[:800],
        })
        included_refs.add(evidence_ref)
    rows.sort(key=lambda row: (-row["at_tick"], row["evidence_ref"]),)
    return rows[:_MAX_HEARD_CLAIMS]


def _pair_private_to_actor_and_listener(record: KnowledgeRecord, actor_id: UUID, listener_id: UUID) -> bool:
    visibility = record.visibility
    if visibility.policy == "subject_ids":
        return len(visibility.subject_ids) == 2 and set(visibility.subject_ids) == {actor_id, listener_id}
    # The speaker and sole holder are the two people authorized to this
    # legacy memory. Other third-party private memories never match the
    # caller's speaker/holder pair above.
    return visibility.policy == "private"


def _heard_utterance(record: KnowledgeRecord) -> str | None:
    marker = ": 「"
    if marker in record.claim and record.claim.rstrip().endswith("」"):
        utterance = record.claim.partition(marker)[2].rstrip()
        if utterance.endswith("」"):
            utterance = utterance[:-1]
        return utterance.strip() or None
    # Older dialogue.exchange memories, and some migrated pair memories, store
    # the listener's words without the newer attribution wrapper.
    return record.claim.strip() or None


def _record_visible_to_both(record: KnowledgeRecord, first_id: UUID, second_id: UUID) -> bool:
    policy = record.visibility.policy
    if policy == "public":
        return True
    if policy == "subject_ids":
        return first_id in record.visibility.subject_ids and second_id in record.visibility.subject_ids
    return False


def _record_subject_safe_for_listener(
    state: WorldState, record: KnowledgeRecord, actor_id: UUID, listener_id: UUID,
) -> bool:
    subject_id = record.subject_id
    return (
        subject_id is None
        or subject_id not in state.entities
        or _entity_visible_to_both(state, subject_id, actor_id, listener_id)
    )


def _shared_claim_speaker(
    record: KnowledgeRecord,
    records_by_id: dict[UUID, KnowledgeRecord],
    state: WorldState,
    actor_id: UUID,
    listener_id: UUID,
    current_tick: int,
) -> UUID | None:
    disclosure = record.disclosure
    if disclosure is not None:
        source = records_by_id.get(disclosure.source_record_id)
        if (
            source is not None
            and disclosure.recipient_id in {actor_id, listener_id}
            and disclosure.disclosed_tick <= current_tick
            and source.holder_id == disclosure.speaker_id
            and source.disclosure_policy == "if_asked"
            and source.kind in {"claim", "belief", "rumor"}
            and source.fact is not None
            and source.claim == record.claim
            and source.subject_id == record.subject_id
            and source.fact == record.fact
            and (source.valid_from_tick is None or source.valid_from_tick <= current_tick)
            and source.received_tick <= current_tick
        ):
            return disclosure.speaker_id
    relationship_disclosure = record.relationship_disclosure
    if relationship_disclosure is not None:
        receipt = relationship_disclosure
        if receipt.recipient_id in {actor_id, listener_id} and receipt.disclosed_tick <= current_tick:
            return receipt.discloser_id
    for source_id in record.source_refs:
        source = records_by_id.get(source_id)
        if (
            source is not None
            and _is_attributed_utterance_memory(source, state, actor_id, listener_id)
            and _record_visible_to_both(source, actor_id, listener_id)
            and source.received_tick <= current_tick
            and (source.valid_from_tick is None or source.valid_from_tick <= current_tick)
        ):
            return source.owner_id
    return None


def _is_attributed_utterance_memory(
    source: KnowledgeRecord, state: WorldState, actor_id: UUID, listener_id: UUID,
) -> bool:
    """Require a speech-writer shaped record before using it for attribution.

    Initial-pack memories can mention a person or contain prose that resembles
    speech. They are not proof that the named person spoke. The writer records
    both a speaker/recipient identity pair and its dedicated provenance note.
    """
    if (
        source.kind != "memory"
        or source.owner_id is None
        or source.holder_id is None
        or source.subject_id != source.owner_id
        or source.owner_id == source.holder_id
        or source.visibility.policy != "subject_ids"
        or not {source.owner_id, source.holder_id, actor_id, listener_id}.issubset(
            set(source.visibility.subject_ids)
        )
        or not _record_visible_to_both(source, actor_id, listener_id)
    ):
        return False
    speaker = state.entities.get(source.owner_id)
    recipient = state.entities.get(source.holder_id)
    if speaker is None or recipient is None:
        return False
    expected_prefix = (
        f"{speaker.name or 'A person'} privately said to "
        f"{recipient.name or 'another person'}: 「"
    )
    if not source.claim.startswith(expected_prefix) or not source.claim.endswith("」"):
        return False
    # Prevent a pack fact with a speech-like phrase from supplying an identity:
    # only the explicit note emitted by the speech rule qualifies.
    return any(
        provenance.kind == "observation"
        and (
            "A private utterance memory" in provenance.notes
            or "Private message via " in provenance.notes
        )
        for provenance in source.provenance
    )


def _intentions(
    state: WorldState, actor: WorldEntity, listener: WorldEntity,
) -> list[dict[str, Any]]:
    active_goals = [
        goal for goal in state.goals
        if goal.owner_id == actor.id
        and goal.status == "active"
        and goal.created_tick <= state.current_tick
        and (goal.deadline is None or goal.deadline >= state.current_tick)
        and _goal_safe_for_listener(state, goal, actor.id, listener.id)
        and _goal_already_disclosed(state, goal, actor.id, listener.id)
    ]
    active_goals.sort(key=lambda goal: (-goal.priority, goal.deadline or 2**63 - 1, str(goal.id)))
    selected_goals = active_goals[:_MAX_GOALS]
    rows: list[dict[str, Any]] = [
        {
            "evidence_ref": f"goal:{goal.id}",
            "semantic_type": "intention",
            "basis": "active_goal",
            "goal_id": str(goal.id),
            "at_tick": goal.updated_tick,
            "status": goal.status,
            "text": goal.title[:240],
        }
        for goal in selected_goals
    ]
    safe_goals = {goal.id: goal for goal in selected_goals}
    plans = sorted(
        (
            plan for plan in state.npc_plans
            if plan.actor_id == actor.id
            and plan.status in {"ready", "running", "blocked"}
            and plan.updated_tick <= state.current_tick
            and plan.current_step < len(plan.steps)
            and (plan.next_review_tick is None or plan.next_review_tick >= state.current_tick)
            and any(goal_id in safe_goals for goal_id in plan.goal_ids)
        ),
        key=lambda plan: (-plan.updated_tick, str(plan.plan_id)),
    )
    for plan in plans[:_MAX_PLAN_STEPS]:
        linked_goal = next((safe_goals[goal_id] for goal_id in plan.goal_ids if goal_id in safe_goals), None)
        if linked_goal is None:
            continue
        rows.append({
            "evidence_ref": f"plan:{plan.plan_id}",
            "semantic_type": "intention",
            "basis": "current_plan_step",
            "plan_id": str(plan.plan_id),
            "goal_ref": f"goal:{linked_goal.id}",
            "at_tick": plan.updated_tick,
            "status": plan.status,
            "capability_id": plan.steps[plan.current_step].capability_id,
            # Deliberately omit plan.reason and step arguments: either may
            # repeat untrusted model text or reveal a hidden target.
            "text": linked_goal.title[:240],
        })
    rows.sort(key=lambda row: (-row["at_tick"], row["evidence_ref"]))
    return rows[:_MAX_GOALS + _MAX_PLAN_STEPS]


def _goal_safe_for_listener(
    state: WorldState, goal: GoalRecord, actor_id: UUID, listener_id: UUID,
) -> bool:
    if goal.counterpart_id is not None and not _entity_visible_to_both(
        state, goal.counterpart_id, actor_id, listener_id,
    ):
        return False
    entity_target_kinds = {
        "reach_location", "relationship_dimension_minimum", "entity_status",
        "discuss_known_topic", "inspect_known_topic", "report_topic_inspection",
    }
    for condition in goal.conditions:
        if condition.kind in entity_target_kinds and condition.target_id is not None:
            if not _entity_visible_to_both(state, condition.target_id, actor_id, listener_id):
                return False
    return _text_safe_for_listener(state, goal.title, actor_id, listener_id)


def _goal_already_disclosed(
    state: WorldState, goal: GoalRecord, actor_id: UUID, listener_id: UUID,
) -> bool:
    """Only repeat goal wording the listener has already heard or can see publicly."""
    title = goal.title.casefold().strip()
    if not title:
        return False
    for record in state.knowledge:
        if (
            not isinstance(record, KnowledgeRecord)
            or record.received_tick > state.current_tick
            or (record.valid_from_tick is not None and record.valid_from_tick > state.current_tick)
        ):
            continue
        if record.kind == "memory" and record.owner_id == actor_id and record.holder_id == listener_id:
            if not _pair_private_to_actor_and_listener(record, actor_id, listener_id):
                continue
            utterance = _heard_utterance(record)
            if utterance and title in utterance.casefold():
                return True
        elif (
            record.subject_id == actor_id
            and record.disclosure is not None
            and record.disclosure.speaker_id == actor_id
            and record.disclosure.recipient_id in {actor_id, listener_id}
            and record.disclosure.disclosed_tick <= state.current_tick
            and _record_visible_to_both(record, actor_id, listener_id)
            and title in record.claim.casefold()
        ):
            return True
    return False


def _artifacts(
    state: WorldState, actor: WorldEntity, listener: WorldEntity,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in state.entities.values():
        if (
            item.kind != "item" or item.status != "active"
            or not _entity_visible_to_both(state, item.id, actor.id, listener.id)
        ):
            continue
        try:
            artifact = NarrativeArtifactComponent.model_validate(item.components.get("narrative_artifact"))
        except (TypeError, ValueError):
            continue
        holder_id = artifact_holder_id(item)
        holder = state.entities.get(holder_id) if holder_id is not None else None
        if (
            holder_id is None or holder is None or holder.status != "active"
            or not _entity_visible_to_both(state, holder.id, actor.id, listener.id)
        ):
            continue
        # The item's name and public description are part of the already visible
        # artifact itself. Do not reject a visible map merely because its name
        # mentions distant places that the listener does not otherwise know.
        name = item.name or "an item"
        current_location_id = effective_artifact_location_id(state.entities, item)
        visible_location_id = (
            str(current_location_id)
            if current_location_id is not None
            and _entity_visible_to_both(state, current_location_id, actor.id, listener.id)
            else None
        )
        custody_event_id = artifact.last_transfer_event_id or artifact.origin_event_id
        custody_tick = artifact.updated_tick if artifact.last_transfer_event_id else artifact.created_tick
        if custody_tick is None:
            custody_tick = state.current_tick
        if custody_tick > state.current_tick:
            continue
        rows.append({
            "evidence_ref": f"artifact:{item.id}",
            "semantic_type": "artifact_custody",
            "basis": "tracked_artifact_current_state",
            "artifact_id": str(item.id),
            "event_id": str(custody_event_id) if custody_event_id else None,
            "at_tick": custody_tick,
            "observed_at_tick": state.current_tick,
            "text": f"{name[:120]} is currently held by {(holder.name or 'someone')[:120]}.",
            "holder_id": str(holder.id),
            "holder_name": (holder.name or "")[:120],
            "location_id": visible_location_id,
            "origin_event_id": str(artifact.origin_event_id) if artifact.origin_event_id else None,
            "last_transfer_event_id": str(artifact.last_transfer_event_id) if artifact.last_transfer_event_id else None,
            "previous_holder_id": None,
            "tracking_version": artifact.tracking_version,
            "content_version": None,
            "content_edit_status": "not_tracked",
        })
        description = _safe_public_artifact_description(item)
        if description:
            rows.append({
                "evidence_ref": f"artifact-description:{item.id}",
                "semantic_type": "artifact_description",
                "basis": "visible_artifact_public_description",
                "artifact_id": str(item.id),
                "at_tick": state.current_tick,
                "observed_at_tick": state.current_tick,
                "content_version": None,
                "content_edit_status": "not_tracked",
                "text": description,
            })
    custody_by_artifact = {
        row["artifact_id"]: row
        for row in rows
        if row["semantic_type"] == "artifact_custody"
    }
    artifact_ids = sorted(
        custody_by_artifact,
        key=lambda artifact_id: (custody_by_artifact[artifact_id]["text"].casefold(), artifact_id),
    )[:_MAX_ARTIFACTS]
    rows_by_artifact: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_artifact.setdefault(row["artifact_id"], []).append(row)
    return [row for artifact_id in artifact_ids for row in rows_by_artifact[artifact_id]]


def _entity_visible_to_both(
    state: WorldState, entity_id: UUID, actor_id: UUID, listener_id: UUID,
) -> bool:
    return (
        entity_id in state.entities
        and entity_visible_to_actor(state, actor_id, entity_id)
        and entity_visible_to_actor(state, listener_id, entity_id)
    )


def _text_safe_for_listener(
    state: WorldState, text: str, actor_id: UUID, listener_id: UUID,
) -> bool:
    """Suppress free-text evidence that names an entity hidden from the listener."""
    folded = text.casefold()
    for entity in state.entities.values():
        if entity.id in {actor_id, listener_id} or not entity.name or entity.components.get("hidden") is not True:
            continue
        name = entity.name.strip()
        if len(name) < 2 or name.casefold() not in folded:
            continue
        if not entity_visible_to_actor(state, listener_id, entity.id):
            return False
    return True


def _self_action_text_safe(text: str) -> bool:
    """Do not repeat quoted speech from an action memory to a new audience."""
    folded = text.casefold()
    return (
        not any(marker in text for marker in ("「", "」", "『", "』", "“", "”", "‘", "’", '"', "'", "`"))
        and not any(marker in folded for marker in (
            " said ", " told ", " asked ", " whispered ", " promised ", " confided ",
        ))
        and _CHINESE_SPEECH_FRAME.search(text) is None
    )


def _safe_public_artifact_description(item: WorldEntity) -> str:
    description = item.components.get("public_description")
    if not isinstance(description, str):
        return ""
    return description[:400]
