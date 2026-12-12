"""Deterministic reducers for the small, registered core event set."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from types import SimpleNamespace
from typing import Annotated, Iterator, cast, get_args, get_origin
from uuid import UUID
from pydantic import TypeAdapter
from pydantic_core import to_json, to_jsonable_python
from ..ambient_events import AmbientEventResolvedEvent
from ..async_letters import AsyncLetterChangedEvent, AsyncLetterFollowupOpportunityScheduledEvent
from ..social_contact_settlement import SocialContactSettledEvent
from ..social_request_events import SocialRequestChangedEvent
from ..errors import InvalidEvent
from ..challenges import ChallengeResolvedEvent
from ..contests import ContestChangedEvent
from ..story_nodes import StoryMilestoneResolvedEvent
from ..npc_plan_events import NpcPlanCreatedEvent, NpcPlanRevisedEvent
from ..npc_plan_review_events import NpcPlanReviewResolvedEvent, NpcPlanReviewScheduledEvent
from ..environmental_source_events import EnvironmentalSourceAccountOpenedEvent
from ..events import parse_event
from ..family_events import KinshipLinkEndedEvent, KinshipLinkRecordedEvent
from ..occupation_events import OccupationAppointedEvent, OccupationResignedEvent
from ..occupation_death_vacancies import OccupationDeathVacanciesResolvedEvent
from ..occupation_legacy_vacancies import OccupationLegacyVacanciesResolvedEvent
from ..npc_attendance_events import (
    NpcAttendanceCancelledEvent,
    NpcAttendanceSettledEvent,
    NpcAttendanceStartedEvent,
)
from ..npc_meeting_attendance import NpcMeetingAttendanceDecisionRecordedEvent
from ..institutional_credit_events import InstitutionalCreditChangedEvent
from ..institutional_credit_extension_events import InstitutionalCreditExtensionChangedEvent
from ..institutional_treasury_reserve_events import InstitutionalTreasuryMobilizedEvent
from ..relationship_invitation_events import RelationInvitationChangedEvent
from ..private_gifts import PrivateGiftChangedEvent
from ..relationship_reflection_events import MeetingReflectionRecordedEvent
from ..relationship_partnership_events import RelationshipPartnershipChangedEvent
from ..relationship_disclosure_events import RelationshipDisclosureRecordedEvent
from ..shipment_relief_events import ShipmentReliefDistributedEvent
from ..travel_journey_events import TravelJourneyChangedEvent
from ..waypoint_opportunity_events import WaypointOpportunityDecisionRecordedEvent
from ..world_books import WorldBookImportedEvent
from ..leadership_ballot_events import LeadershipBallotChangedEvent
from ..autonomous_vacancy_events import LeadershipVacancyReviewRecordedEvent
from ..organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from ..safe_conduct_events import SafeConductChangedEvent
from ..work_shift_events import WorkShiftPaidEvent
from ..market_pricing_events import MarketPriceReviewResolvedEvent
from ..promise_events import (
    PromiseDeadlineBreachedEvent,
    PromiseItemReturnedEvent,
    PromiseReleasedEvent,
    RelationshipPromiseRecordedEvent,
)
from ..promise_trust_events import PromiseDeadlineBreachedWithTrustEvent, PromiseItemReturnedWithTrustEvent
from ..promise_late_return_event import PromiseItemReturnedLateEvent
from ..gameplay_events import (
    AuthorComponentRevisedEvent,
    BackgroundDeprivationResolvedEvent,
    BackgroundNeedsAdvancedEvent,
    BackgroundRoutineAdvancedEvent,
    CombatCoverResolvedEvent,
    ComponentReplacedEvent,
    CombatExchangeResolvedEvent,
    CombatRetreatResolvedEvent,
    DamageAppliedEvent,
    CohortMemberPromotedEvent,
    PopulationYearAdvancedEvent,
    OrganizationMembershipReviewedEvent,
    GovernanceSuccessionEvent,
    GovernanceLeadershipHandedOverEvent,
    OrganizationMemberResignedEvent,
    EntityDiscoveredEvent,
    ImprovisedCheckResolvedEvent,
    GoalCreatedEvent,
    GoalUpdatedEvent,
    InvestigationCaseOpenedEvent,
    InvestigationCaseEvidenceAttachedEvent,
    InvestigationCaseClosedEvent,
    PublicAccusationCorrectionRecordedEvent,
    AccusationRepairOfferRecordedEvent,
    AccusationRepairResolvedEvent,
    ShipmentDispatchedEvent,
    ShipmentArrivalDeliveredEvent,
    ShipmentArrivalDeferredEvent,
    ShipmentReceiptAcceptedEvent,
    ShipmentSpoilageResolvedEvent,
    HistoricalEvidenceDestroyedEvent,
    HealthRestoredEvent,
    InjuryTreatedEvent,
    LifeEndedEvent,
    PlayerCharacterContinuedEvent,
    KnowledgeAcquiredEvent,
    MarketTradeExecutedEvent,
    RelationDimensionChangedEvent,
    RelationEstablishedEvent,
    ResourceConsumedEvent,
    ResourceProducedEvent,
    ResourceAccountOpenedEvent,
    ProductionQuotaRenewedEvent,
    RenewableResourceHarvestedEvent,
    ScheduledEventCompletedEvent,
    LivingNpcActionRejectedEvent,
    MovementCompletedEvent,
)
from ..cultivation_breakthrough_events import CultivationBreakthroughResolvedEvent
from ..macro_evolution import MacroEvolutionRecordedEvent
from ..npc_simulation_tier_events import NpcSimulationTierPromotedEvent
from ..open_actions import OpenActionResolvedEvent
from ..combat_truce import CombatTruceChangedEvent
from ..models import (
    _reuse_component_parsing,
    _PARSED_COMPONENTS,
    _MAX_COMPONENT_BYTES,
    DomainEvent,
    EntityCreatedEvent,
    EntityFieldChangedEvent,
    ResourceAccount,
    ResourceTransferredEvent,
    TimeAdvancedEvent,
    WorldEntity,
    WorldState,
)


STATE_HASH_COMPATIBILITY_VERSION = 1

# Only the repository's already-validated commit/replay paths use this scope.
# Each batch starts from a detached, verified state, then validates every
# replacement and reruns all cross-record invariants after each event.
_TRUSTED_REDUCER_BATCH: ContextVar[bool] = ContextVar("trusted_reducer_batch", default=False)


def canonical_state_payload(
    state: WorldState,
    *,
    compatibility_version: int = STATE_HASH_COMPATIBILITY_VERSION,
) -> dict[str, object]:
    """Return the stable state-hash view, omitting only compatible defaults.

    Version 1 preserves hashes from saves written before NeedValue's fractional
    decay fields, cohort membership, quota-policy, ResourceAccount's finite
    source credit_limit fields, and KnowledgeRecord's typed investigation data
    existed. The
    canonical payload follows ResourceAccount's original field-presence convention;
    explicit ``credit_limit: null`` remains present for worlds already written with
    that field, while absent fields stay absent. The same canonical form is persisted
    so a fork or reopen retains the source schema's hash behavior.
    """
    return _canonical_state_payload(state, compatibility_version=compatibility_version)


def _canonical_state_payload(
    state: WorldState,
    *,
    compatibility_version: int = STATE_HASH_COMPATIBILITY_VERSION,
    excluded_fields: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Build the hash view while optionally skipping reducer-replaced fields."""
    if compatibility_version != STATE_HASH_COMPATIBILITY_VERSION:
        raise ValueError(f"Unsupported state hash compatibility version {compatibility_version}.")
    payload = cast(dict[str, object], state.model_dump(mode="json", exclude=excluded_fields))
    if not state.investigation_cases:
        payload.pop("investigation_cases", None)
    if not state.relationship_promises:
        payload.pop("relationship_promises", None)
    resources = payload.get("resources")
    if isinstance(resources, dict):
        for account_id, account_json in resources.items():
            account = state.resources.get(UUID(account_id))
            if (
                isinstance(account_json, dict)
                and account is not None
                and account.credit_limit is None
                and "credit_limit" not in account.model_fields_set
            ):
                account_json.pop("credit_limit", None)
    knowledge = payload.get("knowledge")
    if isinstance(knowledge, list):
        payload["knowledge"] = [_canonical_knowledge_record(item) for item in knowledge]
    entities = payload.get("entities")
    if isinstance(entities, dict):
        for entity in entities.values():
            if isinstance(entity, dict):
                components = entity.get("components")
                if isinstance(components, dict):
                    for component_name, value in list(components.items()):
                        components[component_name] = _canonical_component_compatibility(component_name, value)
    scheduled_events = payload.get("scheduled_events")
    if isinstance(scheduled_events, list):
        payload["scheduled_events"] = [_canonical_scheduled_event(item) for item in scheduled_events]
    return payload


