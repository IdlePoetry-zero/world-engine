"""Build an author-only, read-only activity audit from an isolated simulation run.

The report summarizes committed ledger evidence for each autonomous person and
organization. It does not call a model or change the run database. Incomplete
runs are allowed, but every output labels the sampled year as partial.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Iterable, Mapping
from urllib.parse import quote
from uuid import UUID, uuid5

from sqlalchemy import create_engine


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from world_engine.application.autonomy_coverage import aggregate_autonomy_coverage  # noqa: E402
from world_engine.domain.models import AccessScope  # noqa: E402
from world_engine.storage.repository import WorldRepository  # noqa: E402


DEFAULT_MAX_EVENTS = 250_000
HARD_MAX_EVENTS = 2_000_000
MAX_SCHEDULE_OCCURRENCES = 100_000
MAX_EXAMPLES_PER_SUBJECT = 5
MAX_REPETITION_ROWS = 12
MAX_TEMPORAL_ASSOCIATIONS = 2
TEMPORAL_ASSOCIATION_TICKS = 30 * 86_400
_SAFE_REASON_CODE = re.compile(r"[a-z][a-z0-9_.-]{0,79}\Z")

_ROUTINE_TYPES = frozenset({
    "core.background_routine_advanced.v1",
    "core.background_needs_advanced.v1",
})
_CHOICE_TYPES = frozenset({
    "core.npc_plan_created.v1",
    "core.npc_plan_revised.v1",
    "core.npc_plan_review_resolved.v1",
    "core.organization_strategy_review_resolved.v1",
    "core.organization_membership_reviewed.v1",
    "core.npc_meeting_attendance_decision_recorded.v1",
    "core.waypoint_opportunity_decision_recorded.v1",
})
_ACTION_TYPES = frozenset({
    "core.npc_attendance_settled.v1",
    "core.work_shift_paid.v1",
    "core.market_trade_executed.v1",
    "core.movement_completed.v1",
    "core.challenge_resolved.v1",
    "core.improvised_check_resolved.v1",
    "core.cultivation_breakthrough_resolved.v1",
    "core.combat_exchange_resolved.v1",
    "core.combat_retreat_resolved.v1",
    "core.investigation_case_opened.v1",
    "core.investigation_case_evidence_attached.v1",
    "core.investigation_case_closed.v1",
})
_RELATIONSHIP_TYPES = frozenset({
    "core.relation_established.v1",
    "core.relation_dimension_changed.v1",
    "core.social_contact_settled.v1",
})
_STORY_TYPES = frozenset({"core.story_milestone_resolved.v1"})
_EFFECT_TYPES = frozenset({
    "core.entity_field_changed.v1",
    "core.component_replaced.v1",
    "core.life_ended.v1",
    "core.damage_applied.v1",
    "core.health_restored.v1",
    "core.injury_treated.v1",
    "core.goal_created.v1",
    "core.goal_updated.v1",
    "core.organization_member_resigned.v1",
    "core.governance_succession.v1",
    "core.governance_leadership_handed_over.v1",
    "core.institutional_credit_changed.v1",
    "core.institutional_credit_extension_changed.v1",
    "core.institutional_treasury_mobilized.v1",
})
_REVIEW_HANDLERS = {
    "npc.goal_review": "actor_id",
    "organization.strategy_review": "organization_id",
}
_AMBIENT_EVENT = "core.ambient_event_resolved.v1"
_KNOWLEDGE_EVENT = "core.knowledge_acquired.v1"
_RELATION_ESTABLISHED = "core.relation_established.v1"
_RELATION_CHANGED = "core.relation_dimension_changed.v1"
_TYPED_SOURCE_REFERENCE_KEYS = frozenset({
    "causation_ids", "source_refs", "source_event_id", "evidence_refs", "evidence_id",
    "speech_memory_id", "topic_record_id", "goal_id",
})


def _json_value(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _as_id(value: object) -> str:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            return ""
    return ""


def _tick(value: object, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"evidence field {name!r} must be an integer tick") from exc


def _readonly_repository(database_path: Path) -> tuple[WorldRepository, Any]:
    """Create a SQLite engine whose URI itself forbids writes."""
    if not database_path.is_file():
        raise ValueError(f"run database not found: {database_path}")
    encoded = quote(database_path.resolve().as_posix(), safe="/:\\")
    sqlite_uri = f"file:{encoded}?mode=ro"

    def connect_readonly() -> sqlite3.Connection:
        connection = sqlite3.connect(sqlite_uri, uri=True, timeout=30.0, check_same_thread=False)
        connection.execute("PRAGMA query_only=ON")
        return connection

    engine = create_engine("sqlite+pysqlite://", creator=connect_readonly, pool_pre_ping=True)
    return WorldRepository(engine), engine


def _read_events(
    repository: WorldRepository,
    scope: AccessScope,
    world_id: UUID,
    branch_id: UUID,
    *,
    after_sequence: int,
    through_sequence: int,
    through_tick: int,
    max_events: int,
) -> tuple[list[Any], int]:
    events = []
    cursor = after_sequence
    selected_sequence = after_sequence
    while cursor < through_sequence:
        page = repository.list_events(
            scope, world_id, branch_id, after_seq=cursor, limit=500,
        )
        if not page.events:
            break
        for event in page.events:
            if event.sequence > through_sequence or event.tick > through_tick:
                break
            events.append(event)
            selected_sequence = event.sequence
            if len(events) > max_events:
                raise ValueError(
                    f"event limit exceeded ({max_events:,}); choose a shorter year window or raise --max-events"
                )
        if page.next_cursor <= cursor:
            raise ValueError("ledger pagination did not advance; refusing an unbounded read")
        if any(event.tick > through_tick for event in page.events):
            break
        cursor = page.next_cursor
    return events, selected_sequence


def _event_person_ids(event: Any, known_ids: set[str]) -> set[str]:
    """Identify only subjects named in event fields used by coverage semantics."""
    event_type = event.type
    payload = event.payload or {}
    found: set[str] = set()

    def add(value: object) -> None:
        candidate = _as_id(value)
        if candidate in known_ids:
            found.add(candidate)

    def add_keys(source: Mapping[str, Any], keys: Iterable[str]) -> None:
        for key in keys:
            add(source.get(key))

    if event_type in _ROUTINE_TYPES:
        for agent in payload.get("expected_agents", ()):
            if isinstance(agent, Mapping):
                add(agent.get("entity_id"))
        return found
    if event_type == "core.social_contact_settled.v1":
        for choice in payload.get("choices", ()):
            opportunity = choice.get("opportunity", {}) if isinstance(choice, Mapping) else {}
            if isinstance(opportunity, Mapping):
                for participant in opportunity.get("participant_ids", ()):
                    add(participant)
        for effect in payload.get("relationship_effects", ()):
            if isinstance(effect, Mapping):
                add_keys(effect, ("from_id", "to_id"))
        return found

    add_keys(payload, (
        "actor_id", "entity_id", "subject_id", "target_id", "person_id", "worker_id",
        "member_id", "from_id", "to_id", "previous_player_id", "new_player_id",
        "victim_id", "owner_actor_id", "counterparty_id", "initiator_id", "organization_id",
        "authorized_actor_id",
    ))
    for participant in payload.get("participant_ids", ()):
        add(participant)
    for key in ("attendance", "plan", "record", "review", "milestone"):
        nested = payload.get(key)
        if isinstance(nested, Mapping):
            add_keys(nested, (
                "actor_id", "entity_id", "organization_id", "authorized_actor_id", "owner_id",
                "holder_id", "from_id", "to_id",
            ))
            milestone = nested.get("arrival_actor_ids", ())
            for participant in milestone:
                add(participant)
            for organization in nested.get("organizations", ()):
                if isinstance(organization, Mapping):
                    add(organization.get("organization_id"))
    if event_type in _ACTION_TYPES or event_type in _CHOICE_TYPES:
        add(event.actor_id)
    return found


def _event_category(event: Any) -> str | None:
    if event.type in _CHOICE_TYPES:
        return "choice"
    if event.type == "core.travel_journey_changed.v1":
        journey = (event.payload or {}).get("journey") or {}
        operation = journey.get("operation") if isinstance(journey, Mapping) else None
        operation = operation or (event.payload or {}).get("operation")
        return "committed_act" if operation == "depart" else "effect"
    if event.type in _ACTION_TYPES:
        return "committed_act"
    if event.type in _RELATIONSHIP_TYPES:
        if event.type != "core.social_contact_settled.v1" or event.payload.get("relationship_effects"):
            return "relationship"
    if event.type in _STORY_TYPES:
        return "story"
    if event.type in _EFFECT_TYPES:
        return "effect"
    return None


def _event_annotations(event: Any) -> dict[str, Any]:
    payload = event.payload or {}
    annotations: dict[str, Any] = {}
    for source in (payload, payload.get("review"), payload.get("plan"), payload.get("milestone")):
        if not isinstance(source, Mapping):
            continue
        for key in ("outcome", "reason", "dimension", "milestone_id", "result_key", "field_name", "operation",
                    "selected_goal_id", "strategy_id"):
            value = source.get(key)
            if key == "reason" and not (isinstance(value, str) and _SAFE_REASON_CODE.fullmatch(value)):
                continue
            if isinstance(value, (str, int)) and len(str(value)) <= 100:
                annotations[key] = value
    if event.type == "core.npc_plan_revised.v1":
        plan = payload.get("plan") or {}
        if isinstance(plan, Mapping):
            steps = plan.get("steps", ())
            capabilities = [
                step.get("capability_id") for step in steps
                if isinstance(step, Mapping) and isinstance(step.get("capability_id"), str)
            ]
            if capabilities:
                annotations["planned_capabilities"] = capabilities[:8]
    if event.type == "core.relation_dimension_changed.v1":
        for key in ("from_id", "to_id", "before", "after"):
            if key in payload:
                annotations[key] = _json_value(payload[key])
    return annotations


def _eligible_at(subject: Mapping[str, Any], tick: int) -> bool:
    for interval in subject.get("eligibility_intervals", ()):
        start = interval.get("start_tick")
        end = interval.get("end_tick_exclusive")
        if isinstance(start, int) and start <= tick and (end is None or tick < end):
            return True
    return False


def _schedule_owner(schedule: Mapping[str, Any]) -> str:
    handler = schedule.get("handler_id")
    key = _REVIEW_HANDLERS.get(handler)
    payload = schedule.get("payload") or {}
    return _as_id(payload.get(key)) if key and isinstance(payload, Mapping) else ""


def _schedule_due_rows(
    start_state: Any,
    end_state: Any,
    events: list[Any],
    window_start: int,
    window_end: int,
    subjects: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Compare recorded due ticks with actual review-resolution events.

    Expected due ticks use the schedule exactly as recorded at the boundary.
    The end-state completed_runs counter is reconciled with resolved review
    events, including follow-up reviews whose later due ticks were rescheduled.
    A missing resolution is a gap candidate only; cancellation or replacement
    can explain it.
    """
    schedules: dict[tuple[str, str, int], dict[str, Any]] = {}

    def add_schedule(raw: Any, source: str) -> None:
        data = _json_value(raw)
        if not isinstance(data, Mapping) or data.get("handler_id") not in _REVIEW_HANDLERS:
            return
        owner = _schedule_owner(data)
        if owner not in subjects:
            return
        due = data.get("due_tick")
        ident = _as_id(data.get("id"))
        revision = data.get("revision")
        if not ident or type(due) is not int or type(revision) is not int:
            return
        schedules[(ident, owner, revision)] = {
            "schedule_id": ident,
            "subject_id": owner,
            "handler_id": data.get("handler_id"),
            "revision": revision,
            "first_due_tick": due,
            "repeat_ticks": data.get("repeat_ticks"),
            "max_runs": data.get("max_runs"),
            "completed_runs_at_boundary": data.get("completed_runs", 0),
            "status_at_boundary": data.get("status"),
            "source": source,
        }

    for schedule in start_state.scheduled_events:
        add_schedule(schedule, "state_at_window_start")
    for event in events:
        if event.type != "core.npc_plan_review_scheduled.v1" or not window_start <= event.tick <= window_end:
            continue
        add_schedule(event.payload.get("schedule"), "committed_schedule_event")

    end_schedules = {}
    for raw in end_state.scheduled_events:
        data = _json_value(raw)
        if not isinstance(data, Mapping) or data.get("handler_id") not in _REVIEW_HANDLERS:
            continue
        ident = _as_id(data.get("id"))
        owner = _schedule_owner(data)
        if ident and owner:
            end_schedules[(ident, owner)] = data

    actual: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        if not window_start <= event.tick <= window_end:
            continue
        if event.type == "core.npc_plan_review_resolved.v1":
            payload = event.payload or {}
            owner = _as_id(payload.get("actor_id"))
            schedule_id = _as_id(payload.get("scheduled_event_id"))
            reason = payload.get("reason")
            source = payload.get("source")
        elif event.type == "core.organization_strategy_review_resolved.v1":
            payload = event.payload or {}
            review = payload.get("review") or {}
            owner = _as_id(review.get("organization_id")) if isinstance(review, Mapping) else ""
            schedule_id = _as_id(payload.get("schedule_id"))
            reason = review.get("reason") if isinstance(review, Mapping) else None
            source = "policy"
        else:
            continue
        if owner in subjects:
            actual[owner].append({
                "tick": event.tick, "sequence": event.sequence,
                "schedule_id": schedule_id, "event_id": str(event.event_id),
                "reason": reason, "source": source,
            })

    result: dict[str, dict[str, Any]] = {
        owner: {
            "expected_due_occurrences_while_eligible": [],
            "actual_review_occurrences": [],
            "due_without_matching_review": [],
            "overdue_schedule_records_at_window_start": [],
            "schedule_progress_reconciliations": [],
            "recorded_schedule_count": 0,
            "schedule_comparison_limit": (
                "A due-without-review is a gap candidate, not proof of a missed model call; "
                "a schedule may have been cancelled or replaced in the ledger."
            ),
        }
        for owner in subjects
    }
    for schedule in schedules.values():
        owner = schedule["subject_id"]
        expected: list[int] = []
        due = schedule["first_due_tick"]
        repeat = schedule["repeat_ticks"]
        remaining = max(0, int(schedule["max_runs"] or 0) - int(schedule["completed_runs_at_boundary"] or 0))
        if schedule["status_at_boundary"] == "queued" and due >= window_start and due <= window_end:
            while remaining > 0 and due <= window_end:
                if due >= window_start and _eligible_at(subjects[owner], due):
                    expected.append(due)
                remaining -= 1
                if not isinstance(repeat, int) or repeat <= 0:
                    break
                due += repeat
                if len(expected) > MAX_SCHEDULE_OCCURRENCES:
                    raise ValueError("schedule occurrence limit exceeded; shorten the selected year window")
        elif schedule["status_at_boundary"] == "queued" and due < window_start:
            schedule["overdue_at_window_start"] = True
        observed = [row for row in actual.get(owner, ()) if row["schedule_id"] == schedule["schedule_id"]]
        observed_ticks = [row["tick"] for row in observed]
        matched = sorted(set(expected).intersection(observed_ticks))
        row = result[owner]
        row["recorded_schedule_count"] += 1
        end_schedule = end_schedules.get((schedule["schedule_id"], owner))
        completed_start = int(schedule["completed_runs_at_boundary"] or 0)
        completed_end = end_schedule.get("completed_runs") if isinstance(end_schedule, Mapping) else None
        completed_delta = (
            completed_end - completed_start
            if type(completed_end) is int and completed_end >= completed_start else None
        )
        row["schedule_progress_reconciliations"].append({
            "handler_id": schedule["handler_id"],
            "schedule_id": schedule["schedule_id"],
            "completed_runs_at_boundary": completed_start,
            "completed_runs_at_snapshot": completed_end,
            "completed_run_delta": completed_delta,
            "recorded_review_resolutions_in_window": len(observed),
            "completed_run_delta_matches_resolutions": completed_delta == len(observed) if completed_delta is not None else None,
            "schedule_status_at_snapshot": end_schedule.get("status") if isinstance(end_schedule, Mapping) else "schedule_not_present",
            "next_due_tick_at_snapshot": end_schedule.get("due_tick") if isinstance(end_schedule, Mapping) else None,
        })
        row["expected_due_occurrences_while_eligible"].extend({
            "handler_id": schedule["handler_id"], "schedule_id": schedule["schedule_id"],
            "tick": tick, "schedule_revision_at_boundary": schedule["revision"],
        } for tick in expected)
        row["due_without_matching_review"].extend({
            "handler_id": schedule["handler_id"], "schedule_id": schedule["schedule_id"],
            "tick": tick, "classification": "gap_candidate",
        } for tick in expected if tick not in matched)
        if schedule.get("overdue_at_window_start"):
            row["overdue_schedule_records_at_window_start"].append({
                "handler_id": schedule["handler_id"], "schedule_id": schedule["schedule_id"],
                "stored_due_tick": schedule["first_due_tick"],
            })
    for owner, row in result.items():
        row["actual_review_occurrences"] = actual.get(owner, [])
        if row["recorded_schedule_count"] == 0:
            row["schedule_comparison_limit"] = (
                "No matching review-role schedule was present in the boundary state or recorded schedule events; "
                "absence of a schedule does not establish why no decision occurred."
            )
    for row in result.values():
        row["expected_due_occurrences_while_eligible"].sort(key=lambda item: (item["tick"], item["schedule_id"]))
        row["actual_review_occurrences"].sort(key=lambda item: (item["tick"], item["sequence"]))
        row["due_without_matching_review"].sort(key=lambda item: (item["tick"], item["schedule_id"]))
        row["schedule_progress_reconciliations"].sort(key=lambda item: (item["handler_id"], item["schedule_id"]))
    return result


