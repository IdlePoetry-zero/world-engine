#!/usr/bin/env python3
"""Read-only, head-pinned audit of overlapping NPC social and report plans.

The audit follows committed event sequence, binds a plan to a social request
revision only when persisted request/plan data proves that binding, and links
effects only through plan evidence_refs plus the consumed action step. It never
starts a simulation, replays into the database, or emits private message text.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any
import uuid


EVENT_TYPES = {
    "core.social_request_changed.v1",
    "core.goal_created.v1",
    "core.goal_updated.v1",
    "core.npc_plan_created.v1",
    "core.npc_plan_revised.v1",
    "core.npc_plan_review_resolved.v1",
    "core.knowledge_acquired.v1",
    "core.private_gift_changed.v1",
    "core.resource_transferred.v1",
}
PLAN_TYPES = {"core.npc_plan_created.v1", "core.npc_plan_revised.v1"}
OPEN_REQUEST_STATUSES = {"pending", "countered", "deferred"}
ACTIVE_PLAN_STATUSES = {"ready", "running"}
SOCIAL_CHOICES = {
    "question": ("answer", "defer", "offer_private_gift"),
    "request": ("request_response",),
}
REPLY_ARGUMENT_KEYS = {"reply_to_memory_id", "dialogue_question_memory_id", "dialogue_request_id"}


def _norm(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value.replace("-", "").lower()


def _show(value: object) -> str | None:
    normalized = _norm(value)
    if normalized is None:
        return None
    try:
        if len(normalized) == 32:
            return str(uuid.UUID(hex=normalized))
    except ValueError:
        pass
    return str(value)


def _id_set(value: object) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {key for item in value if (key := _norm(item)) is not None}


def _num(value: object) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return str(parsed) if parsed.is_finite() else None


def _existing_auditor():
    path = Path(__file__).with_name("audit-institution-opportunity-chains.py")
    spec = importlib.util.spec_from_file_location("_world_engine_boundary_audit", path)
    if spec is None or spec.loader is None:
        raise ValueError("could not load the shared read-only boundary validator")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.RELEVANT_EVENT_TYPES.update(EVENT_TYPES)
    return module


def _source_event_sequences(
    database_path: Path, boundary: dict[str, Any], event_ids: set[str],
) -> dict[str, int]:
    """Resolve source_event_id references only inside the validated lineage."""
    normalized_ids = {_norm(value) for value in event_ids}
    normalized_ids.discard(None)
    if not normalized_ids:
        return {}

    validator = _existing_auditor()
    connection = validator._open_read_only(database_path)
    try:
        lineage = [_norm(value) for value in boundary.get("lineage_branch_ids", [])]
        if not lineage or any(value is None for value in lineage):
            return {}
        placeholders = ",".join("?" for _ in lineage)
        branch_rows = connection.execute(
            f"SELECT branch_id, fork_seq FROM world_branches WHERE branch_id IN ({placeholders})",
            tuple(lineage),
        ).fetchall()
        branches = {_norm(row["branch_id"]): row for row in branch_rows}
        if set(branches) != set(lineage):
            return {}

        start_by_branch = {branch_id: branches[branch_id]["fork_seq"] + 1 for branch_id in lineage}
        end_by_branch = {
            branch_id: (
                branches[lineage[index + 1]]["fork_seq"]
                if index + 1 < len(lineage) else boundary["head_seq"]
            )
            for index, branch_id in enumerate(lineage)
        }
        resolved: dict[str, int] = {}
        normalized_list = sorted(normalized_ids)
        for offset in range(0, len(normalized_list), 400):
            chunk = normalized_list[offset:offset + 400]
            marks = ",".join("?" for _ in chunk)
            rows = connection.execute(
                f"SELECT event_id, branch_id, sequence FROM world_events WHERE event_id IN ({marks})",
                tuple(chunk),
            ).fetchall()
            for row in rows:
                event_id = _norm(row["event_id"])
                branch_id = _norm(row["branch_id"])
                sequence = row["sequence"]
                if (
                    event_id and branch_id in start_by_branch
                    and type(sequence) is int
                    and start_by_branch[branch_id] <= sequence <= end_by_branch[branch_id]
                ):
                    resolved[event_id] = sequence
        return resolved
    finally:
        connection.close()


def _request_anchor(request: dict[str, Any]) -> str | None:
    for key in ("response_anchor_memory_id", "question_memory_id", "latest_memory_id"):
        value = _norm(request.get(key))
        if value:
            return value
    return None


def _counterpart(request: dict[str, Any], actor_id: str) -> str | None:
    requester = _norm(request.get("requester_id"))
    recipient = _norm(request.get("recipient_id"))
    if actor_id == requester:
        return recipient
    if actor_id == recipient:
        return requester
    return None


def _active_request(request: dict[str, Any], actor_id: str, tick: int | None = None) -> bool:
    structurally_open = (
        request.get("status") in OPEN_REQUEST_STATUSES
        and _norm(request.get("response_owner_id")) == actor_id
    )
    if not structurally_open or tick is None:
        return structurally_open
    due_tick = request.get("due_tick")
    opportunity_tick = request.get("response_opportunity_tick")
    deferred_tick = request.get("deferred_until_tick")
    return not (
        type(due_tick) is int and tick > due_tick
        or type(opportunity_tick) is int and tick < opportunity_tick
        or type(deferred_tick) is int and tick < deferred_tick
    )


def _request_at(
    request_id: str, sequence: int, request_history: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    return next((
        row["request"] for row in reversed(request_history.get(request_id, []))
        if row["sequence"] < sequence
    ), None)


def _step_rows(plan: dict[str, Any], *, remaining: bool = True) -> list[tuple[int, dict[str, Any]]]:
    steps = plan.get("steps")
    index = plan.get("current_step")
    if not isinstance(steps, list) or type(index) is not int or index < 0:
        return []
    start = index if remaining else max(0, index - 1)
    return [(i, step) for i, step in enumerate(steps[start:], start) if isinstance(step, dict)]


def _consumed_step(plan: dict[str, Any]) -> dict[str, Any] | None:
    index = plan.get("current_step")
    steps = plan.get("steps")
    if type(index) is not int or index <= 0 or not isinstance(steps, list) or index > len(steps):
        return None
    row = steps[index - 1]
    return row if isinstance(row, dict) else None


def _binding_for_plan(
    plan: dict[str, Any], sequence: int, request_history: dict[str, list[dict[str, Any]]],
    current_requests: dict[str, dict[str, Any]], goals: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    actor_id = _norm(plan.get("actor_id"))
    goal_ids = _id_set(plan.get("goal_ids"))
    candidates: dict[tuple[str, int], set[str]] = defaultdict(set)
    explicit = _norm(plan.get("social_response_request_id"))
    explicit_revision = plan.get("social_response_revision")

    def add_candidate(request_id: str | None, revision: object, proof: str) -> None:
        if request_id is None or type(revision) is not int or revision < 1:
            return
        rows = [
            row for row in request_history.get(request_id, [])
            if row["sequence"] < sequence and row["request"].get("revision") == revision
        ]
        if not rows:
            return
        request = rows[-1]["request"]
        if actor_id and _norm(request.get("response_owner_id")) == actor_id:
            candidates[(request_id, revision)].add(proof)

    if explicit is not None or explicit_revision is not None:
        if explicit is not None and type(explicit_revision) is int:
            add_candidate(explicit, explicit_revision, "plan_social_response_binding")
        if not candidates:
            return {
                "status": "unknown", "reason": "explicit_plan_binding_has_no_matching_request_revision",
                "request_id": _show(explicit), "revision": explicit_revision if type(explicit_revision) is int else None,
                "proof": [],
            }

    for request_id, history in request_history.items():
        for row in history:
            request = row["request"]
            revision = request.get("revision")
            if row["sequence"] >= sequence or type(revision) is not int or not actor_id:
                continue
            if _norm(request.get("response_owner_id")) != actor_id:
                continue
            choices = SOCIAL_CHOICES.get(request.get("dialogue_kind"), SOCIAL_CHOICES["request"])
            try:
                base = uuid.UUID(hex=request_id)
            except ValueError:
                continue
            for choice in choices:
                goal_id = uuid.uuid5(base, f"npc.social_response_goal.v1:{revision}:{choice}").hex
                if goal_id in goal_ids:
                    candidates[(request_id, revision)].add(f"deterministic_response_goal:{choice}")

    for goal_id in goal_ids:
        goal_row = goals.get(goal_id)
        if goal_row is None or goal_row["sequence"] >= sequence:
            continue
        goal = goal_row["goal"]
        if _norm(goal.get("owner_id")) != actor_id:
            continue
        for condition in goal.get("conditions", []):
            if not isinstance(condition, dict) or condition.get("kind") != "npc_action_completed":
                continue
            if condition.get("capability_id") != "world.action.speak.v1":
                continue
            key = condition.get("argument_key")
            value = _norm(condition.get("argument_value"))
            target = _norm(condition.get("target_id"))
            if key not in REPLY_ARGUMENT_KEYS or value is None:
                continue
            if key == "dialogue_request_id":
                request = current_requests.get(value)
                if request and actor_id and _active_request(request, actor_id, plan.get("created_tick")):
                    add_candidate(value, request.get("revision"), "response_goal_request_condition")
                continue
            for request_id, request in current_requests.items():
                if not actor_id or not _active_request(request, actor_id, plan.get("created_tick")):
                    continue
                if _request_anchor(request) != value or _counterpart(request, actor_id) != target:
                    continue
                add_candidate(request_id, request.get("revision"), "response_goal_message_anchor")

    # Old plans sometimes predate the dedicated social_response_* fields and
    # store only the exact private reply anchor in their action step.
    for _, step in _step_rows(plan):
        if step.get("capability_id") != "world.action.speak.v1":
            continue
        args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
        anchor = _norm(args.get("reply_to_memory_id"))
        targets = _id_set(args.get("target_ids"))
        if anchor is None:
            continue
        for request_id, request in current_requests.items():
            if (
                actor_id and _active_request(request, actor_id, plan.get("created_tick"))
                and _request_anchor(request) == anchor
                and _counterpart(request, actor_id) in targets
            ):
                add_candidate(request_id, request.get("revision"), "current_request_reply_anchor")

    if explicit is not None and type(explicit_revision) is int:
        requested_key = (explicit, explicit_revision)
        if requested_key not in candidates:
            return {
                "status": "unknown", "reason": "explicit_plan_binding_conflicts_with_request_history",
                "request_id": _show(explicit), "revision": explicit_revision,
                "proof": [],
            }
        candidates = {requested_key: candidates[requested_key]}

    if len(candidates) != 1:
        return {
            "status": "unknown",
            "reason": "no_exact_request_revision_match" if not candidates else "multiple_request_revision_matches",
            "candidate_count": len(candidates), "proof": [],
        }
    (request_id, revision), proofs = next(iter(candidates.items()))
    current = current_requests.get(request_id)
    open_now = bool(current and current.get("revision") == revision and actor_id
                    and _active_request(current, actor_id, plan.get("created_tick")))
    if current is None:
        open_reason = "request_current_state_unavailable"
    elif current.get("revision") != revision:
        open_reason = "request_revision_already_advanced"
    elif not _active_request(current, actor_id or ""):
        open_reason = "request_revision_not_open_or_not_owned_by_actor"
    elif not _active_request(current, actor_id or "", plan.get("created_tick")):
        open_reason = "request_response_window_not_open_at_plan_tick"
    else:
        open_reason = None
    request_version = next((
        row["request"] for row in request_history.get(request_id, [])
        if row["sequence"] < sequence and row["request"].get("revision") == revision
    ), None)
    choices = []
    if request_version:
        try:
            base = uuid.UUID(hex=request_id)
            for choice in SOCIAL_CHOICES.get(request_version.get("dialogue_kind"), SOCIAL_CHOICES["request"]):
                if uuid.uuid5(base, f"npc.social_response_goal.v1:{revision}:{choice}").hex in goal_ids:
                    choices.append(choice)
        except ValueError:
            pass
    return {
        "status": "exact", "request_id": request_id, "revision": revision,
        "proof": sorted(proofs), "choice_ids": sorted(set(choices)),
        "open_when_planned": open_now,
        "not_open_reason": open_reason,
        "current_request_revision_at_plan": current.get("revision") if current else None,
        "current_request_status_at_plan": current.get("status") if current else None,
        "anchor_memory_id": _request_anchor(request_version or {}),
        "counterpart_id": _show(_counterpart(request_version or {}, actor_id or "")),
    }


def _report_scopes(plan: dict[str, Any], sequence: int, goals: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    actor = _norm(plan.get("actor_id"))
    if not actor:
        return []
    targets_in_steps: set[str] = set()
    steps = plan.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict) or step.get("capability_id") != "world.action.speak.v1":
                continue
            args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
            targets_in_steps.update(_id_set(args.get("target_ids")))
    found: set[tuple[str, str]] = set()
    for goal_id in _id_set(plan.get("goal_ids")):
        row = goals.get(goal_id)
        if row is None or row["sequence"] >= sequence:
            continue
        goal = row["goal"]
        if _norm(goal.get("owner_id")) != actor:
            continue
        for condition in goal.get("conditions", []):
            if not isinstance(condition, dict) or condition.get("kind") != "report_topic_inspection":
                continue
            if _norm(condition.get("subject_id")) != actor:
                continue
            target, topic = _norm(condition.get("target_id")), _norm(condition.get("evidence_id"))
            if target and topic and target in targets_in_steps:
                found.add((target, topic))
    return [{"actor_id": actor, "target_id": target, "topic_record_id": topic} for target, topic in sorted(found)]


def _inspection_report_sources(
    record: dict[str, Any], owner_id: str, source_records: dict[str, dict[str, Any]],
    source_record_sequences: dict[str, int], effect_sequence: int,
) -> tuple[str, str] | None:
    """Return (inspection id, original topic id) for a well-formed report memory.

    The inspection receipt is owned by the reporting actor, but its subject is
    the entity from the original observation. Those identities are commonly
    different, so validate the receipt against the original topic's subject
    rather than assuming the receipt subject is its owner.
    """
    refs = record.get("source_refs")
    if not isinstance(refs, list) or len(refs) != 2:
        return None
    inspection_id, topic_id = (_norm(refs[0]), _norm(refs[1]))
    owner = _norm(owner_id)
    if not inspection_id or not topic_id or not owner:
        return None
    inspection = source_records.get(inspection_id)
    topic = source_records.get(topic_id)
    if not isinstance(inspection, dict) or not isinstance(topic, dict):
        return None
    if (
        source_record_sequences.get(inspection_id, effect_sequence) >= effect_sequence
        or source_record_sequences.get(topic_id, effect_sequence) >= effect_sequence
    ):
        return None
    topic_subject = _norm(topic.get("subject_id"))
    if not topic_subject:
        return None
    if (
        topic.get("kind") != "observation"
        or _norm(topic.get("holder_id")) != owner
        or inspection.get("kind") != "observation"
        or _norm(inspection.get("owner_id")) != owner
        or _norm(inspection.get("subject_id")) != topic_subject
        or not isinstance(inspection.get("source_refs"), list)
        or len(inspection["source_refs"]) != 1
        or _norm(inspection["source_refs"][0]) != topic_id
        or inspection.get("topic_inspection") not in {"discovered", "nothing_hidden_found"}
    ):
        return None
    return inspection_id, topic_id


def _plan_scopes(
    row: dict[str, Any], current_requests: dict[str, dict[str, Any]], goals: dict[str, dict[str, Any]],
    gifts: dict[str, dict[str, Any]], current_tick: int,
) -> list[tuple[str, ...]]:
    plan, actor, binding = row["plan"], row["actor_id"], row["binding"]
    if plan.get("status") not in ACTIVE_PLAN_STATUSES:
        return []
    scopes: set[tuple[str, ...]] = set()
    if binding.get("status") == "exact":
        request_id, revision = binding["request_id"], binding["revision"]
        current = current_requests.get(request_id)
        if (
            current and current.get("revision") == revision and _active_request(current, actor, current_tick)
        ):
            scopes.add(("social_request_revision", actor, request_id, str(revision)))
    for report in _report_scopes(plan, row["sequence"], goals):
        scopes.add(("report_topic", report["actor_id"], report["topic_record_id"], report["target_id"]))
    for _, step in _step_rows(plan):
        if step.get("capability_id") != "world.action.resolve_private_gift.v1":
            continue
        args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
        gift_id = _norm(args.get("gift_id"))
        gift = gifts.get(gift_id or "")
        if gift_id and gift and gift.get("status") == "pending":
            scopes.add(("private_gift_resolution", actor, gift_id, str(gift.get("revision"))))
    if binding.get("status") != "exact":
        for _, step in _step_rows(plan):
            if step.get("capability_id") != "world.action.speak.v1":
                continue
            args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
            anchor = _norm(args.get("reply_to_memory_id"))
            for target in _id_set(args.get("target_ids")):
                if anchor:
                    scopes.add(("unbound_reply_anchor", actor, anchor, target))
    return sorted(scopes)


def _current_overlaps(
    current_plans: dict[str, dict[str, Any]], current_requests: dict[str, dict[str, Any]],
    goals: dict[str, dict[str, Any]], gifts: dict[str, dict[str, Any]], current_tick: int,
) -> dict[tuple[tuple[str, ...], str, str], dict[str, Any]]:
    by_scope: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for plan_id, row in current_plans.items():
        for scope in _plan_scopes(row, current_requests, goals, gifts, current_tick):
            by_scope[scope].append(plan_id)
    overlaps = {}
    for scope, plan_ids in by_scope.items():
        unique = sorted(set(plan_ids))
        for i, left in enumerate(unique):
            for right in unique[i + 1:]:
                left_row, right_row = current_plans[left], current_plans[right]
                overlaps[(scope, left, right)] = {
                    "scope": scope, "left": left, "right": right,
                    "left_status": left_row["plan"].get("status"),
                    "right_status": right_row["plan"].get("status"),
                }
    return overlaps


def _find_linked_plans(
    event: dict[str, Any], plan_history: dict[str, list[dict[str, Any]]],
    matches_step,
) -> list[dict[str, Any]]:
    found = []
    event_id = event["event_id"]
    for plan_id, rows in plan_history.items():
        for row in rows:
            if row["sequence"] <= event["sequence"]:
                continue
            refs = _id_set(row["plan"].get("evidence_refs"))
            step = _consumed_step(row["plan"])
            if event_id not in refs or step is None or not matches_step(row, step):
                continue
            found.append({
                "plan_id": plan_id, "actor_id": row["actor_id"], "sequence": row["sequence"],
                "tick": row["tick"], "revision": row["plan"].get("revision"),
                "binding": row["binding"], "plan": row["plan"],
            })
            break
    return sorted(found, key=lambda row: (row["sequence"], row["plan_id"]))


def _public_link(link: dict[str, Any]) -> dict[str, Any]:
    binding = link["binding"]
    return {
        "plan_id": _show(link["plan_id"]), "plan_revision": link["revision"],
        "plan_event_sequence": link["sequence"], "plan_event_tick": link["tick"],
        "request_binding": {
            "status": binding.get("status"), "request_id": _show(binding.get("request_id")),
            "revision": binding.get("revision"), "proof": binding.get("proof", []),
        } if binding.get("status") == "exact" else {"status": "unknown", "reason": binding.get("reason")},
    }


def _audit(evidence_directory: Path, max_examples: int) -> dict[str, Any]:
    evidence_path = evidence_directory / "evidence.json"
    database_path = evidence_directory / "world-engine.db"
    if not evidence_path.is_file() or not database_path.is_file():
        raise ValueError("expected evidence.json and world-engine.db in the supplied directory")
    validator = _existing_auditor()
    evidence = validator._json_object(evidence_path.read_bytes(), "evidence.json")
    connection = validator._open_read_only(database_path)
    try:
        boundary, head_state, events, root_state = validator._load_boundary(connection, evidence)
    finally:
        connection.close()

    request_history: dict[str, list[dict[str, Any]]] = defaultdict(list)
    current_requests: dict[str, dict[str, Any]] = {}
    for raw in root_state.get("social_requests", []):
        if isinstance(raw, dict) and (request_id := _norm(raw.get("request_id"))):
            current_requests[request_id] = raw
            request_history[request_id].append({"sequence": 0, "tick": 0, "request": raw})
    goals: dict[str, dict[str, Any]] = {}
    for raw in root_state.get("goals", []):
        if isinstance(raw, dict) and (goal_id := _norm(raw.get("id"))):
            goals[goal_id] = {"sequence": 0, "goal": raw}
    gifts: dict[str, dict[str, Any]] = {}
    for raw in root_state.get("private_gifts", []):
        if isinstance(raw, dict) and (gift_id := _norm(raw.get("gift_id"))):
            gifts[gift_id] = raw

    source_records: dict[str, dict[str, Any]] = {}
    source_record_sequences: dict[str, int] = {}
    for raw in root_state.get("knowledge", []):
        if isinstance(raw, dict) and (record_id := _norm(raw.get("id"))):
            source_records[record_id] = raw
            source_record_sequences[record_id] = 0

    source_event_ids = {
        event_id
        for raw in head_state.get("knowledge", [])
        if isinstance(raw, dict) and (event_id := _norm(raw.get("source_event_id")))
    }
    source_event_sequences = _source_event_sequences(database_path, boundary, source_event_ids)

    plan_history: dict[str, list[dict[str, Any]]] = defaultdict(list)
    current_plans: dict[str, dict[str, Any]] = {}
    for raw in root_state.get("npc_plans", []):
        if isinstance(raw, dict) and (plan_id := _norm(raw.get("plan_id"))):
            actor_id = _norm(raw.get("actor_id"))
            if actor_id:
                row = {
                    "sequence": 0, "tick": raw.get("created_tick", 0), "event_id": "",
                    "event_type": "initial_state", "plan": raw, "plan_id": plan_id,
                    "actor_id": actor_id, "binding": {"status": "unknown", "reason": "initial_state_plan_binding_not_reconstructed"},
                }
                current_plans[plan_id] = row
                plan_history[plan_id].append(row)

    overlap_intervals: dict[tuple[tuple[str, ...], str, str], list[dict[str, Any]]] = defaultdict(list)
    open_overlaps: dict[tuple[tuple[str, ...], str, str], dict[str, Any]] = {}
    review_rows: list[dict[str, Any]] = []
    response_rows: list[dict[str, Any]] = []
    knowledge_rows: list[dict[str, Any]] = []
    gift_rows: list[dict[str, Any]] = []
    resource_rows: list[dict[str, Any]] = []
    request_transition_rows: list[dict[str, Any]] = []

    def update_overlap_intervals(event: dict[str, Any]) -> None:
        nonlocal open_overlaps
        now = _current_overlaps(current_plans, current_requests, goals, gifts, event["tick"])
        for key, detail in list(open_overlaps.items()):
            if key not in now:
                detail["end_sequence"] = max(detail["start_sequence"], event["sequence"] - 1)
                overlap_intervals[key].append(detail)
                del open_overlaps[key]
        for key, detail in now.items():
            if key not in open_overlaps:
                open_overlaps[key] = {
                    **detail, "start_sequence": event["sequence"], "end_sequence": None,
                    "start_tick": event["tick"],
                }

    for event in events:
        sequence, tick = event["sequence"], event["tick"]
        payload = event["payload"]
        event_type = event["event_type"]
        if event_type == "core.social_request_changed.v1":
            request = payload.get("resulting_request")
            request_id = _norm(request.get("request_id")) if isinstance(request, dict) else None
            if request_id and isinstance(request, dict):
                row = {"sequence": sequence, "tick": tick, "request": request}
                request_history[request_id].append(row)
                current_requests[request_id] = request
                if payload.get("operation") in {
                    "accept", "counter", "defer", "refuse", "answer_question", "defer_question",
                }:
                    request_transition_rows.append({
                        "sequence": sequence, "tick": tick, "event_id": event["event_id"],
                        "request_id": request_id, "expected_revision": payload.get("expected_revision"),
                        "result_revision": request.get("revision"), "operation": payload.get("operation"),
                        "actor_id": _norm(payload.get("actor_id")), "memory_id": _norm(payload.get("memory_id")),
                    })
        elif event_type == "core.goal_created.v1":
            goal = payload.get("goal")
            goal_id = _norm(goal.get("id")) if isinstance(goal, dict) else None
            if goal_id and isinstance(goal, dict):
                goals[goal_id] = {"sequence": sequence, "goal": goal}
        elif event_type == "core.goal_updated.v1":
            goal_id = _norm(payload.get("goal_id"))
            prior = goals.get(goal_id or "")
            if prior:
                updated = dict(prior["goal"])
                for key in ("status", "progress", "evidence_refs"):
                    if key in payload:
                        updated[key] = payload[key]
                goals[goal_id] = {"sequence": prior["sequence"], "goal": updated}
        elif event_type in PLAN_TYPES:
            plan = payload.get("plan")
            plan_id = _norm(plan.get("plan_id")) if isinstance(plan, dict) else None
            actor_id = _norm(plan.get("actor_id")) if isinstance(plan, dict) else None
            if not plan_id or not actor_id or not isinstance(plan, dict):
                raise ValueError(f"sequence {sequence}: plan event is missing a valid plan/actor")
            row = {
                **event, "plan": plan, "plan_id": plan_id, "actor_id": actor_id,
                "binding": _binding_for_plan(plan, sequence, request_history, current_requests, goals),
            }
            plan_history[plan_id].append(row)
            current_plans[plan_id] = row
        elif event_type == "core.npc_plan_review_resolved.v1":
            if payload.get("outcome") == "ready":
                plan_id = _norm(payload.get("plan_id"))
                plan = current_plans.get(plan_id or "")
                review_rows.append({
                    "sequence": sequence, "tick": payload.get("at_tick", tick),
                    "event_id": event["event_id"], "actor_id": _norm(payload.get("actor_id")),
                    "plan_id": plan_id, "binding": plan["binding"] if plan else {
                        "status": "unknown", "reason": "ready_review_plan_not_seen_in_event_prefix",
                    },
                    "plan_status": plan["plan"].get("status") if plan else None,
                })
        elif event_type == "core.knowledge_acquired.v1":
            record = payload.get("record")
            if isinstance(record, dict):
                record_id = _norm(record.get("id"))
                if record_id:
                    source_records[record_id] = record
                    source_record_sequences[record_id] = sequence
                knowledge_rows.append({"event": event, "record": record})
        elif event_type == "core.private_gift_changed.v1":
            offer = payload.get("offer")
            gift_id = _norm(offer.get("gift_id")) if isinstance(offer, dict) else None
            if gift_id and isinstance(offer, dict):
                gifts[gift_id] = offer
                gift_rows.append({"event": event, "offer": offer, "transfer": payload.get("transfer")})
        elif event_type == "core.resource_transferred.v1":
            resource_rows.append({"event": event, "transfer": payload})
        update_overlap_intervals(event)

    # Some observations are materialized by other reducers and identify their
    # creating event through source_event_id instead of a standalone
    # KnowledgeAcquiredEvent. Resolve only those records whose source event is
    # in this branch's validated committed lineage.
    for raw in head_state.get("knowledge", []):
        if not isinstance(raw, dict) or not (record_id := _norm(raw.get("id"))):
            continue
        source_records.setdefault(record_id, raw)
        if record_id not in source_record_sequences:
            source_event_id = _norm(raw.get("source_event_id"))
            sequence = source_event_sequences.get(source_event_id or "")
            if sequence is not None:
                source_record_sequences[record_id] = sequence

    for key, detail in open_overlaps.items():
        detail["end_sequence"] = boundary["head_seq"]
        overlap_intervals[key].append(detail)

    # Link events only when a later plan revision both cites the event and has
    # consumed the exact action step. This keeps mere temporal proximity out.
    reply_effects: list[dict[str, Any]] = []
    report_effects: list[dict[str, Any]] = []
    for item in knowledge_rows:
        event, record = item["event"], item["record"]
        owner, holder = _norm(record.get("owner_id")), _norm(record.get("holder_id"))
        visibility = record.get("visibility") if isinstance(record.get("visibility"), dict) else {}
        subjects = _id_set(visibility.get("subject_ids"))
        pair_private = (
            record.get("kind") == "memory" and owner and holder and owner != holder
            and _norm(record.get("subject_id")) == owner
            and visibility.get("policy") == "subject_ids" and subjects == {owner, holder}
        )
        if pair_private and _norm(record.get("speech_reply_to")):
            anchor = _norm(record.get("speech_reply_to"))
            links = _find_linked_plans(event, plan_history, lambda row, step: (
                row["actor_id"] == owner and step.get("capability_id") == "world.action.speak.v1"
                and _norm((step.get("arguments") or {}).get("reply_to_memory_id")) == anchor
                and holder in _id_set((step.get("arguments") or {}).get("target_ids"))
            ))
            candidate_scopes = {
                (link["binding"].get("request_id"), link["binding"].get("revision"))
                for link in links
                if link["binding"].get("status") == "exact"
                and link["actor_id"] == owner
                and link["binding"].get("anchor_memory_id") == anchor
                and _norm(link["binding"].get("counterpart_id")) == holder
            }
            for request_id, history in request_history.items():
                latest = next((row["request"] for row in reversed(history) if row["sequence"] < event["sequence"]), None)
                if (
                    latest and _active_request(latest, owner, event["tick"])
                    and _counterpart(latest, owner) == holder and _request_anchor(latest) == anchor
                ):
                    candidate_scopes.add((request_id, latest.get("revision")))
            exact_scopes = [(rid, rev) for rid, rev in candidate_scopes if rid and type(rev) is int]
            exact_scope = exact_scopes[0] if len(set(exact_scopes)) == 1 else None
            reply_effects.append({
                "sequence": event["sequence"], "tick": event["tick"], "event_id": event["event_id"],
                "record_id": _norm(record.get("id")), "actor_id": owner, "target_id": holder,
                "reply_to_memory_id": anchor,
                "request_binding": {"status": "exact", "request_id": exact_scope[0], "revision": exact_scope[1]}
                if exact_scope else {"status": "unknown", "reason": "reply_anchor_does_not_identify_one_request_revision"},
                "links": links,
            })

        report_sources = _inspection_report_sources(
            record, owner, source_records, source_record_sequences, event["sequence"],
        ) if pair_private else None
        if report_sources is not None:
            inspection_id, topic_id = report_sources
            links = _find_linked_plans(event, plan_history, lambda row, step: (
                row["actor_id"] == owner and step.get("capability_id") == "world.action.speak.v1"
                and holder in _id_set((step.get("arguments") or {}).get("target_ids"))
                and _norm((step.get("arguments") or {}).get("topic_record_id")) == inspection_id
                and any(
                    scope["target_id"] == holder and scope["topic_record_id"] == topic_id
                    for scope in _report_scopes(row["plan"], row["sequence"], goals)
                )
            ))
            report_effects.append({
                "sequence": event["sequence"], "tick": event["tick"], "event_id": event["event_id"],
                "record_id": _norm(record.get("id")), "actor_id": owner, "target_id": holder,
                "topic_record_id": topic_id, "inspection_record_id": inspection_id, "links": links,
            })

    gift_effects = []
    gift_offers_by_id: dict[str, dict[str, Any]] = {}
    for item in gift_rows:
        event, offer, transfer = item["event"], item["offer"], item["transfer"]
        gift_id = _norm(offer.get("gift_id"))
        if not gift_id:
            continue
        operation = event["payload"].get("operation")
        if operation == "offer":
            links = _find_linked_plans(event, plan_history, lambda row, step: (
                row["actor_id"] == _norm(offer.get("giver_id"))
                and step.get("capability_id") == "world.action.offer_private_gift.v1"
                and _norm((step.get("arguments") or {}).get("recipient_id")) == _norm(offer.get("recipient_id"))
                and (step.get("arguments") or {}).get("resource_id") == offer.get("resource_id")
            ))
            gift_offers_by_id[gift_id] = {
                "event": event, "offer": offer, "links": links, "acceptances": [],
            }
        elif operation == "accept" and isinstance(transfer, dict):
            links = _find_linked_plans(event, plan_history, lambda row, step: (
                row["actor_id"] == _norm(offer.get("recipient_id"))
                and step.get("capability_id") == "world.action.resolve_private_gift.v1"
                and _norm((step.get("arguments") or {}).get("gift_id")) == gift_id
            ))
            row = {
                "sequence": event["sequence"], "tick": event["tick"], "event_id": event["event_id"],
                "gift_id": gift_id, "giver_id": _norm(offer.get("giver_id")),
                "recipient_id": _norm(offer.get("recipient_id")), "resource_id": offer.get("resource_id"),
                "quantity": _num(offer.get("quantity")), "transfer": transfer, "links": links,
            }
            gift_effects.append(row)
            if gift_id in gift_offers_by_id:
                gift_offers_by_id[gift_id]["acceptances"].append(row)

    resource_effects = []
    for item in resource_rows:
        event, transfer = item["event"], item["transfer"]
        resource_effects.append({
            "sequence": event["sequence"], "tick": event["tick"], "event_id": event["event_id"],
            "from_account_id": _norm(transfer.get("from_account_id")),
            "to_account_id": _norm(transfer.get("to_account_id")),
            "resource_id": transfer.get("resource_id"), "quantity": _num(transfer.get("quantity")),
            "links": [],
        })

    exact_overlaps = []
    unbound_overlaps = []
    for intervals in overlap_intervals.values():
        if not intervals:
            continue
        detail = intervals[0]
        scope = detail["scope"]
        public = {
            "scope_type": scope[0], "plan_ids": [_show(detail["left"]), _show(detail["right"])],
            "start_sequence": intervals[0]["start_sequence"], "end_sequence": intervals[-1]["end_sequence"],
            "interval_count": len(intervals), "continuous_range": len(intervals) == 1,
            "start_tick": detail["start_tick"],
            "statuses": [detail["left_status"], detail["right_status"]],
            "overlap_intervals": [
                {"start_sequence": row["start_sequence"], "end_sequence": row["end_sequence"],
                 "start_tick": row["start_tick"],
                 "statuses_at_start": [row["left_status"], row["right_status"]]}
                for row in intervals
            ],
        }
        if scope[0] == "social_request_revision":
            public["actor_id"] = _show(scope[1])
            public["request_id"] = _show(scope[2])
            public["request_revision"] = int(scope[3])
            public["plan_choices"] = []
            for plan_id in (detail["left"], detail["right"]):
                first_row = plan_history.get(plan_id, [None])[0]
                binding = first_row["binding"] if first_row else {}
                public["plan_choices"].append({
                    "plan_id": _show(plan_id),
                    "choice_ids": binding.get("choice_ids", []),
                    "binding_proof": binding.get("proof", []),
                })
            exact_overlaps.append(public)
        elif scope[0] == "report_topic":
            public.update({"actor_id": _show(scope[1]), "topic_record_id": _show(scope[2]), "target_id": _show(scope[3])})
            unbound_overlaps.append(public)
        elif scope[0] == "private_gift_resolution":
            public.update({"actor_id": _show(scope[1]), "gift_id": _show(scope[2]), "gift_revision": int(scope[3])})
            unbound_overlaps.append(public)
        elif scope[0] == "unbound_reply_anchor":
            public.update({"actor_id": _show(scope[1]), "reply_to_memory_id": _show(scope[2]), "target_id": _show(scope[3]),
                           "request_binding": "unknown"})
            unbound_overlaps.append(public)

    def interval_for_pair(
        scope_key: tuple[str, ...], plan_ids: set[str], review_sequences: set[int],
    ) -> bool:
        return any(
            row["scope"] == scope_key and {row["left"], row["right"]}.issubset(plan_ids)
            and any(row["start_sequence"] <= sequence <= row["end_sequence"] for sequence in review_sequences)
            for rows in overlap_intervals.values() for row in rows
        )

    def pair_overlapped(scope_key: tuple[str, ...], plan_ids: set[str]) -> bool:
        return any(
            row["scope"] == scope_key and {row["left"], row["right"]}.issubset(plan_ids)
            for rows in overlap_intervals.values() for row in rows
        )

    # Pairwise duplicate and one-effect classifications stay tied to exact
    # plan/request bindings. Different recipients or report topics never merge.
    overlap_outcomes = []
    for overlap in exact_overlaps:
        plan_pair = {_norm(value) for value in overlap["plan_ids"]}
        req_scope = ("social_request_revision", _norm(overlap["request_id"]), overlap["request_revision"])
        linked_replies = [
            effect for effect in reply_effects
            if effect["request_binding"].get("status") == "exact"
            and effect["request_binding"].get("request_id") == req_scope[1]
            and effect["request_binding"].get("revision") == req_scope[2]
            and any(_norm(link["plan_id"]) in plan_pair for link in effect["links"])
        ]
        linked_offers = [
            gift for gift in gift_offers_by_id.values()
            if any(
                link["binding"].get("status") == "exact"
                and link["binding"].get("request_id") == req_scope[1]
                and link["binding"].get("revision") == req_scope[2]
                and _norm(link["plan_id"]) in plan_pair
                for link in gift["links"]
            )
        ]
        accepted_offers = [gift for gift in linked_offers if gift["acceptances"]]
        duplicate_reply = len({effect["event_id"] for effect in linked_replies}) > 1
        duplicate_gift = False
        for i, left in enumerate(accepted_offers):
            left_offer = left["offer"]
            for right in accepted_offers[i + 1:]:
                right_offer = right["offer"]
                if (
                    left["event"]["event_id"] != right["event"]["event_id"]
                    and _norm(left_offer.get("giver_id")) == _norm(right_offer.get("giver_id"))
                    and _norm(left_offer.get("recipient_id")) == _norm(right_offer.get("recipient_id"))
                    and left_offer.get("resource_id") == right_offer.get("resource_id")
                    and _num(left_offer.get("quantity")) == _num(right_offer.get("quantity"))
                ):
                    duplicate_gift = True
        if duplicate_reply:
            classification = "overlapping_plans_linked_to_duplicate_reply_deliveries"
        elif duplicate_gift:
            classification = "overlapping_offer_plans_linked_to_duplicate_accepted_gift_transfers"
        elif linked_replies or accepted_offers:
            classification = "overlapping_plans_with_one_or_more_linked_effects"
        else:
            classification = "plan_only_overlap_no_linked_reply_or_accepted_gift"
        overlap_outcomes.append({
            **overlap, "classification": classification,
            "linked_reply_events": [
                {"sequence": row["sequence"], "tick": row["tick"], "event_id": _show(row["event_id"]),
                 "record_id": _show(row["record_id"]), "linked_plan_ids": [
                     _show(link["plan_id"]) for link in row["links"] if _norm(link["plan_id"]) in plan_pair
                 ]}
                for row in linked_replies
            ],
            "accepted_gift_ids": [
                _show(row["offer"].get("gift_id")) for row in accepted_offers
            ],
        })

    duplicate_effect_groups = []
    reply_groups: dict[tuple[str, int, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in reply_effects:
        binding = row["request_binding"]
        if binding.get("status") != "exact":
            continue
        reply_groups[(binding["request_id"], binding["revision"], row["actor_id"], row["target_id"],
                      row["reply_to_memory_id"])].append(row)
    for key, rows in reply_groups.items():
        event_ids = sorted({row["event_id"] for row in rows})
        plan_ids = sorted({
            _norm(link["plan_id"]) for row in rows for link in row["links"]
            if _norm(link["plan_id"])
        })
        if len(event_ids) < 2:
            continue
        request_scope = ("social_request_revision", key[2], key[0], str(key[1]))
        concurrent = any(
            row["scope"] == request_scope and {row["left"], row["right"]}.issubset(set(plan_ids))
            for rows in overlap_intervals.values() for row in rows
        )
        duplicate_effect_groups.append({
            "kind": "reply", "classification": "duplicate_reply_deliveries_linked_to_overlapping_plans"
            if concurrent else "repeated_reply_deliveries_without_proven_plan_overlap",
            "request_id": _show(key[0]), "request_revision": key[1],
            "actor_id": _show(key[2]), "target_id": _show(key[3]),
            "reply_to_memory_id": _show(key[4]), "event_ids": [_show(value) for value in event_ids],
            "sequences": sorted(row["sequence"] for row in rows), "linked_plan_ids": [_show(value) for value in plan_ids],
        })

    report_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in report_effects:
        report_groups[(row["actor_id"], row["topic_record_id"], row["target_id"])].append(row)
    for key, rows in report_groups.items():
        event_ids = sorted({row["event_id"] for row in rows})
        plan_ids = sorted({
            _norm(link["plan_id"]) for row in rows for link in row["links"]
            if _norm(link["plan_id"])
        })
        if len(event_ids) < 2:
            continue
        report_scope = ("report_topic", *key)
        concurrent = pair_overlapped(report_scope, set(plan_ids))
        duplicate_effect_groups.append({
            "kind": "inspection_report", "classification": "duplicate_report_deliveries_linked_to_overlapping_plans"
            if concurrent else "repeated_report_deliveries_without_proven_plan_overlap",
            "actor_id": _show(key[0]), "topic_record_id": _show(key[1]), "target_id": _show(key[2]),
            "event_ids": [_show(value) for value in event_ids],
            "sequences": sorted(row["sequence"] for row in rows), "linked_plan_ids": [_show(value) for value in plan_ids],
        })

    gift_groups: dict[tuple[str, int, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for gift_id, gift in gift_offers_by_id.items():
        offer = gift["offer"]
        accepted = gift["acceptances"]
        for link in gift["links"]:
            binding = link["binding"]
            if binding.get("status") != "exact":
                continue
            key = (binding["request_id"], binding["revision"], _norm(offer.get("giver_id")) or "",
                   _norm(offer.get("recipient_id")) or "", str(offer.get("resource_id")), _num(offer.get("quantity")) or "")
            gift_groups[key].append({
                "gift_id": gift_id, "offer_sequence": gift["event"]["sequence"],
                "offer_event_id": gift["event"]["event_id"], "plan_id": link["plan_id"],
                "accepted": accepted,
            })
    for key, rows in gift_groups.items():
        accepted_rows = [row for row in rows if row["accepted"]]
        unique_gifts = {row["gift_id"] for row in accepted_rows}
        if len(unique_gifts) < 2:
            continue
        plan_ids = {_norm(row["plan_id"]) for row in accepted_rows if _norm(row["plan_id"])}
        request_scope = ("social_request_revision", key[2], key[0], str(key[1]))
        concurrent = any(
            row["scope"] == request_scope and {row["left"], row["right"]}.issubset(plan_ids)
            for rows in overlap_intervals.values() for row in rows
        )
        transfer_events = {
            acceptance["event_id"]: acceptance
            for row in accepted_rows for acceptance in row["accepted"]
        }
        duplicate_effect_groups.append({
            "kind": "private_gift_transfer", "classification": "duplicate_accepted_gift_transfers_linked_to_overlapping_offer_plans"
            if concurrent else "repeated_accepted_gift_transfers_without_proven_plan_overlap",
            "request_id": _show(key[0]), "request_revision": key[1],
            "giver_id": _show(key[2]), "recipient_id": _show(key[3]),
            "resource_id": key[4], "quantity": key[5],
            "gift_ids": [_show(value) for value in sorted(unique_gifts)],
            "offer_sequences": sorted({row["offer_sequence"] for row in accepted_rows}),
            "offer_plan_ids": [_show(value) for value in sorted(plan_ids)],
            "accepted_transfer_events": [
                {"sequence": row["sequence"], "tick": row["tick"], "event_id": _show(event_id),
                 "gift_id": _show(row["gift_id"]),
                 "acceptance_plan_ids": [_show(link["plan_id"]) for link in row["links"]]}
                for event_id, row in sorted(transfer_events.items(), key=lambda item: item[1]["sequence"])
            ],
        })

    unknown_resource_groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for effect in resource_effects:
        signature = (effect["from_account_id"] or "", effect["to_account_id"] or "",
                     str(effect["resource_id"]), effect["quantity"] or "")
        unknown_resource_groups[signature].append({"effect": effect, "plan_ids": []})
    for key, rows in unknown_resource_groups.items():
        unique_events = {row["effect"]["event_id"] for row in rows}
        plan_ids = {plan_id for row in rows for plan_id in row["plan_ids"] if plan_id}
        if len(unique_events) < 2:
            continue
        duplicate_effect_groups.append({
            "kind": "resource_transfer_signature", "classification": "repeated_resource_transfer_signature_request_revision_unknown",
            "request_binding": "unknown", "plan_link": "not_established",
            "from_account_id": _show(key[0]), "to_account_id": _show(key[1]),
            "resource_id": key[2], "quantity": key[3], "event_ids": [_show(value) for value in sorted(unique_events)],
            "linked_plan_ids": [_show(value) for value in sorted(plan_ids)],
        })

    review_groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in review_rows:
        if row["actor_id"] and type(row["tick"]) is int:
            review_groups[(row["actor_id"], row["tick"])].append(row)
    same_tick_groups = []
    for (actor, tick), rows in review_groups.items():
        if len({row["plan_id"] for row in rows if row["plan_id"]}) < 2:
            continue
        by_exact: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        unknown = []
        for row in rows:
            binding = row["binding"]
            if binding.get("status") == "exact":
                by_exact[(binding["request_id"], binding["revision"])].append(row)
            else:
                unknown.append(row)
        same_tick_groups.append({
            "actor_id": _show(actor), "tick": tick,
            "plan_ids": [_show(value) for value in sorted({row["plan_id"] for row in rows if row["plan_id"]})],
            "plan_bindings": [
                {
                    "plan_id": _show(row["plan_id"]),
                    "status": row["binding"].get("status"),
                    "request_id": _show(row["binding"].get("request_id")),
                    "request_revision": row["binding"].get("revision"),
                    "choice_ids": row["binding"].get("choice_ids", []),
                    "proof": row["binding"].get("proof", []),
                    "reason": row["binding"].get("reason"),
                }
                for row in sorted({row["plan_id"]: row for row in rows if row["plan_id"]}.values(),
                                  key=lambda item: item["plan_id"])
            ],
            "same_request_revision_groups": [
                {"request_id": _show(key[0]), "request_revision": key[1],
                 "plan_ids": [_show(value) for value in sorted({row["plan_id"] for row in values if row["plan_id"]})],
                 "active_overlap_at_ready_review_sequence": interval_for_pair(
                     ("social_request_revision", actor, key[0], str(key[1])),
                     {row["plan_id"] for row in values if row["plan_id"]},
                     {row["sequence"] for row in values},
                 )}
                for key, values in sorted(by_exact.items())
                if len({row["plan_id"] for row in values if row["plan_id"]}) > 1
            ],
            "unknown_or_unbound_plan_ids": [_show(row["plan_id"]) for row in unknown if row["plan_id"]],
        })

    stale_active = []
    stale_response_plan_events = []
    unbound_response_plans = []
    plans_by_request: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for plan_id, rows in plan_history.items():
        first = rows[0]
        for row in rows:
            binding = row["binding"]
            plan = row["plan"]
            first_speech = next((step for _, step in _step_rows(plan) if step.get("capability_id") == "world.action.speak.v1"), None)
            args = first_speech.get("arguments", {}) if isinstance(first_speech, dict) else {}
            reply_anchor = _norm(args.get("reply_to_memory_id")) if isinstance(args, dict) else None
            if binding.get("status") == "exact":
                plans_by_request[(binding["request_id"], binding["revision"])].append(row)
                current = _request_at(binding["request_id"], row["sequence"] + 1, request_history)
                open_at_event = bool(current and current.get("revision") == binding["revision"]
                                     and _active_request(current, row["actor_id"], row["tick"]))
                if (
                    current and not open_at_event and plan.get("status") in {"ready", "running", "blocked"}
                ):
                    if current.get("revision") != binding["revision"]:
                        stale_reason = "request_revision_advanced"
                    elif not _active_request(current, row["actor_id"]):
                        stale_reason = "request_closed_or_response_owner_changed"
                    else:
                        stale_reason = "request_response_window_not_open_at_event_tick"
                    stale_response_plan_events.append({
                        "plan_id": _show(plan_id), "actor_id": _show(row["actor_id"]),
                        "plan_revision": plan.get("revision"), "status": plan.get("status"),
                        "sequence": row["sequence"], "tick": row["tick"],
                        "request_id": _show(binding["request_id"]), "request_revision": binding["revision"],
                        "current_request_revision": current.get("revision"),
                        "current_request_status": current.get("status"),
                        "stale_reason": stale_reason,
                    })
                now_open = bool(current_requests.get(binding["request_id"])
                                and current_requests[binding["request_id"]].get("revision") == binding["revision"]
                                and _active_request(current_requests[binding["request_id"]], row["actor_id"], boundary["current_tick"]))
                if row is current_plans.get(plan_id) and plan.get("status") in ACTIVE_PLAN_STATUSES and not now_open:
                    head_request = current_requests.get(binding["request_id"])
                    if not head_request or head_request.get("revision") != binding["revision"]:
                        stale_reason = "request_revision_advanced_or_current_state_missing"
                    elif not _active_request(head_request, row["actor_id"]):
                        stale_reason = "request_closed_or_response_owner_changed"
                    else:
                        stale_reason = "request_response_window_not_open_at_head_tick"
                    stale_active.append({
                        "plan_id": _show(plan_id), "actor_id": _show(row["actor_id"]),
                        "plan_revision": plan.get("revision"), "status": plan.get("status"),
                        "sequence": row["sequence"], "tick": row["tick"],
                        "request_id": _show(binding["request_id"]), "request_revision": binding["revision"],
                        "current_request_revision": current.get("revision") if current else None,
                        "current_request_status": current.get("status") if current else None,
                        "stale_reason": stale_reason,
                    })
            elif reply_anchor:
                unbound_response_plans.append({
                    "plan_id": _show(plan_id), "actor_id": _show(row["actor_id"]),
                    "sequence": row["sequence"], "tick": row["tick"],
                    "reply_to_memory_id": _show(reply_anchor), "target_ids": [_show(value) for value in sorted(_id_set(args.get("target_ids")))],
                    "binding_status": "unknown", "reason": binding.get("reason"),
                })

    retry_rows = []
    for scope, rows in plans_by_request.items():
        by_plan: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            by_plan[row["plan_id"]].append(row)
        first_rows = sorted((versions[0] for versions in by_plan.values()), key=lambda row: row["sequence"])
        for prior, later in zip(first_rows, first_rows[1:]):
            prior_versions = [row for row in by_plan[prior["plan_id"]] if row["sequence"] < later["sequence"]]
            if not prior_versions:
                continue
            prior_latest = max(prior_versions, key=lambda row: row["sequence"])
            prior_plan = prior_latest["plan"]
            due = prior_plan.get("next_review_tick")
            creation_tick = later["plan"].get("created_tick")
            request = _request_at(scope[0], later["sequence"], request_history)
            request_still_open = bool(request and request.get("revision") == scope[1]
                                      and _active_request(request, later["actor_id"], creation_tick if type(creation_tick) is int else None))
            actor_id = prior["actor_id"]
            had_overlap = pair_overlapped(
                ("social_request_revision", actor_id, scope[0], str(scope[1])),
                {prior["plan_id"], later["plan_id"]},
            )
            if (
                prior_plan.get("status") == "blocked" and type(due) is int
                and type(creation_tick) is int and due > prior_latest["tick"]
                and creation_tick >= due and request_still_open and not had_overlap
                and bool(prior_plan.get("last_failure"))
            ):
                retry_rows.append({
                    "classification": "due_blocked_retry_without_overlapping_active_plan",
                    "request_id": _show(scope[0]), "request_revision": scope[1],
                    "prior_plan_id": _show(prior["plan_id"]), "prior_status": "blocked",
                    "prior_failure_present": bool(prior_plan.get("last_failure")),
                    "retry_due_tick": due, "retry_plan_id": _show(later["plan_id"]),
                    "retry_created_tick": creation_tick, "retry_sequence": later["sequence"],
                })

    def effect_public(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "sequence": row["sequence"], "tick": row["tick"], "event_id": _show(row["event_id"]),
            "request_binding": ({
                "status": "exact", "request_id": _show(row["request_binding"]["request_id"]),
                "revision": row["request_binding"]["revision"],
            } if row.get("request_binding", {}).get("status") == "exact" else {"status": "unknown"}),
            "record_id": _show(row.get("record_id")),
            "reply_to_memory_id": _show(row.get("reply_to_memory_id")),
            "actor_id": _show(row.get("actor_id")), "target_id": _show(row.get("target_id")),
            "linked_plans": [_public_link(link) for link in row["links"]],
        }

    return {
        "schema_version": 1,
        "boundary": boundary,
        "counts": {
            "social_request_transitions": len(request_transition_rows),
            "plan_lifecycles": len(plan_history),
            "plan_versions": sum(len(rows) for rows in plan_history.values()),
            "plans_with_exact_request_revision_binding": sum(
                1 for rows in plan_history.values()
                if any(row["binding"].get("status") == "exact" for row in rows)
            ),
            "ready_review_events": len(review_rows),
            "same_actor_same_tick_multiple_ready_review_groups": len(same_tick_groups),
            "exact_request_revision_overlapping_plan_pairs": len(exact_overlaps),
            "plan_only_exact_request_overlaps": sum(
                1 for row in overlap_outcomes if row["classification"] == "plan_only_overlap_no_linked_reply_or_accepted_gift"
            ),
            "report_topic_overlapping_plan_pairs": sum(1 for row in unbound_overlaps if row["scope_type"] == "report_topic"),
            "gift_resolution_overlapping_plan_pairs": sum(1 for row in unbound_overlaps if row["scope_type"] == "private_gift_resolution"),
            "unbound_reply_anchor_overlapping_plan_pairs": sum(1 for row in unbound_overlaps if row["scope_type"] == "unbound_reply_anchor"),
            "reply_deliveries": len(reply_effects),
            "verified_report_deliveries": len(report_effects),
            "report_deliveries_linked_to_plan": sum(bool(row["links"]) for row in report_effects),
            "report_deliveries_without_plan_link": sum(not row["links"] for row in report_effects),
            "accepted_private_gift_transfers": len(gift_effects),
            "resource_transfers_without_plan_attribution": len(resource_effects),
            "repeated_effect_groups": len(duplicate_effect_groups),
            "duplicate_reply_groups": sum(1 for row in duplicate_effect_groups if row["kind"] == "reply"),
            "duplicate_report_groups": sum(1 for row in duplicate_effect_groups if row["kind"] == "inspection_report"),
            "duplicate_or_repeated_gift_transfer_groups": sum(1 for row in duplicate_effect_groups if row["kind"] == "private_gift_transfer"),
            "repeated_resource_transfer_signature_groups": sum(
                1 for row in duplicate_effect_groups if row["kind"] == "resource_transfer_signature"
            ),
            "stale_active_response_plans_at_head": len(stale_active),
            "response_plan_events_after_request_closed_or_window_closed": len(stale_response_plan_events),
            "due_blocked_retries": len(retry_rows),
        },
        "same_tick_ready_review_groups": same_tick_groups[:max_examples],
        "overlapping_exact_request_plans": overlap_outcomes[:max_examples],
        "other_overlapping_plans": unbound_overlaps[:max_examples],
        "repeated_effect_groups": duplicate_effect_groups[:max_examples],
        "stale_active_response_plans": stale_active[:max_examples],
        "stale_response_plan_events": stale_response_plan_events[:max_examples],
        "unknown_reply_like_plans": unbound_response_plans[:max_examples],
        "due_blocked_retries": retry_rows[:max_examples],
        "reply_deliveries": [effect_public(row) for row in reply_effects[:max_examples]],
        "report_deliveries": [
            {"sequence": row["sequence"], "tick": row["tick"], "event_id": _show(row["event_id"]),
             "record_id": _show(row["record_id"]), "actor_id": _show(row["actor_id"]),
             "target_id": _show(row["target_id"]), "topic_record_id": _show(row["topic_record_id"]),
             "inspection_record_id": _show(row["inspection_record_id"]),
             "linked_plans": [_public_link(link) for link in row["links"]]}
            for row in report_effects[:max_examples]
        ],
        "accepted_gift_transfers": [
            {"sequence": row["sequence"], "tick": row["tick"], "event_id": _show(row["event_id"]),
             "gift_id": _show(row["gift_id"]), "giver_id": _show(row["giver_id"]),
             "recipient_id": _show(row["recipient_id"]), "resource_id": row["resource_id"],
             "quantity": row["quantity"], "linked_plans": [_public_link(link) for link in row["links"]]}
            for row in gift_effects[:max_examples]
        ],
        "resource_transfers": [
            {"sequence": row["sequence"], "tick": row["tick"], "event_id": _show(row["event_id"]),
             "from_account_id": _show(row["from_account_id"]), "to_account_id": _show(row["to_account_id"]),
             "resource_id": row["resource_id"], "quantity": row["quantity"],
             "plan_link": "unknown; this audit has no direct NPC-plan transfer capability contract"}
            for row in resource_effects[:max_examples]
        ],
        "method": {
            "request_binding": "A request/revision is exact only from an observed SocialRequestChangedEvent revision plus the plan's explicit social_response_request_id/social_response_revision, deterministic npc.social_response_goal.v1 UUID, or a unique current pair-private request anchor and response owner. Schedule expected_schedule_revision is never treated as a social request revision.",
            "overlap": "Plan state is applied in sequence order. Only ready/running plans with the same exact active request revision are grouped; report scopes additionally require exact actor/topic/recipient. Settled request revisions stop counting as active competition.",
            "effects": "Pair-private report deliveries require a two-source memory from the report owner to the target, citing an owner-held inspection receipt and its original observation; the receipt owner is the reporting actor and its subject_id must match the original observation's subject_id. The verified_report_deliveries count includes every such committed message; report_deliveries_linked_to_plan separately counts messages cited by a later plan revision that has consumed the matching speak step. Accepted gifts require an accept event with transfer evidence; an offer alone is not a transfer. Generic ResourceTransferredEvent rows are listed as observed transfers, but remain unattributed to plans because this audit has no direct NPC-plan transfer capability contract.",
            "retry": "A due blocked retry requires an earlier blocked plan with last_failure and next_review_tick, a later same-request-revision plan created at or after that tick, an open request at the later creation, and no active overlap.",
            "privacy": "Private message claim/body and plan reason/title/description are never emitted.",
        },
        "analysis_limits": [
            "This tool validates evidence.json against the stored branch head/state_hash and reads only its committed lineage. It does not replay the branch or recompute state_hash.",
            "No request/revision binding is inferred from tick, recipient name, schedule revision, approximate topic, or terminal state alone; unresolved links remain unknown.",
            "Repeated effects after plans stop overlapping are reported as events but are not labeled concurrent duplicates.",
            "Initial-state plans have no event-level creation proof and remain unknown unless a later committed plan event binds them.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_directory", type=Path, help="directory containing pinned evidence.json and world-engine.db")
    parser.add_argument("--max-examples", type=int, default=20, help="maximum examples per output section")
    parser.add_argument("--output", type=Path, help="optional UTF-8 JSON output path; otherwise writes to stdout")
    args = parser.parse_args(argv)
    if not 0 <= args.max_examples <= 1000:
        parser.error("--max-examples must be between 0 and 1000")
    try:
        report = _audit(args.evidence_directory, args.max_examples)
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