def _canonical_needs_value(value: object) -> object:
    """Omit the new defaults only from typed NeedValue records."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    for key, item in list(result.items()):
        if key == "custom" and isinstance(item, dict):
            result[key] = {name: _canonical_need_value(need) for name, need in item.items()}
        elif isinstance(item, dict) and "value" in item and "critical_below" in item:
            result[key] = _canonical_need_value(item)
    return result


def _canonical_need_value(value: dict[str, object]) -> dict[str, object]:
    result = dict(value)
    if result.get("decay_remainder") == 0:
        result.pop("decay_remainder", None)
    if result.get("last_critical_damage_tick") is None:
        result.pop("last_critical_damage_tick", None)
    return result


def _canonical_component_compatibility(component_name: str | None, value: object) -> object:
    """Omit only newly introduced typed defaults from their registered components."""
    if component_name == "needs":
        return _canonical_needs_value(value)
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if component_name == "life":
        if result.get("population_group_id") is None:
            result.pop("population_group_id", None)
        if result.get("population_origin") is None:
            result.pop("population_origin", None)
    elif component_name == "personality" and result.get("locked_fields") == []:
        result.pop("locked_fields", None)
    elif component_name == "governance":
        if result.get("charter_clause_ids") == []:
            result.pop("charter_clause_ids", None)
        if result.get("membership_recruitment") == []:
            result.pop("membership_recruitment", None)
    elif component_name == "population":
        if result.get("unmodeled_headcount") is None:
            result.pop("unmodeled_headcount", None)
        if result.get("age_rates") == []:
            result.pop("age_rates", None)
        if result.get("age_cohorts") == []:
            result.pop("age_cohorts", None)
        if result.get("last_advanced_year") is None:
            result.pop("last_advanced_year", None)
        if result.get("seat_policy") is None:
            result.pop("seat_policy", None)
    elif component_name == "production" and result.get("quotas") == []:
        result.pop("quotas", None)
    elif component_name == "place" and result.get("renewable_harvests") == []:
        result.pop("renewable_harvests", None)
    elif component_name == "shipment":
        if result.get("lifecycle_version", "legacy_v1") == "legacy_v1":
            result.pop("lifecycle_version", None)
            if result.get("spoilage_schedule_id") is None:
                result.pop("spoilage_schedule_id", None)
            if result.get("spoiled_lots") == []:
                result.pop("spoiled_lots", None)
            if result.get("delivered_lots") == []:
                result.pop("delivered_lots", None)
    elif component_name == "capabilities" and result.get("combat_death_protection") is False:
        result.pop("combat_death_protection", None)
    elif component_name == "health":
        if result.get("incapacitating_injury_id") is None:
            result.pop("incapacitating_injury_id", None)
        injuries = result.get("injuries")
        if isinstance(injuries, list):
            result["injuries"] = [
                {
                    key: field
                    for key, field in item.items()
                    if key not in {"treated_event_id", "treated_tick"} or field is not None
                }
                if isinstance(item, dict) else item
                for item in injuries
            ]
    return result


def _canonical_scheduled_event(value: object) -> object:
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if result.get("repeat_ticks") is None:
        result.pop("repeat_ticks", None)
    if result.get("max_runs") == 1:
        result.pop("max_runs", None)
    if result.get("completed_runs") == 0:
        result.pop("completed_runs", None)
    return result


def _canonical_knowledge_record(value: object) -> object:
    """Omit optional investigation fields when they carry no data.

    These fields were added after persisted worlds already contained knowledge
    records. Null values have no semantics, so dropping them preserves original
    state hashes and keeps canonical reducer state stable.
    """
    if not isinstance(value, dict):
        return value
    result = dict(value)
    for key in ("fact", "assessment", "disclosure", "action_outcome"):
        if result.get(key) is None:
            result.pop(key, None)
    if result.get("disclosure_policy") == "never":
        result.pop("disclosure_policy", None)
    return result


def state_hash(state: WorldState) -> str:
    payload = canonical_state_payload(state)
    cache = _PARSED_COMPONENTS.get() if _TRUSTED_REDUCER_BATCH.get() else None
    if cache is None:
        return state_payload_hash(payload)
    # A repeated preflight and its mutation check often have identical
    # inputs. Compare every canonical byte before reusing the sorted hash.
    raw = _strict_state_json(payload)
    if cache.last_digest is not None and cache.last_digest[0] == raw:
        return cache.last_digest[1]
    digest = state_payload_hash(payload)
    cache.last_digest = (raw, digest) if len(raw) <= _MAX_COMPONENT_BYTES else None
    return digest


def state_payload_hash(payload: dict[str, object]) -> str:
    """Hash a payload already normalized by the canonical state serializer."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def state_json(state: WorldState) -> dict[str, object]:
    return canonical_state_payload(state)