def _causal_examples(
    events: list[Any],
    subject_rows: Mapping[str, Mapping[str, Any]],
    participant_index: Mapping[str, set[str]],
    *,
    window_start: int,
    window_end: int,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    in_window = [event for event in events if window_start <= event.tick <= window_end]
    by_id = {str(event.event_id): event for event in in_window}
    participants = participant_index
    supported: dict[str, list[dict[str, Any]]] = defaultdict(list)
    choices_by_subject: dict[str, list[Any]] = defaultdict(list)
    relationship_by_subject: dict[str, list[Any]] = defaultdict(list)

    for later in in_window:
        category = _event_category(later)
        involved = participants[str(later.event_id)]
        if category == "choice":
            for subject_id in involved:
                choices_by_subject[subject_id].append(later)
        if category == "relationship":
            for subject_id in involved:
                relationship_by_subject[subject_id].append(later)
        if category not in {"choice", "relationship", "story"}:
            continue
        for cause_id in (str(item) for item in later.causation_ids):
            cause = by_id.get(cause_id)
            if cause is None:
                continue
            cause_order = (cause.tick, cause.sequence)
            later_order = (later.tick, later.sequence)
            if later_order <= cause_order:
                continue
            shared = participants[str(cause.event_id)] & involved
            for subject_id in shared:
                bucket = supported[subject_id]
                if len(bucket) >= MAX_EXAMPLES_PER_SUBJECT:
                    continue
                bucket.append({
                    "classification": "explicit_ledger_causation_reference",
                    "subject_id": subject_id,
                    "cause": {
                        "event_id": str(cause.event_id), "tick": cause.tick,
                        "event_type": cause.type,
                    },
                    "later_recorded_event": {
                        "event_id": str(later.event_id), "tick": later.tick,
                        "event_type": later.type, "category": category,
                        "annotations": _event_annotations(later),
                    },
                    "tick_gap": later.tick - cause.tick,
                    "basis": "The later committed event directly lists the earlier event in causation_ids, and the subject is named in both events.",
                })

    associations: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for subject_id, relationships in relationship_by_subject.items():
        decisions = choices_by_subject.get(subject_id, ())
        candidates = []
        for relation in relationships:
            later_causes = {str(item) for item in relation.causation_ids}
            prior = [
                choice for choice in decisions
                if (choice.tick, choice.sequence) < (relation.tick, relation.sequence)
                and relation.tick - choice.tick <= TEMPORAL_ASSOCIATION_TICKS
                and str(choice.event_id) not in later_causes
            ]
            if not prior:
                continue
            choice = max(prior, key=lambda item: (item.tick, item.sequence))
            candidates.append((relation.tick - choice.tick, choice, relation))
        candidates.sort(key=lambda row: (row[0], row[2].tick, row[1].sequence))
        for gap, choice, relation in candidates[:MAX_TEMPORAL_ASSOCIATIONS]:
            associations[subject_id].append({
                "classification": "inferred_temporal_association_only",
                "subject_id": subject_id,
                "earlier_choice": {
                    "event_id": str(choice.event_id), "tick": choice.tick,
                    "event_type": choice.type, "annotations": _event_annotations(choice),
                },
                "later_relationship_event": {
                    "event_id": str(relation.event_id), "tick": relation.tick,
                    "event_type": relation.type, "annotations": _event_annotations(relation),
                },
                "tick_gap": gap,
                "basis": "The events are within 30 world days and share a subject, but the later event does not directly cite the earlier event; no causal claim is made.",
            })
    return supported, associations


def _social_contact_detail(events: list[Any], subject_ids: set[str], start: int, end: int) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "opportunity_slots": 0,
        "outcomes": {"kept_to_self": 0, "acknowledged": 0, "exchanged_words": 0},
        "relationship_effects": 0,
    })
    for event in events:
        if event.type != "core.social_contact_settled.v1" or not start <= event.tick <= end:
            continue
        for choice in event.payload.get("choices", ()):
            if not isinstance(choice, Mapping):
                continue
            opportunity = choice.get("opportunity") or {}
            if not isinstance(opportunity, Mapping):
                continue
            outcome = choice.get("outcome")
            for participant in opportunity.get("participant_ids", ()):
                subject_id = _as_id(participant)
                if subject_id not in subject_ids:
                    continue
                result[subject_id]["opportunity_slots"] += 1
                if outcome in result[subject_id]["outcomes"]:
                    result[subject_id]["outcomes"][outcome] += 1
        for effect in event.payload.get("relationship_effects", ()):
            if not isinstance(effect, Mapping):
                continue
            for participant in (effect.get("from_id"), effect.get("to_id")):
                subject_id = _as_id(participant)
                if subject_id in subject_ids:
                    result[subject_id]["relationship_effects"] += 1
    return dict(result)


