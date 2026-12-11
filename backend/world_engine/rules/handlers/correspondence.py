"""Correspondence."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid5
from world_engine.domain.components import KnowledgeRecord
from world_engine.domain.investigation import (
    WEIGH_EVIDENCE_DURATION,
    WEIGH_EVIDENCE_POLICY,
    EvidenceAssessment,
    assessment_text,
    compare_evidence_sources,
    validate_assessment_record,
)
from world_engine.domain.gameplay_events import KnowledgeAcquiredEvent, ProvenanceReference
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.async_letters import (
    AsyncLetterChangedEvent,
    plan_async_letter_followup_opportunity,
    async_letter_event_id,
    async_letter_visibility,
    create_async_letter,
)
from ..contracts import AsyncLetterIntent, RuleContext, RuleResolution, SpeakIntent, WeighEvidenceIntent
from ..speech import SpeechActionError, build_private_speech_events


class CorrespondenceHandlers:
    def _weigh_evidence(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: WeighEvidenceIntent,
        context: RuleContext,
    ) -> RuleResolution:
        duration = WEIGH_EVIDENCE_DURATION
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        try:
            finding = compare_evidence_sources(
                intent.observation_id,
                intent.claim_id,
                state.knowledge,
                actor_id=actor.id,
                at_tick=state.current_tick,
            )
        except ValueError:
            return self._rejected(
                context,
                "evidence_unavailable",
                "Choose an available observation and a distinct, independently sourced claim about the same subject and time.",
            )

        observation = next(record for record in state.knowledge if record.id == intent.observation_id)
        claim_source = next(record for record in state.knowledge if record.id == intent.claim_id)
        assert observation.fact is not None
        end_tick = state.current_tick + duration
        claim_text, message = assessment_text(observation.fact, finding)
        assessment = EvidenceAssessment(
            finding=finding,
            observation_id=observation.id,
            claim_id=claim_source.id,
            predicate=observation.fact.predicate,
            effective_tick=observation.fact.effective_tick,
        )
        assessment_record = KnowledgeRecord(
            id=self._event_id(context, "weigh_evidence.record"),
            owner_id=actor.id,
            subject_id=observation.subject_id,
            claim=claim_text,
            summary=message,
            confidence=Decimal("1"),
            source_refs=[observation.id, claim_source.id],
            received_tick=end_tick,
            kind="belief",
            assessment=assessment,
            provenance=[ProvenanceReference(kind="rule", reference_id=WEIGH_EVIDENCE_POLICY)],
            visibility={"policy": "private"},
        )
        try:
            validate_assessment_record(
                assessment_record,
                [*state.knowledge, assessment_record],
                actor_id=actor.id,
                at_tick=end_tick,
            )
        except ValueError:
            return self._rejected(context, "evidence_unavailable", "The selected sources cannot be compared safely.")

        knowledge_event = KnowledgeAcquiredEvent(
            event_id=self._event_id(context, "weigh_evidence.acquired"),
            record=assessment_record,
        )
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events: list[DomainEvent] = [knowledge_event]
        if needs_event is not None:
            events.append(needs_event)
        if deprivation is not None:
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)

        status = "partial" if deprivation is not None or life_event is not None else "succeeded"
        code = "evidence_corroborated" if finding == "corroborated" else "evidence_conflict"
        if life_event is not None:
            status, code = "partial", "lifespan_expired"
            message = "证据复核期间角色寿终；复核记录已保存。"
        elif deprivation is not None:
            status = "partial"
            message += " 复核期间还发生了生存压力，请检查角色状态。"
        return self._resolution(
            state,
            context,
            status=status,
            code=code,
            message=message,
            details={
                "finding": finding,
                "predicate": observation.fact.predicate,
                "effective_tick": observation.fact.effective_tick,
                "observation_id": str(observation.id),
                "claim_id": str(claim_source.id),
                "assessment_id": str(assessment_record.id),
            },
            elapsed_ticks=duration,
            events=events,
        )

    def _speak(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: SpeakIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            events = build_private_speech_events(state, actor, intent, context)
        except SpeechActionError as exc:
            return self._rejected(context, exc.code, exc.message)
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="private_speech_recorded",
            message="The private utterance was recorded as a memory for its named audience.",
            details={"recipient_count": len(intent.target_ids)},
            events=events,
        )

    def _letter_action_event(
        self,
        state: WorldState,
        actor: WorldEntity,
        letter_id: UUID,
        operation: str,
        *,
        reply_text: str | None,
        context: RuleContext,
        sent_tick: int,
    ) -> AsyncLetterChangedEvent:
        letter = next((item for item in state.async_letters if item.letter_id == letter_id), None)
        if letter is None or letter.recipient_id != actor.id:
            raise ValueError("the letter is not available to this recipient")
        if operation == "pickup":
            if (
                letter.delivery_method != "local_pickup" or letter.delivered_tick is not None
                or letter.delivery_place_id != actor.location_id or sent_tick < letter.sent_tick
            ):
                raise ValueError("the recipient must be present at their pending physical letter")
            event_id = async_letter_event_id(
                context.command_id, context.ruleset_version, "pickup", letter.letter_id, letter.revision,
            )
            resulting = letter.model_copy(update={
                "delivered_tick": sent_tick,
                "revision": letter.revision + 1,
                "last_event_id": event_id,
            })
            return AsyncLetterChangedEvent(
                event_id=event_id,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                actor_id=actor.id,
                operation="pickup",
                expected_revision=letter.revision,
                resulting_letter=resulting,
                visibility=async_letter_visibility(letter.sender_id, letter.recipient_id),
            )
        if letter.delivered_tick is None:
            raise ValueError("the letter is not available to this recipient")
        if operation == "read" and letter.read_tick is not None:
            raise ValueError("the letter is already read")
        if operation == "read":
            event_id = async_letter_event_id(
                context.command_id, context.ruleset_version, "read", letter.letter_id, letter.revision,
            )
            resulting = letter.model_copy(update={
                "read_tick": sent_tick,
                "revision": letter.revision + 1,
                "last_event_id": event_id,
            })
            return AsyncLetterChangedEvent(
                event_id=event_id,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                actor_id=actor.id,
                operation="read",
                expected_revision=letter.revision,
                resulting_letter=resulting,
                visibility=async_letter_visibility(letter.sender_id, letter.recipient_id),
            )
        if operation != "reply" or not isinstance(reply_text, str) or not reply_text.strip():
            raise ValueError("a reply requires private text")
        if letter.reply_letter_id is not None:
            raise ValueError("the letter already has a reply")
        origin = state.entities.get(actor.location_id) if actor.location_id is not None else None
        if origin is None or origin.kind not in {"place", "location"} or origin.status != "active":
            raise ValueError("a reply must be written at an active place")
        reply_id = uuid5(
            context.command_id,
            f"{context.ruleset_version}:async_letter.reply:{letter.letter_id}:{letter.revision}",
        )
        event_id = async_letter_event_id(
            context.command_id, context.ruleset_version, "send", reply_id, letter.revision,
        )
        reply = create_async_letter(
            state,
            letter_id=reply_id,
            event_id=event_id,
            sender_id=actor.id,
            recipient_id=letter.sender_id,
            origin_place_id=origin.id,
            text=reply_text,
            sent_tick=sent_tick,
            reply_to_letter_id=letter.letter_id,
        )
        parent_after_reply = letter.model_copy(update={
            "read_tick": letter.read_tick if letter.read_tick is not None else sent_tick,
            "reply_letter_id": reply_id,
            "revision": letter.revision + 1,
            "last_event_id": event_id,
        })
        return AsyncLetterChangedEvent(
            event_id=event_id,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            operation="send",
            expected_revision=letter.revision,
            resulting_letter=reply,
            related_letter=parent_after_reply,
            visibility=async_letter_visibility(letter.sender_id, letter.recipient_id),
        )

    def _async_letter_action(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: AsyncLetterIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            event = self._letter_action_event(
                state,
                actor,
                intent.letter_id,
                intent.operation,
                reply_text=intent.reply_text,
                context=context,
                sent_tick=state.current_tick,
            )
        except (KeyError, ValueError):
            return self._rejected(
                context,
                "async_letter_unavailable",
                "Only a letter delivered to this character can be read or answered.",
            )
        events: list[DomainEvent] = [event]
        if intent.operation in {"pickup", "reply"} and event.resulting_letter.delivered_tick is not None:
            opportunity = plan_async_letter_followup_opportunity(
                state,
                event.resulting_letter,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                delivery_event_id=event.event_id,
            )
            if opportunity is not None:
                events.append(opportunity)
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=f"async_letter_{intent.operation}",
            message=(
                "A delivered private letter was marked read." if intent.operation == "read"
                else "A private letter was picked up." if intent.operation == "pickup"
                else "A private reply was recorded under this world's delivery rules."
            ),
            details={"letter_id": str(intent.letter_id)},
            events=events,
        )