def _canonical_dump_included(state: WorldState, field_name: str) -> bool:
    """Return whether the original canonical dump had this top-level field."""
    field = WorldState.model_fields.get(field_name)
    if field is None or field.exclude is True:
        return False
    value = getattr(state, field_name)
    if field.exclude_if is not None and field.exclude_if(value):
        return False
    # These compatibility omissions predate Pydantic's exclude_if support.
    if field_name in {"investigation_cases", "relationship_promises"} and not value:
        return False
    return True


def _merge_serialized_state_updates(
    state: WorldState,
    payload: dict[str, object],
    serialized_updates: dict[str, object],
) -> dict[str, object]:
    """Apply reducer replacements without changing canonical dump key order."""
    if not serialized_updates:
        return payload
    merged: dict[str, object] = {}
    for field_name in WorldState.model_fields:
        if field_name in serialized_updates:
            if _canonical_dump_included(state, field_name):
                merged[field_name] = serialized_updates[field_name]
        elif field_name in payload:
            merged[field_name] = payload[field_name]
    # dict.update appends fields absent from the old canonical payload (including
    # extra update keys) in update order. Retain that behavior without dumping
    # replaced old values just to recover their positions.
    for field_name, value in serialized_updates.items():
        if field_name not in merged:
            merged[field_name] = value
    return merged