def _routine_detail(events: list[Any], subject_ids: set[str], start: int, end: int) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = defaultdict(lambda: {
        "routine_advance_events": 0, "needs_maintenance_events": 0,
    })
    counters = {
        "core.background_routine_advanced.v1": "routine_advance_events",
        "core.background_needs_advanced.v1": "needs_maintenance_events",
    }
    for event in events:
        key = counters.get(event.type)
        if key is None or not start <= event.tick <= end:
            continue
        for agent in event.payload.get("expected_agents", ()):
            if not isinstance(agent, Mapping):
                continue
            subject_id = _as_id(agent.get("entity_id"))
            if subject_id in subject_ids:
                result[subject_id][key] += 1
    return dict(result)


def _typed_source_references(value: Any, path: str = "payload") -> list[dict[str, str]]:
    """Extract only registered evidence-reference fields, never participant IDs."""
    found: list[dict[str, str]] = []

    def values(item: Any) -> Iterable[object]:
        if isinstance(item, (list, tuple)):
            for child in item:
                yield from values(child)
        else:
            yield item

    def visit(item: Any, current_path: str) -> None:
        item = _json_value(item)
        if isinstance(item, Mapping):
            for key, child in item.items():
                child_path = f"{current_path}.{key}"
                if key in _TYPED_SOURCE_REFERENCE_KEYS:
                    for candidate in values(child):
                        reference_id = _as_id(candidate)
                        if reference_id:
                            found.append({"id": reference_id, "field": child_path})
                else:
                    visit(child, child_path)
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                visit(child, f"{current_path}[{index}]")

    visit(value, path)
    return found


def _record_is_private_memory(record: Mapping[str, Any]) -> bool:
    owner = _as_id(record.get("owner_id"))
    holder = _as_id(record.get("holder_id"))
    visibility = record.get("visibility") or {}
    return (
        record.get("kind") == "memory"
        and bool(owner and holder and owner != holder)
        and _as_id(record.get("subject_id")) == owner
        and isinstance(visibility, Mapping)
        and visibility.get("policy") == "subject_ids"
        and {_as_id(value) for value in visibility.get("subject_ids", ())} == {owner, holder}
    )


def _reply_parent(record: Mapping[str, Any], records_by_id: Mapping[str, Mapping[str, Any]]) -> tuple[Mapping[str, Any] | None, bool]:
    reply_to = _as_id(record.get("speech_reply_to"))
    parent = records_by_id.get(reply_to)
    if not parent or not _record_is_private_memory(record) or not _record_is_private_memory(parent):
        return parent, False
    return parent, (
        _as_id(parent.get("owner_id")) == _as_id(record.get("holder_id"))
        and _as_id(parent.get("holder_id")) == _as_id(record.get("owner_id"))
        and _tick(parent.get("received_tick", 0), "knowledge.received_tick")
        <= _tick(record.get("received_tick", 0), "knowledge.received_tick")
    )


def _knowledge_timeline_row(
    record: Mapping[str, Any], origin: Mapping[str, Any], event_by_record_id: Mapping[str, Any],
    names: Mapping[str, str], *, outcome: str | None = None,
) -> dict[str, Any]:
    record_id = _as_id(record.get("id"))
    event = event_by_record_id.get(record_id)
    tick = event.tick if event is not None else _tick(record.get("received_tick", origin["tick"]), "knowledge.received_tick")
    item = {
        "record_id": record_id,
        "event_id": str(event.event_id) if event is not None else None,
        "sequence": event.sequence if event is not None else None,
        "tick": tick,
        "ticks_after_ambient_acceptance": tick - origin["tick"],
        "kind": record.get("kind"),
        "owner_id": _as_id(record.get("owner_id")) or None,
        "owner_name": names.get(_as_id(record.get("owner_id")), ""),
        "holder_id": _as_id(record.get("holder_id")) or None,
        "holder_name": names.get(_as_id(record.get("holder_id")), ""),
        "subject_id": _as_id(record.get("subject_id")) or None,
        "source_refs": [_as_id(value) for value in record.get("source_refs", ()) if _as_id(value)],
        "source_event_id": _as_id(record.get("source_event_id")) or None,
        "speech_reply_to": _as_id(record.get("speech_reply_to")) or None,
    }
    if outcome is not None:
        item["outcome"] = outcome
    if event is None:
        item["state_evidence_note"] = "typed knowledge record in the read-only projected snapshot; no separate acquisition event was recorded"
    return item


