"""Knowledge."""

from __future__ import annotations

from uuid import uuid5
from ..social_requests import settle_social_request_for_goal
from ..errors import InvalidEvent
from ..gameplay_events import (
    GoalCreatedEvent,
    GoalUpdatedEvent,
    KnowledgeAcquiredEvent,
    RelationDimensionChangedEvent,
    RelationEstablishedEvent,
)
from ..investigation import validate_assessment_record, validate_disclosure_record
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_knowledge(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, KnowledgeAcquiredEvent):
        if any(record.id == event.record.id for record in state.knowledge):
            raise InvalidEvent(f"Knowledge record {event.record.id} already exists.")
        if event.record.topic_inspection is not None:
            from ..npc_goal_completion import known_inspection_topic

            actor = state.entities.get(event.record.owner_id)
            topic_id = event.record.source_refs[0]
            if (
                actor is None or actor.status != "active" or actor.location_id != event.record.subject_id
                or event.record.received_tick != state.current_tick
                or event.visibility != event.record.visibility.model_dump(mode="json", include={"policy", "subject_ids"})
                or not known_inspection_topic(
                    state, actor_id=actor.id, place_id=actor.location_id, topic_id=topic_id,
                    observation_tick=state.current_tick,
                )
            ):
                raise InvalidEvent("An inspection receipt must match the actor's active topic and observation boundary.")
        if event.record.disclosure is not None:
            try:
                validate_disclosure_record(event.record, state)
            except ValueError as exc:
                raise InvalidEvent(f"NPC claim disclosure failed registered source validation: {exc}") from exc
        if event.record.assessment is not None:
            if event.record.owner_id is None:
                raise InvalidEvent("Evidence assessment must be owned by the assessing character.")
            try:
                validate_assessment_record(
                    event.record,
                    state.knowledge,
                    actor_id=event.record.owner_id,
                    at_tick=state.current_tick,
                )
            except ValueError as exc:
                raise InvalidEvent(f"Evidence assessment failed registered source validation: {exc}") from exc
        return _validated_state(state, {"knowledge": [*state.knowledge, event.record]})

    if isinstance(event, RelationEstablishedEvent):
        if any(item.id == event.relation.id for item in state.relations):
            raise InvalidEvent(f"Relation {event.relation.id} already exists.")
        return _validated_state(state, {"relations": [*state.relations, event.relation]})

    if isinstance(event, RelationDimensionChangedEvent):
        relations = list(state.relations)
        index = next((i for i, item in enumerate(relations) if item.id == event.relation_id), None)
        if index is None:
            raise InvalidEvent(f"Relation {event.relation_id} does not exist.")
        relation = relations[index]
        current_value = relation.dimensions.get(event.dimension)
        if current_value != event.expected_previous:
            raise InvalidEvent("Relation dimension expected_previous does not match stored value.")
        if event.social_policy_id is not None:
            from world_engine.rules.speech import SpeechRelationEvidenceError, speech_relation_evidence

            try:
                receipt = speech_relation_evidence(
                    state, memory_id=event.speech_memory_id, observer_id=relation.from_id, counterpart_id=relation.to_id,
                )
            except SpeechRelationEvidenceError as exc:
                raise InvalidEvent(str(exc)) from exc
            expected_id = uuid5(
                event.speech_memory_id, f"{event.social_policy_id}:familiarity:{relation.from_id}:{relation.to_id}",
            )
            if (
                receipt is None or event.event_id != expected_id
                or event.routine_occurrence != receipt.routine_occurrence
                or event.value != receipt.settlement.resulting_score
                or event.visibility != {"policy": "subject_ids", "subject_ids": sorted(map(str, (relation.from_id, relation.to_id)))}
            ):
                raise InvalidEvent("Social familiarity requires its canonical private speech settlement.")
        extra = {}
        if event.open_routine_key is not None:
            if event.social_policy_id is not None or len(event.evidence_refs) != 1 or event.dimension not in {
                "familiarity", "affinity", "trust", "respect", "fear", "resentment", "gratitude",
            }:
                raise InvalidEvent("An open-action routine requires one source and a supported dimension.")
            key = f"{event.open_routine_key}.{event.dimension}"
            counts = dict(relation.open_routine_counts)
            counts[key] = min(29, counts.get(key, 0) + 1)
            extra["open_routine_counts"] = counts
        dimensions = {**relation.dimensions, event.dimension: event.value}
        evidence = list(dict.fromkeys([*relation.evidence_refs, *event.evidence_refs]))
        relations[index] = relation.model_copy(
            update={
                **extra,
                "dimensions": dimensions,
                "evidence_refs": evidence,
                "updated_tick": state.current_tick,
                "revision": relation.revision + 1,
            }
        )
        return _validated_state(state, {"relations": relations})

    if isinstance(event, GoalCreatedEvent):
        if any(goal.id == event.goal.id for goal in state.goals):
            raise InvalidEvent(f"Goal {event.goal.id} already exists.")
        return _validated_state(state, {"goals": [*state.goals, event.goal]})

    if isinstance(event, GoalUpdatedEvent):
        goals = list(state.goals)
        index = next((i for i, item in enumerate(goals) if item.id == event.goal_id), None)
        if index is None:
            raise InvalidEvent(f"Goal {event.goal_id} does not exist.")
        goal = goals[index]
        if goal.revision != event.expected_revision:
            raise InvalidEvent("Goal expected_revision does not match stored revision.")
        if goal.status in {"succeeded", "failed", "abandoned"}:
            raise InvalidEvent("A terminal goal cannot be changed.")
        if event.progress is not None and event.progress < goal.progress:
            raise InvalidEvent("Goal progress cannot move backwards.")
        status = event.status if event.status is not None else goal.status
        evidence_refs = list(dict.fromkeys([*goal.evidence_refs, *(event.evidence_refs or [])]))
        if status == "succeeded" and not evidence_refs:
            raise InvalidEvent("A succeeded goal requires evidence references.")
        goals[index] = goal.model_copy(
            update={
                "progress": event.progress if event.progress is not None else goal.progress,
                "status": status,
                "evidence_refs": evidence_refs,
                "updated_tick": state.current_tick,
                "revision": goal.revision + 1,
            }
        )
        updates: dict[str, object] = {"goals": goals}
        if status in {"succeeded", "failed", "abandoned"} and any(
            row.goal_id == goal.id and row.status == "accepted" for row in state.social_requests
        ):
            requests, relations = settle_social_request_for_goal(
                state, goal, event_id=event.event_id, goal_status=status,
            )
            updates["social_requests"] = requests
            if relations is not None:
                updates["relations"] = relations
        return _validated_state(state, updates)
    raise InvalidEvent(f"Unexpected event {event.type!r} in knowledge reducer.")