@contextmanager
def _trusted_reducer_batch(
    state: WorldState,
    *,
    prevalidated: bool = False,
    enabled: bool = True,
    copy_input: bool = True,
) -> Iterator[WorldState]:
    """Run reducer events with incremental validation and optional ownership transfer.

    The fast path is intentionally private. ``prevalidated=True`` is reserved
    for repository code holding an integrity-checked branch projection or a
    state produced by the reducer itself. The default path fully canonicalizes
    and validates arbitrary input before entering the batch. Every event still
    validates its changed records and runs the complete cross-record invariant
    validator before its state can be observed by the next event. ``copy_input``
    defaults to an isolated deep copy; internal callers can also supply an already
    detached projection, or borrow a verified read-only snapshot for pure
    planning. Never return shared records to an extension or an API caller.
    """
    if not enabled:
        yield state
        return
    if not copy_input and not prevalidated:
        raise ValueError("An adopted reducer batch input must already be validated.")
    if prevalidated:
        working = state.model_copy(deep=True) if copy_input else state
    else:
        try:
            working = WorldState.model_validate_json(_strict_state_json(canonical_state_payload(state)))
        except MemoryError:
            raise
        except Exception as exc:
            raise InvalidEvent(str(exc)) from exc
    token = _TRUSTED_REDUCER_BATCH.set(True)
    try:
        with _reuse_component_parsing():
            yield working
    finally:
        _TRUSTED_REDUCER_BATCH.reset(token)


def _strict_state_json(payload: object) -> bytes:
    """Encode state JSON while rejecting non-finite numbers in open JSON fields."""
    encoded = to_json(payload, inf_nan_mode="constants")
    if b"NaN" in encoded or b"Infinity" in encoded:
        # The strict encoder distinguishes actual non-finite numbers from
        # quoted text that happens to contain the same characters.
        encoded = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        ).encode("utf-8")
    return encoded


@lru_cache(maxsize=128)
def _type_adapter(annotation: object) -> TypeAdapter:
    return TypeAdapter(annotation)


def _updated_member_json(field_name: str, value: object) -> object:
    payload = to_jsonable_python(value)
    if field_name == "resources" and isinstance(value, ResourceAccount) and isinstance(payload, dict):
        if value.credit_limit is None and "credit_limit" not in value.model_fields_set:
            payload.pop("credit_limit", None)
    elif field_name == "entities" and isinstance(value, WorldEntity) and isinstance(payload, dict):
        components = payload.get("components")
        if isinstance(components, dict):
            for component_name, component_value in list(components.items()):
                components[component_name] = _canonical_component_compatibility(component_name, component_value)
    elif field_name == "scheduled_events":
        payload = _canonical_scheduled_event(payload)
    elif field_name == "knowledge":
        payload = _canonical_knowledge_record(payload)
    return payload


