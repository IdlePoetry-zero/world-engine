"""Investigations."""

from __future__ import annotations

from ..errors import InvalidEvent
from ..gameplay_events import (
    InvestigationCaseOpenedEvent,
    InvestigationCaseEvidenceAttachedEvent,
    InvestigationCaseClosedEvent,
    PublicAccusationCorrectionRecordedEvent,
    AccusationRepairOfferRecordedEvent,
    AccusationRepairResolvedEvent,
)
from ..investigation import entity_visible_to_actor
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_investigations(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, InvestigationCaseOpenedEvent):
        case_file = event.case_file
        anchor = state.entities.get(case_file.anchor_id)
        if (
            event.actor_id != case_file.owner_id
            or case_file.opened_tick != state.current_tick
            or anchor is None
            or anchor.kind != "item"
        ):
            raise InvalidEvent("Investigation case opening does not match the current actor, tick, and item anchor.")
        if any(item.id == case_file.id for item in state.investigation_cases):
            raise InvalidEvent("Investigation case file ID already exists.")
        if any(item.owner_id == case_file.owner_id and item.case_id == case_file.case_id
               for item in state.investigation_cases):
            raise InvalidEvent("This actor already has a file for the authored investigation case.")
        return _validated_state(state, {"investigation_cases": [*state.investigation_cases, case_file]})

    if isinstance(event, InvestigationCaseEvidenceAttachedEvent):
        files = list(state.investigation_cases)
        index = next((i for i, item in enumerate(files) if item.id == event.case_file_id), None)
        if index is None:
            raise InvalidEvent("Investigation case file does not exist.")
        case_file = files[index]
        assessment = next((record for record in state.knowledge if record.id == event.assessment_id), None)
        if (
            event.actor_id != case_file.owner_id
            or case_file.status != "open"
            or case_file.revision != event.expected_revision
            or event.updated_tick != state.current_tick
            or event.assessment_id in case_file.evidence_refs
            or assessment is None
            or assessment.owner_id != case_file.owner_id
            or assessment.holder_id is not None
            or assessment.assessment is None
        ):
            raise InvalidEvent("Case evidence attachment is stale, unavailable, or already recorded.")
        files[index] = case_file.model_copy(update={
            "evidence_refs": [*case_file.evidence_refs, event.assessment_id],
            "revision": case_file.revision + 1,
            "updated_tick": state.current_tick,
        })
        return _validated_state(state, {"investigation_cases": files})

    if isinstance(event, InvestigationCaseClosedEvent):
        files = list(state.investigation_cases)
        index = next((i for i, item in enumerate(files) if item.id == event.case_file_id), None)
        if index is None:
            raise InvalidEvent("Investigation case file does not exist.")
        case_file = files[index]
        if (
            event.actor_id != case_file.owner_id
            or case_file.status != "open"
            or case_file.revision != event.expected_revision
            or event.closed_tick != state.current_tick
        ):
            raise InvalidEvent("Investigation case closure is stale or does not match the current actor and tick.")
        files[index] = case_file.model_copy(update={
            "status": "closed",
            "revision": case_file.revision + 1,
            "updated_tick": event.closed_tick,
            "closed_tick": event.closed_tick,
            "outcome": event.outcome,
            "suspect_id": event.suspect_id,
            "public_accusation": event.public_accusation,
        })
        return _validated_state(state, {"investigation_cases": files})

    if isinstance(event, PublicAccusationCorrectionRecordedEvent):
        record = event.record
        case_file = next((item for item in state.investigation_cases if item.id == record.case_file_id), None)
        actor = state.entities.get(record.actor_id)
        suspect = state.entities.get(record.suspect_id)
        location = state.entities.get(record.location_id)
        if (
            record.actor_id != event.actor_id
            or record.event_id != event.event_id
            or record.corrected_tick != state.current_tick
            or record.source_closure_event_id == event.event_id
            or case_file is None
            or case_file.owner_id != record.actor_id
            or case_file.status != "closed"
            or case_file.outcome != "disconfirmed"
            or not case_file.public_accusation
            or case_file.suspect_id != record.suspect_id
            or case_file.revision != record.expected_revision
            or case_file.closed_tick is None
            or case_file.closed_tick > record.corrected_tick
            or actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or suspect is None or suspect.kind not in {"character", "person"} or suspect.status != "active"
            or actor.location_id is None
            or actor.location_id != suspect.location_id
            or actor.location_id != record.location_id
            or location is None or location.kind not in {"place", "location"} or location.status != "active"
            or not entity_visible_to_actor(state, record.actor_id, record.suspect_id)
        ):
            raise InvalidEvent("Public accusation correction is unavailable.")
        if any(item.case_file_id == record.case_file_id for item in state.public_accusation_corrections):
            raise InvalidEvent("Public accusation correction is unavailable.")
        return _validated_state(state, {
            "public_accusation_corrections": [*state.public_accusation_corrections, record],
        })

    if isinstance(event, AccusationRepairOfferRecordedEvent):
        record = event.record
        correction = next((
            item for item in state.public_accusation_corrections
            if item.event_id == record.correction_event_id
        ), None)
        case_file = next((item for item in state.investigation_cases if item.id == record.case_file_id), None)
        actor = state.entities.get(record.accuser_id)
        suspect = state.entities.get(record.suspect_id)
        location = state.entities.get(actor.location_id) if actor is not None and actor.location_id is not None else None
        if (
            record.offer_id != event.event_id
            or event.actor_id != record.accuser_id
            or record.offered_tick != state.current_tick
            or record.updated_tick != state.current_tick
            or record.revision != 1
            or record.status != "pending"
            or record.last_operation is not None
            or correction is None
            or correction.actor_id != record.accuser_id
            or correction.suspect_id != record.suspect_id
            or correction.case_file_id != record.case_file_id
            or correction.expected_revision != record.case_revision
            or correction.source_closure_event_id != record.source_closure_event_id
            or correction.corrected_tick > record.offered_tick
            or case_file is None
            or case_file.owner_id != record.accuser_id
            or case_file.status != "closed"
            or case_file.outcome != "disconfirmed"
            or not case_file.public_accusation
            or case_file.suspect_id != record.suspect_id
            or case_file.revision != record.case_revision
            or any(item.correction_event_id == record.correction_event_id for item in state.accusation_repair_offers)
            or actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or suspect is None or suspect.kind not in {"character", "person"} or suspect.status != "active"
            or actor.location_id is None
            or actor.location_id != suspect.location_id
            or location is None or location.kind not in {"place", "location"} or location.status != "active"
            or not entity_visible_to_actor(state, record.accuser_id, record.suspect_id)
        ):
            raise InvalidEvent("Accusation repair is unavailable.")
        return _validated_state(state, {
            "accusation_repair_offers": [*state.accusation_repair_offers, record],
        })

    if isinstance(event, AccusationRepairResolvedEvent):
        updated = event.resulting_offer
        offers = list(state.accusation_repair_offers)
        index = next((i for i, item in enumerate(offers) if item.offer_id == updated.offer_id), None)
        if index is None:
            raise InvalidEvent("Accusation repair is unavailable.")
        current = offers[index]
        accuser = state.entities.get(current.accuser_id)
        suspect = state.entities.get(current.suspect_id)
        if (
            current.status != "pending"
            or event.actor_id != current.suspect_id
            or accuser is None or accuser.kind not in {"character", "person"} or accuser.status != "active"
            or suspect is None or suspect.kind not in {"character", "person"} or suspect.status != "active"
            or event.expected_revision != current.revision
            or updated.offer_id != current.offer_id
            or updated.correction_event_id != current.correction_event_id
            or updated.source_closure_event_id != current.source_closure_event_id
            or updated.case_file_id != current.case_file_id
            or updated.case_revision != current.case_revision
            or updated.accuser_id != current.accuser_id
            or updated.suspect_id != current.suspect_id
            or updated.statement != current.statement
            or updated.offered_tick != current.offered_tick
            or updated.revision != current.revision + 1
            or updated.updated_tick != state.current_tick
            or updated.status != {"accept": "accepted", "decline": "declined", "defer": "pending"}[event.operation]
            or updated.last_operation != event.operation
            or event.requested_by is not None and event.requested_by != current.accuser_id
        ):
            raise InvalidEvent("Accusation repair is unavailable.")
        offers[index] = updated
        return _validated_state(state, {"accusation_repair_offers": offers})
    raise InvalidEvent(f"Unexpected event {event.type!r} in investigations reducer.")
