"""Investigation."""

from __future__ import annotations

from decimal import Decimal
from world_engine.domain.components import KnowledgeRecord, RelationRecord
from world_engine.domain.adjudication import historical_evidence_digest
from world_engine.domain.investigation import (
    ASK_NPC_CLAIM_POLICY,
    FALLIBLE_CLAIM_KINDS,
    entity_visible_to_actor,
    validate_disclosure_record,
)
from world_engine.domain.investigation_cases import (
    InvestigationCaseFile,
    case_anchor_is_local_and_available,
    case_closure_outcome,
    case_definition_digest,
    case_definition_from_anchor,
    matched_case_routes,
    validate_case_assessment_access,
)
from world_engine.domain.evidence_destruction import validate_destroyable_historical_item
from world_engine.domain.errors import DomainError
from world_engine.domain.accusation_repair import (
    plan_accusation_repair_offer,
    plan_accusation_repair_resolution,
)
from world_engine.domain.public_accusation_corrections import plan_public_accusation_correction
from world_engine.domain.gameplay_events import (
    InvestigationCaseOpenedEvent,
    InvestigationCaseEvidenceAttachedEvent,
    InvestigationCaseClosedEvent,
    HistoricalEvidenceDestroyedEvent,
    KnowledgeAcquiredEvent,
    RelationDimensionChangedEvent,
    RelationEstablishedEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from ..contracts import (
    AskNpcClaimIntent,
    OpenInvestigationCaseIntent,
    AttachCaseEvidenceIntent,
    CloseInvestigationCaseIntent,
    CorrectPublicAccusationIntent,
    OfferAccusationRepairIntent,
    ResolveAccusationRepairIntent,
    DestroyHistoricalEvidenceIntent,
    RuleContext,
    RuleResolution,
)
from .shared import _observed_entities

class InvestigationHandlers:
    def _ask_npc_claim(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: AskNpcClaimIntent,
        context: RuleContext,
    ) -> RuleResolution:
        """Disclose one eligible typed claim only after an explicit ask action."""
        location_id = actor.location_id
        location = state.entities.get(location_id) if location_id is not None else None
        speaker = state.entities.get(intent.target_id)
        subject = state.entities.get(intent.subject_id)
        if (
            actor.status != "active"
            or location is None
            or location.kind not in {"place", "location"}
            or location.status != "active"
            or speaker is None
            or speaker.kind not in {"character", "person"}
            or speaker.status != "active"
            or speaker.id == actor.id
            or speaker.location_id != location_id
            or speaker.components.get("hidden") is True and speaker.id not in _observed_entities(state, actor.id)
            or subject is None
            or not entity_visible_to_actor(state, actor.id, subject.id)
        ):
            return self._rejected(
                context,
                "npc_claim_speaker_unavailable",
                "The selected person is not available to answer here.",
            )

        matching = [
            record for record in state.knowledge
            if record.holder_id == speaker.id
            and record.disclosure_policy == "if_asked"
            and record.disclosure is None
            and record.assessment is None
            and record.kind in FALLIBLE_CLAIM_KINDS
            and record.subject_id == intent.subject_id
            and record.fact is not None
            and record.fact.predicate in {"entity_status", "entity_location"}
            and (intent.predicate is None or record.fact.predicate == intent.predicate)
            and (intent.effective_tick is None or record.fact.effective_tick == intent.effective_tick)
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
            and record.visibility.policy == "private"
            and not record.visibility.subject_ids
        ]
        # Do not distinguish an absent claim from a hidden or ambiguous one.
        if len(matching) != 1:
            return self._rejected(
                context,
                "npc_claim_unavailable",
                "That person cannot provide one eligible claim for the requested subject and scope.",
            )

        source = matching[0]
        disclosed = KnowledgeRecord(
            id=self._event_id(context, "ask_npc_claim.disclosed_record"),
            owner_id=actor.id,
            subject_id=source.subject_id,
            claim=source.claim,
            summary=source.summary,
            confidence=source.confidence,
            source_refs=[source.id],
            source_event_id=source.source_event_id,
            provenance=source.provenance,
            received_tick=state.current_tick,
            valid_from_tick=source.valid_from_tick,
            kind=source.kind,
            fact=source.fact,
            disclosure={
                "source_record_id": str(source.id),
                "speaker_id": str(speaker.id),
                "recipient_id": str(actor.id),
                "location_id": str(location_id),
                "disclosed_tick": state.current_tick,
                "policy_version": ASK_NPC_CLAIM_POLICY,
            },
            visibility={"policy": "private"},
        )
        try:
            validate_disclosure_record(disclosed, state)
        except ValueError:
            return self._rejected(
                context,
                "npc_claim_unavailable",
                "That person cannot provide one eligible claim for the requested subject and scope.",
            )
        event = KnowledgeAcquiredEvent(
            event_id=self._event_id(context, "ask_npc_claim.acquired"),
            record=disclosed,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="npc_claim_disclosed",
            message="The person shared one authorized claim without changing the claim's factual effective tick.",
            details={
                "disclosed_record_id": str(disclosed.id),
                "speaker_id": str(speaker.id),
                "source_record_id": str(source.id),
                "subject_id": str(source.subject_id),
                "predicate": source.fact.predicate,
                "effective_tick": source.fact.effective_tick,
            },
            events=[event],
        )

    def _open_investigation_case(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: OpenInvestigationCaseIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if not case_anchor_is_local_and_available(state, actor.id, intent.anchor_id):
            return self._rejected(
                context,
                "investigation_case_anchor_unavailable",
                "The case anchor is not available at the character's current location.",
            )
        anchor = state.entities[intent.anchor_id]
        try:
            definition = case_definition_from_anchor(anchor)
            definition_hash = case_definition_digest(definition)
        except Exception:
            return self._rejected(
                context,
                "investigation_case_definition_invalid",
                "The authored case definition is unavailable.",
            )
        if any(item.owner_id == actor.id and item.case_id == definition.case_id for item in state.investigation_cases):
            return self._rejected(
                context,
                "investigation_case_already_opened",
                "This character already has a file for that case.",
            )
        case_file = InvestigationCaseFile(
            id=self._event_id(context, "investigation_case.file"),
            case_id=definition.case_id,
            anchor_id=anchor.id,
            owner_id=actor.id,
            definition_hash=definition_hash,
            title=definition.title,
            brief=definition.brief,
            opened_tick=state.current_tick,
            updated_tick=state.current_tick,
        )
        event = InvestigationCaseOpenedEvent(
            event_id=self._event_id(context, "investigation_case.opened"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            case_file=case_file,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="investigation_case_opened",
            message="已建立这宗调查的私人档案。",
            details={"case_file_id": str(case_file.id)},
            events=[event],
        )

    def _attach_case_evidence(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: AttachCaseEvidenceIntent,
        context: RuleContext,
    ) -> RuleResolution:
        case_file = next((item for item in state.investigation_cases if item.id == intent.case_file_id), None)
        if case_file is None or case_file.owner_id != actor.id or case_file.status != "open":
            return self._rejected(context, "investigation_case_file_unavailable", "That open case file is unavailable.")
        anchor = state.entities.get(case_file.anchor_id)
        try:
            definition = case_definition_from_anchor(anchor) if anchor is not None else None
        except Exception:
            definition = None
        if definition is None or definition.case_id != case_file.case_id or case_definition_digest(definition) != case_file.definition_hash:
            return self._rejected(
                context,
                "investigation_case_definition_changed",
                "The authored case rules changed after this file was opened.",
            )
        record = next((item for item in state.knowledge if item.id == intent.assessment_id), None)
        if (
            record is None or record.owner_id != actor.id or record.holder_id is not None
            or record.assessment is None or record.visibility.policy != "private"
            or intent.assessment_id in case_file.evidence_refs
        ):
            return self._rejected(
                context,
                "investigation_case_assessment_unavailable",
                "Choose an available private evidence assessment that is not already in this file.",
            )
        try:
            validate_case_assessment_access(
                record, state.knowledge, actor_id=actor.id, at_tick=state.current_tick,
            )
        except ValueError:
            return self._rejected(
                context,
                "investigation_case_assessment_invalid",
                "That evidence assessment no longer has a valid source chain.",
            )
        event = InvestigationCaseEvidenceAttachedEvent(
            event_id=self._event_id(context, "investigation_case.evidence_attached"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            case_file_id=case_file.id,
            expected_revision=case_file.revision,
            assessment_id=record.id,
            updated_tick=state.current_tick,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="case_evidence_attached",
            message="已将这条证据复核记录加入私人档案。",
            details={"case_file_id": str(case_file.id), "assessment_id": str(record.id)},
            events=[event],
        )

    def _accusation_repair(
        self, state: WorldState, action: OfferAccusationRepairIntent | ResolveAccusationRepairIntent,
        context: RuleContext,
    ) -> RuleResolution:
        provenance = dict(world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                          ruleset_version=context.ruleset_version, actor_id=context.actor_id)
        try:
            if isinstance(action, OfferAccusationRepairIntent):
                offer = plan_accusation_repair_offer(
                    state, **provenance, correction_event_id=action.correction_event_id, statement=action.statement,
                )
                events: list[DomainEvent] = [offer]
            else:
                response, relation = plan_accusation_repair_resolution(
                    state, **provenance, offer_id=action.offer_id, expected_revision=action.expected_revision,
                    operation=action.operation, requested_by=context.accusation_repair_requested_by,
                    trust_proof=context.accusation_repair_trust_proof,
                    key_review=context.accusation_repair_key_review,
                )
                events = [response] if relation is None else [response, relation]
        except DomainError:
            return self._rejected(context, "accusation_repair_unavailable", "This repair action is unavailable here.")
        return self._resolution(state, context, status="succeeded", code="accusation_repair_recorded",
                                message="The repair action was recorded.", events=events)

    def _correct_public_accusation(
        self, state: WorldState, actor: WorldEntity, intent: CorrectPublicAccusationIntent, context: RuleContext,
    ) -> RuleResolution:
        try:
            event = plan_public_accusation_correction(
                state, world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                ruleset_version=context.ruleset_version, actor_id=actor.id, case_file_id=intent.case_file_id,
                expected_revision=intent.expected_revision, source_closure_event_id=intent.source_closure_event_id,
            )
        except DomainError:
            return self._rejected(context, "public_accusation_correction_unavailable", "That accusation cannot be corrected here.")
        return self._resolution(
            state, context, status="succeeded", code="public_accusation_corrected",
            message="You publicly corrected the earlier accusation.", events=[event],
        )

    def _close_investigation_case(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: CloseInvestigationCaseIntent,
        context: RuleContext,
    ) -> RuleResolution:
        case_file = next((item for item in state.investigation_cases if item.id == intent.case_file_id), None)
        if case_file is None or case_file.owner_id != actor.id or case_file.status != "open":
            return self._rejected(context, "investigation_case_file_unavailable", "That open case file is unavailable.")
        anchor = state.entities.get(case_file.anchor_id)
        try:
            definition = case_definition_from_anchor(anchor) if anchor is not None else None
        except Exception:
            definition = None
        if definition is None or definition.case_id != case_file.case_id or case_definition_digest(definition) != case_file.definition_hash:
            return self._rejected(
                context,
                "investigation_case_definition_changed",
                "The authored case rules changed after this file was opened.",
            )
        suspect = state.entities.get(intent.suspect_id) if intent.suspect_id is not None else None
        if intent.suspect_id is not None and (
            suspect is None or suspect.kind not in {"character", "person"}
            or suspect.id == actor.id or not entity_visible_to_actor(state, actor.id, suspect.id)
        ):
            return self._rejected(
                context,
                "investigation_case_suspect_unavailable",
                "The selected person is not currently known to this character.",
            )
        routes = matched_case_routes(
            definition, case_file, state.knowledge, actor_id=actor.id, at_tick=state.current_tick,
        )
        outcome = case_closure_outcome(intent.suspect_id, routes)
        if intent.public_accusation:
            if (
                suspect is None or suspect.status != "active" or actor.location_id is None
                or suspect.location_id != actor.location_id
                or not any(route.suspect_id == suspect.id for route in routes)
            ):
                return self._rejected(
                    context,
                    "public_case_accusation_unavailable",
                    "A public accusation requires a present person and an applicable filed evidence route.",
                )
        event = InvestigationCaseClosedEvent(
            event_id=self._event_id(context, "investigation_case.closed"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            case_file_id=case_file.id,
            expected_revision=case_file.revision,
            suspect_id=intent.suspect_id,
            public_accusation=intent.public_accusation,
            outcome=outcome,
            closed_tick=state.current_tick,
        )
        events: list[DomainEvent] = [event]
        relation_effect_applied = False
        if outcome == "disconfirmed" and intent.public_accusation and suspect is not None and definition.wrong_suspect_effect is not None:
            relation = next((
                item for item in state.relations
                if item.from_id == suspect.id and item.to_id == actor.id
            ), None)
            if sum(item.from_id == suspect.id and item.to_id == actor.id for item in state.relations) > 1:
                return self._rejected(context, "case_relation_ambiguous", "The directed relationship for this consequence is ambiguous.")
            effect = definition.wrong_suspect_effect
            current = relation.dimensions.get(effect.dimension) if relation is not None else None
            previous_value = current if current is not None else Decimal("0")
            value = min(Decimal("100"), max(Decimal("-100"), previous_value + Decimal(effect.delta)))
            if value != previous_value:
                participant_ids = sorted({str(actor.id), str(suspect.id)})
                relation_event_id = self._event_id(context, "investigation_case.wrong_suspect_relation.event")
                relation_visibility = {"policy": "subject_ids", "subject_ids": participant_ids}
                if relation is None:
                    events.append(RelationEstablishedEvent(
                        event_id=relation_event_id,
                        relation=RelationRecord(
                            id=self._event_id(context, "investigation_case.wrong_suspect_relation"),
                            from_id=suspect.id,
                            to_id=actor.id,
                            dimensions={effect.dimension: value},
                            evidence_refs=[event.event_id],
                            updated_tick=state.current_tick,
                            visibility=relation_visibility,
                        ),
                        visibility=relation_visibility,
                    ))
                else:
                    events.append(RelationDimensionChangedEvent(
                        event_id=relation_event_id,
                        relation_id=relation.id,
                        dimension=effect.dimension,
                        expected_previous=current,
                        value=value,
                        evidence_refs=[event.event_id],
                        visibility=relation_visibility,
                    ))
                relation_effect_applied = True
        messages = {
            "supported": "档案中的独立证据路线支持你的判断。",
            "disconfirmed": "档案中的证据路线排除了你选定的嫌疑人。",
            "contested": "档案中的证据路线对该嫌疑人相互冲突，结论仍有争议。",
            "unresolved": "档案已结案，但现有记录不足以支持或排除这一判断。",
        }
        message = messages[outcome]
        if intent.public_accusation:
            message = "你已当面公开提出这一指认。" + message
            if relation_effect_applied:
                message += " 对方对你的看法也按案件规则发生了变化。"
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=f"case_{outcome}",
            message=message,
            details={
                "case_file_id": str(case_file.id),
                "outcome": outcome,
                "suspect_id": str(intent.suspect_id) if intent.suspect_id is not None else None,
                "public_accusation": intent.public_accusation,
                "relation_effect_applied": relation_effect_applied,
            },
            events=events,
        )

    def _destroy_historical_evidence(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: DestroyHistoricalEvidenceIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            target, artifact, location_id = validate_destroyable_historical_item(
                state, actor_id=actor.id, target_id=intent.target_id,
            )
        except ValueError:
            return self._rejected(
                context,
                "historical_evidence_unavailable",
                "这件材料当前不可销毁。",
            )
        event = HistoricalEvidenceDestroyedEvent(
            event_id=self._event_id(context, "historical_evidence.destroyed"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            target_id=target.id,
            location_id=location_id,
            historical_evidence_id=artifact.evidence_id,
            historical_evidence_hash=historical_evidence_digest(artifact),
            destroyed_tick=state.current_tick,
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="historical_evidence_destroyed",
            message="已销毁现场的历史材料；已经取得的抄录和个人记录不受影响。",
            details={"target_id": str(target.id)},
            events=[event],
        )
