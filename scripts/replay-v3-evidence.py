"""Export and verify offline, privacy-filtered V3 evaluation evidence.

The exporter accepts one explicit synthetic evaluation label. It reads only
that label's receipts and world.db; it never reads .data, credentials, or the
process environment. Verification uses WorldState + apply_event only.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

DEFAULT_DATA_ROOT = ROOT / ".runtime" / "v3-cloud-evaluation"
THEMES = {"city", "cultivation", "station", "gensokyo"}
ROUTINGS = {"flash", "pro", "mixed"}
LABEL_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
UUID_RE = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?![0-9a-f])")
SECRET_RE = re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|password|secret|authorization|bearer)\b\s*[:=]\s*[^\s,;]+")
BEARER_VALUE_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]+=*")
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
WINDOWS_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'<>]+")
POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:Users|home|mnt|var|tmp|private)/[^\s\"'<>]+")
DROP_KEYS = {
    "tenantid", "userid", "accountid", "accesstoken", "refreshtoken",
    "apikey", "clientsecret", "privatekey", "password", "passphrase", "secret",
    "authorization", "cookie", "setcookie", "headers", "credential", "credentials",
    "email", "phonenumber", "filepath", "workingdirectory", "cwd", "homedirectory",
    "environmentvariables", "envvars",
}
SAFE_TOKEN_COUNT_KEYS = {
    "inputtokens", "cachedinputtokens", "noncachedinputtokens", "outputtokens",
    "reasoningtokens", "totaltokens", "prompttokens", "completiontokens",
    "promptcachehittokens", "promptcachemisstokens",
}
ARTIFACT_FILES = ("calls.jsonl", "wire.jsonl", "probes.jsonl", "decisions.jsonl", "events.jsonl")
MAX_LABEL_FILE_BYTES = 64 * 1024 * 1024
MAX_JSONL_LINE_BYTES = 2 * 1024 * 1024


class EvidenceError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _json_load(path: Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_LABEL_FILE_BYTES:
        raise EvidenceError("SOURCE_FILE_UNAVAILABLE")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise EvidenceError("SOURCE_JSON_INVALID") from None


def _jsonl_load(path: Path) -> tuple[list[dict[str, Any]], list[int]]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_LABEL_FILE_BYTES:
        raise EvidenceError("SOURCE_FILE_UNAVAILABLE")
    rows: list[dict[str, Any]] = []
    invalid_lines: list[int] = []
    try:
        with path.open("rb") as stream:
            for line_number, raw in enumerate(stream, start=1):
                if len(raw) > MAX_JSONL_LINE_BYTES:
                    invalid_lines.append(line_number)
                    continue
                if not raw.strip():
                    continue
                try:
                    value = json.loads(raw.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError):
                    invalid_lines.append(line_number)
                    continue
                if not isinstance(value, dict):
                    invalid_lines.append(line_number)
                    continue
                rows.append(value)
    except OSError:
        raise EvidenceError("SOURCE_FILE_UNAVAILABLE") from None
    return rows, invalid_lines


def _decode_db_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    return json.loads(value) if isinstance(value, str) else value


def _uuid_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _collect_uuid_values(value: Any, result: set[str]) -> None:
    if isinstance(value, dict):
        for child in value.values():
            _collect_uuid_values(child, result)
    elif isinstance(value, (tuple, list)):
        for child in value:
            _collect_uuid_values(child, result)
    elif isinstance(value, str):
        whole = _uuid_text(value)
        if whole is not None:
            result.add(whole)


def _unapproved_uuid_occurrences(value: Any, allowed_uuids: set[str]) -> int:
    occurrences = 0
    if isinstance(value, dict):
        for key, child in value.items():
            occurrences += _unapproved_uuid_occurrences(str(key), allowed_uuids)
            occurrences += _unapproved_uuid_occurrences(child, allowed_uuids)
    elif isinstance(value, (tuple, list)):
        for child in value:
            occurrences += _unapproved_uuid_occurrences(child, allowed_uuids)
    elif isinstance(value, str):
        for match in UUID_RE.finditer(value):
            candidate = _uuid_text(match.group(0))
            if candidate not in allowed_uuids:
                occurrences += 1
    return occurrences


def _safe_text(value: str, allowed_uuids: set[str], counters: Counter) -> str:
    text = SECRET_RE.sub("[redacted-secret]", value)
    text = BEARER_VALUE_RE.sub("[redacted-secret]", text)
    text = EMAIL_RE.sub("[redacted-email]", text)
    text = URL_RE.sub("[redacted-url]", text)
    text = WINDOWS_PATH_RE.sub("[redacted-path]", text)
    text = POSIX_PATH_RE.sub("[redacted-path]", text)
    if text != value:
        counters["text_redactions"] += 1

    def redact_uuid(match: re.Match[str]) -> str:
        candidate = _uuid_text(match.group(0))
        if candidate in allowed_uuids:
            return candidate
        counters["unapproved_uuid_redactions"] += 1
        return "[redacted-uuid]"

    return UUID_RE.sub(redact_uuid, text)


def _sanitize(value: Any, allowed_uuids: set[str], counters: Counter, *, key: str = "") -> Any:
    if isinstance(value, dict):
        clean = {}
        for child_key, child in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(child_key).lower())
            if _sensitive_key(normalized):
                counters["dropped_sensitive_fields"] += 1
                continue
            clean[child_key] = _sanitize(child, allowed_uuids, counters, key=normalized)
        return clean
    if isinstance(value, (list, tuple)):
        return [_sanitize(child, allowed_uuids, counters, key=key) for child in value]
    if isinstance(value, UUID):
        text = str(value)
        if text in allowed_uuids:
            return text
        counters["unapproved_uuid_redactions"] += 1
        return "[redacted-uuid]"
    if isinstance(value, str):
        return _safe_text(value, allowed_uuids, counters)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _safe_text(str(value), allowed_uuids, counters)


def _sensitive_key(normalized: str) -> bool:
    if normalized in DROP_KEYS:
        return True
    if any(part in normalized for part in ("userid", "accountid", "tenantid", "email", "phone")):
        return True
    if any(part in normalized for part in ("secret", "password", "credential", "authorization", "cookie")):
        return True
    if "apikey" in normalized or "privatekey" in normalized:
        return True
    if "token" in normalized and normalized not in SAFE_TOKEN_COUNT_KEYS:
        return True
    if any(part in normalized for part in ("environmentvariable", "envvar", "workingdirectory", "homedirectory")):
        return True
    return False


def _read_source_events(connection: sqlite3.Connection, branch_id_raw: Any) -> list[dict[str, Any]]:
    from world_engine.storage.event_payload_codec import CompressedEventPayload, decode_event_payload

    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT sequence,event_id,world_id,branch_id,tick,event_type,command_id,correlation_id,"
        "ruleset_version,payload_json,visibility_json,state_version_after,commit_boundary "
        "FROM world_events WHERE branch_id=? ORDER BY sequence ASC",
        (branch_id_raw,),
    ).fetchall()
    events = []
    for row in rows:
        payload = _decode_db_json(row["payload_json"])
        if isinstance(payload, dict) and "$event_payload" in payload:
            sidecar = connection.execute(
                "SELECT compressed_bytes,raw_byte_count,codec_version,sha256 "
                "FROM world_event_payloads WHERE event_id=?", (row["event_id"],),
            ).fetchone()
            if sidecar is None or payload != {"$event_payload": sidecar["codec_version"], "sha256": sidecar["sha256"]}:
                raise EvidenceError("EVENT_PAYLOAD_SIDECAR_INVALID")
            payload = decode_event_payload(
                row["event_type"],
                compressed_payload=CompressedEventPayload(
                    codec_version=sidecar["codec_version"], raw_byte_count=sidecar["raw_byte_count"],
                    sha256=sidecar["sha256"], compressed_bytes=sidecar["compressed_bytes"],
                ),
            )
        else:
            payload = decode_event_payload(row["event_type"], inline_payload=payload)
        envelope = {
            "type": row["event_type"],
            "event_id": str(UUID(row["event_id"])),
            "visibility": _decode_db_json(row["visibility_json"]),
            **payload,
        }
        events.append({
            "sequence": row["sequence"],
            "tick": row["tick"],
            "state_version_after": row["state_version_after"],
            "commit_boundary": bool(row["commit_boundary"]),
            "world_id": str(UUID(row["world_id"])),
            "branch_id": str(UUID(row["branch_id"])),
            "command_id": str(UUID(row["command_id"])),
            "correlation_id": str(UUID(row["correlation_id"])) if row["correlation_id"] else None,
            "ruleset_version": row["ruleset_version"],
            "event": envelope,
        })
    return events


def _flatten_window_events(windows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flattened = []
    for window_index, row in enumerate(windows, start=1):
        values = row.get("events")
        if not isinstance(values, list):
            continue
        for event in values:
            if isinstance(event, dict):
                flattened.append({"window": window_index, "event": event})
    return flattened


def _export(args) -> dict[str, Any]:
    if not LABEL_RE.fullmatch(args.label):
        raise EvidenceError("INVALID_LABEL")
    data_root = args.data_root.resolve()
    if ".data" in {part.lower() for part in data_root.parts}:
        raise EvidenceError("DATA_ROOT_PROTECTED")
    unresolved_source = data_root / args.label
    if unresolved_source.is_symlink():
        raise EvidenceError("LABEL_DIRECTORY_UNAVAILABLE")
    source_dir = unresolved_source.resolve()
    if source_dir.parent != data_root or not source_dir.is_dir():
        raise EvidenceError("LABEL_DIRECTORY_UNAVAILABLE")
    output_path = args.output.resolve()
    if source_dir == output_path.parent or source_dir in output_path.parents:
        raise EvidenceError("OUTPUT_MUST_BE_OUTSIDE_LABEL")
    if ".data" in {part.lower() for part in output_path.parts}:
        raise EvidenceError("OUTPUT_TARGET_PROTECTED")

    scenario = _json_load(source_dir / "scenario.json")
    if not isinstance(scenario, dict) or scenario.get("theme") not in THEMES or scenario.get("routing") not in ROUTINGS:
        raise EvidenceError("SCENARIO_INVALID")
    try:
        routing_text = (source_dir / "routing.txt").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise EvidenceError("ROUTING_UNAVAILABLE") from None
    if routing_text not in ROUTINGS or routing_text != scenario["routing"]:
        raise EvidenceError("SCENARIO_ROUTING_MISMATCH")

    source_rows = {}
    source_parse_errors = {}
    for name in ARTIFACT_FILES:
        path = source_dir / name
        key = name.removesuffix(".jsonl")
        if name == "probes.jsonl" and not path.exists():
            source_rows[key], source_parse_errors[key] = [], []
        else:
            source_rows[key], source_parse_errors[key] = _jsonl_load(path)

    result_file = _json_load(source_dir / "result.json")
    if not isinstance(result_file, dict):
        raise EvidenceError("RESULT_INVALID")
    db_path = source_dir / "world.db"
    if db_path.is_symlink() or not db_path.is_file():
        raise EvidenceError("WORLD_DATABASE_UNAVAILABLE")
    database_uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    try:
        connection = sqlite3.connect(database_uri, uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        world = connection.execute(
            "SELECT world_id,tenant_id,owner_id,active_branch_id FROM worlds"
        ).fetchall()
        if len(world) != 1:
            raise EvidenceError("EXPECTED_SINGLE_SYNTHETIC_WORLD")
        world_row = world[0]
        branch = connection.execute(
            "SELECT branch_id,parent_branch_id,fork_seq,head_seq,state_version,current_tick,"
            "initial_state_hash,state_hash,initial_state_json FROM world_branches WHERE branch_id=?",
            (world_row["active_branch_id"],),
        ).fetchone()
        if branch is None or branch["parent_branch_id"] is not None or branch["fork_seq"] != 0:
            raise EvidenceError("EXPECTED_GENESIS_BRANCH")
        initial_state = _decode_db_json(branch["initial_state_json"])
        committed_events = _read_source_events(connection, branch["branch_id"])
        connection.close()
    except EvidenceError:
        raise
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        raise EvidenceError("WORLD_DATABASE_INVALID") from None

    allowed_uuids: set[str] = {str(UUID(world_row["world_id"])), str(UUID(branch["branch_id"]))}
    _collect_uuid_values(initial_state, allowed_uuids)
    for record in committed_events:
        _collect_uuid_values(record, allowed_uuids)
    for record in source_rows["calls"]:
        value = _uuid_text(record.get("request_id"))
        if value:
            allowed_uuids.add(value)
    for record in source_rows["decisions"]:
        value = _uuid_text(record.get("request_id"))
        if value:
            allowed_uuids.add(value)

    sanitization = Counter()
    calls = []
    for row in source_rows["calls"]:
        calls.append(_sanitize({
            "case": row.get("case"), "tick": row.get("tick"), "role": row.get("role"),
            "model": row.get("model"), "reported_model": row.get("reported_model"),
            "request_id": row.get("request_id"), "context": row.get("context"),
            "output": row.get("output"), "usage": {
                key: row.get("usage", {}).get(key) for key in (
                    "source", "input_tokens", "cached_input_tokens", "non_cached_input_tokens",
                    "output_tokens", "reasoning_tokens", "total_tokens",
                ) if isinstance(row.get("usage"), dict) and key in row["usage"]
            },
            "seconds": row.get("seconds"), "error": row.get("error"),
        }, allowed_uuids, sanitization))
    wire = []
    for row in source_rows["wire"]:
        usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
        wire.append(_sanitize({
            "status": row.get("status"), "model": row.get("model"), "error": row.get("error"),
            "usage": {
                key: usage.get(key) for key in (
                    "prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens",
                    "prompt_cache_miss_tokens", "prompt_tokens_details", "completion_tokens_details",
                ) if key in usage
            },
            "reply": row.get("reply"),
        }, allowed_uuids, sanitization))
    probes = []
    for row in source_rows["probes"]:
        probes.append(_sanitize({
            key: row.get(key) for key in (
                "query", "decision", "reason", "interrupt_at_tick", "conflict_resolution", "rule", "upcoming", "error",
            ) if key in row
        }, allowed_uuids, sanitization))
    decisions = [_sanitize(row, allowed_uuids, sanitization) for row in source_rows["decisions"]]
    windows = [_sanitize(row, allowed_uuids, sanitization) for row in source_rows["events"]]
    committed = [_sanitize(row, allowed_uuids, sanitization) for row in committed_events]
    clean_initial = _sanitize(initial_state, allowed_uuids, sanitization)
    final_hash = branch["state_hash"]
    initial_hash = branch["initial_state_hash"]

    artifact = {
        "schema": "living-world-v3.gold-evidence.v1",
        "scenario": {"theme": scenario["theme"], "routing": routing_text},
        "source_label": args.label,
        "state_anchor": {
            "world_id": str(UUID(world_row["world_id"])),
            "branch_id": str(UUID(branch["branch_id"])),
            "initial_state": clean_initial,
            "initial_state_hash": initial_hash,
            "final_state_hash": final_hash,
            "head_sequence": branch["head_seq"],
            "final_tick": branch["current_tick"],
            "state_version": branch["state_version"],
            "requested_days": result_file.get("days"),
            "result_head_sequence": result_file.get("head"),
            "result_state_hash": result_file.get("hash"),
        },
        "receipts": {
            "calls": calls,
            "wire": wire,
            "probes": probes,
            "decisions": decisions,
            "event_windows": windows,
            "events": committed,
        },
        "source_integrity": {
            "jsonl_invalid_line_numbers": source_parse_errors,
            "privacy_filter_counts": dict(sorted(sanitization.items())),
            "synthetic_uuid_allowlist_size": len(allowed_uuids),
        },
    }
    _write_json_or_gzip(output_path, artifact)
    return {"exported": True, "label": args.label, "events": len(committed), "calls": len(calls),
            "wire": len(wire), "gzip": output_path.suffix.lower() == ".gz"}


def _read_artifact(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024 * 1024:
        raise EvidenceError("EVIDENCE_FILE_UNAVAILABLE")
    try:
        if path.suffix.lower() == ".gz":
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                raw = stream.read(256 * 1024 * 1024 + 1)
        else:
            raw = path.read_text(encoding="utf-8")
        if len(raw.encode("utf-8")) > 256 * 1024 * 1024:
            raise EvidenceError("EVIDENCE_TOO_LARGE")
        value = json.loads(raw)
    except EvidenceError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, EOFError):
        raise EvidenceError("EVIDENCE_JSON_INVALID") from None
    if not isinstance(value, dict) or value.get("schema") != "living-world-v3.gold-evidence.v1":
        raise EvidenceError("EVIDENCE_SCHEMA_UNSUPPORTED")
    return value


def _verify(artifact: dict[str, Any]) -> dict[str, Any]:
    from world_engine.domain.events import parse_event
    from world_engine.domain.models import WorldState
    from world_engine.domain.reducers import apply_event, state_hash
    from world_engine.simulation.contracts import DecisionResponse

    issues: list[dict[str, Any]] = []
    scenario = artifact.get("scenario") if isinstance(artifact.get("scenario"), dict) else {}
    receipts = artifact.get("receipts") if isinstance(artifact.get("receipts"), dict) else {}
    anchor = artifact.get("state_anchor") if isinstance(artifact.get("state_anchor"), dict) else {}
    if scenario.get("theme") not in THEMES:
        issues.append({"source": "scenario", "index": None, "issue": "invalid_theme"})
    if scenario.get("routing") not in ROUTINGS:
        issues.append({"source": "scenario", "index": None, "issue": "invalid_routing"})

    initial_ok = False
    initial_matches = False
    try:
        initial = WorldState.model_validate(anchor["initial_state"])
        initial_ok = True
        initial_matches = state_hash(initial) == anchor.get("initial_state_hash")
        if not initial_matches:
            issues.append({"source": "initial_state", "index": None, "issue": "initial_hash_mismatch"})
    except (KeyError, TypeError, ValueError):
        initial = None
        issues.append({"source": "initial_state", "index": None, "issue": "world_state_schema_invalid"})

    events = receipts.get("events") if isinstance(receipts.get("events"), list) else []
    typed_event_ids: list[str] = []
    duplicate_event_ids = 0
    seen_event_ids: set[str] = set()
    applied = 0
    sequence_order_ok = True
    replay_state = initial
    for index, row in enumerate(events, start=1):
        if not isinstance(row, dict) or not isinstance(row.get("event"), dict):
            issues.append({"source": "events", "index": index, "issue": "event_record_shape_invalid"})
            sequence_order_ok = False
            continue
        if row.get("sequence") != index:
            sequence_order_ok = False
            issues.append({"source": "events", "index": index, "issue": "event_sequence_gap_or_reorder"})
        raw_event = row["event"]
        event_id = _uuid_text(raw_event.get("event_id"))
        if event_id is None:
            issues.append({"source": "events", "index": index, "issue": "event_id_invalid"})
        else:
            typed_event_ids.append(event_id)
            if event_id in seen_event_ids:
                duplicate_event_ids += 1
                issues.append({"source": "events", "index": index, "issue": "duplicate_event_id"})
            seen_event_ids.add(event_id)
        try:
            event = parse_event(raw_event)
            if replay_state is not None:
                replay_state = apply_event(replay_state, event)
                applied += 1
        except Exception as error:
            issues.append({
                "source": "events", "index": index,
                "issue": "event_parse_or_apply_failed", "error_type": type(error).__name__,
            })
            replay_state = None
    replay_hash = state_hash(replay_state) if replay_state is not None else None
    final_matches = replay_hash is not None and replay_hash == anchor.get("final_state_hash")
    if replay_state is not None and not final_matches:
        issues.append({"source": "events", "index": len(events), "issue": "final_hash_mismatch"})
    if anchor.get("head_sequence") != len(events):
        issues.append({"source": "events", "index": None, "issue": "head_sequence_count_mismatch"})
    if anchor.get("result_head_sequence") != anchor.get("head_sequence"):
        issues.append({"source": "result", "index": None, "issue": "result_head_sequence_mismatch"})
    if anchor.get("result_state_hash") != anchor.get("final_state_hash"):
        issues.append({"source": "result", "index": None, "issue": "result_state_hash_mismatch"})

    windows = receipts.get("event_windows") if isinstance(receipts.get("event_windows"), list) else []
    window_event_ids = []
    window_shape_issues = 0
    for window_index, window in enumerate(windows, start=1):
        if not isinstance(window, dict) or not isinstance(window.get("events"), list):
            window_shape_issues += 1
            issues.append({"source": "event_windows", "index": window_index, "issue": "window_shape_invalid"})
            continue
        for event in window["events"]:
            event_id = _uuid_text(event.get("event_id")) if isinstance(event, dict) else None
            if event_id is None:
                window_shape_issues += 1
                issues.append({"source": "event_windows", "index": window_index, "issue": "window_event_id_invalid"})
            else:
                window_event_ids.append(event_id)
    event_order_match = window_event_ids == typed_event_ids
    if not event_order_match:
        issues.append({"source": "event_windows", "index": None, "issue": "window_and_database_event_order_mismatch"})

    calls = receipts.get("calls") if isinstance(receipts.get("calls"), list) else []
    wire = receipts.get("wire") if isinstance(receipts.get("wire"), list) else []
    probes = receipts.get("probes") if isinstance(receipts.get("probes"), list) else []
    decisions = receipts.get("decisions") if isinstance(receipts.get("decisions"), list) else []
    wire_status_counts = Counter()
    wire_json_valid = 0
    wire_json_invalid = 0
    wire_json_root_types = Counter()
    wire_reply_structure_issues = 0
    call_structure_issues = 0
    receipt_errors = []
    for index, row in enumerate(wire, start=1):
        status = row.get("status")
        wire_status_counts[str(status) if status is not None else "unknown"] += 1
        reply = row.get("reply")
        try:
            parsed = json.loads(reply) if isinstance(reply, str) else reply
        except json.JSONDecodeError:
            parsed = None
            wire_json_invalid += 1
            receipt_errors.append({"source": "wire", "index": index, "issue": "reply_json_invalid"})
        else:
            if isinstance(parsed, dict):
                wire_json_valid += 1
                wire_json_root_types["object"] += 1
                for field_name in ("decision", "reason"):
                    if not isinstance(parsed.get(field_name), str):
                        wire_reply_structure_issues += 1
                        receipt_errors.append({
                            "source": "wire", "index": index,
                            "issue": f"reply_{field_name}_missing_or_not_string",
                        })
            else:
                wire_json_valid += 1
                wire_json_root_types[type(parsed).__name__] += 1
                receipt_errors.append({"source": "wire", "index": index, "issue": "reply_root_not_object"})
        if row.get("error"):
            receipt_errors.append({"source": "wire", "index": index, "issue": "provider_error_code_present"})

    for index, row in enumerate(calls, start=1):
        output = row.get("output")
        if row.get("error"):
            receipt_errors.append({"source": "calls", "index": index, "issue": "generation_error_code_present"})
        if output is not None and not isinstance(output, dict):
            call_structure_issues += 1
            receipt_errors.append({"source": "calls", "index": index, "issue": "normalized_output_not_object"})
        elif isinstance(output, dict):
            if not isinstance(output.get("decision"), str):
                call_structure_issues += 1
                receipt_errors.append({"source": "calls", "index": index, "issue": "decision_field_missing_or_not_string"})
            if not isinstance(output.get("reason"), str):
                call_structure_issues += 1
                receipt_errors.append({"source": "calls", "index": index, "issue": "reason_field_missing_or_not_string"})

    decision_source_counts = Counter()
    decision_schema_issues = 0
    model_decision_ids = set()
    for index, row in enumerate(decisions, start=1):
        source = row.get("source") if isinstance(row.get("source"), str) else "unknown"
        decision_source_counts[source] += 1
        if source == "model" and isinstance(row.get("request_id"), str):
            model_decision_ids.add(row["request_id"])
        try:
            DecisionResponse.model_validate(row)
        except (TypeError, ValueError):
            decision_schema_issues += 1
            receipt_errors.append({"source": "decisions", "index": index, "issue": "decision_response_schema_invalid"})

    call_request_ids = {row.get("request_id") for row in calls if isinstance(row.get("request_id"), str)}
    unmatched_model_decisions = sorted(model_decision_ids - call_request_ids)
    if unmatched_model_decisions:
        receipt_errors.append({"source": "decisions", "index": None, "issue": "model_decision_without_matching_call_receipt",
                              "count": len(unmatched_model_decisions)})
    probe_shape_issues = 0
    for index, row in enumerate(probes, start=1):
        if not isinstance(row.get("query"), str) or not isinstance(row.get("decision"), str):
            probe_shape_issues += 1
            receipt_errors.append({"source": "probes", "index": index, "issue": "probe_record_shape_invalid"})

    source_jsonl_issues = artifact.get("source_integrity", {}).get("jsonl_invalid_line_numbers", {})
    if any(source_jsonl_issues.values()):
        issues.append({"source": "source_jsonl", "index": None, "issue": "invalid_source_lines_present",
                       "files": source_jsonl_issues})
    allowed_uuids: set[str] = set()
    _collect_uuid_values(anchor.get("initial_state"), allowed_uuids)
    if initial is not None:
        # Resource definitions are keyed by their synthetic UUID without repeating it in the value.
        allowed_uuids.update(str(resource_id) for resource_id in initial.resources)
    _collect_uuid_values(events, allowed_uuids)
    _collect_uuid_values(calls, allowed_uuids)
    _collect_uuid_values(decisions, allowed_uuids)
    for value in (anchor.get("world_id"), anchor.get("branch_id")):
        normalized = _uuid_text(value)
        if normalized:
            allowed_uuids.add(normalized)
    unapproved_uuid_occurrences = _unapproved_uuid_occurrences(artifact, allowed_uuids)
    if unapproved_uuid_occurrences:
        issues.append({"source": "privacy", "index": None, "issue": "unapproved_uuid_present",
                       "count": unapproved_uuid_occurrences})

    replay_ok = initial_ok and initial_matches and sequence_order_ok and duplicate_event_ids == 0 and final_matches
    return {
        "schema": "living-world-v3.gold-evidence-verification.v1",
        "scenario": scenario,
        "replay": {
            "initial_state_valid": initial_ok,
            "initial_hash_matches": initial_matches,
            "events_in_sequence_order": sequence_order_ok,
            "event_count": len(events),
            "event_ids_valid_count": len(typed_event_ids),
            "duplicate_event_ids": duplicate_event_ids,
            "events_applied": applied,
            "event_window_order_matches_database": event_order_match,
            "replayed_state_hash": replay_hash,
            "expected_final_state_hash": anchor.get("final_state_hash"),
            "final_hash_matches": final_matches,
            "ok": replay_ok,
        },
        "receipts": {
            "calls": len(calls), "wire": len(wire), "probes": len(probes), "decisions": len(decisions),
            "wire_status_counts": dict(sorted(wire_status_counts.items())),
            "provider_reply_json_valid": wire_json_valid,
            "provider_reply_json_invalid": wire_json_invalid,
            "provider_reply_root_types": dict(sorted(wire_json_root_types.items())),
            "provider_reply_structure_issues": wire_reply_structure_issues,
            "normalized_output_structure_issues": call_structure_issues,
            "decision_response_schema_issues": decision_schema_issues,
            "decision_sources": dict(sorted(decision_source_counts.items())),
            "model_decisions_without_call_receipt": unmatched_model_decisions,
            "probe_shape_issues": probe_shape_issues,
            "window_shape_issues": window_shape_issues,
            "provider_and_json_issues": receipt_errors,
        },
        "source_integrity_issues": issues,
        "unapproved_uuid_occurrences": unapproved_uuid_occurrences,
        "privacy_filter_counts": artifact.get("source_integrity", {}).get("privacy_filter_counts", {}),
    }


def _write_json_or_gzip(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path.suffix.lower() == ".gz":
        with gzip.open(path, "wt", encoding="utf-8", newline="\n") as stream:
            stream.write(serialized)
    else:
        path.write_text(serialized, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)
    export_parser = subparsers.add_parser("export", help="Export one explicit evaluation label")
    export_parser.add_argument("--label", required=True)
    export_parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    export_parser.add_argument("--output", type=Path, required=True)
    verify_parser = subparsers.add_parser("verify", help="Replay an exported evidence JSON or JSON.GZ")
    verify_parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.mode == "export":
            report = _export(args)
        else:
            report = _verify(_read_artifact(args.input))
    except EvidenceError as error:
        print(json.dumps({"ok": False, "error": error.code}, separators=(",", ":")))
        return 2
    except Exception as error:
        # Error classes are useful evidence; exception messages can contain paths,
        # prompts, or database data and are deliberately omitted.
        print(json.dumps({"ok": False, "error": type(error).__name__}, separators=(",", ":")))
        return 2
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    if args.mode == "verify":
        return 0 if report["replay"]["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