def _ambient_lifecycle(
    events: list[Any], state: Any, names: Mapping[str, str], *, window_start: int, window_end: int,
) -> list[dict[str, Any]]:
    """Link accepted ambient receipts to typed private knowledge and outcomes.

    This pass uses deterministic topic-record IDs, typed KnowledgeRecord source
    fields, and the opt-in speech relationship receipt. It does not infer causes
    from names, shared participants, or temporal proximity.
    """
    origins: dict[str, dict[str, Any]] = {}
    topic_origin: dict[str, str] = {}
    for event in events:
        if event.type != _AMBIENT_EVENT or not window_start <= event.tick <= window_end:
            continue
        payload = event.payload or {}
        if payload.get("outcome") != "accepted":
            continue
        proposal = _json_value(payload.get("proposal")) or {}
        if not isinstance(proposal, Mapping):
            continue
        origin_id = str(event.event_id)
        participant_ids = list(dict.fromkeys(
            candidate for candidate in (
                _as_id(proposal.get("initiator_id")),
                *(_as_id(value) for value in proposal.get("participant_ids", ())),
            ) if candidate
        ))
        topic_records = []
        topic_ids = []
        for participant_id in participant_ids:
            topic_id = str(uuid5(UUID(origin_id), f"learned:{participant_id}"))
            topic_origin[topic_id] = origin_id
            topic_ids.append(topic_id)
            topic_records.append({
                "topic_record_id": topic_id,
                "participant_id": participant_id,
                "participant_name": names.get(participant_id, ""),
            })
        origins[origin_id] = {
            "origin_id": origin_id,
            "tick": event.tick,
            "sequence": event.sequence,
            "event": event,
            "proposal": proposal,
            "topic_ids": set(topic_ids),
            "expected_topics": topic_records,
        }

    if not origins:
        return []

    event_by_record_id: dict[str, Any] = {}
    record_by_id: dict[str, Mapping[str, Any]] = {}
    for event in events:
        if event.type != _KNOWLEDGE_EVENT:
            continue
        payload = event.payload or {}
        record = _json_value(payload.get("record"))
        if isinstance(record, Mapping):
            record_id = _as_id(record.get("id"))
            if record_id:
                event_by_record_id[record_id] = event
                record_by_id[record_id] = record
    for raw_record in getattr(state, "knowledge", ()):
        record = _json_value(raw_record)
        if isinstance(record, Mapping):
            record_id = _as_id(record.get("id"))
            if record_id:
                record_by_id.setdefault(record_id, record)

    record_origins: dict[str, set[str]] = {}
    ordered_records = sorted(
        record_by_id.items(),
        key=lambda item: (
            _tick(item[1].get("received_tick", 0), "knowledge.received_tick"),
            event_by_record_id[item[0]].sequence if item[0] in event_by_record_id else -1,
            item[0],
        ),
    )
    for record_id, record in ordered_records:
        linked: set[str] = set()
        if record_id in topic_origin:
            linked.add(topic_origin[record_id])
        source_event_id = _as_id(record.get("source_event_id"))
        if source_event_id in origins:
            linked.add(source_event_id)
        references = [_as_id(value) for value in record.get("source_refs", ())]
        for reference_id in references:
            if reference_id in topic_origin:
                linked.add(topic_origin[reference_id])
            linked.update(record_origins.get(reference_id, ()))
        reply_to = _as_id(record.get("speech_reply_to"))
        if reply_to:
            linked.update(record_origins.get(reply_to, ()))
        record_origins[record_id] = linked

    # Map every deterministic topic ID and linked private record ID back to its
    # accepted origin. Later event references can then be resolved in one pass.
    source_origins: dict[str, set[str]] = defaultdict(set)
    for topic_id, origin_id in topic_origin.items():
        source_origins[topic_id].add(origin_id)
    records_by_origin: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record_id, record in record_by_id.items():
        for origin_id in record_origins.get(record_id, ()):
            records_by_origin[origin_id].append(record)
            source_origins[record_id].add(origin_id)
    for origin_id in origins:
        source_origins[origin_id].add(origin_id)

    result_by_origin: dict[str, dict[str, Any]] = {}
    inspection_ids_by_origin: dict[str, set[str]] = defaultdict(set)
    feedback_ids_by_origin: dict[str, set[str]] = defaultdict(set)
    related_memory_ids_by_origin: dict[str, set[str]] = defaultdict(set)
    for origin_id, origin in origins.items():
        proposal = origin["proposal"]
        topic_set = origin["topic_ids"]
        topic_records = []
        for expected in origin["expected_topics"]:
            topic_id = expected["topic_record_id"]
            record = record_by_id.get(topic_id)
            if record is None:
                topic_records.append({
                    **expected,
                    "status": "not_observed_in_projected_snapshot",
                    "known_source_note": "The expected deterministic private topic record is absent from this snapshot.",
                })
                continue
            visible_ids = {
                _as_id(value) for value in (record.get("visibility") or {}).get("subject_ids", ())
            } if isinstance(record.get("visibility"), Mapping) else set()
            valid = (
                _as_id(record.get("id")) == topic_id
                and _as_id(record.get("source_event_id")) == origin_id
                and _as_id(record.get("holder_id")) == expected["participant_id"]
                and not record.get("owner_id")
                and _as_id(record.get("subject_id")) == _as_id(proposal.get("place_id"))
                and record.get("kind") in {"observation", "rumor"}
                and _tick(record.get("received_tick", origin["tick"]), "knowledge.received_tick") == origin["tick"]
                and (record.get("visibility") or {}).get("policy") == "subject_ids"
                and visible_ids == {expected["participant_id"]}
            )
            topic_records.append({
                **expected,
                "status": "typed_source_match" if valid else "record_id_observed_but_typed_fields_differ",
                "kind": record.get("kind"),
                "source_event_id": _as_id(record.get("source_event_id")) or None,
                "received_tick": record.get("received_tick"),
                "unconfirmed_claim": record.get("claim"),
                "claim_status": "private source-backed observation/rumor record; underlying proposal claim is not independently verified",
            })

        inspection_records = {}
        for record in records_by_origin.get(origin_id, ()):
            if record.get("topic_inspection") is None:
                continue
            refs = [_as_id(value) for value in record.get("source_refs", ())]
            if len(refs) == 1 and refs[0] in topic_set:
                inspection_records[_as_id(record.get("id"))] = record
                inspection_ids_by_origin[origin_id].add(_as_id(record.get("id")))

        inspections = [
            _knowledge_timeline_row(
                record, origin, event_by_record_id, names, outcome=str(record.get("topic_inspection")),
            ) | {
                "source_reference_matches_ambient_topic": (
                    len(record.get("source_refs", ())) == 1
                    and _as_id(record.get("source_refs", ())[0]) in topic_set
                ),
                "claim_limit": "The inspection outcome is recorded; it does not independently establish the full ambient proposal text.",
            }
            for record in inspection_records.values()
        ]
        inspections.sort(key=lambda item: (item["tick"], item["sequence"] or 0, item["record_id"]))

        feedback = []
        discussions = []
        later_responses = []
        for record in records_by_origin.get(origin_id, ()):
            record_id = _as_id(record.get("id"))
            refs = [_as_id(value) for value in record.get("source_refs", ())]
            if record.get("kind") == "memory":
                related_memory_ids_by_origin[origin_id].add(record_id)
            if (
                record.get("kind") == "memory"
                and len(refs) == 2
                and refs[0] in inspection_records
                and refs[1] in topic_set
            ):
                inspection = inspection_records[refs[0]]
                topic_record = record_by_id.get(refs[1], {})
                parent, valid_reply = _reply_parent(record, record_by_id)
                successful_inspection = inspection.get("topic_inspection") in {"discovered", "nothing_hidden_found"}
                correct_reporter = (
                    _as_id(record.get("owner_id")) == _as_id(inspection.get("owner_id"))
                    and _as_id(topic_record.get("holder_id")) == _as_id(record.get("owner_id"))
                )
                item = _knowledge_timeline_row(record, origin, event_by_record_id, names)
                parent_event = event_by_record_id.get(_as_id(record.get("speech_reply_to")))
                item.update({
                    "inspection_record_id": refs[0],
                    "topic_record_id": refs[1],
                    "exact_two_source_chain": True,
                    "successful_inspection_outcome": successful_inspection,
                    "reporter_matches_inspector_and_source_holder": correct_reporter,
                    "speech_reply_to_valid_private_reciprocal_record": valid_reply,
                    "replied_to_record_id": _as_id(record.get("speech_reply_to")) or None,
                    "replied_to_event_id": str(parent_event.event_id) if parent_event is not None else None,
                    "replied_to_tick": parent.get("received_tick") if parent else None,
                    "ticks_after_replied_to": (
                        _tick(record.get("received_tick", 0), "knowledge.received_tick")
                        - _tick(parent.get("received_tick", 0), "knowledge.received_tick")
                    ) if parent else None,
                    "typed_feedback_chain_supported": bool(successful_inspection and correct_reporter and valid_reply),
                })
                feedback.append(item)
                feedback_ids_by_origin[origin_id].add(record_id)
            elif record.get("kind") == "memory" and any(reference_id in topic_set for reference_id in refs):
                discussions.append(_knowledge_timeline_row(record, origin, event_by_record_id, names))

            reply_to = _as_id(record.get("speech_reply_to"))
            parent = record_by_id.get(reply_to)
            parent_origins = record_origins.get(reply_to, set())
            if record.get("kind") == "memory" and origin_id in parent_origins:
                parent, valid_reply = _reply_parent(record, record_by_id)
                item = _knowledge_timeline_row(record, origin, event_by_record_id, names)
                item.update({
                    "replied_to_record_id": reply_to,
                    "speech_reply_to_valid_private_reciprocal_record": valid_reply,
                    "response_kind": "inspection_feedback" if record_id in feedback_ids_by_origin[origin_id] else "later_private_reply",
                    "replied_to_source_refs": [
                        _as_id(value) for value in (parent or {}).get("source_refs", ()) if _as_id(value)
                    ],
                })
                later_responses.append(item)

        discussions.sort(key=lambda item: (item["tick"], item["sequence"] or 0, item["record_id"]))
        feedback.sort(key=lambda item: (item["tick"], item["sequence"] or 0, item["record_id"]))
        later_responses.sort(key=lambda item: (item["tick"], item["sequence"] or 0, item["record_id"]))
        result_by_origin[origin_id] = {
            "origin_id": origin_id,
            "accepted_tick": origin["tick"],
            "accepted_sequence": origin["sequence"],
            "observed_through_tick": window_end,
            "elapsed_followup_ticks": max(0, window_end - origin["tick"]),
            "kind": proposal.get("kind"),
            "scope_id": _as_id(proposal.get("place_id")) or None,
            "proposal_claim": {
                "title": proposal.get("title"),
                "description": proposal.get("description"),
                "status": "unconfirmed proposal text; acceptance records the situation, not the truth of every claim in its text",
            },
            "known_source_state": {
                "expected_topic_record_count": len(origin["expected_topics"]),
                "observed_topic_record_count": sum(row.get("status") == "typed_source_match" for row in topic_records),
                "topic_records": topic_records,
                "state_note": "Topic record IDs are derived as UUID5(ambient event, learned:{participant}); source_event_id binds each private record to its accepted receipt.",
            },
            "discussions": discussions,
            "inspection_outcomes": inspections,
            "feedback": feedback,
            "later_responses": later_responses,
            "typed_relationship_deltas": [],
            "typed_later_events": [],
            "snapshot_goal_effects": [],
        }

    # Snapshot goals are projected game state. Match them only on typed evidence
    # references, and retain status/update ticks so their limits remain visible.
    source_origins_for_goals: dict[str, set[str]] = defaultdict(set)
    for raw_goal in getattr(state, "goals", ()):
        goal = _json_value(raw_goal)
        if not isinstance(goal, Mapping):
            continue
        refs = _typed_source_references(goal, "goal")
        goal_origins = set().union(*(source_origins.get(ref["id"], set()) for ref in refs)) if refs else set()
        if not goal_origins:
            continue
        goal_id = _as_id(goal.get("id"))
        if goal_id:
            source_origins_for_goals[goal_id].update(goal_origins)
            source_origins[goal_id].update(goal_origins)
        for origin_id in goal_origins:
            result_by_origin[origin_id]["snapshot_goal_effects"].append({
                "goal_id": goal_id,
                "owner_id": _as_id(goal.get("owner_id")) or None,
                "owner_name": names.get(_as_id(goal.get("owner_id")), ""),
                "status_at_snapshot": goal.get("status"),
                "created_tick": goal.get("created_tick"),
                "updated_tick": goal.get("updated_tick"),
                "ticks_after_ambient_acceptance": (
                    _tick(goal.get("updated_tick", goal.get("created_tick", 0)), "goal.updated_tick")
                    - result_by_origin[origin_id]["accepted_tick"]
                ),
                "typed_evidence_references": refs,
                "evidence_note": "Projected goal state citing a linked typed source; this is a game-state effect, not proof that its proposal claim is true.",
            })

    # Relationship changes count only when the recorded event carries the
    # opt-in speech-memory evidence fields in the same command as that memory.
    relation_directions: dict[str, tuple[str, str]] = {}
    for raw_relation in getattr(state, "relations", ()):
        relation = _json_value(raw_relation)
        if isinstance(relation, Mapping):
            relation_id = _as_id(relation.get("id"))
            if relation_id:
                relation_directions[relation_id] = (
                    _as_id(relation.get("from_id")), _as_id(relation.get("to_id")),
                )
    for event in events:
        if event.type == _RELATION_ESTABLISHED:
            relation = _json_value((event.payload or {}).get("relation"))
            if isinstance(relation, Mapping):
                relation_id = _as_id(relation.get("id"))
                if relation_id:
                    relation_directions.setdefault(relation_id, (
                        _as_id(relation.get("from_id")), _as_id(relation.get("to_id")),
                    ))

    relation_rows_by_origin: dict[str, list[dict[str, Any]]] = defaultdict(list)
    relation_deltas_by_memory: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        if event.type != _RELATION_CHANGED or not window_start <= event.tick <= window_end:
            continue
        payload = event.payload or {}
        memory_id = _as_id(payload.get("speech_memory_id"))
        memory = record_by_id.get(memory_id)
        memory_event = event_by_record_id.get(memory_id)
        if not memory_id or memory is None or memory_event is None:
            continue
        if not (
            payload.get("social_policy_id") == "social_world_v1"
            and payload.get("dimension") == "familiarity"
            and [_as_id(value) for value in payload.get("evidence_refs", ())] == [memory_id]
            and type(payload.get("routine_occurrence")) is int
            and payload.get("routine_occurrence", 0) > 0
            and str(event.command_id) == str(memory_event.command_id)
            and event.tick == memory_event.tick
        ):
            continue
        direction = relation_directions.get(_as_id(payload.get("relation_id")))
        if not direction or set(direction) != {
            _as_id(memory.get("owner_id")), _as_id(memory.get("holder_id")),
        }:
            continue
        before = payload.get("expected_previous")
        after = payload.get("value")
        try:
            delta = Decimal(str(after)) - Decimal(str(before)) if before is not None else None
        except (InvalidOperation, TypeError, ValueError):
            delta = None
        item = {
            "event_id": str(event.event_id),
            "sequence": event.sequence,
            "tick": event.tick,
            "ticks_after_ambient_acceptance": None,
            "command_id": str(event.command_id),
            "speech_memory_id": memory_id,
            "relation_id": _as_id(payload.get("relation_id")),
            "from_id": direction[0],
            "from_name": names.get(direction[0], ""),
            "to_id": direction[1],
            "to_name": names.get(direction[1], ""),
            "dimension": "familiarity",
            "expected_previous": str(before) if before is not None else None,
            "value": str(after),
            "delta": str(delta) if delta is not None else None,
            "routine_occurrence": payload.get("routine_occurrence"),
            "typed_speech_receipt": "social_policy_id + speech_memory_id + evidence_refs + routine_occurrence; same command as the private memory",
        }
        for origin_id in record_origins.get(memory_id, ()):
            origin = origins.get(origin_id)
            if origin is None or event.tick < origin["tick"]:
                continue
            linked_item = {**item, "ticks_after_ambient_acceptance": event.tick - origin["tick"]}
            relation_rows_by_origin[origin_id].append(linked_item)
            relation_deltas_by_memory[(origin_id, memory_id)].append(linked_item)

    for origin_id, row in result_by_origin.items():
        deltas = sorted(relation_rows_by_origin.get(origin_id, ()), key=lambda item: (item["tick"], item["sequence"]))
        row["typed_relationship_deltas"] = deltas
        for feedback in row["feedback"]:
            memory_id = feedback["record_id"]
            pair_deltas = relation_deltas_by_memory.get((origin_id, memory_id), ())
            directions = {(item["from_id"], item["to_id"]) for item in pair_deltas}
            pair = {
                (feedback["owner_id"], feedback["holder_id"]),
                (feedback["holder_id"], feedback["owner_id"]),
            }
            feedback["typed_speech_relationship_delta_count"] = len(pair_deltas)
            feedback["mutual_plus_one_familiarity"] = (
                len(pair_deltas) == 2 and directions == pair
                and all(Decimal(item["delta"]) == Decimal("1") for item in pair_deltas if item.get("delta") is not None)
                and all(item.get("delta") is not None for item in pair_deltas)
            )

    # Link subsequent events by direct ledger causation or explicit typed source
    # fields. Goal updates are followed only after a source-linked goal is known.
    for event in events:
        if not window_start <= event.tick <= window_end or event.type in {_AMBIENT_EVENT, _KNOWLEDGE_EVENT, _RELATION_CHANGED}:
            continue
        typed_refs = _typed_source_references(event.payload or {})
        direct_causation = [
            _as_id(value) for value in getattr(event, "causation_ids", ()) if _as_id(value)
        ]
        refs = typed_refs + [{"id": value, "field": "causation_ids"} for value in direct_causation]
        linked: dict[str, set[str]] = defaultdict(set)
        for reference in refs:
            for origin_id in source_origins.get(reference["id"], ()):
                if event.tick > origins[origin_id]["tick"] or (
                    event.tick == origins[origin_id]["tick"] and event.sequence > origins[origin_id]["sequence"]
                ):
                    linked[origin_id].add(reference["field"])

        payload = event.payload or {}
        if event.type == "core.goal_created.v1":
            goal = _json_value(payload.get("goal"))
            if isinstance(goal, Mapping):
                goal_refs = _typed_source_references(goal, "goal")
                goal_origins = set().union(*(
                    source_origins.get(reference["id"], set()) for reference in goal_refs
                )) if goal_refs else set()
                goal_id = _as_id(goal.get("id"))
                if goal_id:
                    source_origins[goal_id].update(goal_origins)
                for origin_id in goal_origins:
                    linked[origin_id].add("goal.evidence_refs/conditions.evidence_id")

        for origin_id, fields in linked.items():
            if not fields:
                continue
            category = _event_category(event)
            if category == "choice":
                event_bucket = "later_choices"
            elif category in {"committed_act", "effect", "relationship", "story"}:
                event_bucket = "typed_later_events"
            elif event.type in {"core.goal_created.v1", "core.goal_updated.v1"}:
                event_bucket = "typed_later_events"
            else:
                event_bucket = "typed_later_events"
            result_by_origin[origin_id].setdefault(event_bucket, []).append({
                "event_id": str(event.event_id),
                "sequence": event.sequence,
                "tick": event.tick,
                "ticks_after_ambient_acceptance": event.tick - origins[origin_id]["tick"],
                "event_type": event.type,
                "category": category or "other_recorded_event",
                "typed_link_fields": sorted(fields),
                "basis": "explicit typed source reference or direct causation_ids; participant overlap alone is not used",
            })

    for origin_id, row in result_by_origin.items():
        row.setdefault("later_choices", [])
        row["game_effects"] = [
            *[
                {"effect_kind": "speech_relationship_delta", **item}
                for item in row["typed_relationship_deltas"]
            ],
            *[
                {"effect_kind": "goal_state_at_snapshot", **item}
                for item in row["snapshot_goal_effects"]
            ],
            *[
                {"effect_kind": "typed_later_ledger_event", **item}
                for item in row["typed_later_events"]
            ],
        ]
        has_followup = any((
            row["discussions"], row["inspection_outcomes"], row["feedback"],
            row["later_responses"], row["later_choices"], row["typed_later_events"],
            row["typed_relationship_deltas"],
        ))
        row["continuation_status"] = (
            "observable_followup_in_selected_window" if has_followup
            else "no_observable_followup_in_selected_window"
        )
        row["continuation_limit"] = (
            "This is a bounded observation through the captured year-window tick; absence here does not establish no later continuation."
        )
        row["unconfirmed_claim_limit"] = (
            "Accepted ambient proposal text and its derived private source records are recorded claims. Even a linked inspection result is reported as its own outcome and does not independently verify the full proposal text."
        )
        for key in ("discussions", "inspection_outcomes", "feedback", "later_responses", "later_choices", "typed_relationship_deltas", "typed_later_events", "snapshot_goal_effects", "game_effects"):
            row[key].sort(key=lambda item: (item.get("tick", 0), item.get("sequence") or 0, item.get("event_id", item.get("record_id", ""))))
    return sorted(result_by_origin.values(), key=lambda item: (item["accepted_tick"], item["accepted_sequence"], item["origin_id"]))


