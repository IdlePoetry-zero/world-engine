"""Build one private exchange from an already adjudicated, speakable reply."""
from uuid import uuid5

from world_engine.domain.components import KnowledgeRecord, ProvenanceReference, VisibilityScope, RelationRecord
from world_engine.domain.gameplay_events import (
    KnowledgeAcquiredEvent, RelationDimensionChangedEvent, RelationEstablishedEvent,
)
from world_engine.domain.models import CommandEnvelope


def exchange_events(state, actor, target, request, version, final_utterance, directional_relations):
    memories = [
        KnowledgeAcquiredEvent(record=KnowledgeRecord(
            id=uuid5(request.request_id, str(holder)), holder_id=holder, subject_id=speaker,
            kind="memory", claim=speech, received_tick=state.current_tick,
            provenance=[ProvenanceReference(kind="observation", reference_id=str(request.request_id))],
        ))
        for holder, speaker, speech in (
            (actor.id, target.id, final_utterance),
            (target.id, actor.id, request.text[:4000]),
        )
    ]
    command = CommandEnvelope(
        command_id=request.request_id, actor_id=actor.id, idempotency_key=f"message:{request.request_id}",
        expected_state_version=version, command_type="dialogue.exchange",
        payload={"target_id": str(target.id)},
    )
    relations = []
    if state.metadata.get("social_world_v1") is True:
        from world_engine.rules.speech import build_social_familiarity_events

        reply, opening = memories
        visibility = VisibilityScope(policy="subject_ids", subject_ids=sorted((actor.id, target.id), key=str))
        opening_record = KnowledgeRecord.model_validate(opening.record.model_dump(mode="python") | {
            "owner_id": actor.id, "visibility": visibility,
        })
        reply_record = KnowledgeRecord.model_validate(reply.record.model_dump(mode="python") | {
            "owner_id": target.id, "visibility": visibility, "speech_reply_to": opening_record.id,
        })
        memories = [opening.model_copy(update={"record": opening_record}), reply.model_copy(update={"record": reply_record})]
        after_opening = state.model_copy(update={"knowledge": [*state.knowledge, opening_record]})
        relations.extend(build_social_familiarity_events(after_opening, reply_record, request.world_id))
    else:
        for memory in memories:
            holder_id, speaker_id = memory.record.holder_id, memory.record.subject_id
            relation = directional_relations[holder_id, speaker_id]
            if relation is None:
                relations.append(RelationEstablishedEvent(relation=RelationRecord(
                    id=uuid5(request.world_id, f"relation:{holder_id}:{speaker_id}"),
                    from_id=holder_id, to_id=speaker_id, dimensions={"familiarity": "1"},
                    updated_tick=state.current_tick, evidence_refs=[memory.event_id],
                )))
                continue
            familiarity = relation.dimensions.get("familiarity")
            if familiarity is None or familiarity < 100:
                relations.append(RelationDimensionChangedEvent(
                    relation_id=relation.id, dimension="familiarity", expected_previous=familiarity,
                    value=min(100, (familiarity or 0) + 1), evidence_refs=[memory.event_id],
                ))
    return command, [*memories, *relations]