def _validate_updated_member(field_name: str, annotation: object, value: object) -> object:
    payload = _updated_member_json(field_name, value)
    encoded = _strict_state_json(payload)
    return _type_adapter(annotation).validate_json(encoded)


def _validate_updated_field(state: WorldState, field_name: str, value: object) -> object:
    field = WorldState.model_fields.get(field_name)
    if field is None:
        raise ValueError(f"Unknown world state field: {field_name}")
    annotation = field.annotation
    origin = get_origin(annotation)
    args = get_args(annotation)
    previous = getattr(state, field_name)

    if origin is dict and len(args) == 2 and isinstance(value, dict):
        key_annotation, member_annotation = args
        key_adapter = _type_adapter(key_annotation)
        old_mapping = previous if isinstance(previous, dict) else {}
        normalized: dict[object, object] = {}
        for raw_key, member in value.items():
            key = key_adapter.validate_python(raw_key)
            old_member = old_mapping.get(key, _MISSING_STATE_MEMBER)
            normalized[key] = (
                old_member if old_member is member else
                _validate_updated_member(field_name, member_annotation, member)
            )
        container_annotation = (
            Annotated[dict[object, object], *field.metadata]
            if field.metadata else dict[object, object]
        )
        return _type_adapter(container_annotation).validate_python(normalized)

    if origin is list and len(args) == 1 and isinstance(value, list):
        (member_annotation,) = args
        available_old_members = Counter(id(member) for member in previous) if isinstance(previous, list) else Counter()
        normalized_members: list[object] = []
        for member in value:
            identity = id(member)
            if available_old_members[identity]:
                available_old_members[identity] -= 1
                normalized_members.append(member)
            else:
                normalized_members.append(_validate_updated_member(field_name, member_annotation, member))
        container_annotation = (
            Annotated[list[object], *field.metadata]
            if field.metadata else list[object]
        )
        return _type_adapter(container_annotation).validate_python(normalized_members)

    return _validate_updated_member(field_name, field.rebuild_annotation(), value)


_MISSING_STATE_MEMBER = object()


def _validated_state_incrementally(state: WorldState, updates: dict[str, object]) -> WorldState:
    try:
        validated_updates = {
            name: _validate_updated_field(state, name, value)
            for name, value in updates.items()
        }
        candidate = state.model_copy(update=validated_updates)
        # Nested records were parsed when introduced or changed. Recheck the
        # same full set of world-wide reference, ledger, timing and lifecycle
        # invariants used by the normal JSON validation path.
        candidate.validate_state_invariants(SimpleNamespace(mode="json"))
        return candidate
    except MemoryError:
        raise
    except Exception as exc:
        raise InvalidEvent(str(exc)) from exc


def _validated_state(state: WorldState, updates: dict[str, object]) -> WorldState:
    if _TRUSTED_REDUCER_BATCH.get():
        return _validated_state_incrementally(state, updates)
    # Reducers provide replacement values for updated top-level fields. Skip
    # serializing their old values; the complete merged state is still validated.
    payload = _canonical_state_payload(state, excluded_fields=frozenset(updates))
    serialized_updates = to_jsonable_python(updates)
    if isinstance(updates.get("resources"), dict) and isinstance(serialized_updates.get("resources"), dict):
        for account_id, account in updates["resources"].items():
            account_json = serialized_updates["resources"].get(str(account_id))
            if (
                isinstance(account, ResourceAccount)
                and isinstance(account_json, dict)
                and account.credit_limit is None
                and "credit_limit" not in account.model_fields_set
            ):
                account_json.pop("credit_limit", None)
    if isinstance(updates.get("entities"), dict) and isinstance(serialized_updates.get("entities"), dict):
        for entity_id, entity in updates["entities"].items():
            entity_json = serialized_updates["entities"].get(str(entity_id))
            if isinstance(entity, WorldEntity) and isinstance(entity_json, dict):
                components = entity_json.get("components")
                if isinstance(components, dict):
                    for component_name, value in list(components.items()):
                        components[component_name] = _canonical_component_compatibility(component_name, value)
    if isinstance(updates.get("scheduled_events"), list) and isinstance(serialized_updates.get("scheduled_events"), list):
        serialized_updates["scheduled_events"] = [
            _canonical_scheduled_event(item) for item in serialized_updates["scheduled_events"]
        ]
    if isinstance(updates.get("knowledge"), list) and isinstance(serialized_updates.get("knowledge"), list):
        serialized_updates["knowledge"] = [
            _canonical_knowledge_record(item) for item in serialized_updates["knowledge"]
        ]
    payload = _merge_serialized_state_updates(state, payload, serialized_updates)
    try:
        # This intermediate JSON is validated immediately and never hashed or
        # persisted. Keep the strict non-finite check even for open components.
        serialized_payload = _strict_state_json(payload)
        return WorldState.model_validate_json(serialized_payload)
    except MemoryError:
        raise
    except Exception as exc:
        raise InvalidEvent(str(exc)) from exc


