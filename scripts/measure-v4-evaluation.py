"""Summarize labeled V4 live receipts without making any model requests."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import mean, median
from uuid import UUID, uuid5

from world_engine.application.living_world_host import _MacroProposalEnvelope
from world_engine.application.open_action_adjudicator import OpenActionAdjudicationEnvelope

DAY = 86_400
RARE_FIELDS = ("inscribe_core_memory", "evolved_life_pursuit", "reputation_tag", "inscribe_chapter_memory")


def rows(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines() if line.strip()] if path.exists() else []


def category(row):
    context = row.get("context") or {}
    case = row["case"].removeprefix("letter-followup-intervening-")
    if case == "world.macro_evolution_beat":
        return "macro"
    if case in {"world.living_npc_beat", "letter-followup-target"}:
        return "ensemble" if row["role"] == "social_adjudication" else "solo"
    options = context.get("options") if isinstance(context, dict) else None
    if isinstance(context, dict) and "authorization" in context and "commitments" in context and "boundary_tick" in context:
        return "commitment"
    if isinstance(options, list) and any(str(o.get("option_id","")).startswith("settle_commitment_") for o in options if isinstance(o,dict)):
        return "commitment"
    return row["role"]


def action_metrics(folder):
    """Measure the selected outcomes that actually settled in the synthetic save."""
    events = [event for step in rows(folder / "events.jsonl") for event in step["events"]]
    actions = [event for event in events if event["type"] == "core.open_action_resolved.v1"]
    if not actions:
        return {}
    seeds = {}
    settlements = []
    for action in actions:
        if action.get("echo_seed"):
            key = str(uuid5(UUID(action["event_id"]), "open_action.echo"))
            seeds[key] = action
        key = action.get("settled_echo_id")
        if key in seeds:
            seed = seeds[key]
            settlements.append({
                "seed_event": seed["event_id"], "settlement_event": action["event_id"],
                "seed_day": seed["resolved_tick"] / DAY, "settlement_day": action["resolved_tick"] / DAY,
                "seed": seed["echo_seed"]["seed_note"], "settlement": action["echo_settlement"],
            })
    periods = {}
    for name, chosen in (("first_30_days", [a for a in actions if a["resolved_tick"] <= 30 * DAY]), ("entire_save", actions)):
        count = sum(any(a.get(field) for field in RARE_FIELDS) for a in chosen)
        periods[name] = {
            "resolved_actions": len(chosen), "new_echoes": sum(bool(a.get("echo_seed")) for a in chosen),
            "rare_actions": count, "rare_percent": round(100 * count / len(chosen), 2) if chosen else None,
            "rare_field_counts": {field: sum(bool(a.get(field)) for a in chosen) for field in RARE_FIELDS},
        }
    return {"periods": periods, "new_echo_settlements": settlements}


def compute(labels):
    groups = defaultdict(list)
    errors = []
    unknown = []
    cost = 0
    structured_calls = 0
    structured_failures = 0
    for label in labels:
        calls = rows(label/"calls.jsonl")
        wire = rows(label/"wire.jsonl")
        # A pre-transmission rejection or a transport timeout has no upstream JSON receipt.
        index = 0
        for ordinal, row in enumerate(calls,1):
            role = category(row)
            if row.get("error") in {"timeout","client","network"} and len(calls) > len(wire):
                unknown.append({"run":label.name,"call":ordinal,"error":row["error"],"seconds":row["seconds"]})
                continue
            if index >= len(wire):
                raise ValueError(f"Missing provider receipt in {label.name}, call {ordinal}")
            receipt = wire[index]
            index += 1
            usage = receipt.get("usage")
            if not usage:
                unknown.append({"run":label.name,"call":ordinal,"status":receipt["status"]})
                continue
            if receipt.get("model") != "deepseek-flash":
                raise ValueError("Review the peak tariff before measuring another model.")
            valid = not row.get("error")
            diagnostic = row.get("error")
            candidate = row.get("output")
            if valid and isinstance(candidate,dict) and "decision" in candidate:
                try:
                    if role == "macro":
                        _MacroProposalEnvelope.model_validate(candidate)
                    elif role in {"ensemble", "solo"}:
                        OpenActionAdjudicationEnvelope.model_validate(candidate)
                except ValueError as exc:
                    valid = False
                    diagnostic = str(exc).splitlines()[0]
            if not valid:
                errors.append({"run":label.name,"call":ordinal,"role":role,"error":diagnostic})
            if row.get("schema_ref") or role in {"macro", "ensemble", "solo", "commitment"}:
                structured_calls += 1
                structured_failures += int(not valid)
            hit = usage.get("prompt_cache_hit_tokens",0)
            inp = usage["prompt_tokens"]
            out = usage["completion_tokens"]
            charge = (hit*.04 + (inp-hit)*2 + out*8)/1_000_000
            groups[role].append((row["seconds"],inp,out,hit,charge))
            cost += charge
        if index != len(wire):
            raise ValueError(f"Unmatched provider receipts in {label.name}")
    summary = {}
    for role, group in groups.items():
        latency = sorted(r[0] for r in group)
        summary[role] = dict(calls=len(group),mean_input=round(mean(r[1] for r in group)),mean_output=round(mean(r[2] for r in group)),
                             p50=round(median(latency),3),p95=latency[math.ceil(.95*len(latency))-1],max_seconds=latency[-1],
                             cache_percent=round(100*sum(r[3] for r in group)/sum(r[1] for r in group),2),
                             peak_yuan=round(sum(r[4] for r in group),6))
    return dict(roles=summary,providers_with_usage=sum(len(g) for g in groups.values()),peak_yuan=round(cost,6),validation_errors=errors,
                missing_usage=unknown,labels=[label.name for label in labels],
                structured_calls=structured_calls, structured_failures=structured_failures,
                first_pass_schema_percent=round(100 * (1 - structured_failures / structured_calls), 2) if structured_calls else None,
                world_actions={label.name: action_metrics(label) for label in labels if (label / "events.jsonl").exists()})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels",type=Path,nargs="+")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    args.output.write_text(json.dumps(compute(args.labels),ensure_ascii=False,indent=2)+"\n","utf8")
