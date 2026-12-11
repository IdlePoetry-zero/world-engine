"""Institutional."""

from __future__ import annotations

from ..errors import InvalidEvent
from ..npc_commitments import update_npc_meeting_commitment
from ..occupation_events import OccupationAppointedEvent, OccupationResignedEvent
from ..occupation_death_vacancies import (
    OccupationDeathVacanciesResolvedEvent,
    OccupationDeathVacancyError,
    apply_occupation_death_vacancies,
)
from ..occupation_legacy_vacancies import (
    OccupationLegacyVacanciesResolvedEvent,
    OccupationLegacyVacancyError,
    apply_legacy_occupation_vacancies,
)
from ..occupation_settlement import apply_occupation_change
from ..institutional_credit import InstitutionalCreditError
from ..institutional_credit_events import InstitutionalCreditChangedEvent
from ..institutional_credit_state import apply_institutional_credit_event
from ..institutional_credit_extension_events import InstitutionalCreditExtensionChangedEvent
from ..institutional_credit_extension_state import apply_credit_extension_event
from ..institutional_treasury_reserve import apply_reserve_mobilization
from ..institutional_treasury_reserve_events import InstitutionalTreasuryMobilizedEvent
from ..relationship_invitation_events import RelationInvitationChangedEvent
from ..world_books import WorldBookImportedEvent
from ..relationship_invitation_state import apply_relationship_invitation
from ..models import DomainEvent, WorldState
from . import _validated_state

def reduce_institutional(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, WorldBookImportedEvent):
        if len(state.world_book_entries) + len(event.entries) > 512:
            raise InvalidEvent("A world cannot contain more than 512 world book entries.")
        existing_ids = {entry.entry_id for entry in state.world_book_entries}
        imported_ids = [entry.entry_id for entry in event.entries]
        if len(imported_ids) != len(set(imported_ids)) or existing_ids.intersection(imported_ids):
            raise InvalidEvent("World book import entries must have distinct, previously unused IDs.")
        return _validated_state(state, {"world_book_entries": [*state.world_book_entries, *event.entries]})
    if isinstance(event, (OccupationAppointedEvent, OccupationResignedEvent)):
        return _validated_state(state, {"work_assignments": apply_occupation_change(state, event)})
    if isinstance(event, OccupationDeathVacanciesResolvedEvent):
        if event.effective_tick != state.current_tick:
            raise InvalidEvent("Occupation death vacancies must close at the current world tick.")
        for row in event.closures:
            worker = state.entities.get(row.actor_id)
            if worker is None or worker.kind not in {"character", "person"} or worker.status != "dead":
                raise InvalidEvent("Employment vacancies require a newly dead assignment holder.")
        terminal_events = {row.actor_id: row.terminal_event_id for row in event.closures}
        try:
            assignments = apply_occupation_death_vacancies(
                state.work_assignments,
                event,
                terminal_transition_event_by_actor=terminal_events,
                current_tick=state.current_tick,
            )
        except OccupationDeathVacancyError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, {"work_assignments": assignments})
    if isinstance(event, OccupationLegacyVacanciesResolvedEvent):
        try:
            assignments = apply_legacy_occupation_vacancies(state, event)
        except OccupationLegacyVacancyError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, {"work_assignments": assignments})
    if isinstance(event, RelationInvitationChangedEvent):
        updated = _validated_state(state, {"relationship_invitations": apply_relationship_invitation(state, event)})
        return update_npc_meeting_commitment(updated, event)
    if isinstance(event, InstitutionalCreditChangedEvent):
        try:
            patches = apply_institutional_credit_event(state, event)
        except InstitutionalCreditError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, patches)
    if isinstance(event, InstitutionalTreasuryMobilizedEvent):
        try:
            resources = apply_reserve_mobilization(state, event)
        except InstitutionalCreditError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, {"resources": resources})
    if isinstance(event, InstitutionalCreditExtensionChangedEvent):
        try:
            changes = apply_credit_extension_event(state, event)
        except InstitutionalCreditError as exc:
            raise InvalidEvent(str(exc)) from exc
        return _validated_state(state, changes)
    raise InvalidEvent(f"Unexpected event {event.type!r} in institutional reducer.")
