"""Continue one saved V4 player letter through the ordinary NPC beat worker.

This module has no command-line entry point. Call ``await run(app)`` from the
budgeted V4 evaluator. ``V4_LETTER_SOURCE`` may name a saved label or directory;
the source database is snapshotted into this probe's folder before simulation.
Only the local copy advances, and all model calls use the supplied
``app.generate(scope, request)`` path.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
from uuid import UUID

from world_engine.application.living_world_host import invoke_living_npc_beat
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.async_letters import (
    ASYNC_LETTER_FOLLOWUP_EVENT_TYPE,
    ASYNC_LETTER_FOLLOWUP_HANDLER,
    async_letter_followup_schedule_id,
)
from world_engine.domain.models import AccessScope, JobStatus
from world_engine.simulation import WorldAdvancePlan
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


class _ProtectedModelRecorder:
    """Record actual prompts and outputs while preserving the budgeted route."""

    def __init__(self, app):
        self.app = app
        self.calls: list[dict[str, Any]] = []

    async def generate(self, scope, request):
        item: dict[str, Any] = {
            "role_task": getattr(request.role_task, "value", str(request.role_task)),
            "request_id": getattr(request.trace_context, "request_id", None),
            "parent_trace": getattr(request.trace_context, "parent_trace", None),
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "output_schema": request.output_schema,
            "generation_path": "app.generate(scope, request)",
        }
        try:
            result = await self.app.generate(scope, request)
        except Exception as error:
            item["error"] = {
                "type": type(error).__name__,
                "code": getattr(getattr(error, "code", None), "value", None),
            }
            self.calls.append(item)
            raise
        item["reported_model"] = getattr(result, "reported_model", None)
        item["normalized_model_text"] = _plain(getattr(result, "normalized_output", None))
        public = getattr(result, "to_public_dict", None)
        if callable(public):
            item["provider_result"] = _plain(public())
        self.calls.append(item)
        return result


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(mode="json", exclude_none=True))
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if isinstance(value, UUID):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _atomic_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(_plain(value), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _preserve_previous_report(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(previous, dict):
        return []
    historical = previous.get("historical_runs", [])
    runs = [row for row in historical if isinstance(row, dict)] if isinstance(historical, list) else []
    runs.append({key: value for key, value in previous.items() if key != "historical_runs"})
    return runs


def _resolve_source_folder(folder: Path) -> tuple[str, Path]:
    label = os.environ.get("V4_LETTER_SOURCE", "").strip()
    source_value = label or folder.name
    candidate = Path(source_value).expanduser()
    if candidate.is_absolute():
        source = candidate.resolve()
    elif len(candidate.parts) == 1 and (folder.parent / candidate).is_dir():
        source = (folder.parent / candidate).resolve()
    elif candidate.exists():
        source = candidate.resolve()
    else:
        source = (folder.parent / candidate).resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"V4 letter source directory is missing: {source}")
    return source_value, source


def _snapshot_sqlite(source_path: Path, destination_path: Path) -> None:
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=15) as source:
        with sqlite3.connect(destination_path, timeout=15) as destination:
            source.backup(destination)


def _file_digest(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _all_events(repository: WorldRepository, scope: AccessScope, world_id: UUID, branch_id: UUID):
    result = []
    cursor = 0
    while True:
        page = repository.list_events(scope, world_id, branch_id, after_seq=cursor, limit=250)
        result.extend(_plain(row) for row in page.events)
        if not page.has_more:
            return result
        if page.next_cursor <= cursor:
            raise RuntimeError("The follow-up event cursor did not advance.")
        cursor = page.next_cursor


def _event_payload(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload")
    return payload if isinstance(payload, dict) else {}


def _received_letter_context(state, actor_id: UUID, letter_id: UUID) -> dict[str, Any] | None:
    from world_engine.application.open_action_adjudicator import build_open_action_context

    context = build_open_action_context(state, actor_id)
    row = next((item for item in context["private_letters"] if item["letter_id"] == str(letter_id)), None)
    return {"letter": row, "visible_private_letters_count": len(context["private_letters"])}


def _find_letter_projection(value: Any, letter_id: UUID) -> dict[str, Any] | None:
    if isinstance(value, dict):
        if value.get("letter_id") == str(letter_id):
            return value
        for child in value.values():
            found = _find_letter_projection(child, letter_id)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_letter_projection(child, letter_id)
            if found is not None:
                return found
    return None


def _sealed_letter_in_actual_model_call(call: dict[str, Any], letter_id: UUID) -> bool:
    """Require the actual recipient prompt to contain the sealed envelope, never its body."""
    messages = call.get("messages")
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            continue
        try:
            payload = json.loads(message["content"])
        except (TypeError, ValueError):
            continue
        row = _find_letter_projection(payload, letter_id)
        if row is not None:
            return row.get("sealed") is True and row.get("can_read") is True and "text" not in row
    return False


def _event_reactions(events: list[dict[str, Any]], incoming_letter_id: UUID) -> dict[str, Any]:
    read_events = [
        row for row in events
        if row.get("type") == "core.async_letter_changed.v1"
        and _event_payload(row).get("operation") == "read"
        and (_event_payload(row).get("resulting_letter") or {}).get("letter_id") == str(incoming_letter_id)
    ]
    replies = [
        row for row in events
        if row.get("type") == "core.async_letter_changed.v1"
        and _event_payload(row).get("operation") == "send"
        and (_event_payload(row).get("resulting_letter") or {}).get("reply_to_letter_id") == str(incoming_letter_id)
    ]
    actions = [
        row for row in events
        if row.get("type") == "core.open_action_resolved.v1"
    ]
    return {
        "read": bool(read_events),
        "read_events": read_events,
        "reply": bool(replies),
        "reply_events": replies,
        "npc_action_events": actions,
        "other_action_without_read_or_reply": bool(actions) and not read_events and not replies,
    }


def _mention_evidence(incoming_text: str, target_response: dict[str, Any] | None,
                      target_calls: list[dict[str, Any]]) -> dict[str, Any]:
    response = target_response or {}
    intent = response.get("living_npc_intent")
    branches = [intent.get(name) for name in ("on_success", "on_partial", "on_failure")] if isinstance(intent, dict) else []
    proposals = [call.get("normalized_model_text") for call in target_calls]
    output = json.dumps({
        "explanation": response.get("explanation"),
        "intent": intent,
        "model_proposals": proposals,
    }, ensure_ascii=False)
    letter_terms = ("来信", "信件", "读信", "回信", "信中", "信里")
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{3,}", incoming_text)
    literal_ngrams = sorted({
        run[index:index + 3]
        for run in cjk_runs
        for index in range(len(run) - 2)
        if run[index:index + 3] in output
    })
    structured_letter_action = any(
        isinstance(branch, dict) and branch.get("letter_action") is not None
        for branch in branches
    )
    return {
        "explicit_letter_reference_heuristic": structured_letter_action or any(term in output for term in letter_terms),
        "structured_letter_action_selected": structured_letter_action,
        "literal_three_character_matches_from_reply": literal_ngrams,
        "decision_explanation": response.get("explanation"),
        "model_proposals": proposals,
        "interpretation": "Raw NPC output is retained so mention can be judged without prompting a response.",
    }


def _target_model_evidence(
    target_calls: list[dict[str, Any]], target_response: dict[str, Any] | None,
    controlled_ids: set[str],
) -> dict[str, Any]:
    outputs = [
        call.get("normalized_model_text") for call in target_calls
        if isinstance(call.get("normalized_model_text"), dict)
    ]
    proposal = outputs[-1] if outputs else {}
    intent = proposal.get("intent") if isinstance(proposal, dict) else None
    participant_ids = [str(value) for value in (intent.get("participant_ids") or [])] if isinstance(intent, dict) else []
    controlled_participants = sorted(set(participant_ids).intersection(controlled_ids))
    letter_actions = []
    if isinstance(intent, dict):
        for outcome in ("on_success", "on_partial", "on_failure"):
            branch = intent.get(outcome)
            action = branch.get("letter_action") if isinstance(branch, dict) else None
            if isinstance(action, dict) and action.get("operation"):
                item = {"outcome": outcome, "operation": action["operation"]}
                if item not in letter_actions:
                    letter_actions.append(item)
    attempted = bool(target_calls)
    response_received = bool(outputs)
    disposition = (target_response or {}).get("source")
    explanation = str((target_response or {}).get("explanation") or "")
    if not attempted:
        classification = "no_model_call"
    elif not response_received:
        classification = "model_call_without_validated_response"
    elif disposition == "policy" and (
        controlled_participants
        or "player-controlled participant must choose to join" in explanation.lower()
    ):
        classification = "model_proposal_blocked_for_controlled_participant"
    elif disposition == "policy":
        classification = "model_proposal_overridden_by_policy"
    else:
        classification = "model_response_returned"
    return {
        "model_call_attempted": attempted,
        "model_response_received": response_received,
        "reported_models": [call.get("reported_model") for call in target_calls if call.get("reported_model")],
        "proposal_decision": proposal.get("decision") if isinstance(proposal, dict) else None,
        "proposal_participant_count": len(participant_ids),
        "proposal_controlled_participant_count": len(controlled_participants),
        "proposed_letter_actions": letter_actions,
        "host_response_source": disposition,
        "host_living_npc_decision": (target_response or {}).get("living_npc_decision"),
        "host_response_explanation": explanation,
        "classification": classification,
    }


async def run(app) -> Path:
    """Use a saved player reply as ordinary NPC-beat context and record the result."""
    if not callable(getattr(app, "generate", None)):
        raise TypeError("The probe requires app.generate(scope, request).")
    scope = getattr(app, "scope", None)
    if not isinstance(scope, AccessScope):
        raise TypeError("The probe requires app.scope to be an AccessScope.")
    folder = Path(getattr(app, "folder")).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    report_path = folder / "letter-followup.json"
    historical_runs = _preserve_previous_report(report_path)
    source_label = None
    source_folder = None
    source_report_digest = None
    source_db_digest = None
    report: dict[str, Any] = {
        "probe": "living-world-v4-letter-followup",
        "schema_version": 1,
        "status": "running",
        "model_generation_path": "app.generate(scope, request)",
        "historical_runs": historical_runs,
        "steps": [],
    }
    database: Database | None = None
    recorder = _ProtectedModelRecorder(app)
    stage = "source"
    try:
        source_label, source_folder = _resolve_source_folder(folder)
        source_report_path = source_folder / "letter.json"
        source_database_path = source_folder / "letter-probe.sqlite3"
        if not source_report_path.is_file() or not source_database_path.is_file():
            raise FileNotFoundError("The selected V4 letter source must contain letter.json and letter-probe.sqlite3.")
        source_report = json.loads(source_report_path.read_text(encoding="utf-8"))
        if not isinstance(source_report, dict) or source_report.get("status") != "passed":
            raise RuntimeError("The source letter probe must have a passed, persisted result.")
        source_world_id = UUID(source_report["world_id"])
        source_branch_id = UUID(source_report["branch_id"])
        source_verification = source_report.get("verification") or {}
        reply_id = UUID(source_verification["reply_letter_id"])
        source_report_digest = _file_digest(source_report_path)
        source_db_digest = _file_digest(source_database_path)

        database_path = folder / "letter-followup.sqlite3"
        _snapshot_sqlite(source_database_path, database_path)
        database = Database("sqlite:///" + database_path.as_posix())
        repository = WorldRepository(database)
        source_view = repository.read_world(scope, source_world_id, source_branch_id)
        source_replay = repository.replay(scope, source_world_id, source_branch_id, from_genesis=True)
        if source_replay.state_hash != source_view.state_hash:
            raise RuntimeError("The copied source world does not replay to its saved head hash.")
        if source_verification.get("replay_matches_head") is True and (
            source_verification.get("head_state_hash") != source_view.state_hash
        ):
            raise RuntimeError("The persisted source report and copied source DB disagree.")

        state = source_view.state
        incoming = next((letter for letter in state.async_letters if letter.letter_id == reply_id), None)
        if (
            incoming is None or incoming.sender_id != state.player_id
            or incoming.recipient_id == state.player_id or incoming.delivered_tick is None
            or incoming.read_tick is not None
        ):
            raise RuntimeError("The source must contain an unread, delivered player reply addressed to an NPC.")
        npc = state.entities.get(incoming.recipient_id)
        if npc is None or npc.status != "active" or npc.kind not in {"character", "person"}:
            raise RuntimeError("The saved reply recipient is not an active person.")
        schedule_id = async_letter_followup_schedule_id(incoming.letter_id)
        schedule = next((row for row in state.scheduled_events if row.id == schedule_id), None)
        if (
            schedule is None or schedule.handler_id != ASYNC_LETTER_FOLLOWUP_HANDLER
            or schedule.status != "queued" or schedule.due_tick <= state.current_tick
            or schedule.payload.get("actor_id") != str(npc.id)
        ):
            raise RuntimeError("A new delivery run must persist this reply's one-time follow-up schedule first.")
        opportunity_event = next((
            row for row in _all_events(repository, scope, source_world_id, source_branch_id)
            if row.get("type") == ASYNC_LETTER_FOLLOWUP_EVENT_TYPE
            and ((row.get("payload") or {}).get("schedule") or {}).get("id") == str(schedule_id)
        ), None)
        if opportunity_event is None:
            raise RuntimeError("The source schedule has no replayable letter-follow-up opportunity event.")
        visible_context = _received_letter_context(state, npc.id, incoming.letter_id)
        if visible_context is None or visible_context["letter"] is None:
            raise RuntimeError("The normal NPC action context cannot see the saved player reply.")
        if (
            visible_context["letter"].get("sealed") is not True
            or visible_context["letter"].get("can_read") is not True
            or "text" in visible_context["letter"]
        ):
            raise RuntimeError("An unread saved reply must remain a sealed envelope before the recipient acts.")

        source_seq = source_view.last_seq
        source_hash = source_view.state_hash
        report.update({
            "source": {
                "label": source_label,
                "folder": str(source_folder),
                "world_id": str(source_world_id),
                "branch_id": str(source_branch_id),
                "reply_letter_id": str(incoming.letter_id),
                "reply_delivered_tick": incoming.delivered_tick,
                "reply_read_tick_before": incoming.read_tick,
                "recipient_id": str(npc.id),
                "recipient_name": npc.name,
                "opportunity_event_id": opportunity_event.get("event_id"),
                "opportunity_schedule_id": str(schedule_id),
                "opportunity_due_tick": schedule.due_tick,
                "state_hash_before": source_hash,
                "replay_matches_before": True,
            },
            "visible_material_before_beat": visible_context,
            "isolation": {
                "source_database_mutated": False,
                "simulation_database": str(database_path),
                "source_letter_json_overwritten": False,
            },
        })

        jobs = SimulationJobs(repository)
        job = jobs.enqueue_world_advance(
            scope,
            source_world_id,
            source_branch_id,
            WorldAdvancePlan(started_tick=state.current_tick, target_tick=schedule.due_tick),
            idempotency_key=f"v4-letter-followup:{source_label}:{schedule_id}",
            speed="balanced",
            depth="standard",
            expected_state_version=source_view.branch.state_version,
        )
        lease = repository.claim_job(
            "v4-letter-followup-probe",
            job_type=job.job_type,
            lease_seconds=180,
        )
        if lease is None or lease.job_id != job.job_id:
            raise RuntimeError("The isolated follow-up world-advance job could not be claimed.")

        stage = "normal_npc_beat"
        target_response: dict[str, Any] | None = None
        target_request: dict[str, Any] | None = None
        target_resolution_events: list[dict[str, Any]] = []
        target_prompt_calls: list[int] = []
        encountered_target = False
        steps = []
        for attempt in range(1024):
            lease = repository.renew_job(lease, lease_seconds=180)
            job = repository.read_job(scope, job.job_id)
            if job.status == JobStatus.SUCCEEDED:
                break
            if job.status != JobStatus.RUNNING:
                raise RuntimeError(f"Follow-up world advancement stopped in {job.status.value}.")
            if hasattr(app, "case"):
                app.case = "letter-followup"
            if hasattr(app, "tick"):
                app.tick = repository.read_world(scope, source_world_id, source_branch_id).state.current_tick
            result = jobs.advance(scope, lease)
            requests = list(getattr(result, "decision_requests", ()))
            step: dict[str, Any] = {
                "attempt": attempt,
                "world_tick": repository.read_world(scope, source_world_id, source_branch_id).state.current_tick,
                "job_status": repository.read_job(scope, job.job_id).status.value,
                "outcome": getattr(result, "outcome", None),
                "events": _plain(getattr(result, "events", ())),
                "decision_requests": [
                    {
                        "request_id": str(request.request_id),
                        "kind": request.kind,
                        "actor_id": str(request.actor_id) if request.actor_id else None,
                        "at_tick": request.at_tick,
                        "decision_owner": request.decision_owner,
                        "causal_subject_id": str(request.causal_subject_id) if request.causal_subject_id else None,
                    }
                    for request in requests
                ],
            }
            steps.append(step)
            if not requests:
                current_job = repository.read_job(scope, job.job_id)
                if current_job.status == JobStatus.SUCCEEDED:
                    break
                if not getattr(result, "events", ()) and getattr(result, "outcome", None) not in {"advanced", "completed"}:
                    raise RuntimeError(f"World advancement made no progress at attempt {attempt}.")
                continue
            if len(requests) != 1:
                report["stopped_for"] = "multiple_unresolved_decisions"
                report["pending_decisions"] = step["decision_requests"]
                break
            decision = requests[0]
            if decision.decision_owner != "model":
                report["stopped_for"] = "user_owned_decision"
                report["pending_decisions"] = step["decision_requests"]
                break
            is_target = (
                decision.kind == ASYNC_LETTER_FOLLOWUP_HANDLER
                and decision.actor_id == npc.id
                and decision.causal_subject_id == schedule.id
                and decision.at_tick == schedule.due_tick
            )
            job_for_host = repository.read_job(scope, job.job_id)
            if is_target:
                encountered_target = True
                target_request = step["decision_requests"][0]
            if hasattr(app, "case"):
                app.case = "letter-followup-target" if is_target else f"letter-followup-intervening-{decision.kind}"
            if hasattr(app, "tick"):
                app.tick = decision.at_tick
            from world_engine.runtime import _invoke_worker_model_decision

            prompt_start = len(recorder.calls)
            if is_target:
                response = await invoke_living_npc_beat(
                    recorder, repository, scope, lease, job_for_host, decision,
                )
            else:
                response = await _invoke_worker_model_decision(
                    recorder, repository, scope, lease, job_for_host, decision,
                )
            if is_target:
                target_response = _plain(response)
                target_prompt_calls = list(range(prompt_start, len(recorder.calls)))
            step["model_decision"] = _plain(response)
            result = jobs.advance(scope, lease, model_decision=response)
            if is_target:
                target_resolution_events = _plain(getattr(result, "events", ()))
            step["resolution_after_decision"] = {
                "outcome": getattr(result, "outcome", None),
                "events": _plain(getattr(result, "events", ())),
                "job_status": repository.read_job(scope, job.job_id).status.value,
            }
        else:
            raise RuntimeError("Follow-up world advancement exceeded 1024 deterministic windows.")

        final_view = repository.read_world(scope, source_world_id, source_branch_id)
        final_replay = repository.replay(scope, source_world_id, source_branch_id, from_genesis=True)
        if final_view.state_hash != final_replay.state_hash:
            raise RuntimeError("The follow-up outcome does not replay to its committed world hash.")
        new_events = [
            row for row in _all_events(repository, scope, source_world_id, source_branch_id)
            if int(row.get("sequence", 0)) > source_seq
        ]
        target_event_ids = {
            row.get("event_id") for row in target_resolution_events
            if isinstance(row, dict) and row.get("event_id")
        }
        target_events = [row for row in new_events if row.get("event_id") in target_event_ids]
        reactions = _event_reactions(target_events, incoming.letter_id)
        final_incoming = next((item for item in final_view.state.async_letters if item.letter_id == incoming.letter_id), None)
        committed_reply_ids = {
            (_event_payload(row).get("resulting_letter") or {}).get("letter_id")
            for row in reactions["reply_events"]
        }
        npc_replies = [
            item for item in final_view.state.async_letters
            if item.reply_to_letter_id == incoming.letter_id and item.sender_id == npc.id
            and str(item.letter_id) in committed_reply_ids
        ]
        action_events = [row for row in target_events if row.get("type") == "core.open_action_resolved.v1"]
        target_calls = [recorder.calls[index] for index in target_prompt_calls if index < len(recorder.calls)]
        controlled_ids = {str(final_view.state.player_id)}
        controlled_ids.update(str(actor_id) for actor_id in repository.world_actor_control_ids(scope, source_world_id))
        target_model_evidence = _target_model_evidence(target_calls, target_response, controlled_ids)
        sealed_envelope_seen = any(
            _sealed_letter_in_actual_model_call(call, incoming.letter_id)
            for call in target_calls
        )
        body_in_model_context = any(
            incoming.text in json.dumps(call.get("messages", []), ensure_ascii=False)
            for call in target_calls
        )
        mention = _mention_evidence(incoming.text, target_response, target_calls)
        source_report_preserved = _file_digest(source_report_path) == source_report_digest
        source_database_preserved = _file_digest(source_database_path) == source_db_digest
        report.update({
            "status": "passed" if (
                encountered_target and final_view.branch.current_tick >= schedule.due_tick
                and final_view.state_hash == final_replay.state_hash
                and target_model_evidence["model_response_received"] and sealed_envelope_seen
                and not body_in_model_context
            ) else "incomplete",
            "job": {
                "job_id": str(job.job_id),
                "status": repository.read_job(scope, job.job_id).status.value,
                "target_tick": schedule.due_tick,
                "final_tick": final_view.state.current_tick,
                "target_request": target_request,
                "target_response": target_response,
                "encountered_recipient_beat": encountered_target,
            },
            "steps": steps,
            "model_calls": recorder.calls,
            "target_resolution_events": target_resolution_events,
            "target_model_evidence": target_model_evidence,
            "npc_model_context": {
                "incoming_reply_text_present_in_actual_model_request": body_in_model_context,
                "sealed_envelope_present_in_actual_model_request": sealed_envelope_seen,
                "unread_body_absent_from_actual_model_request": not body_in_model_context,
                "actual_target_call_indices": target_prompt_calls,
                "normal_private_letter_projection": visible_context,
                "system_prompts_and_user_messages": [
                    {"index": index, "messages": call.get("messages", [])}
                    for index, call in zip(target_prompt_calls, target_calls, strict=False)
                ],
                "probe_prompt_overrode_npc_choice": False,
                "probe_added_instruction_to_reply": False,
            },
            "reaction": {
                **reactions,
                "reply_letter_ids": [str(item.letter_id) for item in npc_replies],
                "reply_texts": [item.text for item in npc_replies],
                "left_unread": bool(final_incoming is not None and final_incoming.read_tick is None),
                "action_summaries": [_event_payload(row).get("action_summary") for row in action_events],
                "mentioned": mention["explicit_letter_reference_heuristic"],
                "mention_evidence": mention,
                "selected_model_outputs": [
                    call.get("normalized_model_text") for call in target_calls
                    if call.get("normalized_model_text") is not None
                ],
                "independent_action_observed": reactions["other_action_without_read_or_reply"],
                "proposed_letter_actions": target_model_evidence["proposed_letter_actions"],
                "proposal_decision": target_model_evidence["proposal_decision"],
                "policy_disposition": target_model_evidence["classification"],
            },
            "new_events": new_events,
            "verification": {
                "initial_source_state_hash": source_hash,
                "final_head_state_hash": final_view.state_hash,
                "final_replay_state_hash": final_replay.state_hash,
                "final_replay_matches_head": final_view.state_hash == final_replay.state_hash,
                "source_database_isolated": True,
                "source_letter_report_preserved": source_report_preserved,
                "source_database_preserved": source_database_preserved,
                "reply_envelope_visible_to_actual_model": sealed_envelope_seen,
                "reply_body_absent_from_actual_model": not body_in_model_context,
            },
        })
        if not source_report_preserved or not source_database_preserved:
            report["status"] = "incomplete"
            report["error"] = "source_bundle_changed_during_followup"
        if target_model_evidence["classification"] in {
            "no_model_call", "model_call_without_validated_response",
        }:
            report["stopped_for"] = target_model_evidence["classification"]
            report["status"] = "incomplete"
            report["error"] = report["stopped_for"]
        if not sealed_envelope_seen:
            report["status"] = "incomplete"
            report["error"] = "saved_reply_envelope_not_observed_in_actual_recipient_model_request"
        if body_in_model_context:
            report["status"] = "incomplete"
            report["error"] = "unread_reply_body_leaked_to_actual_recipient_model_request"
        if not encountered_target:
            report.setdefault("error", report.get("stopped_for", "target_living_npc_beat_not_reached"))
        if report["status"] != "passed":
            report["error"] = report.get("error", "followup_did_not_reach_recipient_beat")
    except Exception as error:
        report.update({
            "status": "incomplete",
            "stage": stage,
            "error": {"type": type(error).__name__, "message": str(error)},
            "model_calls": recorder.calls,
        })
    finally:
        if database is not None:
            try:
                database.dispose()
            except Exception:
                pass
        _atomic_json(report_path, report)
    if report["status"] != "passed":
        raise RuntimeError(f"V4 letter follow-up stopped in {stage}; inspect {report_path}.")
    return report_path
