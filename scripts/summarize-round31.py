"""Audit opt-in, synthetic round 31 trials. Never export free text or bank credentials.

Use --inspect for a read-only checkpoint without a replay claim. A normal run
validates both the pre-interview head and the latest state from genesis before
writing non-identifying evidence. Output is for the author, not a player view.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
from math import ceil
from pathlib import Path
import sqlite3
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".runtime/round31/cloud"
spec = importlib.util.spec_from_file_location("prior", ROOT / "scripts/summarize-five-stage.py")
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)


def tag(value):
    return sha256(str(value).encode()).hexdigest()[:24]


def digest(value):
    return tag(json.dumps(value, sort_keys=True, ensure_ascii=False))


def distributions(values):
    ordered = sorted(x for x in values if x is not None)
    if not ordered:
        return {}
    return {f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1], 4) for p in (50, 95, 100)}


def lines(path):
    if path.is_file():
        with path.open(encoding="utf8") as f:
            for row in f:
                if row.endswith("\n"):
                    yield json.loads(row)


def path_read(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def write(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n")


def timings(folder):
    with path_read(folder / "world.db") as db:
        stages = Counter()
        for (row,) in db.execute("select payload_json from world_jobs"):
            stages.update(json.loads(row).get("window_timings", {}))
    return dict(stages)


def spend(folder, label):
    from round31_spend import EFFECTIVE_HOLD

    with path_read(HOME / "ceiling.sqlite3") as db:
        db.row_factory = sqlite3.Row
        sends = {
            x["attempt"]: dict(x)
            for x in db.execute(
                f"select *,{EFFECTIVE_HOLD} as adjusted from sends where line=? order by stamp", (label,)
            )
        }
    for row in sends.values():
        row["original_held"] = row["held"]
        row["held"] = row.pop("adjusted")
        if row["state"] == "received":
            row["billed_upper"] = row["held"]
    groups = defaultdict(list)
    requests = {x["request"] for x in lines(folder / "review-local.jsonl")}
    samples = list(lines(folder / "store-reserve.jsonl"))
    reserve = {x["attempt"]: x["reserve_ms"] for x in samples}
    locks = {x["attempt"]: x["begin_immediate_ns"] for x in samples if "begin_immediate_ns" in x}
    with path_read(folder / "ops.db") as db:
        for (data,) in db.execute("select document from model_attempts"):
            row = json.loads(data)
            key = tag(row["attempt_id"])
            if key not in sends:
                # Forks inherit old operations. Join the new logical requests and
                # reservations, never wall-clock proximity. A stopped transport
                # can reject before a physical send even if the gateway sees an error.
                if key not in reserve and tag(row["request_id"]) not in requests:
                    continue
                sends[key] = dict(
                    attempt=key,
                    logical=tag(row["request_id"]),
                    retry=row["attempt_number"],
                    line=label,
                    role=row["role_task"],
                    model=row["requested_model"],
                    state="no_wire",
                    stamp=row["started_at"],
                    held=0,
                )
            wire = sends[key]
            assert wire["logical"] == tag(row["request_id"])
            wire.update(
                gateway=row["status"],
                failure=row.get("transport_failure_kind") or row.get("error_code"),
                parent=tag(row["parent_trace"]) if row["parent_trace"] else None,
                accounting=row.get("reservation_state"),
                possibly_billed=row.get("possibly_billed"),
                gateway_ms=round(float(row.get("elapsed_seconds") or 0) * 1000, 2),
            )
            groups[wire["logical"]].append(wire)
    by_currency = {}
    for ccy in ("CNY", "USD"):
        rows = [v for v in sends.values() if v.get("currency") == ccy]
        if not rows:
            continue
        by_currency[ccy] = dict(
            calls=len(rows),
            states=Counter(v["state"] for v in rows),
            provider_times_ms=distributions(v["elapsed_ms"] for v in rows if v["elapsed_ms"] is not None),
            known_upper=sum(v["billed_upper"] or 0 for v in rows) / 1e9,
            with_holds=sum(v["held"] for v in rows) / 1e9,
            pending_or_unknown=sum(v["held"] for v in rows if v["state"] in ("pending", "unknown")) / 1e9,
            prompt=sum(v["prompt"] or 0 for v in rows),
            cached=sum(v["cached"] or 0 for v in rows),
            output=sum(v["output"] or 0 for v in rows),
        )
    for key, v in sends.items():
        v["store_reserve_ms"] = reserve.get(key)
        v["begin_immediate_ns"] = locks.get(key)
    return dict(
        by_currency=by_currency,
        store_reserve_ms=distributions(reserve.values()),
        writer_samples=len(locks),
        begin_immediate_ns=distributions(locks.values()),
        gateway_states=Counter(v.get("gateway", "unmatched") for v in sends.values()),
        physical_attempts=sum(row["state"] != "no_wire" for row in sends.values()),
        blocked_before_transport=sum(row["state"] == "no_wire" for row in sends.values()),
        logical_count=len(groups),
    ), list(sends.values())


def outcome(b):
    if b["source"] == "model" and b.get("plan_id"):
        return "planned"
    reason = b.get("reason") or ""
    if reason in {"npc_plan_semantic_rejected", "npc_plan_first_step_unavailable"}:
        return "rejected_by_rules"
    if b["outcome"] == "invalid":
        return "technical"
    if any(
        word in reason
        for word in (
            "invalid",
            "unavailable",
            "exhausted",
            "unsupported",
            "malformed",
            "timeout",
            "inconsistent",
            "unparseable",
            "schema",
            "error",
        )
    ):
        return "technical"
    if any(word in reason for word in ("active_plan", "in_progress", "already_running")):
        return "in_flight"
    if "no_actionable" in reason or "no_pursuable" in reason:
        return "no_candidate"
    if b["outcome"] in ("blocked", "failed") or any(x in reason for x in ("preflight", "failed", "blocked")):
        return "blocked"
    if "declin" in reason or "declin" in b["outcome"]:
        return "declined"
    if b["source"] == "model" and b["outcome"] in ("deferred", "defer"):
        return "model_wait"
    return b["source"] + "_" + b["outcome"]


def accounts(world):
    return {(v["owner_id"], v["resource_id"], k): v["balance"] for k, v in world["resources"].items()}


def changed(start, end):
    entities = end["entities"]
    delta = defaultdict(dict)
    all_accounts = accounts(start), accounts(end)
    for owner, resource, account in sorted(all_accounts[0].keys() | all_accounts[1].keys(), key=str):
        balances = [x.get((owner, resource, account)) for x in all_accounts]
        if balances[0] != balances[1]:
            delta[owner].setdefault("balances", []).append([resource, *balances])
    before = {x["id"]: x for x in start["relations"]}
    for rel in end["relations"]:
        old = before.get(rel["id"], {})
        public = rel.get("visibility", {}).get("policy") == "public"
        for field in ("dimensions", "private_dimensions"):
            if rel.get(field, {}) != old.get(field, {}):
                k = "public" if public and field == "dimensions" else "restricted"
                delta[rel["from_id"]].setdefault(k, []).append(tag(rel["to_id"]))
    for actor, entity in entities.items():
        old = start["entities"].get(actor, {})
        for field in ("status", "location_id"):
            if old.get(field) != entity.get(field):
                delta[actor][field] = [
                    entities.get(v.get(field), {}).get("name") if field == "location_id" else v.get(field)
                    for v in (old, entity)
                ]
        a, b = old.get("components", {}), entity["components"]
        for field in (
            "public_role",
            "governance",
            "public_services",
            "local_services",
            "service",
            "work",
            "employment",
            "work_assignment",
            "active_job",
            "training",
            "treasury",
            "inventory",
            "open_state_tags",
            "health",
        ):

            def normalized(v):
                x = v.get(field)
                return {k: y for k, y in x.items() if k != "revision"} if isinstance(x, dict) else x

            if normalized(a) != normalized(b):
                delta[actor].setdefault("fields", []).append(field)
        skills = [x.get("skills", {}).get("skills", {}) for x in (a, b)]
        for k in sorted(skills[0].keys() | skills[1].keys()):
            values = [
                [v.get(k, {}).get(key) for key in ("level", "experience", "trained_ticks")] for v in skills
            ]
            if values[0] != values[1]:
                delta[actor].setdefault("skills", []).append([k, *values])
    for row in end.get("work_assignments", ()):
        old = next((x for x in start.get("work_assignments", ())
                    if x["assignment_id"] == row["assignment_id"]), None)
        if old is None or old.get("ended_tick") != row.get("ended_tick"):
            status = "ended" if row.get("ended_tick") is not None else "appointed"
            for owner in (row["actor_id"], row["employer_id"]):
                delta[owner].setdefault("appointments", []).append([tag(row["posting_id"]), status])
    return delta


def inspect_reviews(folder, start, end, records, report):
    cast = {
        i: v
        for i, v in end["entities"].items()
        if v["status"] == "active" and i != end["player_id"] and v["kind"] in ("person", "character")
    }
    groups = {
        i: v
        for i, v in end["entities"].items()
        if v["status"] == "active"
        and v["kind"] in ("organization", "company", "polity", "government", "faction")
    }
    assert len(cast) == len(report["residents"]) and len(groups) == len(report["organizations"])
    residents = dict(zip(cast, report["residents"]))
    orgs = dict(zip(groups, report["organizations"]))
    delta = changed(start, end)
    observed = {x["request"]: x for x in lines(folder / "review-local.jsonl") if x.get("mode") == "planning"}
    by_parent = defaultdict(list)
    for v in observed.values():
        by_parent[v.get("parent")].append(v)
    windows = defaultdict(list)
    classification = Counter()
    plan_signatures = defaultdict(list)
    actions = defaultdict(list)
    institutions = {}
    for actor, r in list(residents.items()) + list(orgs.items()):
        assert r["name"] == end["entities"][actor]["name"]
        r["key"] = tag(actor)
        r["differences"] = delta[actor]
        if "latest_revision" in r and r["latest_revision"][-1]:
            r["latest_revision"][-1] = r["latest_revision"][-1].partition(":")[0][:48]
        if actor in orgs:
            institutions.update((v["event"], v) for v in r["reviews"])
    for seq, tick, kind, _, b in records:
        actor = b.get("actor_id")
        if kind == "npc_plan_review_resolved" and actor in residents:
            proposal = observed.get(tag(b.get("model_call_id")))
            siblings = by_parent.get(tag(b.get("decision_request_id")), [])
            if not proposal and len(siblings) == 1:
                proposal = siblings[0]
            if proposal:
                assert proposal["actor"] == actor
            candidate_count = len(proposal["offered"]) if proposal else b.get("opportunity_candidate_count")
            reason = outcome(b)
            selected = (proposal or {}).get("decision", {}).get("goal_ids") or []
            classification[reason] += 1
            opportunity = dict(
                seq=seq,
                tick=tick,
                resolution=reason,
                reason=b.get("reason"),
                candidates=candidate_count,
                source=b["source"],
                related_calls=len(siblings),
            )
            if proposal:
                decision = proposal.get("decision", {})
                opportunity.update(
                    request=proposal["request"],
                    choice=decision.get("kind"),
                    selected=[item["kinds"] for item in proposal["offered"] if item["goal"] in selected],
                    alternatives=sorted({x for goal in proposal["offered"] for x in goal["kinds"] if x}),
                    blockers=proposal.get("has_blocker"),
                    method_history=proposal.get("prior_methods"),
                )
            residents[actor].setdefault("opportunities", []).append(opportunity)
            if b["source"] == "model" and reason in ("model_wait", "declined", "planned"):
                windows[actor].append(tick)
        if kind == "open_action_resolved" and actor in residents:
            windows[actor].append(tick)
            actions[actor].append(
                [
                    seq,
                    tick,
                    b["category"],
                    b["outcome"],
                    [tag(v) for v in b.get("participant_ids", ()) if v != actor],
                ]
            )
        if kind == "npc_plan_created" and actor in residents:
            plan = b["plan"]
            for step in plan["steps"]:
                # Free text is not exported. Actor, purpose, method and intended target stay separable.
                arguments = step.get("arguments", {})
                targets = {k: v for k, v in arguments.items() if k.endswith(("_id", "_ids"))}
                plan_signatures[actor].append(
                    [
                        seq,
                        tick,
                        step["capability_id"],
                        digest(sorted(plan["goal_ids"])),
                        digest(targets),
                        digest(arguments),
                    ]
                )
        if kind == "organization_strategy_review_resolved" and seq in institutions:
            review = b["review"]
            evaluations = review["goal_evaluations"]
            item = institutions[seq]
            item["feasible"] = [
                g["goal_id"] for g in evaluations if g["conditions_satisfied"] and g["action_fundable"]
            ]
            item["prior_feedback"] = sorted(
                {
                    c["observed_previous_review_feedback"]
                    for g in evaluations
                    for c in g["conditions"]
                    if c.get("observed_previous_review_feedback")
                }
            )
            for field, value in review.items():
                if not field.endswith("_offer") or not isinstance(value, dict):
                    continue
                if value.get("recipient_id"):
                    item["recipient_key"] = tag(value["recipient_id"])
            item["index"] = review["review_index"]
    roles = Counter()
    for actor, r in residents.items():
        ticks = sorted(set(windows[actor]))
        marks = [start["current_tick"], *ticks, end["current_tick"]]
        r["longest_gap_including_edges"] = max(b - a for a, b in zip(marks, marks[1:]))
        r["first_effective_opportunity"] = ticks[0] if ticks else None
        r["last_effective_opportunity"] = ticks[-1] if ticks else None
        r["methods"] = plan_signatures[actor]
        r["open_action_targets"] = actions[actor]
        role = cast[actor]["components"].get("public_role")
        r["role_group"] = digest(role)
        roles[r["role_group"]] += 1
        reviews = r.get("opportunities", [])
        if not ticks:
            r["opportunity_gap_reason"] = (
                reviews[-1]["resolution"] if reviews else r.get("no_observed_review_or_action", "inspect")
            )
        r["next_trigger"] = sorted(
            set(
                [
                    x["due_tick"]
                    for x in end["scheduled_events"]
                    if x["status"] == "queued"
                    and x["payload"].get("actor_id") == actor
                    and x["handler_id"] in {"world.living_npc_beat", "npc.goal_review"}
                ]
                + [
                    x["next_review_tick"]
                    for x in end["npc_plans"]
                    if x["actor_id"] == actor
                    and x["status"] in {"ready", "running", "blocked"}
                    and x.get("next_review_tick") is not None
                ]
            )
        )
    report.update(
        effective_people=sum(bool(windows[k]) for k in residents),
        effective_gap_seconds=distributions(x["longest_gap_including_edges"] for x in residents.values()),
        first_opportunity_tick=distributions(x["first_effective_opportunity"] for x in residents.values()),
        no_effective=Counter(
            x["opportunity_gap_reason"] for x in residents.values() if "opportunity_gap_reason" in x
        ),
        review_types=classification,
        reviewed_organizations_twice=sum(len(r["reviews"]) >= 2 for r in orgs.values()),
        role_groups=len(roles),
        omitted_from_activity=Counter(
            x["status"]
            for x in end["entities"].values()
            if x["kind"] in ("character", "person") and x["status"] != "active"
        ),
    )


def lifecycle(start, end, records, report):
    """Correlate plan references with settlements, not just neighbouring events."""
    from decimal import Decimal

    people = {x["key"]: x for x in report["residents"]}
    goals = {x["id"]: x for x in end["goals"]}
    reviews = {r["event"]: r for org in report["organizations"] for r in org["reviews"]}
    paths = {}
    shifts = defaultdict(list)
    requests = defaultdict(list)
    known_completions = defaultdict(list)
    arrivals = {}
    hires = {}
    for seq, tick, kind, _, b in records:
        if kind == "occupation_appointed":
            hires[b["resulting_assignment"]["assignment_id"]] = seq
        if kind == "npc_attendance_started":
            visit = b["attendance"]
            arrivals[visit["assignment_id"], visit["starts_at_tick"]] = seq
        if kind == "work_shift_paid" or kind == "npc_attendance_settled" and b.get("payment"):
            plan = b["plan"] if kind == "work_shift_paid" else b["payment"]
            lines = plan["ledger_entries"]
            amounts = [Decimal(x["amount"]) for x in lines]
            assert len(amounts) == 2 and sum(amounts) == 0 and amounts[0] > 0
            assert [x["owner_id"] for x in lines] == [plan["actor_id"], plan["employer_id"]]
            assert all(Decimal(x["balance_after"]) - Decimal(x["balance_before"]) == Decimal(x["amount"])
                       for x in lines)
            start_event = arrivals.get((plan["assignment_id"], plan["shift_started_tick"]))
            if kind == "npc_attendance_settled":
                assert start_event is not None and start_event < seq and plan["completed_tick"] == tick
            shifts[plan["assignment_id"]].append({
                "arrival": start_event, "paid": seq, "tick": tick, "deltas": list(map(str, amounts)),
                "balances": [[x["balance_before"], x["balance_after"]] for x in lines],
            })
        if kind == "social_request_changed":
            row = b["resulting_request"]
            requests[row["request_id"]].append([seq, tick, b["operation"]])
        if kind not in {"npc_plan_created", "npc_plan_revised"}:
            continue
        plan = b["plan"]
        if kind == "npc_plan_created":
            paths[plan["plan_id"]] = dict(created=seq, key=tag(b["actor_id"]), last=seq)
        entry = paths.get(plan["plan_id"])
        if not entry:
            continue
        entry.update(
            last=seq,
            tick=tick,
            status=plan["status"],
            completed_steps=plan["current_step"],
            blocked=(plan.get("last_failure") or "").partition(":")[0][:60] or None,
        )
        if plan.get("last_failure"):
            entry.setdefault("failures", []).append(
                [seq, tick, entry["blocked"], plan.get("next_review_tick")]
            )
        if b.get("fulfilled_goal_ids"):
            for g in b["fulfilled_goal_ids"]:
                known_completions[g].append(seq)
    for row in paths.values():
        if row["key"] in people:
            people[row.pop("key")].setdefault("plan_results", []).append(row)
    assignments = []
    for x in end.get("work_assignments", []):
        assignments.append(
            dict(
                actor=tag(x["actor_id"]),
                employer=tag(x["employer_id"]),
                posting=tag(x["posting_id"]),
                hired_at=hires.get(x["assignment_id"]),
                started=x["started_tick"],
                ended=x.get("ended_tick"),
                wages=shifts[x["assignment_id"]],
            )
        )
    report["assignments"] = assignments
    report["questions"] = []
    for r in end.get("social_requests", []):
        responder = tag(r["recipient_id"])
        evidence = [
            [seq, b.get("reason")]
            for seq, t, k, i, b in records
            if k == "npc_plan_review_resolved"
            and b.get("actor_id") == r["recipient_id"]
            and t == r["updated_tick"]
        ]
        report["questions"].append(
            dict(
                sender=tag(r["requester_id"]),
                recipient=responder,
                status=r["status"],
                reason=r.get("unavailable_reason"),
                issued=r["proposed_tick"],
                last=r["updated_tick"],
                deadline=r["due_tick"],
                events=requests[r["request_id"]],
                recipient_reviews_at_last_tick=evidence,
                technical_failures=r.get("technical_retry_count", 0),
                next_scheduled=[
                    v["due_tick"]
                    for v in end["scheduled_events"]
                    if v["status"] == "queued" and v["payload"].get("social_request_id") == r["request_id"]
                ],
            )
        )
    for seq, tick, k, i, b in records:
        if k != "organization_strategy_review_resolved" or seq not in reviews:
            continue
        receipt = reviews[seq]
        for key, offer in b["review"].items():
            if not key.endswith("_offer") or not isinstance(offer, dict) or "offered_goal" not in offer:
                continue
            ref = offer["offered_goal"]["id"]
            goal = goals.get(ref, {})
            target = tag(offer["recipient_id"])
            assert goal.get("owner_id", offer["recipient_id"]) == offer["recipient_id"]
            recipient = people.get(target, {})
            choices = [x for x in recipient.get("opportunities", []) if x["seq"] > seq]
            chosen = [x["seq"] for x in choices if x["resolution"] == "planned"]
            effects = [
                x
                for x in recipient.get("plan_results", [])
                if x["created"] in receipt["offer"]["related_plans"]
            ]
            details = dict(
                deadline=goal.get("deadline"),
                reviews_after_offer=[x["seq"] for x in choices],
                chosen_any=chosen,
                matched=effects,
                proof_of_goal=known_completions[ref],
                next_due=recipient.get("next_trigger", [])[:1],
            )
            if "posting_id" in offer:
                post = tag(offer["posting_id"])
                details.update(
                    posting=post,
                    hires=[
                        x
                        for x in assignments
                        if x["actor"] == target and x["posting"] == post and x["started"] >= tick
                    ],
                )
            if "skill_id" in offer:
                skill = offer["skill_id"]
                learned = (
                    end["entities"][offer["recipient_id"]]["components"]
                    .get("skills", {})
                    .get("skills", {})
                    .get(skill, {})
                )
                details.update(
                    skill=skill,
                    level_at_offer=offer.get("skill_level_before"),
                    level_at_stop=learned.get("level"),
                    trained_at_offer=offer.get("trained_ticks_before"),
                    trained_at_stop=learned.get("trained_ticks"),
                )
            receipt["path"] = details
    report["net_changed_people"] = sum(bool(x["differences"]) for x in people.values())
    report["net_changed_institutions"] = sum(bool(x["differences"]) for x in report["organizations"])
    report["changes_beyond_restricted_relations"] = sum(
        bool(set(x["differences"]) - {"restricted"}) for x in people.values()
    )
    report["completed_plan_people"] = sum(
        any(r["completed_steps"] > 0 for r in x.get("plan_results", [])) for x in people.values()
    )
    report["first_review_including_rejections"] = distributions(
        x["opportunities"][0]["tick"] for x in people.values() if x.get("opportunities")
    )


def analyze(folder, label, *, inspect=False):
    data = json.loads((folder / "report.json").read_bytes())
    meta = data["source"]
    world, branch = UUID(meta["world"]), UUID(meta["branch"])
    with path_read(folder / "world.db") as db:
        db.execute("BEGIN")
        first, head, state = db.execute(
            "select initial_state_json, head_seq, state_json from world_branches where branch_id=?",
            (branch.hex,),
        ).fetchone()
        stop = head if inspect else data["finish_head"]
        records = list(prior.events(db, branch.hex, stop))
    start = json.loads(first)
    end = json.loads(state)
    verified = {}
    segments = []
    if not inspect:
        from check_round31_replay import prove

        view, segments, verified = prove(folder, complete=True)
        assert head in verified and stop in verified
        # Compare the same persistence format at both ends. In particular,
        # optional empty governance fields must not count as policy changes.
        from world_engine.domain.reducers import canonical_state_payload

        end = canonical_state_payload(view.state)
    report = prior.describe(start, end, records, meta["day"])
    inspect_reviews(folder, start, end, records, report)
    lifecycle(start, end, records, report)
    report["timings"] = timings(folder)
    report["economics"], sends = spend(folder, label)
    report["label"] = label
    report["pre_interview"] = stop
    report["genesis_verified"] = verified
    report["segments"] = segments
    report["starting_hash"] = meta["state_hash"]
    report["version"] = meta["version"]
    report["windows"] = data.get("windows", [])
    report["interviews"] = [
        dict(seq=[a["before"], a["after"]], person=tag(a.get("person")), status=a["kind"])
        for a in data.get("answers", ())
    ]
    keys = ("people", "routes", "market_offers", "local_work_postings", "scene_followups")
    for key in ("start", "finish"):
        if key not in data:
            continue
        image = data[key]
        revisit = image.get("scene_revisit") or {}
        continuity = image.get("scene_continuity") or {}
        report[key] = dict(
            place=image["place"],
            visible={k: len(image.get(k) or ()) for k in keys},
            observations=len(revisit.get("observations", ())),
            matters=len(continuity.get("continuing_matters", ())),
            departure=revisit.get("departure_sequence"),
            arrival=revisit.get("arrival_sequence"),
        )
    return report, sends


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--path", required=True, type=Path, help="Relative to the private synthetic cloud directory"
    )
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    folder = (HOME / args.path).resolve()
    if (
        not folder.is_relative_to(HOME.resolve())
        or folder.parent.name != "runs"
        or not args.label.replace("-", "").isalnum()
    ):
        parser.error("Only generated trial directories are accepted")
    report, sends = analyze(folder, args.label, inspect=args.inspect)
    if args.inspect:
        if not args.out.resolve().is_relative_to((ROOT / ".runtime").resolve()):
            parser.error("Unverified checkpoints stay private")
    write(args.out / (args.label + ".json"), report)
    write(args.out / (args.label + "-cost.json"), sends)
    print(
        args.label,
        {
            k: report[k]
            for k in ("ticks", "people", "effective_people", "review_types", "reviewed_organizations_twice")
        },
    )


if __name__ == "__main__":
    main()