def _require_location(state: WorldState, location_id: UUID) -> WorldEntity:
    location = state.entities.get(location_id)
    if location is None or location.kind not in {"location", "place"}:
        raise InvalidEvent(f"Location {location_id} does not exist or is not a location entity.")
    if location.status in {"dead", "retired"}:
        raise InvalidEvent(f"Location {location_id} is retired.")
    return location


class _RecomputedPrefix:
    """Single use inside a locked NPC batch, never across jobs or commands.

    An exact transition is already re-solved inside the transaction. Keep the
    *intermediate* states of that independent computation so the final pass
    can use each validated result once. An extra, reordered or differently
    serialized event or a different input object takes the ordinary path.
    """

    def __init__(self, state: WorldState, events):
        self.before = state
        self.after = []
        self.expected = [(type(e), e.model_dump_json()) for e in events[:32]]
        self.cursor = 0

    def remember(self, before, event, after):
        index = len(self.after)
        if (index < len(self.expected) and self.before is before
                and self.expected[index] == (type(event), event.model_dump_json())):
            self.after.append(after)
            self.before = after

    def consume(self, state, event):
        if self.cursor >= len(self.after):
            return None
        if (self.before is not state
                or self.expected[self.cursor] != (type(event), event.model_dump_json())):
            self.cursor = len(self.after)
            return None
        self.before = self.after[self.cursor]
        self.cursor += 1
        return self.before


_RECORD_PREFIX: ContextVar[_RecomputedPrefix | None] = ContextVar("recomputed_prefix", default=None)


@contextmanager
def _capture_recomputed_prefix(state, events):
    """Use only for the synchronous built-in re-solver, after lease/scope checks."""
    prefix = _RecomputedPrefix(state, events)
    token = _RECORD_PREFIX.set(prefix)
    try:
        yield prefix
    finally:
        _RECORD_PREFIX.reset(token)
        prefix.before = state


def apply_event(state: WorldState, raw_event: DomainEvent | dict[str, object]) -> WorldState:
    event = parse_event(raw_event)
    handler = _EVENT_HANDLERS.get(type(event))
    if handler is None:
        raise InvalidEvent(f"No reducer is registered for event {event.type!r}")
    result = handler(state, event)
    prefix = _RECORD_PREFIX.get()
    if prefix is not None and _TRUSTED_REDUCER_BATCH.get():
        prefix.remember(state, event, result)
    return result


