"""Summarize existing V3 evaluation receipts without making provider calls.

Only the evaluator's six documented output files are read. Optional gzip output
contains aggregate-only synthetic rows; prompts, replies, UUIDs, paths, and
environment data are never exported.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / ".runtime" / "v3-cloud-evaluation"
FILES = (
    "calls.jsonl",
    "wire.jsonl",
    "probes.jsonl",
    "decisions.jsonl",
    "events.jsonl",
    "result.json",
)
THEMES = ("city", "cultivation", "station")
ROUTINGS = ("flash", "pro", "mixed")
MODELS = ("deepseek-flash", "deepseek-v4-pro")
ROLE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}\Z")
LABEL_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
UUID_FIELDS = {
    "id",
    "event_id",
    "request_id",
    "command_id",
    "world_id",
    "branch_id",
    "actor_id",
    "route_id",
    "from_place_id",
    "to_place_id",
    "journey_id",
    "place_id",
    "region_id",
    "entity_id",
    "discoverer_id",
    "target_id",
    "initiator_id",
    "source_event_id",
    "source_clock_id",
    "clock_tick_id",
    "owner_id",
    "holder_id",
    "subject_id",
    "recipient_id",
    "speaker_id",
    "counterpart_id",
    "invitation_id",
    "job_id",
    "window_id",
    "echo_id",
    "schedule_id",
    "rumor_id",
    "record_id",
    "commitment_id",
}
UUID_LIST_FIELDS = {
    "subject_ids",
    "source_refs",
    "participant_ids",
    "target_ids",
    "audience_ids",
}
EXCLUDED_ID_SUFFIXES = (
    "handler_id",
    "type_id",
    "version_id",
    "capability_id",
    "provider_id",
    "model_id",
)
VISIBILITY_POLICIES = {"public", "author_only", "subject_ids", "private", "owner_only"}

# Official model rates from the V3 evaluation tariff, in CNY per million tokens.
OFFICIAL_RATES = {
    "deepseek-flash": {"cache_hit": 0.04, "cache_miss": 2.0, "output": 8.0},
    "deepseek-v4-pro": {"cache_hit": 0.30, "cache_miss": 9.0, "output": 27.0},
}
# Stable cross-run comparison ceiling; the live ledger also recognizes exact Flash reservations.
GUARD_INPUT_CNY_PER_MILLION = 9.0
GUARD_OUTPUT_CNY_PER_MILLION = 27.0
GUARD_CONTEXT_TOKENS = 1_048_576
EVALUATOR_MAX_OUTPUT_TOKENS = 3_072


def _read_json(path: Path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, 1
    return (value if isinstance(value, dict) else None), 0


def _read_jsonl(path: Path):
    rows = []
    errors = 0
    if not path.is_file() or path.is_symlink():
        return rows, errors
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, UnicodeError):
                    errors += 1
                    continue
                if isinstance(item, dict):
                    rows.append(item)
                else:
                    errors += 1
    except (OSError, UnicodeError):
        errors += 1
    return rows, errors


def _nonnegative_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0 or int(value) != value:
        return None
    return int(value)


def _nonnegative_float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _first_int(obj, keys):
    for key in keys:
        value = _nonnegative_int(obj.get(key))
        if value is not None:
            return value
    return None


def _usage(row):
    """Return token counters while preserving unknown cache attribution."""
    usage = row.get("usage")
    if not isinstance(usage, dict):
        return {"input": None, "cached": None, "uncached": None, "output": None}
    details = usage.get("prompt_tokens_details", usage.get("input_tokens_details", {}))
    details = details if isinstance(details, dict) else {}
    input_tokens = _first_int(usage, ("input_tokens", "prompt_tokens"))
    output_tokens = _first_int(usage, ("output_tokens", "completion_tokens"))
    cached = _first_int(
        usage,
        ("cached_input_tokens", "prompt_cache_hit_tokens", "cache_read_input_tokens"),
    )
    if cached is None:
        cached = _nonnegative_int(details.get("cached_tokens"))
    uncached = _first_int(
        usage, ("non_cached_input_tokens", "prompt_cache_miss_tokens")
    )
    if input_tokens is None and cached is not None and uncached is not None:
        input_tokens = cached + uncached
    if input_tokens is not None:
        if cached is not None and uncached is None and cached <= input_tokens:
            uncached = input_tokens - cached
        elif uncached is not None and cached is None and uncached <= input_tokens:
            cached = input_tokens - uncached
        elif cached is None and uncached is None:
            # Some provider usage schemas omit cache counters; keep this input
            # unclassified instead of asserting it was a cache miss.
            pass
        elif (
            cached is not None
            and uncached is not None
            and cached + uncached != input_tokens
        ):
            cached = uncached = None
    return {
        "input": input_tokens,
        "cached": cached,
        "uncached": uncached,
        "output": output_tokens,
    }


def _percentile(values, fraction):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    # Nearest-rank percentile, consistent for small samples.
    index = max(0, math.ceil(fraction * len(values)) - 1)
    return round(values[index], 3)


def _mean(values):
    values = [value for value in values if value is not None]
    return round(mean(values), 3) if values else None


def _model_name(*values):
    for value in values:
        if isinstance(value, str):
            lowered = value.lower()
            if "v4-pro" in lowered or lowered.endswith("-pro"):
                return "deepseek-v4-pro"
            if "flash" in lowered:
                return "deepseek-flash"
    return "unknown"


def _safe_role(value):
    return value if isinstance(value, str) and ROLE_RE.fullmatch(value) else "other"


def _count_actor_refs(value):
    """Count explicitly named people without returning any identifiers."""
    count = 0
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"participant_ids", "target_ids", "subject_ids"} and isinstance(
                child, list
            ):
                count = max(count, len(child))
            elif key in {"participants", "targets"} and isinstance(child, list):
                count = max(count, len(child))
            else:
                count = max(count, _count_actor_refs(child))
    elif isinstance(value, list):
        for child in value:
            count = max(count, _count_actor_refs(child))
    return count


def _call_category(row):
    case = str(row.get("case", ""))
    role = str(row.get("role", "")).lower()
    if case.startswith("player-") or "open_action" in role or "player" in role:
        return "player"
    if "macro" in role or "macro" in case:
        return "macro"
    if "social" in role:
        return "multi_person"
    if "living_npc" in role or "npc_beat" in role or "npc_decision" in role:
        return "single_person"
    return "unknown"


def _decision_category(row):
    if (
        "macro" in str(row.get("kind", "")).lower()
        or "macro" in str(row.get("decision", "")).lower()
    ):
        return "macro"
    return (
        "single_person"
        if row.get("actor_id") or row.get("living_npc_state_hash")
        else "unknown"
    )


def _event_category(event):
    event_type = str(event.get("type", "")).lower()
    if "macro" in event_type:
        return "macro"
    if _count_actor_refs(event) > 1:
        return "multi_person"
    if event.get("actor_id") or event.get("journey"):
        return "single_person"
    return "unknown"


def _walk_uuid_fields(value, key=""):
    if isinstance(value, dict):
        for name, child in value.items():
            if (
                name in UUID_FIELDS
                or name in UUID_LIST_FIELDS
                or (name.endswith("_id") and not name.endswith(EXCLUDED_ID_SUFFIXES))
            ):
                if isinstance(child, list):
                    for item in child:
                        if isinstance(item, str):
                            yield name, item
                elif isinstance(child, str):
                    yield name, child
            else:
                yield from _walk_uuid_fields(child, name)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_uuid_fields(child, key)


def _uuid_quality(calls, decisions, events):
    result = {
        "valid_values": 0,
        "invalid_uuid_values": 0,
        "missing_request_ids": 0,
        "duplicate_request_ids": 0,
        "missing_event_ids": 0,
        "duplicate_event_ids": 0,
    }
    seen_requests = set()
    seen_events = set()
    for call in calls:
        request_id = call.get("request_id")
        if not isinstance(request_id, str):
            result["missing_request_ids"] += 1
        else:
            try:
                UUID(request_id)
            except (ValueError, AttributeError, TypeError):
                result["invalid_uuid_values"] += 1
            else:
                result["valid_values"] += 1
                if request_id in seen_requests:
                    result["duplicate_request_ids"] += 1
                seen_requests.add(request_id)
    for event in _events_from_rows(events):
        event_id = event.get("event_id")
        if not isinstance(event_id, str):
            result["missing_event_ids"] += 1
            continue
        try:
            UUID(event_id)
        except (ValueError, AttributeError, TypeError):
            result["invalid_uuid_values"] += 1
        else:
            result["valid_values"] += 1
            if event_id in seen_events:
                result["duplicate_event_ids"] += 1
            seen_events.add(event_id)
    for row in events:
        for key, value in _walk_uuid_fields(row):
            if key == "event_id":
                continue
            try:
                UUID(value)
            except (ValueError, AttributeError, TypeError):
                result["invalid_uuid_values"] += 1
            else:
                result["valid_values"] += 1
    return result


def _events_from_rows(rows):
    for row in rows:
        items = row.get("events", [])
        if isinstance(items, list):
            for event in items:
                if isinstance(event, dict):
                    yield event


def _visibility_counts(decisions, events):
    counts = Counter()
    for row in [*decisions, *_events_from_rows(events)]:
        stack = [row]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                visibility = value.get("visibility")
                if isinstance(visibility, dict):
                    policy = visibility.get("policy")
                    if isinstance(policy, str):
                        counts[
                            policy if policy in VISIBILITY_POLICIES else "other"
                        ] += 1
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    return dict(sorted(counts.items()))


def _travel_edges(events):
    place_aliases = {}
    edge_counts = Counter()
    operation_counts = Counter()

    def alias(place_id):
        if not isinstance(place_id, str):
            return None
        try:
            UUID(place_id)
        except (ValueError, TypeError, AttributeError):
            return None
        if place_id not in place_aliases:
            place_aliases[place_id] = f"place_{len(place_aliases) + 1:03d}"
        return place_aliases[place_id]

    for event in _events_from_rows(events):
        journey = (
            event.get("journey") if isinstance(event.get("journey"), dict) else event
        )
        origin = alias(journey.get("from_place_id"))
        destination = alias(journey.get("to_place_id"))
        if origin and destination:
            operation = event.get("operation")
            operation = (
                operation
                if operation in {"depart", "arrive", "interrupt", "delay"}
                else "unknown"
            )
            edge_counts[(origin, destination, operation)] += 1
            operation_counts[operation] += 1
    return {
        "journey_transitions": sum(edge_counts.values()),
        "operations": dict(sorted(operation_counts.items())),
        "edges": [
            {"from": origin, "to": destination, "operation": operation, "count": count}
            for (origin, destination, operation), count in sorted(edge_counts.items())
        ],
    }


def _metrics(calls):
    usage_rows = [(row, _usage(row)) for row in calls]
    input_values = [usage["input"] for _, usage in usage_rows]
    output_values = [usage["output"] for _, usage in usage_rows]
    cached_values = [usage["cached"] for _, usage in usage_rows]
    uncached_values = [usage["uncached"] for _, usage in usage_rows]
    latencies = [_nonnegative_float(row.get("seconds")) for row in calls]
    return {
        "calls": len(calls),
        "input_tokens": {
            "measured_calls": sum(value is not None for value in input_values),
            "mean": _mean(input_values),
            "total": sum(v for v in input_values if v is not None),
        },
        "output_tokens": {
            "measured_calls": sum(value is not None for value in output_values),
            "mean": _mean(output_values),
            "total": sum(v for v in output_values if v is not None),
        },
        "cache_tokens": {
            "measured_calls": sum(
                value is not None or uncached_values[i] is not None
                for i, value in enumerate(cached_values)
            ),
            "hit": sum(v for v in cached_values if v is not None),
            "miss": sum(v for v in uncached_values if v is not None),
            "unclassified_input": sum(
                usage["input"]
                for _, usage in usage_rows
                if usage["input"] is not None
                and usage["cached"] is None
                and usage["uncached"] is None
            ),
        },
        "latency_seconds": {
            "measured_calls": sum(v is not None for v in latencies),
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
        },
    }


def _price(calls, wire):
    by_model = defaultdict(lambda: Counter())
    model_usage = []
    for row in calls:
        model = _model_name(row.get("reported_model"), row.get("model"))
        model_usage.append((model, _usage(row)))
    # The wire receipt records provider-reported response usage and actual model.
    # Pair it with the corresponding logical call in the common one-attempt case.
    # If retries differ from calls, bill wire usage using its own model/counters.
    if wire:
        model_usage = [(_model_name(row.get("model")), _usage(row)) for row in wire]
    for model, usage in model_usage:
        input_tokens, output_tokens = usage["input"], usage["output"]
        if model not in OFFICIAL_RATES:
            if input_tokens is not None:
                by_model["unknown"]["unclassified_input_tokens"] += input_tokens
            continue
        rates = OFFICIAL_RATES[model]
        if usage["cached"] is not None:
            by_model[model]["cache_hit_tokens"] += usage["cached"]
            by_model[model]["official_hit_cost_cny"] += (
                usage["cached"] * rates["cache_hit"] / 1_000_000
            )
        if usage["uncached"] is not None:
            by_model[model]["cache_miss_tokens"] += usage["uncached"]
            by_model[model]["official_miss_cost_cny"] += (
                usage["uncached"] * rates["cache_miss"] / 1_000_000
            )
        if (
            input_tokens is not None
            and usage["cached"] is None
            and usage["uncached"] is None
        ):
            by_model[model]["unclassified_input_tokens"] += input_tokens
            by_model[model]["official_unclassified_at_miss_cost_cny"] += (
                input_tokens * rates["cache_miss"] / 1_000_000
            )
        if output_tokens is not None:
            by_model[model]["output_tokens"] += output_tokens
            by_model[model]["official_output_cost_cny"] += (
                output_tokens * rates["output"] / 1_000_000
            )

    # This comparison upper bound charges every reported input token
    # at Pro's miss rate. Keep it separate from the official per-model estimate.
    all_usage = [usage for _, usage in model_usage]
    known_input = sum(
        usage["input"] for usage in all_usage if usage["input"] is not None
    )
    known_output = sum(
        usage["output"] for usage in all_usage if usage["output"] is not None
    )
    guard_usage = {
        "input_tokens_all_at_peak_miss": known_input,
        "output_tokens_at_peak": known_output,
        "input_cost_cny": known_input * GUARD_INPUT_CNY_PER_MILLION / 1_000_000,
        "output_cost_cny": known_output * GUARD_OUTPUT_CNY_PER_MILLION / 1_000_000,
        "total_cost_cny": (
            known_input * GUARD_INPUT_CNY_PER_MILLION
            + known_output * GUARD_OUTPUT_CNY_PER_MILLION
        )
        / 1_000_000,
        "observed_wire_attempt_full_context_reservation_upper_bound_cny": len(wire)
        * (
            GUARD_CONTEXT_TOKENS * GUARD_INPUT_CNY_PER_MILLION
            + EVALUATOR_MAX_OUTPUT_TOKENS * GUARD_OUTPUT_CNY_PER_MILLION
        )
        / 1_000_000,
    }
    result_by_model = {}
    for model, values in sorted(by_model.items()):
        normalized = {key: value for key, value in values.items()}
        normalized["official_total_cny"] = sum(
            value
            for key, value in values.items()
            if key.startswith("official_") and key.endswith("_cost_cny")
        )
        result_by_model[model] = normalized
    return {
        "official_by_model_cny": result_by_model,
        "all_pro_comparison_upper_bound_cny": guard_usage,
        "rates_cny_per_million_tokens": OFFICIAL_RATES,
        "comparison_upper_bound_rates_cny_per_million_tokens": {
            "input_miss": GUARD_INPUT_CNY_PER_MILLION,
            "output": GUARD_OUTPUT_CNY_PER_MILLION,
        },
    }


def _theme(label):
    lowered = label.lower()
    matches = [
        theme
        for theme in THEMES
        if re.search(rf"(?:^|[_.-]){theme}(?:$|[_.-])", lowered)
    ]
    return matches[0] if len(matches) == 1 else "unknown"


def _safe_label(label, index):
    return label if LABEL_RE.fullmatch(label) else f"label_{index:03d}"


def _label_summary(folder: Path, index: int):
    name = folder.name
    routing = "unknown"
    routing_path = folder / "routing.txt"
    if routing_path.is_file() and not routing_path.is_symlink():
        try:
            candidate = routing_path.read_text(encoding="utf-8").strip()
            if candidate in ROUTINGS:
                routing = candidate
        except (OSError, UnicodeError):
            pass

    sources = {}
    parse_errors = Counter()
    for filename in FILES:
        path = folder / filename
        if filename.endswith(".jsonl"):
            rows, errors = _read_jsonl(path)
        elif path.is_file() and not path.is_symlink():
            value, errors = _read_json(path)
            rows = [value] if value is not None else []
        else:
            rows, errors = [], 0
        sources[filename.removesuffix(".jsonl").removesuffix(".json")] = rows
        if errors:
            parse_errors[filename] += errors

    calls = sources["calls"]
    wire = sources["wire"]
    probes = sources["probes"]
    decisions = sources["decisions"]
    event_rows = sources["events"]
    result_row = sources["result"][0] if sources["result"] else None
    info_path = folder / "scenario.json"
    theme = (
        json.loads(info_path.read_text(encoding="utf8")).get("theme")
        if info_path.is_file()
        else _theme(name)
    )
    counts = {
        key: len(sources[key])
        for key in ("calls", "wire", "probes", "decisions", "events")
    }
    counts["result"] = int(result_row is not None)
    calls_by_category = defaultdict(list)
    calls_by_role = defaultdict(list)
    for row in calls:
        category = _call_category(row)
        calls_by_category[category].append(row)
        calls_by_role[_safe_role(row.get("role"))].append(row)

    category_counts = defaultdict(Counter)
    for row in calls:
        category_counts[_call_category(row)]["calls"] += 1
    for row in probes:
        category_counts["player"]["probes"] += 1
    for row in decisions:
        category_counts[_decision_category(row)]["decisions"] += 1
    for event_row in event_rows:
        nested = event_row.get("events", [])
        if isinstance(nested, list):
            for event in nested:
                if isinstance(event, dict):
                    category_counts[_event_category(event)]["events"] += 1

    errors = Counter()
    for source in ("calls", "wire", "probes"):
        for row in sources[source]:
            if row.get("error"):
                errors[source] += 1
    for row in wire:
        status = _nonnegative_int(row.get("status"))
        if status is not None and status >= 400:
            errors["wire_http"] += 1
    errors["malformed_lines"] = sum(parse_errors.values())

    rule_rejections = Counter()
    rule_results = 0
    for row in probes:
        rule = row.get("rule")
        if isinstance(rule, dict) and isinstance(rule.get("status"), str):
            rule_results += 1
            if rule["status"] in {"rejected", "failed"}:
                rule_rejections["rejected_or_failed"] += 1
            code = rule.get("code")
            if isinstance(code, str) and ROLE_RE.fullmatch(code):
                rule_rejections[f"code:{code}"] += int(
                    rule["status"] in {"rejected", "failed"}
                )

    event_types = Counter()
    for event in _events_from_rows(event_rows):
        event_type = event.get("type")
        if isinstance(event_type, str) and ROLE_RE.fullmatch(event_type):
            event_types[event_type] += 1

    serialized_decisions_events = [*decisions, *event_rows]
    summary = {
        "label": _safe_label(name, index),
        "theme": theme,
        "theme_inferred_from_label": not info_path.is_file() and theme != "unknown",
        "routing": routing,
        "counts": counts,
        "groups": {
            category: {
                "counts": dict(sorted(values.items())),
                "model_calls": _metrics(calls_by_category[category]),
            }
            for category, values in sorted(category_counts.items())
        },
        "model_calls": _metrics(calls),
        "provider_wire": {
            "responses": len(wire),
            "models": dict(
                sorted(Counter(_model_name(row.get("model")) for row in wire).items())
            ),
            "usage": _metrics(wire),
        },
        "calls_by_role": {
            role: _metrics(rows) for role, rows in sorted(calls_by_role.items())
        },
        "quality": {
            "errors_by_source": dict(sorted(errors.items())),
            "uuid": _uuid_quality(calls, decisions, event_rows),
            "rule_results": rule_results,
            "rule_rejections": dict(sorted(rule_rejections.items())),
            "visibility_policies": _visibility_counts(decisions, event_rows),
            "event_types": dict(sorted(event_types.items())),
            "malformed_jsonl_or_result": dict(sorted(parse_errors.items())),
        },
        "travel": _travel_edges(event_rows),
        "pricing": _price(calls, wire),
        "result": (
            {"present": False}
            if result_row is None
            else {
                "present": True,
                "days": _nonnegative_int(result_row.get("days")),
                "head_sequence": _nonnegative_int(result_row.get("head")),
                "hash_present": isinstance(result_row.get("hash"), str),
                "job_uuid_valid": _is_uuid(result_row.get("job")),
            }
        ),
    }
    # Only in-memory aggregates survive this function. None of the source rows,
    # raw prompt text, provider replies, UUID values, or endpoint UUIDs are returned.
    synthetic = {
        "record_type": "synthetic_label_aggregate",
        "label": f"label_{index:03d}",
        "theme": theme,
        "routing": routing,
        "counts": counts,
        "groups": summary["groups"],
        "model_calls": summary["model_calls"],
        "provider_wire": summary["provider_wire"],
        "travel": summary["travel"],
        "quality_counts": {
            "errors": sum(errors.values()),
            "uuid": summary["quality"]["uuid"],
            "rule_rejections": sum(rule_rejections.values()),
            "visibility_policies": summary["quality"]["visibility_policies"],
        },
        "pricing": summary["pricing"],
        "result": summary["result"],
    }
    return summary, synthetic, calls, wire


def _is_uuid(value):
    try:
        UUID(value)
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _rollup(labels, dimension):
    buckets = defaultdict(lambda: {"counts": Counter(), "calls": []})
    for label in labels:
        key = label["summary"][dimension]
        bucket = buckets[key]
        for source, count in label["summary"]["counts"].items():
            bucket["counts"][source] += count
        bucket["calls"].extend(label["calls"])
    return {
        key: {
            "counts": dict(sorted(values["counts"].items())),
            "model_calls": _metrics(values["calls"]),
        }
        for key, values in sorted(buckets.items())
    }


def summarize(data_dir: Path):
    labels = []
    if not data_dir.is_dir():
        return {
            "schema": "v3.evaluation.summary.v1",
            "data_dir_exists": False,
            "labels": [],
            "rollups": {},
        }
    folders = sorted(
        (
            path
            for path in data_dir.iterdir()
            if path.is_dir() and not path.is_symlink()
        ),
        key=lambda path: path.name.lower(),
    )
    for index, folder in enumerate(folders, start=1):
        if not any(
            (folder / name).is_file() and not (folder / name).is_symlink()
            for name in FILES
        ):
            continue
        summary, synthetic, calls, wire = _label_summary(folder, index)
        labels.append(
            {"summary": summary, "synthetic": synthetic, "calls": calls, "wire": wire}
        )
    call_rows = [row for label in labels for row in label["calls"]]
    total_counts = Counter()
    for label in labels:
        total_counts.update(label["summary"]["counts"])
    return {
        "schema": "v3.evaluation.summary.v1",
        "data_dir_exists": True,
        "labels_count": len(labels),
        "counts": dict(sorted(total_counts.items())),
        "pricing_basis": {
            "source": "scripts/budgeted_cloud_retest.py guard rates and V3 official tariff supplied for this evaluation",
            "official_rates_cny_per_million_tokens": OFFICIAL_RATES,
            "comparison_upper_bound_rates_cny_per_million_tokens": {
                "input_miss": GUARD_INPUT_CNY_PER_MILLION,
                "output": GUARD_OUTPUT_CNY_PER_MILLION,
            },
            "comparison_reservation_assumption": {
                "context_tokens": GUARD_CONTEXT_TOKENS,
                "max_output_tokens": EVALUATOR_MAX_OUTPUT_TOKENS,
            },
            "cache_unknown_policy": "unknown cache split is priced at the model miss rate in official estimate; guard estimate prices all input at Pro miss rate",
        },
        "labels": [item["summary"] for item in labels],
        "rollups": {
            "by_theme": _rollup(labels, "theme"),
            "by_routing": _rollup(labels, "routing"),
            "by_category": {
                category: {
                    "counts": dict(
                        sorted(
                            Counter(
                                {
                                    source: sum(
                                        item["summary"]["groups"]
                                        .get(category, {})
                                        .get("counts", {})
                                        .get(source, 0)
                                        for item in labels
                                    )
                                    for source in (
                                        "calls",
                                        "probes",
                                        "decisions",
                                        "events",
                                    )
                                }
                            ).items()
                        )
                    ),
                    "model_calls": _metrics(
                        [row for row in call_rows if _call_category(row) == category]
                    ),
                }
                for category in (
                    "player",
                    "single_person",
                    "multi_person",
                    "macro",
                    "unknown",
                )
            },
        },
        "_synthetic_evidence": [item["synthetic"] for item in labels],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument(
        "--output", type=Path, help="Write the summary JSON here; defaults to stdout"
    )
    parser.add_argument(
        "--evidence-gzip",
        type=Path,
        help="Optionally write aggregate-only synthetic evidence as gzip JSONL",
    )
    args = parser.parse_args()
    summary = summarize(args.data_dir)
    synthetic_rows = summary.pop("_synthetic_evidence", [])
    output = (
        json.dumps(summary, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")
    if args.evidence_gzip is not None:
        args.evidence_gzip.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(
            args.evidence_gzip, "wt", encoding="utf-8", newline="\n"
        ) as stream:
            for row in synthetic_rows:
                stream.write(
                    json.dumps(
                        row, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                    )
                    + "\n"
                )


if __name__ == "__main__":
    main()
