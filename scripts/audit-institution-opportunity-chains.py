#!/usr/bin/env python3
"""Read-only, head-pinned audit of institutional opportunities and private replies.

The tool reads only committed event rows visible through the evidenced branch
lineage. It never starts a simulation, replays into the database, or emits
private message text. A chain is attributed only through stable receipt, goal,
person, posting/skill, plan and event identifiers; missing links remain unknown.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.parse import quote
import uuid
import zlib


MAX_EVENT_BYTES = 64 * 1024 * 1024
PAYLOAD_REF = "$event_payload"
OPPORTUNITY_TYPES = {
    "work_application": "work_application_offer",
    "skill_development": "skill_development_offer",
}
PLAN_TYPES = {"core.npc_plan_created.v1", "core.npc_plan_revised.v1"}
RELEVANT_EVENT_TYPES = PLAN_TYPES | {
    "core.organization_strategy_review_resolved.v1",
    "core.occupation_appointed.v1",
    "core.component_replaced.v1",
    "core.knowledge_acquired.v1",
}
UUID_HEX = re.compile(r"^[0-9a-f]{32}$")


def _normalized_id(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value.replace("-", "").lower()


def _display_id(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = _normalized_id(value)
    if normalized is not None and UUID_HEX.fullmatch(normalized):
        try:
            return str(uuid.UUID(hex=normalized))
        except ValueError:
            pass
    return value


def _json_object(value: object, label: str) -> dict[str, Any]:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{label} is not UTF-8 JSON") from exc
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} is invalid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _open_read_only(database_path: Path) -> sqlite3.Connection:
    uri_path = quote(str(database_path.resolve()).replace("\\", "/"), safe="/:")
    connection = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("BEGIN")
    return connection


def _decode_event_payload(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    payload = _json_object(row["payload_json"], f"sequence {row['sequence']} payload")
    if PAYLOAD_REF not in payload:
        return payload

    sidecar = connection.execute(
        "SELECT compressed_bytes, raw_byte_count, codec_version, sha256 "
        "FROM world_event_payloads WHERE event_id = ?",
        (row["event_id"],),
    ).fetchone()
    if sidecar is None:
        raise ValueError(f"sequence {row['sequence']}: compressed payload sidecar is missing")
    compressed, raw_count, codec_version, digest = sidecar
    if (
        type(codec_version) is not int
        or type(raw_count) is not int
        or codec_version != 1
        or not 0 < raw_count <= MAX_EVENT_BYTES
        or payload != {PAYLOAD_REF: codec_version, "sha256": digest}
    ):
        raise ValueError(f"sequence {row['sequence']}: invalid compressed payload envelope")

    decompressor = zlib.decompressobj()
    try:
        raw = decompressor.decompress(compressed, MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES or decompressor.unconsumed_tail:
            raise ValueError("decompressed payload exceeds the audit limit")
        if not decompressor.eof or decompressor.unused_data:
            raise ValueError("compressed payload is truncated or has trailing bytes")
        raw += decompressor.flush()
    except zlib.error as exc:
        raise ValueError(f"sequence {row['sequence']}: corrupt compressed payload") from exc
    if len(raw) != raw_count or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"sequence {row['sequence']}: compressed payload digest mismatch")
    try:
        result = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"sequence {row['sequence']}: invalid compressed event JSON") from exc
    if not isinstance(result, dict):
        raise ValueError(f"sequence {row['sequence']}: event payload is not an object")
    return result


def _load_boundary(connection: sqlite3.Connection, evidence: dict[str, Any]) -> tuple[
    dict[str, Any], dict[str, Any], list[dict[str, Any]], dict[str, Any],
]:
    branch_id = _normalized_id(evidence.get("branch_id"))
    world_id = _normalized_id(evidence.get("world_id"))
    evidence_head = evidence.get("last_seq")
    evidence_hash = evidence.get("final_hash")
    if not branch_id or not world_id or type(evidence_head) is not int or evidence_head < 0:
        raise ValueError("evidence.json must identify a world, branch and nonnegative last_seq")
    if not isinstance(evidence_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", evidence_hash):
        raise ValueError("evidence.json must contain a 64-character final_hash")

    target = connection.execute(
        "SELECT branch_id, world_id, parent_branch_id, fork_seq, head_seq, current_tick, "
        "state_hash, initial_state_json, state_json FROM world_branches "
        "WHERE branch_id = ? AND world_id = ?",
        (branch_id, world_id),
    ).fetchone()
    if target is None:
        raise ValueError("evidence branch/world pair is absent from world_branches")
    if target["head_seq"] != evidence_head or target["state_hash"].lower() != evidence_hash.lower():
        raise ValueError("evidence last_seq/final_hash does not match the current branch head/state_hash")

    head_state = _json_object(target["state_json"], "branch head state_json")
    if head_state.get("current_tick") != target["current_tick"]:
        raise ValueError("branch current_tick disagrees with its stored state_json")

    chain: list[sqlite3.Row] = []
    cursor = target
    seen: set[str] = set()
    while True:
        current_id = _normalized_id(cursor["branch_id"])
        if not current_id or current_id in seen:
            raise ValueError("branch lineage contains a cycle or invalid ID")
        seen.add(current_id)
        chain.append(cursor)
        parent_id = _normalized_id(cursor["parent_branch_id"])
        if parent_id is None:
            if cursor["fork_seq"] != 0:
                raise ValueError("root branch has a nonzero fork_seq with no parent history")
            break
        if type(cursor["fork_seq"]) is not int or cursor["fork_seq"] < 0:
            raise ValueError("branch fork_seq is invalid")
        parent = connection.execute(
            "SELECT branch_id, world_id, parent_branch_id, fork_seq, head_seq, current_tick, "
            "state_hash, initial_state_json, state_json FROM world_branches WHERE branch_id = ?",
            (parent_id,),
        ).fetchone()
        if parent is None or _normalized_id(parent["world_id"]) != world_id:
            raise ValueError("branch lineage has a missing or cross-world parent")
        if cursor["fork_seq"] > parent["head_seq"]:
            raise ValueError("branch fork_seq exceeds its parent's head")
        cursor = parent

    chain.reverse()
    root = chain[0]
    root_state = _json_object(root["initial_state_json"], "root initial_state_json")
    segments: list[tuple[str, int, int]] = []
    upper = evidence_head
    for row in reversed(chain):
        end_seq = min(upper, row["head_seq"])
        start_seq = row["fork_seq"] + 1
        if start_seq <= end_seq:
            segments.append((_normalized_id(row["branch_id"]) or "", start_seq, end_seq))
        upper = min(upper, row["fork_seq"])
    segments.reverse()

    event_rows: list[sqlite3.Row] = []
    for segment_id, first, last in segments:
        event_rows.extend(connection.execute(
            "SELECT sequence, tick, event_id, world_id, branch_id, event_type, payload_json, "
            "commit_boundary FROM world_events WHERE branch_id = ? AND world_id = ? "
            "AND sequence BETWEEN ? AND ? ORDER BY sequence",
            (segment_id, world_id, first, last),
        ).fetchall())
    event_rows.sort(key=lambda row: row["sequence"])

    start_seq = root["fork_seq"] + 1
    sequences = [row["sequence"] for row in event_rows]
    if sequences != list(range(start_seq, evidence_head + 1)):
        raise ValueError("branch lineage events have a gap, duplicate, or missing committed prefix")
    event_ids = [_normalized_id(row["event_id"]) for row in event_rows]
    if None in event_ids or len(event_ids) != len(set(event_ids)):
        raise ValueError("branch lineage contains a missing or duplicate event_id")
    previous_tick: int | None = None
    for row in event_rows:
        if _normalized_id(row["world_id"]) != world_id:
            raise ValueError(f"sequence {row['sequence']}: event belongs to another world")
        if type(row["tick"]) is not int or (previous_tick is not None and row["tick"] < previous_tick):
            raise ValueError(f"sequence {row['sequence']}: event tick is invalid or moves backwards")
        previous_tick = row["tick"]
    if event_rows and event_rows[-1]["commit_boundary"] not in (1, True):
        raise ValueError("evidenced head is not a complete committed command boundary")

    initial_calendar = root_state.get("calendar") or {}
    head_calendar = head_state.get("calendar") or {}
    day_seconds = head_calendar.get("day_seconds")
    if type(day_seconds) is not int or day_seconds <= 0 or initial_calendar.get("day_seconds") != day_seconds:
        raise ValueError("root and head state must agree on a positive day_seconds value")
    boundary = {
        "world_id": _display_id(evidence.get("world_id")),
        "branch_id": _display_id(evidence.get("branch_id")),
        "head_seq": evidence_head,
        "state_hash": evidence_hash.lower(),
        "current_tick": target["current_tick"],
        "day_seconds": day_seconds,
        "event_count_in_lineage": len(event_rows),
        "lineage_branch_ids": [_display_id(row["branch_id"]) for row in chain],
    }
    decoded_events: list[dict[str, Any]] = []
    for row in event_rows:
        if row["event_type"] not in RELEVANT_EVENT_TYPES:
            continue
        payload = _decode_event_payload(connection, row)
        payload_world_id = _normalized_id(payload.get("world_id"))
        payload_branch_id = _normalized_id(payload.get("branch_id"))
        row_branch_id = _normalized_id(row["branch_id"])
        if payload_world_id is not None and payload_world_id != world_id:
            raise ValueError(f"sequence {row['sequence']}: payload world_id differs from the evidenced world")
        if payload_branch_id is not None and payload_branch_id != row_branch_id:
            raise ValueError(f"sequence {row['sequence']}: payload branch_id differs from its event row")
        event_id = _normalized_id(row["event_id"])
        if event_id is None:
            raise ValueError(f"sequence {row['sequence']}: event_id is invalid")
        decoded_events.append({
            "sequence": row["sequence"],
            "tick": row["tick"],
            "event_id": event_id,
            "branch_id": row_branch_id,
            "event_type": row["event_type"],
            "payload": payload,
        })
    return boundary, head_state, decoded_events, root_state


def _entity_names(state: dict[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    entities = state.get("entities")
    if not isinstance(entities, dict):
        return names
    for entity_id, entity in entities.items():
        if isinstance(entity, dict) and isinstance(entity.get("name"), str):
            names[_normalized_id(entity_id) or ""] = entity["name"]
    return names


def _record_is_private_pair(record: dict[str, Any]) -> bool:
    owner_id = _normalized_id(record.get("owner_id"))
    holder_id = _normalized_id(record.get("holder_id"))
    visibility = record.get("visibility")
    if not isinstance(visibility, dict):
        return False
    subjects = visibility.get("subject_ids")
    return (
        record.get("kind") == "memory"
        and owner_id is not None
        and holder_id is not None
        and owner_id != holder_id
        and _normalized_id(record.get("subject_id")) == owner_id
        and visibility.get("policy") == "subject_ids"
        and isinstance(subjects, list)
        and {_normalized_id(value) for value in subjects} == {owner_id, holder_id}
        and type(record.get("received_tick")) is int
    )


def _step_cites_message(step: dict[str, Any], message_id: str, target_id: str) -> bool:
    arguments = step.get("arguments")
    if not isinstance(arguments, dict):
        return False
    target_ids = arguments.get("target_ids")
    return (
        step.get("capability_id") == "world.action.speak.v1"
        and _normalized_id(arguments.get("reply_to_memory_id")) == message_id
        and isinstance(target_ids, list)
        and target_id in {_normalized_id(value) for value in target_ids}
    )


def _skill_value(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    ticks = value.get("trained_ticks")
    if type(ticks) is not int or ticks < 0:
        return None
    level = value.get("level")
    last_practiced_tick = value.get("last_practiced_tick")
    if last_practiced_tick is not None and type(last_practiced_tick) is not int:
        return None
    try:
        parsed_level = Decimal(str(level))
        if not parsed_level.is_finite():
            return None
    except (InvalidOperation, ValueError):
        return None
    return {
        "level": str(parsed_level),
        "trained_ticks": ticks,
        "experience": value.get("experience"),
        "revision": value.get("revision"),
        "last_practiced_tick": last_practiced_tick,
    }


def _skill_component_timeline(
    root_state: dict[str, Any], events: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    current: dict[str, dict[str, dict[str, Any]]] = {}
    entities = root_state.get("entities") or {}
    if not isinstance(entities, dict):
        raise ValueError("root state entities must be an object")
    for entity_key, entity in entities.items():
        if not isinstance(entity, dict):
            continue
        entity_id = _normalized_id(entity_key)
        components = entity.get("components") or {}
        skills_component = components.get("skills") if isinstance(components, dict) else None
        skills = skills_component.get("skills") if isinstance(skills_component, dict) else None
        if entity_id and isinstance(skills, dict):
            current[entity_id] = {
                skill_id: parsed for skill_id, raw in skills.items()
                if (parsed := _skill_value(raw)) is not None
            }

    changes_by_event: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["event_type"] != "core.component_replaced.v1":
            continue
        payload = event["payload"]
        if payload.get("component_name") != "skills":
            continue
        person_id = _normalized_id(payload.get("entity_id"))
        replacement = payload.get("replacement")
        replacement_skills = replacement.get("skills") if isinstance(replacement, dict) else None
        if not person_id or not isinstance(replacement_skills, dict):
            raise ValueError(f"sequence {event['sequence']}: malformed skills component replacement")
        before_skills = current.get(person_id, {})
        after_skills = {
            skill_id: parsed for skill_id, raw in replacement_skills.items()
            if (parsed := _skill_value(raw)) is not None
        }
        deltas: dict[str, Any] = {}
        for skill_id, after in after_skills.items():
            before = before_skills.get(skill_id)
            if before != after:
                deltas[skill_id] = {"before": before, "after": after}
        changes_by_event[event["event_id"]] = {
            "person_id": person_id,
            "sequence": event["sequence"],
            "tick": event["tick"],
            "skill_deltas": deltas,
        }
        current[person_id] = after_skills
    return changes_by_event


def _validate_offer_receipt(
    event: dict[str, Any], kind: str, receipt: dict[str, Any],
) -> dict[str, Any]:
    review = event["payload"].get("review")
    if not isinstance(review, dict):
        raise ValueError(f"sequence {event['sequence']}: organization review is missing")
    goal = receipt.get("offered_goal")
    if not isinstance(goal, dict) or not isinstance(goal.get("conditions"), list):
        raise ValueError(f"sequence {event['sequence']}: {kind} receipt has no typed offered_goal")
    recipient_id = _normalized_id(receipt.get("recipient_id"))
    opportunity_goal_id = _normalized_id(goal.get("id"))
    strategy_goal_id = receipt.get("goal_id")
    if not recipient_id or not opportunity_goal_id or not isinstance(strategy_goal_id, str):
        raise ValueError(f"sequence {event['sequence']}: {kind} receipt is missing stable IDs")
    if _normalized_id(goal.get("owner_id")) != recipient_id:
        raise ValueError(f"sequence {event['sequence']}: {kind} goal owner differs from its recipient")
    if review.get("selected_goal_id") != strategy_goal_id:
        raise ValueError(f"sequence {event['sequence']}: receipt does not match selected strategy goal")

    result: dict[str, Any] = {
        "kind": kind,
        "delivery": {
            "sequence": event["sequence"],
            "tick": event["tick"],
            "event_id": _display_id(event["event_id"]),
        },
        "organization_id": _display_id(review.get("organization_id")),
        "strategy_id": review.get("strategy_id"),
        "strategy_goal_id": strategy_goal_id,
        "opportunity_goal_id": _display_id(goal.get("id")),
        "person_id": _display_id(receipt.get("recipient_id")),
    }
    if kind == "skill_development":
        skill_id = receipt.get("skill_id")
        conditions = goal["conditions"]
        if (
            not isinstance(skill_id, str)
            or len(conditions) != 1
            or not isinstance(conditions[0], dict)
            or conditions[0].get("kind") != "skill_practice_minimum"
            or _normalized_id(conditions[0].get("subject_id")) != recipient_id
            or conditions[0].get("skill_id") != skill_id
        ):
            raise ValueError(f"sequence {event['sequence']}: skill receipt and offered goal disagree")
        result["skill_id"] = skill_id
        result["offered_before"] = {
            "skill_level": str(receipt.get("skill_level_before")),
            "trained_ticks": receipt.get("trained_ticks_before"),
        }
    else:
        posting_id = _normalized_id(receipt.get("posting_id"))
        conditions = goal["conditions"]
        if (
            not posting_id
            or len(conditions) != 1
            or not isinstance(conditions[0], dict)
            or conditions[0].get("kind") != "npc_action_completed"
            or _normalized_id(conditions[0].get("subject_id")) != recipient_id
            or conditions[0].get("capability_id") != "world.action.take_job.v1"
            or conditions[0].get("argument_key") != "posting_id"
            or _normalized_id(conditions[0].get("argument_value")) != posting_id
        ):
            raise ValueError(f"sequence {event['sequence']}: work receipt and offered goal disagree")
        result["posting_id"] = _display_id(receipt.get("posting_id"))
    return result


def _plan_rows(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    rows: list[dict[str, Any]] = []
    by_plan: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        if event["event_type"] not in PLAN_TYPES:
            continue
        plan = event["payload"].get("plan")
        if not isinstance(plan, dict):
            raise ValueError(f"sequence {event['sequence']}: plan event has no plan object")
        plan_id = _normalized_id(plan.get("plan_id"))
        actor_id = _normalized_id(plan.get("actor_id"))
        if not plan_id or not actor_id:
            raise ValueError(f"sequence {event['sequence']}: plan event is missing plan/actor ID")
        row = {
            **event,
            "plan": plan,
            "plan_id": plan_id,
            "actor_id": actor_id,
            "goal_ids": {_normalized_id(value) for value in plan.get("goal_ids", []) if _normalized_id(value)},
        }
        rows.append(row)
        by_plan[plan_id].append(row)
    return rows, by_plan


def _select_offer_plan(
    offer: dict[str, Any], plan_rows: list[dict[str, Any]], plan_history: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, Any] | None, bool]:
    goal_id = _normalized_id(offer["opportunity_goal_id"])
    person_id = _normalized_id(offer["person_id"])
    if not goal_id or not person_id:
        return None, False
    already_selected_before_delivery = any(
        row["actor_id"] == person_id
        and row["sequence"] < offer["delivery"]["sequence"]
        and goal_id in row["goal_ids"]
        for versions in plan_history.values()
        for row in versions
    )
    if already_selected_before_delivery:
        return None, True
    candidates = [
        row for row in plan_rows
        if row["sequence"] > offer["delivery"]["sequence"]
        and row["tick"] >= offer["delivery"]["tick"]
        and row["actor_id"] == person_id
        and goal_id in row["goal_ids"]
    ]
    if not candidates:
        return None, False
    candidates.sort(key=lambda row: (row["sequence"], row["plan_id"]))
    for candidate in candidates:
        earlier_versions = [
            row for row in plan_history[candidate["plan_id"]]
            if row["sequence"] < offer["delivery"]["sequence"]
        ]
        if any(goal_id in row["goal_ids"] for row in earlier_versions):
            continue
        return candidate, False
    return None, True


def _consumed_step(plan: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    steps = plan.get("steps")
    current_step = plan.get("current_step")
    if not isinstance(steps, list) or type(current_step) is not int or current_step <= 0:
        return None
    index = current_step - 1
    if index >= len(steps) or not isinstance(steps[index], dict):
        return None
    return index, steps[index]


def _linked_plan_revision(
    plan_id: str, event_id: str, after_seq: int, before_seq: int,
    expected_person_id: str, expected_goal_id: str, action_kind: str, action_value: str,
    plan_history: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    for row in plan_history.get(plan_id, []):
        if not after_seq < row["sequence"] or row["sequence"] > before_seq:
            continue
        plan = row["plan"]
        if (
            row["actor_id"] != expected_person_id
            or expected_goal_id not in row["goal_ids"]
            or event_id not in {_normalized_id(value) for value in plan.get("evidence_refs", [])}
        ):
            continue
        consumed = _consumed_step(plan)
        if consumed is None:
            continue
        _, step = consumed
        arguments = step.get("arguments")
        if not isinstance(arguments, dict):
            continue
        if action_kind == "skill":
            action_matches = (
                step.get("capability_id") == "world.action.train.v1"
                and arguments.get("skill_id") == action_value
            )
        else:
            action_matches = (
                step.get("capability_id") == "world.action.take_job.v1"
                and _normalized_id(arguments.get("posting_id")) == action_value
            )
        if action_matches:
            return row
    return None


def _work_appointment_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    appointments: list[dict[str, Any]] = []
    for event in events:
        if event["event_type"] != "core.occupation_appointed.v1":
            continue
        payload = event["payload"]
        actor_id = _normalized_id(payload.get("actor_id"))
        posting_id = _normalized_id(payload.get("posting_id"))
        assignment = payload.get("resulting_assignment")
        if not actor_id or not posting_id or not isinstance(assignment, dict):
            raise ValueError(f"sequence {event['sequence']}: malformed occupation appointment")
        source = assignment.get("source")
        if (
            _normalized_id(assignment.get("actor_id")) != actor_id
            or _normalized_id(assignment.get("posting_id")) != posting_id
            or assignment.get("started_tick") != payload.get("effective_tick")
            or payload.get("effective_tick") != event["tick"]
            or not isinstance(source, dict)
            or _normalized_id(source.get("reference_id")) != event["event_id"]
        ):
            raise ValueError(f"sequence {event['sequence']}: appointment and assignment disagree")
        appointments.append({**event, "actor_id": actor_id, "posting_id": posting_id, "assignment": assignment})
    return appointments


def _audit_institution_opportunities(
    events: list[dict[str, Any]], plan_rows: list[dict[str, Any]],
    plan_history: dict[str, list[dict[str, Any]]], skill_changes: dict[str, dict[str, Any]],
    names: dict[str, str], max_examples: int, head_seq: int,
) -> dict[str, Any]:
    offers: list[dict[str, Any]] = []
    review_count = 0
    for event in events:
        if event["event_type"] != "core.organization_strategy_review_resolved.v1":
            continue
        review_count += 1
        review = event["payload"].get("review")
        if not isinstance(review, dict):
            raise ValueError(f"sequence {event['sequence']}: organization review has no review object")
        for kind, field in OPPORTUNITY_TYPES.items():
            receipt = review.get(field)
            if receipt is None:
                continue
            if not isinstance(receipt, dict):
                raise ValueError(f"sequence {event['sequence']}: {field} must be an object")
            offers.append(_validate_offer_receipt(event, kind, receipt))

    appointments = _work_appointment_rows(events)
    chains: list[dict[str, Any]] = []
    counts: dict[str, dict[str, int]] = {
        kind: {"delivered": 0, "selected": 0, "effect_linked": 0, "unknown": 0}
        for kind in OPPORTUNITY_TYPES
    }
    for offer in offers:
        kind = offer["kind"]
        counts[kind]["delivered"] += 1
        goal_id = _normalized_id(offer["opportunity_goal_id"]) or ""
        person_id = _normalized_id(offer["person_id"]) or ""
        selection, preexisting_only = _select_offer_plan(offer, plan_rows, plan_history)
        chain: dict[str, Any] = {
            **offer,
            "person_name": names.get(person_id),
        }
        if selection is None:
            chain["selection"] = None
            chain["outcome"] = {
                "status": "unknown",
                "reason": "goal_already_linked_before_delivery" if preexisting_only else "no_post_delivery_plan_selected_goal_by_head",
            }
            counts[kind]["unknown"] += 1
            chains.append(chain)
            continue

        counts[kind]["selected"] += 1
        plan_id = selection["plan_id"]
        chain["selection"] = {
            "sequence": selection["sequence"],
            "tick": selection["tick"],
            "event_id": _display_id(selection["event_id"]),
            "event_type": selection["event_type"],
            "plan_id": _display_id(selection["plan_id"]),
            "revision": selection["plan"].get("revision"),
            "status_at_selection": selection["plan"].get("status"),
            "selected_goal_id": _display_id(offer["opportunity_goal_id"]),
        }

        effect: dict[str, Any] | None = None
        unknown_reason = "selected_goal_has_no_linked_outcome_by_head"
        if kind == "skill_development":
            skill_id = offer["skill_id"]
            for row in plan_history.get(plan_id, []):
                if row["sequence"] <= selection["sequence"]:
                    continue
                plan = row["plan"]
                if (
                    row["actor_id"] != person_id
                    or goal_id not in row["goal_ids"]
                    or row["payload"].get("training_result") != "training_completed"
                ):
                    continue
                if row["event_id"] not in {
                    _normalized_id(value) for value in plan.get("evidence_refs", [])
                }:
                    unknown_reason = "training_result_event_is_not_in_plan_evidence"
                    continue
                consumed = _consumed_step(plan)
                if consumed is None:
                    continue
                _, step = consumed
                args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
                if step.get("capability_id") != "world.action.train.v1" or args.get("skill_id") != skill_id:
                    continue
                duration_ticks = args.get("duration_ticks")
                if type(duration_ticks) is not int or duration_ticks <= 0:
                    unknown_reason = "consumed_train_step_has_no_valid_duration"
                    continue
                linked_changes = [
                    (reference, skill_changes.get(_normalized_id(reference) or ""))
                    for reference in plan.get("evidence_refs", [])
                ]
                linked = next((
                    (reference, delta) for reference, delta in linked_changes
                    if delta is not None
                    and delta["person_id"] == person_id
                    and skill_id in delta["skill_deltas"]
                    and delta["sequence"] > selection["sequence"]
                    and delta["sequence"] < row["sequence"]
                ), None)
                if linked is None:
                    unknown_reason = "training_receipt_has_no_linked_skill_component_change"
                    continue
                component_id, delta = linked
                change = delta["skill_deltas"][skill_id]
                before, after = change["before"], change["after"]
                actual_delta = after["trained_ticks"] - before["trained_ticks"] if before is not None else 0
                if (
                    before is None
                    or actual_delta != duration_ticks
                    or after.get("last_practiced_tick") != delta["tick"]
                ):
                    unknown_reason = "linked_skill_component_does_not_match_the_consumed_training_step"
                    continue
                effect = {
                    "status": "skill_changed",
                    "training_result": {
                        "sequence": row["sequence"],
                        "tick": row["tick"],
                        "event_id": _display_id(row["event_id"]),
                    },
                    "skill_component_change": {
                        "sequence": delta["sequence"],
                        "tick": delta["tick"],
                        "event_id": _display_id(component_id),
                        "skill_id": skill_id,
                        "before": before,
                        "after": after,
                        "trained_ticks_delta": actual_delta,
                        "planned_duration_ticks": duration_ticks,
                    },
                }
                break
        else:
            posting_id = _normalized_id(offer["posting_id"]) or ""
            for appointment in appointments:
                if (
                    appointment["sequence"] <= selection["sequence"]
                    or appointment["actor_id"] != person_id
                    or appointment["posting_id"] != posting_id
                ):
                    continue
                linked_row = _linked_plan_revision(
                    plan_id, appointment["event_id"], appointment["sequence"], head_seq,
                    person_id, goal_id, "posting", posting_id, plan_history,
                )
                if linked_row is None:
                    unknown_reason = "matching_appointment_exists_without_plan_evidence_link"
                    continue
                effect = {
                    "status": "appointed",
                    "appointment": {
                        "sequence": appointment["sequence"],
                        "tick": appointment["tick"],
                        "event_id": _display_id(appointment["event_id"]),
                        "assignment_id": _display_id(appointment["assignment"].get("assignment_id")),
                        "posting_id": _display_id(offer["posting_id"]),
                        "started_tick": appointment["assignment"].get("started_tick"),
                    },
                    "plan_result": {
                        "sequence": linked_row["sequence"],
                        "tick": linked_row["tick"],
                        "event_id": _display_id(linked_row["event_id"]),
                    },
                }
                break

        if effect is None:
            chain["outcome"] = {"status": "unknown", "reason": unknown_reason}
            counts[kind]["unknown"] += 1
        else:
            chain["outcome"] = effect
            counts[kind]["effect_linked"] += 1
        chains.append(chain)

    receipts_by_kind = {kind: counts[kind]["delivered"] for kind in OPPORTUNITY_TYPES}
    legacy_note = None
    if not offers:
        legacy_note = (
            "No v3 work_application_offer or skill_development_offer receipt was present through this head. "
            "Legacy review goals are not treated as delivered v3 opportunities."
        )
    return {
        "organization_review_events": review_count,
        "v3_receipts_by_kind": receipts_by_kind,
        "chains_by_kind": counts,
        "chains": chains[:max_examples],
        "total_chains": len(chains),
        "legacy_note": legacy_note,
    }


def _audit_private_message_chains(
    events: list[dict[str, Any]], plan_rows: list[dict[str, Any]],
    plan_history: dict[str, list[dict[str, Any]]], names: dict[str, str],
    day_seconds: int, max_examples: int, head_seq: int,
) -> dict[str, Any]:
    messages: dict[str, dict[str, Any]] = {}
    deliveries: list[dict[str, Any]] = []
    for event in events:
        if event["event_type"] != "core.knowledge_acquired.v1":
            continue
        record = event["payload"].get("record")
        if not isinstance(record, dict) or not _record_is_private_pair(record):
            continue
        record_id = _normalized_id(record.get("id"))
        if not record_id:
            raise ValueError(f"sequence {event['sequence']}: private memory has no record ID")
        if record.get("received_tick") != event["tick"]:
            raise ValueError(f"sequence {event['sequence']}: private memory received_tick differs from event tick")
        item = {
            "sequence": event["sequence"],
            "tick": event["tick"],
            "event_id": _display_id(event["event_id"]),
            "record_id": _display_id(record.get("id")),
            "owner_id": _normalized_id(record.get("owner_id")),
            "holder_id": _normalized_id(record.get("holder_id")),
            "speech_reply_to": _normalized_id(record.get("speech_reply_to")),
            "event_id_normalized": event["event_id"],
            "record_id_normalized": record_id,
        }
        messages[record_id] = item
        deliveries.append({**item, "record": record})

    plans_by_actor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in plan_rows:
        if row["event_type"] == "core.npc_plan_created.v1":
            plans_by_actor[row["actor_id"]].append(row)
    for rows in plans_by_actor.values():
        rows.sort(key=lambda row: row["sequence"])

    counts = {
        "pair_private_memory_events": len(messages),
        "next_plan_explicitly_cites_prior_message": 0,
        "month_scale_explicit_chains": 0,
        "reply_deliveries_linked_to_plan_evidence": 0,
        "reply_deliveries_without_plan_evidence_link": 0,
        "explicit_plans_without_reply_delivery_by_head": 0,
    }
    candidate_rows: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for message_id, message in sorted(messages.items(), key=lambda item: item[1]["sequence"]):
        next_plan = next((
            row for row in plans_by_actor.get(message["holder_id"], [])
            if row["sequence"] > message["sequence"]
        ), None)
        if next_plan is None:
            continue
        steps = next_plan["plan"].get("steps")
        if not isinstance(steps, list):
            continue
        cited_steps = [
            index for index, step in enumerate(steps)
            if isinstance(step, dict) and _step_cites_message(step, message_id, message["owner_id"])
        ]
        if not cited_steps:
            continue
        counts["next_plan_explicitly_cites_prior_message"] += 1
        elapsed_ticks = next_plan["tick"] - message["tick"]
        if elapsed_ticks < 30 * day_seconds:
            continue
        month_windows = next_plan["tick"] // (30 * day_seconds) - message["tick"] // (30 * day_seconds)
        counts["month_scale_explicit_chains"] += 1
        candidate: dict[str, Any] = {
            "source_message": {
                "sequence": message["sequence"],
                "tick": message["tick"],
                "event_id": message["event_id"],
                "record_id": message["record_id"],
                "sender_id": _display_id(message["owner_id"]),
                "sender_name": names.get(message["owner_id"]),
                "recipient_id": _display_id(message["holder_id"]),
                "recipient_name": names.get(message["holder_id"]),
            },
            "next_plan": {
                "sequence": next_plan["sequence"],
                "tick": next_plan["tick"],
                "event_id": _display_id(next_plan["event_id"]),
                "plan_id": _display_id(next_plan["plan_id"]),
                "revision": next_plan["plan"].get("revision"),
                "person_id": _display_id(next_plan["actor_id"]),
                "person_name": names.get(next_plan["actor_id"]),
                "cited_step_indices": cited_steps,
                "action": "world.action.speak.v1",
                "target_ids": sorted({
                    _display_id(value)
                    for index in cited_steps
                    for value in (
                        steps[index].get("arguments", {}).get("target_ids", [])
                        if isinstance(steps[index].get("arguments"), dict) else []
                    )
                    if _normalized_id(value)
                }),
                "reply_to_memory_id": message["record_id"],
            },
            "elapsed_ticks": elapsed_ticks,
            "elapsed_days": round(elapsed_ticks / day_seconds, 3),
            "crossed_30_day_windows": month_windows,
            "delivery": None,
            "outcome": {"status": "unknown", "reason": "reply_delivery_not_observed_by_head"},
        }

        reply_candidates = [
            item for item in deliveries
            if item["sequence"] > next_plan["sequence"]
            and item["speech_reply_to"] == message_id
            and item["owner_id"] == message["holder_id"]
            and item["holder_id"] == message["owner_id"]
        ]
        linked_delivery: tuple[dict[str, Any], dict[str, Any]] | None = None
        unlinked_delivery: dict[str, Any] | None = None
        for delivery in reply_candidates:
            if unlinked_delivery is None:
                unlinked_delivery = delivery
            revision = None
            # A speech step has a different action signature from employment
            # or training; require its consumed step and exact delivery event.
            for row in plan_history.get(next_plan["plan_id"], []):
                if not delivery["sequence"] < row["sequence"] <= head_seq:
                    continue
                plan = row["plan"]
                consumed = _consumed_step(plan)
                if (
                    row["actor_id"] == message["holder_id"]
                    and consumed is not None
                    and consumed[0] in cited_steps
                    and _step_cites_message(consumed[1], message_id, message["owner_id"])
                    and delivery["event_id_normalized"] in {
                        _normalized_id(value) for value in plan.get("evidence_refs", [])
                    }
                ):
                    revision = row
                    break
            if revision is not None:
                linked_delivery = (delivery, revision)
                break

        if linked_delivery is not None:
            delivery, revision = linked_delivery
            candidate["delivery"] = {
                "sequence": delivery["sequence"],
                "tick": delivery["tick"],
                "event_id": delivery["event_id"],
                "record_id": delivery["record_id"],
                "speech_reply_to": message["record_id"],
                "sender_id": _display_id(delivery["owner_id"]),
                "recipient_id": _display_id(delivery["holder_id"]),
            }
            candidate["plan_result_receipt"] = {
                "sequence": revision["sequence"],
                "tick": revision["tick"],
                "event_id": _display_id(revision["event_id"]),
                "plan_id": _display_id(revision["plan_id"]),
            }
            candidate["outcome"] = {"status": "verified_reply_delivery_linked_to_plan_evidence"}
            counts["reply_deliveries_linked_to_plan_evidence"] += 1
            candidate_rows.append(candidate)
        elif unlinked_delivery is not None:
            candidate["delivery"] = {
                "sequence": unlinked_delivery["sequence"],
                "tick": unlinked_delivery["tick"],
                "event_id": unlinked_delivery["event_id"],
                "record_id": unlinked_delivery["record_id"],
                "speech_reply_to": message["record_id"],
                "sender_id": _display_id(unlinked_delivery["owner_id"]),
                "recipient_id": _display_id(unlinked_delivery["holder_id"]),
            }
            candidate["outcome"] = {
                "status": "unknown",
                "reason": "reciprocal_private_delivery_exists_but_plan_evidence_link_is_missing",
            }
            counts["reply_deliveries_without_plan_evidence_link"] += 1
            unresolved.append(candidate)
        else:
            counts["explicit_plans_without_reply_delivery_by_head"] += 1
            unresolved.append(candidate)

    return {
        "method": "next plan created by the recipient must cite the prior pair-private record via reply_to_memory_id and target the sender; a later reciprocal private KnowledgeRecord must set speech_reply_to to that exact record and be present in the plan's evidence_refs.",
        "month_scale_definition": "at least 30 elapsed world days; crossed_30_day_windows uses fixed 30-day windows, not a named calendar month",
        "counts": counts,
        "verified_chain_count": len(candidate_rows),
        "examples": candidate_rows[:max_examples],
        "unresolved_examples": unresolved[:max_examples],
        "private_text_included": False,
    }


def audit(evidence_directory: Path, *, max_examples: int = 12) -> dict[str, Any]:
    evidence_path = evidence_directory / "evidence.json"
    database_path = evidence_directory / "world-engine.db"
    if not evidence_path.is_file() or not database_path.is_file():
        raise ValueError("expected evidence.json and world-engine.db in the supplied directory")
    evidence = _json_object(evidence_path.read_bytes(), "evidence.json")
    connection = _open_read_only(database_path)
    try:
        boundary, head_state, events, root_state = _load_boundary(connection, evidence)
    finally:
        connection.close()

    names = _entity_names(head_state)
    plan_rows, plan_history = _plan_rows(events)
    skill_changes = _skill_component_timeline(root_state, events)
    opportunities = _audit_institution_opportunities(
        events, plan_rows, plan_history, skill_changes, names, max_examples, boundary["head_seq"],
    )
    private_chains = _audit_private_message_chains(
        events, plan_rows, plan_history, names, boundary["day_seconds"], max_examples, boundary["head_seq"],
    )
    return {
        "schema_version": 1,
        "boundary": boundary,
        "institutional_opportunity_chains": opportunities,
        "cross_month_private_message_chains": private_chains,
        "analysis_limits": [
            "Only exact committed event, goal, plan, person, posting/skill and evidence references create a causal link.",
            "An absent selection or effect is reported as unknown through this head; it is not treated as a refusal or permanent failure.",
            "An appointment event proves a WorkAssignment started, not that a shift was attended or wages were paid.",
            "This report validates the evidence head against stored branch head/state_hash and audits that prefix; it does not replay or independently recompute state_hash.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "evidence_directory",
        type=Path,
        help="directory containing the pinned evidence.json and world-engine.db",
    )
    parser.add_argument("--max-examples", type=int, default=12, help="maximum verified/unresolved examples per section")
    parser.add_argument("--output", type=Path, help="optional UTF-8 JSON output path; otherwise writes to stdout")
    args = parser.parse_args(argv)
    if not 0 <= args.max_examples <= 1000:
        parser.error("--max-examples must be between 0 and 1000")
    try:
        report = audit(args.evidence_directory, max_examples=args.max_examples)
        encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.output is None:
            sys.stdout.write(encoded)
        else:
            args.output.write_text(encoded, encoding="utf-8", newline="\n")
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"audit failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