# Reducer modules use the shared validation functions defined above.
from ._ledger import (
    LedgerPosting,
    ledger_postings,
    _apply_resource_flow_event,
    _validate_production_recipe,
    _ResourceFlow,
    _flow_totals,
    _validate_flow_accounts,
    validate_ledger_postings,
    _ledger_precision,
)
from ._combat import _close_combat_cover_for_encounter, reduce_combat
from ._population import (
    _apply_population_departure,
    _apply_cohort_member_promotion,
    _apply_population_year_advance,
    _apply_organization_membership_review,
    _membership_recruitment_enabled,
)
from ._background import (
    _apply_background_needs_advanced,
    _apply_background_routine_advanced,
    _apply_background_deprivation,
    _place_is_within_group,
)
from ._governance import (
    _apply_governance_succession,
    _apply_leadership_vacancy_review,
    _apply_organization_strategy_review,
    _apply_organization_member_resignation,
    _apply_governance_leadership_handover,
)
from ._production import _apply_production_quota_renewal, _apply_renewable_resource_harvest
from ._schedule import _story_resolution_updates, _apply_scheduled_event_completion
from ._trade import _apply_market_trade
from ._shipments import (
    _apply_shipment_dispatched,
    _validate_shipment_arrival_schedule,
    _apply_shipment_arrival_deferred,
    _apply_shipment_arrival_delivered,
    _apply_shipment_receipt_accepted,
    _apply_shipment_relief,
    _apply_shipment_receipt,
)
from ._spoilage import _apply_shipment_spoilage_resolved
from ._author_values import author_value_hash
from ._institutional import reduce_institutional
from ._relationships import reduce_relationships
from ._travel import reduce_travel
from ._social import reduce_social
from ._async_letters import reduce_async_letters
from ._plans import reduce_plans
from ._entities import reduce_entities
from ._open_actions import reduce_open_actions
from ._health import reduce_health
from ._macro_and_tiers import reduce_macro_and_tiers
from ._accounts import reduce_accounts
from ._authoring import reduce_authoring
from ._knowledge import reduce_knowledge
from ._investigations import reduce_investigations
from ._resources import reduce_resources

from ..constraint_events import ConstraintsRevisedEvent
from ..world_constraints import WORLD_CONSTRAINTS_METADATA_KEY


def _revise_constraints(state: WorldState, event: ConstraintsRevisedEvent) -> WorldState:
    for rule in event.rules:
        if rule.scope == "entity":
            target = state.entities.get(rule.target_entity_id)
            if target is None or target.kind not in {"character", "person", "npc", "player"}:
                raise InvalidEvent("铁律的指定角色不在此分支中。")
    metadata = dict(state.metadata)
    metadata[WORLD_CONSTRAINTS_METADATA_KEY] = [rule.model_dump(mode="json") for rule in event.rules]
    return _validated_state(state, {"metadata": metadata})