def _subject_names(states: Iterable[Any], events: list[Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for state in states:
        for entity in state.entities.values():
            if entity.name:
                names[str(entity.id)] = entity.name
    for event in events:
        if event.type != "core.entity_created.v1":
            continue
        entity = (event.payload or {}).get("entity") or {}
        if isinstance(entity, Mapping) and entity.get("name"):
            names.setdefault(_as_id(entity.get("id")), str(entity["name"]))
    return names


def _inactivity_note(subject: Mapping[str, Any], schedule: Mapping[str, Any] | None) -> str:
    if subject.get("action_count", 0) > 0:
        return "Committed act evidence exists; this subject is not classified as inactive."
    reasons = subject.get("recorded_non_action_reasons", ())
    if reasons and subject.get("opportunity_count", 0) > 0:
        return "A review/opportunity was recorded without a committed act. Recorded non-action code(s): " + ", ".join(reasons) + "."
    if schedule and not schedule["actual_review_occurrences"] and schedule["schedule_progress_reconciliations"]:
        queued = [
            item["next_due_tick_at_snapshot"] for item in schedule["schedule_progress_reconciliations"]
            if item["schedule_status_at_snapshot"] == "queued" and isinstance(item["next_due_tick_at_snapshot"], int)
        ]
        if queued:
            return f"No completed review in this window. The next review remains queued for tick {min(queued)}."
    if subject.get("opportunity_count", 0) > 0:
        return "A review/opportunity was recorded without a committed act; no reason code explains the outcome, so the cause is unknown."
    routine = subject.get("routine_count", 0)
    note = "No recorded eligible decision/opportunity or committed act; the reason is unknown."
    if routine:
        note = "Routine/maintenance or contact-slot evidence exists, but no committed act or decision opportunity was recorded; the cause is unknown."
    if schedule:
        gaps = schedule.get("due_without_matching_review", ())
        if gaps:
            note += f" {len(gaps)} eligible review due tick(s) have no matching resolution in the captured ledger (gap candidates; schedule cancellation/replacement is not ruled out)."
        if schedule.get("overdue_schedule_records_at_window_start"):
            note += " A review schedule was already recorded as overdue at the window boundary."
    return note


def _decision_mix(events: list[Any], start: int, end: int) -> dict[str, Any]:
    """Count plan choices, consumed steps, and exact organization outcomes separately."""
    first_steps: Counter[str] = Counter()
    consumed: Counter[str] = Counter()
    review_reasons: Counter[str] = Counter()
    organizations: dict[str, list[dict[str, Any]]] = {}
    completed_steps: dict[str, int] = {}
    for event in events:
        payload = event.payload
        in_window = start <= event.tick <= end
        if event.type in {"core.npc_plan_created.v1", "core.npc_plan_revised.v1"}:
            plan = _mapping_payload(payload["plan"])
            plan_id = str(plan["plan_id"])
            steps = plan["steps"]
            step_cursor = int(plan["current_step"])
            if event.type == "core.npc_plan_created.v1" and in_window:
                first_steps[_mapping_payload(steps[0])["capability_id"]] += 1
            prior = completed_steps.get(plan_id, 0)
            if in_window:
                consumed.update(_mapping_payload(step)["capability_id"] for step in steps[prior:step_cursor])
            completed_steps[plan_id] = step_cursor
        elif in_window and event.type == "core.npc_plan_review_resolved.v1":
            review_reasons[payload["reason"]] += 1
        elif in_window and event.type == "core.organization_strategy_review_resolved.v1":
            review = _mapping_payload(payload["review"])
            subject_id = _as_id(review["organization_id"])
            organizations.setdefault(subject_id, []).append({
                "sequence": event.sequence, "tick": event.tick,
                "reason": review["reason"], "selected_goal_id": review.get("selected_goal_id"),
                "transfer": _json_value(review.get("transfer")),
                "goal_evaluations": _json_value(review.get("goal_evaluations")),
            })
    return {
        "new_plan_first_capabilities": dict(first_steps.most_common()),
        "consumed_plan_step_capabilities": dict(consumed.most_common()),
        "npc_review_reasons": dict(review_reasons.most_common()),
        "organization_strategy_reviews": organizations,
    }


def _mapping_payload(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else value.model_dump(mode="python")


def _build_report(
    evidence_dir: Path,
    *,
    year_index: int = 1,
    max_events: int = DEFAULT_MAX_EVENTS,
    duration_ticks: int | None = None,
) -> dict[str, Any]:
    evidence_path = evidence_dir / "evidence.json"
    identity_path = evidence_dir / "local-identity.json"
    database_path = evidence_dir / "world-engine.db"
    if not evidence_path.is_file() or not identity_path.is_file():
        raise ValueError("expected evidence.json and local-identity.json in the isolated run directory")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    scope = AccessScope.model_validate_json(identity_path.read_text(encoding="utf-8"))
    world_id = UUID(str(evidence["world_id"]))
    branch_id = UUID(str(evidence["branch_id"]))
    genesis_sequence = _tick(evidence.get("genesis_sequence", 0), "genesis_sequence")
    run_start = _tick(evidence.get("start", 0), "start")

    repository, engine = _readonly_repository(database_path)
    try:
        live_head = repository.read_world(scope, world_id, branch_id)
        replay_status = evidence.get("replay_status")
        # A completed evidence receipt pins its own terminal sequence. A live or
        # partial receipt instead uses the committed head observed by this read.
        snapshot_sequence = live_head.last_seq
        if replay_status == "checked" and evidence.get("last_seq") is not None:
            recorded_sequence = _tick(evidence["last_seq"], "last_seq")
            if genesis_sequence <= recorded_sequence <= live_head.last_seq:
                snapshot_sequence = recorded_sequence
        if snapshot_sequence < genesis_sequence:
            raise ValueError("branch head precedes the evidence genesis sequence")
        snapshot_view = (
            live_head if snapshot_sequence == live_head.last_seq
            else repository.replay(scope, world_id, branch_id, through_seq=snapshot_sequence)
        )
        start_view = repository.replay(scope, world_id, branch_id, through_seq=genesis_sequence)

        calendar = snapshot_view.state.calendar
        year_ticks = calendar.day_seconds * calendar.year_days
        if year_index < 1:
            raise ValueError("year index must be at least 1")
        window_start = run_start + (year_index - 1) * year_ticks
        if window_start > snapshot_view.state.current_tick:
            raise ValueError(
                f"year {year_index} starts at tick {window_start}, beyond the captured tick {snapshot_view.state.current_tick}"
            )
        if duration_ticks is not None and not 1 <= duration_ticks <= year_ticks:
            raise ValueError("duration_ticks must be positive and fit within the selected calendar year")
        requested_window_end = min(
            snapshot_view.state.current_tick, window_start + (duration_ticks or year_ticks) - 1,
        )

        events, window_sequence = _read_events(
            repository, scope, world_id, branch_id,
            after_sequence=genesis_sequence,
            through_sequence=snapshot_sequence,
            through_tick=requested_window_end,
            max_events=max_events,
        )
        window_view = (
            snapshot_view if window_sequence == snapshot_sequence
            else repository.replay(scope, world_id, branch_id, through_seq=window_sequence)
        )
        window_end = min(requested_window_end, window_view.state.current_tick)
        controls = repository.world_actor_control_ids(scope, world_id)

        # For later audit years, reconstruct the last complete commit before the
        # year boundary so schedule comparisons use the schedule state then.
        boundary_sequence = genesis_sequence
        if year_index > 1:
            before = [
                event.sequence for event in events
                if event.tick < window_start and event.commit_boundary
            ]
            if before:
                boundary_sequence = max(before)
        boundary_view = (
            start_view if boundary_sequence == genesis_sequence
            else repository.replay(scope, world_id, branch_id, through_seq=boundary_sequence)
        )

        existing_detail_path = evidence_dir / "autonomy-author-detail.json"
        cached_detail = None
        existing_detail_match = False
        if existing_detail_path.is_file():
            try:
                cached_detail = json.loads(existing_detail_path.read_text(encoding="utf-8"))
                existing_detail_match = (
                    cached_detail.get("view") == "author_detail"
                    and cached_detail.get("window") == {
                        "start_tick": window_start,
                        "end_tick_exclusive": window_end + 1,
                    }
                )
            except (OSError, json.JSONDecodeError):
                cached_detail = None
                existing_detail_match = False

        period_ticks = 30 * calendar.day_seconds
        # Storage removes registered envelope fields from payload_json. Include
        # the committed identity in this independent audit so deterministic
        # private speech IDs can still be validated end-to-end.
        coverage = aggregate_autonomy_coverage(
            start_view.state,
            events,
            current_state=window_view.state,
            window_start_tick=window_start,
            window_end_tick=window_end,
            period_ticks=period_ticks,
            excluded_actor_ids=controls,
        )
        author_detail = coverage.author_detail
        portable = coverage.portable
        coverage_source = "read-only committed ledger with event envelope identity"

        expected_subjects = author_detail["subjects"]
        subject_lookup = {item["subject_id"]: item for item in expected_subjects}

        review_schedules = _schedule_due_rows(
            boundary_view.state, window_view.state, events, window_start, window_end, subject_lookup,
        )
        subject_ids = set(subject_lookup)
        participant_index = {
            str(event.event_id): _event_person_ids(event, subject_ids)
            for event in events
        }
        causal, associations = _causal_examples(
            events, subject_lookup, participant_index,
            window_start=window_start, window_end=window_end,
        )
        routine = _routine_detail(events, subject_ids, window_start, window_end)
        social = _social_contact_detail(events, subject_ids, window_start, window_end)
        names = _subject_names((start_view.state, boundary_view.state, window_view.state), events)
        ambient_lifecycles = _ambient_lifecycle(
            events, window_view.state, names, window_start=window_start, window_end=window_end,
        )

        subjects = []
        for row in expected_subjects:
            subject_id = row["subject_id"]
            subjects.append({
                "subject_id": subject_id,
                "name": names.get(subject_id) or f"Unnamed {row['entity_kind']} ({subject_id})",
                "subject_class": row["subject_class"],
                "entity_kind": row["entity_kind"],
                "eligibility_intervals": row["eligibility_intervals"],
                "eligible_ticks_in_window": row["eligible_ticks_in_window"],
                "eligibility_incomplete": row["eligibility_incomplete"],
                "activity": {
                    "routine_and_maintenance": {
                        **routine.get(subject_id, {"routine_advance_events": 0, "needs_maintenance_events": 0}),
                        "coverage_routine_count": row["routine_count"],
                        "coverage_count_note": (
                            "autonomy_coverage routine_count also includes participants in scheduled social-contact opportunities; "
                            "maintenance counts above are split from background-routine and background-needs events."
                        ),
                    },
                    "decisions_and_reviews": {
                        "review_count": row["review_count"],
                        "decision_count": row["decision_count"],
                        "opportunity_count": row["opportunity_count"],
                        "opportunity_note": (
                            "An opportunity or review is not a committed act. Social-contact candidates, including kept_to_self, "
                            "are opportunities rather than dialogue/actions."
                        ),
                    },
                    "committed_acts": {
                        "count": row["action_count"],
                        "note": "Count uses the event classifications in autonomy_coverage; candidate opportunities alone are not acts.",
                    },
                    "effects": {"count": row["effect_count"]},
                    "other_recorded_events": row["other_event_count"],
                    "social_contact": social.get(subject_id, {
                        "opportunity_slots": 0,
                        "outcomes": {"kept_to_self": 0, "acknowledged": 0, "exchanged_words": 0},
                        "relationship_effects": 0,
                    }),
                    "recorded_non_action_reasons": row["recorded_non_action_reasons"],
                    "inactivity_interpretation": _inactivity_note(row, review_schedules.get(subject_id)),
                },
                "monthly_activity": row["period_activity"],
                "review_schedule_due_vs_actual": review_schedules.get(subject_id, {
                    "expected_due_occurrences_while_eligible": [],
                    "actual_review_occurrences": [],
                    "due_without_matching_review": [],
                    "overdue_schedule_records_at_window_start": [],
                "schedule_progress_reconciliations": [],
                "recorded_schedule_count": 0,
                    "schedule_comparison_limit": (
                        "No matching review-role schedule was present in the boundary state or recorded schedule events; "
                        "absence of a schedule does not establish why no decision occurred."
                    ),
                }),
                "supported_causal_examples": causal.get(subject_id, []),
                "inferred_associations": associations.get(subject_id, []),
                "repeated_recorded_event_types": _repetition_rows(
                    events, subject_id, participant_index, window_start, window_end,
                ),
                "notable_committed_events": _notable_events(
                    events, subject_id, participant_index, window_start, window_end,
                ),
                "coverage_status": row["coverage_status"],
                "opportunity_status": row["opportunity_status"],
            })
        subjects.sort(key=lambda item: (item["subject_class"], item["name"].casefold(), item["subject_id"]))

        year_complete = (window_end - window_start + 1) >= year_ticks
        run_terminal = (
            replay_status == "checked"
            and evidence.get("replay_equal") is True
            and evidence.get("target_reached") is True
            and not (evidence.get("active_job") or {}).get("status") in {"queued", "running"}
        )
        partial_reasons = []
        if not year_complete and not run_terminal:
            partial_reasons.append(f"captured {window_end - window_start + 1:,} of {year_ticks:,} ticks in this calendar year")
        if not run_terminal:
            partial_reasons.append("simulation receipt has no checked, target-reaching terminal replay")
        observed_at = datetime.now(timezone.utc).isoformat()
        return {
            "schema_version": 1,
            "report_type": "annual_autonomy_audit",
            "evidence": {
                "directory": str(evidence_dir.resolve()),
                "opening": evidence.get("opening"),
                "mode": evidence.get("mode"),
                "pack": evidence.get("pack"),
                "cloud": evidence.get("cloud") is True,
                "provider_unavailable": evidence.get("provider_unavailable") is True,
                "world_id": str(world_id),
                "branch_id": str(branch_id),
            },
            "snapshot": {
                "status": "partial" if partial_reasons else "complete",
                "label": "PARTIAL SNAPSHOT — " + "; ".join(partial_reasons) if partial_reasons else "Terminal target and replay verified.",
                "observed_at_utc": observed_at,
                "end_tick": snapshot_view.state.current_tick,
                "snapshot_sequence": snapshot_sequence,
                "window_end_sequence": window_sequence,
                "branch_head_at_read": live_head.last_seq,
                "branch_advanced_during_analysis": live_head.last_seq != snapshot_sequence,
                "terminal_replay_checked": replay_status == "checked" and evidence.get("replay_equal") is True,
                "existing_author_detail_present": existing_detail_path.is_file(),
                "existing_author_detail_window_matches": existing_detail_match,
                "coverage_source": coverage_source,
                "database_access": "SQLite mode=ro plus PRAGMA query_only; operations.db and model-call service were not opened.",
            },
            "window": {
                "year_index": year_index,
                "calendar_id": calendar.calendar_id,
                "day_seconds": calendar.day_seconds,
                "year_days": calendar.year_days,
                "year_ticks": year_ticks,
                "start_tick": window_start,
                "end_tick_inclusive": window_end,
                "end_tick_exclusive": window_end + 1,
                "elapsed_ticks": window_end - window_start + 1,
                "complete_calendar_year": year_complete,
            },
            "summary": {
                "active_actors": portable["actors"]["eligible_count"],
                "active_organizations": portable["organizations"]["eligible_count"],
                "actors_with_committed_acts": portable["actors"]["eligible_count"] - portable["actors"]["eligible_without_recorded_action_count"],
                "organizations_with_committed_acts": portable["organizations"]["eligible_count"] - portable["organizations"]["eligible_without_recorded_action_count"],
                "actors_with_unknown_no_action_reason": portable["actors"]["no_action_reason_unknown_count"],
                "organizations_with_unknown_no_action_reason": portable["organizations"]["no_action_reason_unknown_count"],
                "committed_event_count_in_loaded_ledger": portable["ledger"]["committed_event_count"],
                "decision_mix": _decision_mix(events, window_start, window_end),
                "coverage": portable,
            },
            "subjects": subjects,
            "ambient_lifecycles": ambient_lifecycles,
            "interpretation_limits": [
                "Routine/maintenance, review, decision, opportunity, committed act, and effect counts are separate categories.",
                "A recorded reason code is reported as evidence attached to a non-action/review. No cause is inferred from silence.",
                "An expected due tick without a matching resolution is a gap candidate; schedule cancellation or replacement is not ruled out.",
                "Supported causal examples require a later committed event to directly cite an earlier event in causation_ids and name the same subject in both.",
                "Inferred associations are timestamp proximity only and are never presented as causal.",
                "A social-contact kept_to_self result is an opportunity outcome, not dialogue or a committed act.",
                "Accepted ambient proposal claims remain unconfirmed unless a separate linked typed outcome is observed.",
                "Ambient continuation links use deterministic topic IDs and typed knowledge/source references; typed speech relationship deltas require the same-command private-memory receipt fields.",
            ],
        }
    finally:
        engine.dispose()


def _repetition_rows(
    events: list[Any], subject_id: str, participant_index: Mapping[str, set[str]], start: int, end: int,
) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    for event in events:
        if not start <= event.tick <= end or _event_category(event) is None:
            continue
        if subject_id not in participant_index.get(str(event.event_id), set()):
            continue
        counts[event.type] += 1
        if len(samples[event.type]) < 3:
            samples[event.type].append(str(event.event_id))
    return [
        {"event_type": event_type, "occurrences": count, "sample_event_ids": samples[event_type],
         "interpretation": "repeated event type; no motive or habit inferred"}
        for event_type, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        if count > 1
    ][:MAX_REPETITION_ROWS]


def _notable_events(
    events: list[Any], subject_id: str, participant_index: Mapping[str, set[str]], start: int, end: int,
) -> list[dict[str, Any]]:
    result = []
    for event in events:
        if not start <= event.tick <= end or _event_category(event) is None:
            continue
        if subject_id not in participant_index.get(str(event.event_id), set()):
            continue
        result.append({
            "tick": event.tick,
            "sequence": event.sequence,
            "event_id": str(event.event_id),
            "event_type": event.type,
            "category": _event_category(event),
            "annotations": _event_annotations(event),
        })
        if len(result) >= MAX_EXAMPLES_PER_SUBJECT:
            break
    return result


def _md(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _md_literal(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|])", r"\\\1", text)


def render_markdown(report: Mapping[str, Any]) -> str:
    evidence = report["evidence"]
    snapshot = report["snapshot"]
    window = report["window"]
    summary = report["summary"]
    lines = [
        f"# Annual autonomy audit: {_md(evidence.get('opening') or 'simulation')}",
        "",
        f"**{_md(snapshot['label'])}**",
        "",
        f"Run: `{_md(evidence.get('mode'))}` · pack `{_md(evidence.get('pack'))}` · year {window['year_index']} · ticks {window['start_tick']}–{window['end_tick_inclusive']}.",
        f"Calendar: {window['year_days']} days/year × {window['day_seconds']:,} seconds/day; {window['elapsed_ticks']:,}/{window['year_ticks']:,} ticks captured.",
        f"Snapshot: selected window sequence {snapshot['window_end_sequence']:,} (captured snapshot sequence {snapshot['snapshot_sequence']:,}), observed {_md(snapshot['observed_at_utc'])}; cloud evidence: {evidence['cloud']}; terminal replay checked: {snapshot['terminal_replay_checked']}.",
        f"Database access: {_md(snapshot['database_access'])}",
        "",
        "## Population and coverage",
        "",
        "| Subjects | Count | With committed acts | No-act reason unknown |",
        "| --- | ---: | ---: | ---: |",
        f"| Active NPCs | {summary['active_actors']} | {summary['actors_with_committed_acts']} | {summary['actors_with_unknown_no_action_reason']} |",
        f"| Active organizations | {summary['active_organizations']} | {summary['organizations_with_committed_acts']} | {summary['organizations_with_unknown_no_action_reason']} |",
        "",
        f"Ledger events loaded for coverage: {summary['committed_event_count_in_loaded_ledger']:,}. The subject counts below come from the selected year window.",
        "",
        "## Per-subject records",
        "",
        "Routine and needs maintenance are separate from decisions, committed acts, and effects. Social-contact outcomes are listed as opportunities; `kept_to_self` does not count as dialogue. Unknown remains unknown unless a recorded reason or schedule comparison supports a narrower statement.",
        "",
    ]
    ambient_rows = report.get("ambient_lifecycles", [])
    lines.extend([
        "## Accepted ambient continuation",
        "",
        "Proposal text is shown as unconfirmed. Private knowledge, inspection outcomes, feedback memories, and relationship deltas are reported only when their typed source fields match. A missing continuation means none was observable by the captured tick.",
        "",
    ])
    if not ambient_rows:
        lines.extend(["No accepted ambient receipts were recorded in this selected year window.", ""])
    for ambient in ambient_rows:
        proposal = ambient["proposal_claim"]
        outcomes = Counter(item["outcome"] for item in ambient["inspection_outcomes"])
        lines.extend([
            f"### `{_md(ambient['kind'])}` accepted at tick {ambient['accepted_tick']} (sequence {ambient['accepted_sequence']})",
            "",
            f"Receipt `{ambient['origin_id']}` · observed through tick {ambient['observed_through_tick']} · follow-up horizon {ambient['elapsed_followup_ticks']} ticks · `{ambient['continuation_status']}`.",
            f"Unconfirmed proposal claim: **{_md_literal(proposal.get('title') or '')}** — {_md_literal(proposal.get('description') or '')}",
            f"Known-source topic records: {ambient['known_source_state']['observed_topic_record_count']}/{ambient['known_source_state']['expected_topic_record_count']} deterministic participant records matched their `source_event_id` and private visibility fields.",
        ])
        for topic in ambient["known_source_state"]["topic_records"]:
            lines.append(
                f"- Topic `{topic['topic_record_id']}` for {_md(topic.get('participant_name') or topic['participant_id'])}: `{topic['status']}`."
            )
        lines.append(
            f"Continuation counts: {len(ambient['discussions'])} topic-linked discussion memory/memories; {len(ambient['inspection_outcomes'])} inspection outcome(s) ({', '.join(f'{name} {count}' for name, count in sorted(outcomes.items())) or 'none'}); {len(ambient['feedback'])} two-source feedback memory/memories; {len(ambient['later_responses'])} private response(s); {len(ambient.get('later_choices', []))} typed linked plan/choice event(s); {len(ambient['typed_relationship_deltas'])} same-command typed speech relationship delta(s); {len(ambient['game_effects'])} linked game effect(s)."
        )
        lines.append(f"{_md(ambient['continuation_limit'])}")
        lines.append(f"{_md(ambient['unconfirmed_claim_limit'])}")
        for discussion in ambient["discussions"]:
            lines.append(
                f"- Topic-linked private discussion memory `{discussion['record_id']}` at tick {discussion['tick']} (+{discussion['ticks_after_ambient_acceptance']}); source refs `{', '.join(discussion['source_refs'])}`."
            )
        for inspection in ambient["inspection_outcomes"]:
            lines.append(
                f"- Inspection `{inspection['record_id']}` by {_md(inspection.get('owner_name') or inspection.get('owner_id') or 'unknown actor')}: `{inspection['outcome']}` at tick {inspection['tick']} (+{inspection['ticks_after_ambient_acceptance']} ticks; source topic `{inspection['source_refs'][0] if inspection['source_refs'] else ''}`)."
            )
        for feedback in ambient["feedback"]:
            lines.append(
                f"- Feedback memory `{feedback['record_id']}` at tick {feedback['tick']} (+{feedback['ticks_after_ambient_acceptance']}); exact `source_refs` are inspection `{feedback['inspection_record_id']}` then topic `{feedback['topic_record_id']}`; `speech_reply_to` `{feedback.get('replied_to_record_id')}` is a valid reciprocal private-memory link: {feedback['speech_reply_to_valid_private_reciprocal_record']}; supported feedback chain: {feedback['typed_feedback_chain_supported']}; mutually +1 familiarity: {feedback.get('mutual_plus_one_familiarity', False)}."
            )
        for response in ambient["later_responses"]:
            lines.append(
                f"- Private response `{response['record_id']}` at tick {response['tick']} (+{response['ticks_after_ambient_acceptance']}); replies to `{response.get('replied_to_record_id')}`; response classification `{response['response_kind']}`; pair-private reciprocal validation: {response['speech_reply_to_valid_private_reciprocal_record']}."
            )
        for delta in ambient["typed_relationship_deltas"]:
            lines.append(
                f"- Familiarity delta `{delta['event_id']}` at tick {delta['tick']} (+{delta['ticks_after_ambient_acceptance']}): {_md(delta.get('from_name') or delta['from_id'])} → {_md(delta.get('to_name') or delta['to_id'])}, {delta['expected_previous']} → {delta['value']} (Δ {delta['delta']}); same command as memory `{delta['speech_memory_id']}`."
            )
        for choice in ambient.get("later_choices", []):
            lines.append(
                f"- Linked later choice `{choice['event_type']}` at tick {choice['tick']} (+{choice['ticks_after_ambient_acceptance']}); references `{', '.join(choice['typed_link_fields'])}`; event `{choice['event_id']}`."
            )
        for effect in ambient["game_effects"]:
            if effect["effect_kind"] == "goal_state_at_snapshot":
                lines.append(
                    f"- Goal state `{effect['goal_id']}` for {_md(effect.get('owner_name') or effect.get('owner_id') or 'unknown')}: `{effect['status_at_snapshot']}` at captured state (updated tick {effect['updated_tick']}; evidence references {', '.join(row['id'] for row in effect['typed_evidence_references'])})."
                )
            elif effect["effect_kind"] == "typed_later_ledger_event":
                lines.append(
                    f"- Linked later event `{effect['event_type']}` ({effect['category']}) at tick {effect['tick']} (+{effect['ticks_after_ambient_acceptance']}); typed fields `{', '.join(effect['typed_link_fields'])}`; event `{effect['event_id']}`."
                )
        if not any((ambient["discussions"], ambient["inspection_outcomes"], ambient["feedback"], ambient["later_responses"], ambient.get("later_choices"), ambient["game_effects"])):
            lines.append("No observable follow-up is recorded in the selected window after this acceptance.")
        lines.append("")
    for subject in report["subjects"]:
        activity = subject["activity"]
        routine = activity["routine_and_maintenance"]
        decisions = activity["decisions_and_reviews"]
        social = activity["social_contact"]
        lines.extend([
            f"### {_md(subject['name'])} ({_md(subject['entity_kind'])})",
            "",
            f"ID `{subject['subject_id']}` · eligible ticks: {_md(subject['eligible_ticks_in_window'])} · coverage: `{_md(subject['coverage_status'])}`.",
            f"Routine/maintenance: {routine['routine_advance_events']} routine advances, {routine['needs_maintenance_events']} needs-maintenance events; coverage routine counter {routine['coverage_routine_count']}.",
            f"Decisions/reviews/opportunities: {decisions['decision_count']} decisions, {decisions['review_count']} reviews, {decisions['opportunity_count']} opportunities. Committed acts: {activity['committed_acts']['count']}. Effects: {activity['effects']['count']}. Other recorded events: {activity['other_recorded_events']}.",
            f"Social-contact opportunities: {social['opportunity_slots']} (kept to self {social['outcomes']['kept_to_self']}, acknowledged {social['outcomes']['acknowledged']}, exchanged words {social['outcomes']['exchanged_words']}); recorded relationship effects {social['relationship_effects']}.",
            f"Inactivity interpretation: {_md(activity['inactivity_interpretation'])}",
        ])
        reasons = activity.get("recorded_non_action_reasons") or []
        if reasons:
            lines.append(f"Recorded non-action reason codes: `{_md(', '.join(reasons))}`.")
        schedule = subject.get("review_schedule_due_vs_actual") or {}
        expected = schedule.get("expected_due_occurrences_while_eligible", [])
        actual = schedule.get("actual_review_occurrences", [])
        gaps = schedule.get("due_without_matching_review", [])
        lines.append(
            f"Scheduled role reviews due while eligible: {len(expected)}; recorded resolutions: {len(actual)}; unmatched due ticks: {len(gaps)}. {_md(schedule.get('schedule_comparison_limit', ''))}"
        )
        reconciliations = schedule.get("schedule_progress_reconciliations", [])
        known_progress = [
            row["completed_run_delta_matches_resolutions"]
            for row in reconciliations
            if row.get("completed_run_delta_matches_resolutions") is not None
        ]
        if known_progress:
            lines.append(
                f"Schedule-state progress reconciliation: {sum(value is True for value in known_progress)}/{len(known_progress)} schedule record(s) match the observed resolution count by completed_runs."
            )
        if gaps:
            lines.append("Due-without-resolution ticks: " + ", ".join(str(item["tick"]) for item in gaps[:12]) + ".")
        if subject.get("monthly_activity"):
            months = [
                f"{(row['start_tick'] - window['start_tick']) // (30 * window['day_seconds']) + 1}: {row['action_count']} acts/{row['decision_count']} decisions/{row['effect_count']} effects"
                for row in subject["monthly_activity"]
            ]
            lines.append("30-day coverage periods (acts/decisions/effects): " + "; ".join(months) + ".")
        strategy_reviews = summary.get("decision_mix", {}).get("organization_strategy_reviews", {}).get(subject["subject_id"], [])
        if strategy_reviews:
            lines.extend(["", "Formal strategy checkpoints", "", "| Sequence | Day | Decision or constraint | Executed transfer |",
                          "| ---: | ---: | --- | --- |"])
            for review in strategy_reviews:
                transfer = review.get("transfer")
                day = (review["tick"] - window["start_tick"]) / window["day_seconds"]
                decision = review.get("selected_goal_id") or review["reason"]
                effect = (
                    f"{transfer['quantity']} {transfer['resource_id']}, "
                    f"source {transfer['source_balance_before']} → {transfer['source_balance_after']}, "
                    f"target {transfer['target_balance_before']} → {transfer['target_balance_after']}"
                    if transfer else ""
                )
                lines.append(f"| {review['sequence']} | {day:.2f} | {_md(decision)} | {_md(effect)} |")
            lines.append("")
        if subject.get("notable_committed_events"):
            lines.append("Recorded choices, committed acts, effects, relationship or story events:")
            for item in subject["notable_committed_events"]:
                annotations = json.dumps(item["annotations"], ensure_ascii=False, sort_keys=True) if item["annotations"] else "{}"
                lines.append(f"- Tick {item['tick']}: `{item['event_type']}` ({item['category']}); event `{item['event_id']}`; evidence fields {annotations}.")
        if subject.get("supported_causal_examples"):
            lines.append("Explicit ledger-linked later outcomes:")
            for item in subject["supported_causal_examples"]:
                cause, later = item["cause"], item["later_recorded_event"]
                lines.append(
                    f"- Tick {cause['tick']} `{cause['event_type']}` → tick {later['tick']} `{later['event_type']}` ({later['category']}; gap {item['tick_gap']} ticks); direct causation reference, events `{cause['event_id']}` → `{later['event_id']}`."
                )
        if subject.get("inferred_associations"):
            lines.append("Temporal associations only (not established as causal):")
            for item in subject["inferred_associations"]:
                earlier, later = item["earlier_choice"], item["later_relationship_event"]
                lines.append(
                    f"- Tick {earlier['tick']} `{earlier['event_type']}` preceded tick {later['tick']} `{later['event_type']}` by {item['tick_gap']} ticks; the later event does not cite the earlier event."
                )
        if subject.get("repeated_recorded_event_types"):
            lines.append("Repeated event types (counts, not a claim of motive or habit):")
            lines.extend(
                f"- `{row['event_type']}` × {row['occurrences']}"
                for row in subject["repeated_recorded_event_types"]
            )
        lines.append("")
    lines.extend([
        "## Evidence limits",
        "",
        *[f"- {_md(item)}" for item in report["interpretation_limits"]],
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_directory", type=Path, help="isolated run directory containing evidence.json and world-engine.db")
    parser.add_argument("--year-index", type=int, default=1, help="1-based calendar-year window from the run start (default: 1)")
    parser.add_argument("--duration-ticks", type=int, help="Cap the selected window to a comparable duration.")
    parser.add_argument("--max-events", type=int, default=DEFAULT_MAX_EVENTS, help=f"ledger event read cap (maximum {HARD_MAX_EVENTS:,}; default {DEFAULT_MAX_EVENTS:,})")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--output", type=Path, help="write this report file; default is stdout")
    args = parser.parse_args()
    if not 1 <= args.max_events <= HARD_MAX_EVENTS:
        parser.error(f"--max-events must be between 1 and {HARD_MAX_EVENTS:,}")
    try:
        report = _build_report(
            args.evidence_directory.resolve(), year_index=args.year_index,
            max_events=args.max_events, duration_ticks=args.duration_ticks,
        )
        output = (
            render_markdown(report) if args.format == "markdown"
            else json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output, encoding="utf-8")
        else:
            sys.stdout.write(output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