_EVENT_HANDLERS = {
    ConstraintsRevisedEvent: _revise_constraints,
    WorldBookImportedEvent: reduce_institutional,
    OccupationAppointedEvent: reduce_institutional,
    OccupationResignedEvent: reduce_institutional,
    OccupationDeathVacanciesResolvedEvent: reduce_institutional,
    OccupationLegacyVacanciesResolvedEvent: reduce_institutional,
    RelationInvitationChangedEvent: reduce_institutional,
    InstitutionalCreditChangedEvent: reduce_institutional,
    InstitutionalTreasuryMobilizedEvent: reduce_institutional,
    InstitutionalCreditExtensionChangedEvent: reduce_institutional,
    NpcMeetingAttendanceDecisionRecordedEvent: reduce_relationships,
    PrivateGiftChangedEvent: reduce_relationships,
    MeetingReflectionRecordedEvent: reduce_relationships,
    RelationshipPartnershipChangedEvent: reduce_relationships,
    RelationshipDisclosureRecordedEvent: reduce_relationships,
    ShipmentReliefDistributedEvent: reduce_travel,
    TravelJourneyChangedEvent: reduce_travel,
    WaypointOpportunityDecisionRecordedEvent: reduce_travel,
    LeadershipBallotChangedEvent: reduce_social,
    LeadershipVacancyReviewRecordedEvent: reduce_social,
    OrganizationStrategyReviewResolvedEvent: reduce_social,
    AmbientEventResolvedEvent: reduce_social,
    SocialContactSettledEvent: reduce_social,
    SocialRequestChangedEvent: reduce_social,
    AsyncLetterChangedEvent: reduce_async_letters,
    AsyncLetterFollowupOpportunityScheduledEvent: reduce_async_letters,
    SafeConductChangedEvent: reduce_plans,
    NpcPlanCreatedEvent: reduce_plans,
    NpcPlanRevisedEvent: reduce_plans,
    NpcPlanReviewScheduledEvent: reduce_plans,
    NpcPlanReviewResolvedEvent: reduce_plans,
    NpcAttendanceStartedEvent: reduce_plans,
    NpcAttendanceCancelledEvent: reduce_plans,
    NpcAttendanceSettledEvent: reduce_plans,
    WorkShiftPaidEvent: reduce_plans,
    KinshipLinkRecordedEvent: reduce_plans,
    KinshipLinkEndedEvent: reduce_plans,
    MarketPriceReviewResolvedEvent: reduce_plans,
    PromiseItemReturnedWithTrustEvent: reduce_plans,
    PromiseDeadlineBreachedWithTrustEvent: reduce_plans,
    PromiseItemReturnedLateEvent: reduce_plans,
    RelationshipPromiseRecordedEvent: reduce_plans,
    PromiseItemReturnedEvent: reduce_plans,
    PromiseReleasedEvent: reduce_plans,
    PromiseDeadlineBreachedEvent: reduce_plans,
    EntityCreatedEvent: reduce_entities,
    EntityFieldChangedEvent: reduce_entities,
    MovementCompletedEvent: reduce_entities,
    EntityDiscoveredEvent: reduce_entities,
    ImprovisedCheckResolvedEvent: reduce_open_actions,
    OpenActionResolvedEvent: reduce_open_actions,
    MacroEvolutionRecordedEvent: reduce_combat,
    CombatCoverResolvedEvent: reduce_combat,
    CombatExchangeResolvedEvent: reduce_combat,
    CombatTruceChangedEvent: reduce_combat,
    CombatRetreatResolvedEvent: reduce_combat,
    DamageAppliedEvent: reduce_health,
    InjuryTreatedEvent: reduce_health,
    HealthRestoredEvent: reduce_health,
    CultivationBreakthroughResolvedEvent: reduce_health,
    LifeEndedEvent: reduce_health,
    PlayerCharacterContinuedEvent: reduce_health,
    CohortMemberPromotedEvent: reduce_macro_and_tiers,
    PopulationYearAdvancedEvent: reduce_macro_and_tiers,
    OrganizationMembershipReviewedEvent: reduce_macro_and_tiers,
    BackgroundNeedsAdvancedEvent: reduce_macro_and_tiers,
    BackgroundRoutineAdvancedEvent: reduce_macro_and_tiers,
    BackgroundDeprivationResolvedEvent: reduce_macro_and_tiers,
    GovernanceSuccessionEvent: reduce_macro_and_tiers,
    OrganizationMemberResignedEvent: reduce_macro_and_tiers,
    GovernanceLeadershipHandedOverEvent: reduce_macro_and_tiers,
    ProductionQuotaRenewedEvent: reduce_macro_and_tiers,
    RenewableResourceHarvestedEvent: reduce_macro_and_tiers,
    ScheduledEventCompletedEvent: reduce_macro_and_tiers,
    LivingNpcActionRejectedEvent: reduce_macro_and_tiers,
    NpcSimulationTierPromotedEvent: reduce_macro_and_tiers,
    ChallengeResolvedEvent: reduce_macro_and_tiers,
    ContestChangedEvent: reduce_macro_and_tiers,
    StoryMilestoneResolvedEvent: reduce_macro_and_tiers,
    EnvironmentalSourceAccountOpenedEvent: reduce_accounts,
    ResourceAccountOpenedEvent: reduce_accounts,
    MarketTradeExecutedEvent: reduce_accounts,
    ShipmentDispatchedEvent: reduce_accounts,
    ShipmentArrivalDeliveredEvent: reduce_accounts,
    ShipmentArrivalDeferredEvent: reduce_accounts,
    ShipmentReceiptAcceptedEvent: reduce_accounts,
    ShipmentSpoilageResolvedEvent: reduce_accounts,
    HistoricalEvidenceDestroyedEvent: reduce_authoring,
    ComponentReplacedEvent: reduce_authoring,
    AuthorComponentRevisedEvent: reduce_authoring,
    KnowledgeAcquiredEvent: reduce_knowledge,
    RelationEstablishedEvent: reduce_knowledge,
    RelationDimensionChangedEvent: reduce_knowledge,
    GoalCreatedEvent: reduce_knowledge,
    GoalUpdatedEvent: reduce_knowledge,
    InvestigationCaseOpenedEvent: reduce_investigations,
    InvestigationCaseEvidenceAttachedEvent: reduce_investigations,
    InvestigationCaseClosedEvent: reduce_investigations,
    PublicAccusationCorrectionRecordedEvent: reduce_investigations,
    AccusationRepairOfferRecordedEvent: reduce_investigations,
    AccusationRepairResolvedEvent: reduce_investigations,
    ResourceConsumedEvent: reduce_resources,
    ResourceProducedEvent: reduce_resources,
    ResourceTransferredEvent: reduce_resources,
    TimeAdvancedEvent: reduce_resources,
}
