"""Read-only comparison of the material and social changes in a captured world."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
from math import log2
from pathlib import Path
import sqlite3


def graph_summary(actors, pairs):
    edges = {actor: set() for actor in actors}
    for first, second in pairs:
        if first in actors and second in actors:
            edges[first].add(second)
            edges[second].add(first)
    unvisited = set(actors)
    sizes = []
    while unvisited:
        frontier = [unvisited.pop()]
        size = 0
        while frontier:
            actor = frontier.pop()
            size += 1
            unseen = unvisited.intersection(edges[actor])
            unvisited.difference_update(unseen)
            frontier.extend(unseen)
        sizes.append(size)
    return {
        "distinct_npc_pairs": sum(map(len, edges.values())) // 2,
        "components": len(sizes), "largest": max(sizes, default=0),
        "actors_by_partner_count": dict(sorted(Counter(map(len, edges.values())).items())),
    }


def stable_first_step(step):
    """Compare repeat encounters without turning new messages, clocks or receipts into new activities."""
    capability = step['capability_id']
    action = capability.split('.')[2]
    args = step['arguments']
    fields = {
        'move': ('destination_id',), 'explore': ('place_id', 'focus'), 'train': ('skill_id',),
        'trade': ('listing_id', 'side'), 'produce': ('recipe_id', 'place_id'), 'take_job': ('posting_id',),
    }
    if action == 'speak':
        return (capability, tuple(sorted(args.get('target_ids', []))), args.get('channel'),
                args.get('dialogue_action'), (args.get('dialogue_task') or {}).get('kind'))
    return (capability, *(args.get(f) for f in fields.get(action, ())))


def state_summary(state):
    actors = [e for e in state["entities"].values() if e["kind"] in ("character", "person") and e["id"] != state["player_id"]]
    needs = {}
    for need in ("food", "water", "rest"):
        values = [v["value"] for actor in actors if (v := actor["components"].get("needs", {}).get(need))]
        if values:
            needs[need] = {"distinct": len(set(values)), "range": [min(values, key=Decimal), max(values, key=Decimal)],
                           "most_common": Counter(values).most_common(3)}
    return {
        "npc_count": len(actors), "needs": needs, "relations": len(state.get("relations", [])),
        "knowledge": len(state.get("knowledge", [])),
        "active_places": sum(e["kind"] in ("place", "location") and e["status"] == "active" for e in state["entities"].values()),
        "goals_by_status_and_condition": dict(Counter(
            g["status"] + "/" + "+".join(x["kind"] for x in g.get("conditions", [])) for g in state.get("goals", [])
        )),
    }


def material_changes(before, after):
    """Compare playable fields, ignoring revision and timestamp-only writes."""
    def skill_levels(components):
        return {key: Decimal(v['level']) for key, v in components.get('skills', {}).get('skills', {}).items()}

    def inventory_by_resource(components):
        amounts = Counter()
        for lot in components.get('inventory', {}).get('lots', []):
            amounts[lot['resource_id']] += Decimal(lot['quantity'])
        return amounts

    counts = Counter()
    for actor_id, actor in after["entities"].items():
        old = before["entities"].get(actor_id)
        if old is None:
            counts["new_entities"] += 1
            continue
        for field in ("location_id", "status"):
            if old.get(field) != actor.get(field):
                counts[f"{actor['kind']}.{field}"] += 1
        old_health = old["components"].get("health", {})
        new_health = actor["components"].get("health", {})
        for field in ("current", "injuries", "conditions"):
            if old_health.get(field) != new_health.get(field):
                counts[f"{actor['kind']}.health.{field}"] += 1
        previous, current = old['components'], actor['components']
        if skill_levels(previous) != skill_levels(current):
            counts[f"{actor['kind']}.skill_levels"] += 1
        for field in ('members', 'leader_id'):
            if previous.get('governance', {}).get(field) != current.get('governance', {}).get(field):
                counts[f"{actor['kind']}.governance.{field}"] += 1
        old_prices = {v['listing_id']: v['unit_price_minor'] for v in previous.get('market', {}).get('offers', [])}
        for offer in current.get('market', {}).get('offers', []):
            if offer['listing_id'] in old_prices and offer['unit_price_minor'] != old_prices[offer['listing_id']]:
                counts['existing_market_offers_with_price_change'] += 1
        if inventory_by_resource(previous) != inventory_by_resource(current):
            counts[f"{actor['kind']}.inventory_quantities"] += 1
    for account_id, account in after["resources"].items():
        old = before["resources"].get(account_id)
        if old and Decimal(old["balance"]) != Decimal(account["balance"]):
            counts[f"changed_balances.{account['resource_id']}"] += 1
    old_postings = {p["posting_id"]: p for p in before.get("work_postings", [])}
    for posting in after.get("work_postings", []):
        old = old_postings.get(posting["posting_id"])
        if old is None:
            counts["job_postings.created"] += 1
        elif old["status"] != posting["status"]:
            counts["job_postings.status_changed"] += 1
    old_goals = {goal["id"]: goal for goal in before.get("goals", [])}
    for goal in after.get("goals", []):
        old = old_goals.get(goal["id"])
        if old is None:
            counts[f"new_goals.{goal['status']}"] += 1
        elif old["status"] != goal["status"]:
            counts[f"opening_goals.{old['status']}_to_{goal['status']}"] += 1
    return dict(sorted(counts.items()))


def inspect_report_failures(state, goals):
    """Distinguish a missing topic from using the observation instead of its inspection receipt."""
    inspections = defaultdict(list)
    for record in state["knowledge"]:
        if record.get("topic_inspection") and len(record.get("source_refs", [])) == 1:
            inspections[(record["owner_id"], record["source_refs"][0])].append(record)
    counts = Counter()
    for plan in state["npc_plans"]:
        if not (plan.get("last_failure") or "").startswith("speech_topic_unavailable:"):
            continue
        index = plan["current_step"]
        if index >= len(plan["steps"]):
            continue
        step = plan["steps"][index]
        if step["capability_id"] != "world.action.speak.v1":
            continue
        arguments = step["arguments"]
        reports = [
            condition for gid in plan["goal_ids"] for goal in (goals.get(gid, {}),)
            if goal.get("title") == "Report a completed inspection"
            for condition in goal.get("conditions", []) if condition["kind"] == "report_topic_inspection"
        ]
        if not reports:
            continue
        counts["blocked_report_plans"] += 1
        matched = [
            c for c in reports if c["evidence_id"] == arguments.get("topic_record_id")
            and c["target_id"] in arguments.get("target_ids", [])
        ]
        if matched:
            counts["step_targets_recipient_with_original_observation"] += 1
            if any(r["received_tick"] <= plan["created_tick"]
                   for c in matched for r in inspections[(plan["actor_id"], c["evidence_id"])]):
                counts["actor_already_had_separate_inspection_receipt"] += 1
    return dict(counts)


def entropy(frequencies):
    total = sum(frequencies.values())
    return round(-sum((n / total) * log2(n / total) for n in frequencies.values()), 3) if total else None


def audit(directory, verified_tokens=None):
    if verified_tokens is not None and verified_tokens <= 0:
        raise ValueError("Verified model usage must be positive.")
    evidence = json.loads((directory / "evidence.json").read_text(encoding="utf-8"))
    db = sqlite3.connect((directory / "world-engine.db").resolve().as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        branch = evidence["branch_id"].replace("-", "")
        head, before, after, digest = db.execute(
            "SELECT head_seq,initial_state_json,state_json,state_hash FROM world_branches WHERE branch_id=?", (branch,),
        ).fetchone()
        if head != evidence.get("last_seq") or digest != evidence.get("final_hash"):
            raise ValueError("Evidence and database must refer to the same captured boundary.")
        before, after = json.loads(before), json.loads(after)
        day = after["calendar"]["day_seconds"]
        people = {i for i,e in after["entities"].items() if e["kind"] in ("character","person")
                  and e["status"] == "active" and i != after["player_id"]}
        goals_by_id = {g["id"]: g for g in after["goals"]}
        selected_conditions = Counter()
        purchased_resources = Counter()
        conditions_by_actor = defaultdict(Counter)
        purchases_by_buyer = defaultdict(Counter)
        monthly = defaultdict(Counter)
        speech_pairs, brief_pairs = Counter(), Counter()
        first_steps, progress, parent_examples = Counter(), Counter(), []
        stable_steps = Counter()
        families_by_actor = defaultdict(Counter)
        contextual_choices = defaultdict(Counter)
        words = {}
        request_history = defaultdict(list)
        goal_receipts = defaultdict(list)
        plan_actors = Counter()
        choices_by_person = defaultdict(list)
        reviews_by_person = defaultdict(Counter)
        revisions = {}
        failures = defaultdict(list)
        strategies, reasons = defaultdict(list), Counter()
        query = ("SELECT sequence,tick,event_type,payload_json,causation_json,event_id FROM world_events "
                 "WHERE branch_id=? AND sequence<=? ORDER BY sequence")
        for seq,tick,full_kind,raw,causes,event_id in db.execute(query, (branch,head)):
            kind = full_kind.split(".")[1]
            period = monthly[(tick - before["current_tick"]) // (day * 30)]
            period[full_kind] += 1
            if kind not in ("npc_plan_review_resolved", "social_request_changed", "npc_plan_revised", "knowledge_acquired","npc_plan_created","organization_strategy_review_resolved",
                             "ambient_event_resolved","social_contact_settled","market_trade_executed"):
                continue
            data = json.loads(raw)
            if kind == "market_trade_executed":
                purchased_resources[data["resource_id"]] += 1
                purchases_by_buyer[data["buyer_id"]][data["resource_id"]] += 1
            if kind == "npc_plan_review_resolved":
                reviews_by_person[data["actor_id"]][data["reason"]] += 1
            elif kind == "social_request_changed":
                request = data["resulting_request"]
                request_history[request["request_id"]].append({
                    "seq": seq, "day": round(tick / day, 2), "operation": data["operation"],
                    "actor": after["entities"][data["actor_id"]]["name"],
                })
            elif kind == "npc_plan_revised":
                plan = data["plan"]
                revisions[plan["plan_id"]] = {
                    "last_receipt_seq": seq, "status": plan["status"],
                    "executed_steps": plan["current_step"], "evidence_refs": plan["evidence_refs"],
                }
                if plan["status"] == "blocked" and plan["last_failure"]:
                    failures[plan["actor_id"]].append({
                        "seq": seq, "day": round(tick/day, 2), "plan_id": plan["plan_id"],
                        "reason": plan["last_failure"].partition(":")[0], "goals": plan["goal_ids"],
                    })
                for goal_id in data.get("fulfilled_goal_ids", []):
                    goal_receipts[goal_id].append({"seq": seq, "day": round(tick / day, 2)})
            elif kind == "knowledge_acquired":
                r = data["record"]
                if " privately said to " not in r.get("claim",""):
                    continue
                pair = tuple(sorted((r["owner_id"], r["holder_id"])))
                speech_pairs[pair] += 1
                parent = words.get(r.get("speech_reply_to"))
                origin = parent[2] if parent else seq
                words[r["id"]] = (seq,tick,origin,event_id,pair)
                if parent and parent[4] == pair:
                    progress["verifiable_replies"] += 1
                    if parent[3] in {value.replace("-", "") for value in json.loads(causes)}:
                        progress["reply_with_committed_cause"] += 1
                    if (parent[1] - before["current_tick"]) // (30 * day) != (tick - before["current_tick"]) // (30 * day):
                        parent_examples.append({"origin_seq":origin,"parent_seq":parent[0],"reply_seq":seq,
                                                "day":round(tick/day,2), "elapsed_days":round((tick - parent[1]) / day, 2),
                                                "participants":[after["entities"][p]["name"] for p in pair]})
            elif kind == "social_contact_settled":
                for x in data["choices"]:
                    if x["outcome"] == "exchanged_words":
                        brief_pairs[tuple(sorted(x["opportunity"]["participant_ids"]))] += 1
            elif kind == "npc_plan_created":
                plan = data["plan"]
                plan_actors[plan["actor_id"]] += 1
                # A single choice can serve several intentions; count each
                # condition kind at most once per plan, independent of first step.
                conditions = {
                    c["kind"] for gid in plan["goal_ids"]
                    for c in goals_by_id.get(gid, {}).get("conditions", [])
                }
                for condition in conditions:
                    selected_conditions[condition] += 1
                    conditions_by_actor[plan["actor_id"]][condition] += 1
                if plan["steps"]:
                    step = plan["steps"][0]
                    args = {k:v for k,v in step["arguments"].items() if k not in (
                        "utterance","message","text","narration","reply_to_memory_id","kind",
                    )}
                    contextual_choices[(plan["actor_id"], tuple(sorted(conditions)))][step["capability_id"]] += 1
                    signature = (plan["actor_id"],step["capability_id"],json.dumps(args,sort_keys=True))
                    first_steps[signature] += 1
                    stable_steps[(plan['actor_id'], stable_first_step(step))] += 1
                    families_by_actor[plan['actor_id']][step['capability_id']] += 1
                    choices_by_person[plan["actor_id"]].append({
                        "plan_id": plan["plan_id"], "seq": seq, "day": round(tick/day, 2),
                        "first_step": step["capability_id"], "goals": plan["goal_ids"],
                    })
            elif kind == "ambient_event_resolved":
                reasons[data.get("deferral_reason") or data["outcome"]] += 1
            elif kind == "organization_strategy_review_resolved":
                review = data["review"]
                owner = review.get("organization_id") or str(data["schedule_id"])
                strategies[owner].append({
                    "seq": seq, "day": round(tick / day, 2),
                    "organization": after["entities"].get(owner, {}).get("name"),
                    "goal": review.get("selected_goal_id"), "reason": review["reason"],
                    "action_receipts": {
                        key: value for key, value in review.items()
                        if isinstance(value, dict) and value.get("goal_id")
                    },
                })
        changed_dimensions = Counter()
        original = {r["id"]:r for r in before.get("relations", [])}
        for r in after.get("relations", []):
            for dim,score in r["dimensions"].items():
                old = original.get(r["id"],{}).get("dimensions",{}).get(dim,0)
                delta = Decimal(score)-Decimal(old)
                if delta:
                    changed_dimensions[dim + ("/up" if delta>0 else "/down")] += 1
        requests = [{
            "id": request["request_id"], "task": (request.get("task") or {}).get("kind", "question"), "terminal_status": request["status"],
            "requester": after["entities"][request["requester_id"]]["name"],
            "recipient": after["entities"][request["recipient_id"]]["name"],
            "deadline_day": round(request["due_tick"] / day, 2),
            "time_kind": "response_window" if request.get("dialogue_kind") == "question" else "stated_deadline",
            "unavailable_reason": request.get("unavailable_reason"),
            "open_past_due": request["status"] in {"pending", "countered", "deferred", "accepted"}
                and request["due_tick"] < after["current_tick"],
            "requester_saw_outcome": request.get("requester_saw_outcome"),
            "final_day": round(request["updated_tick"] / day, 2),
            "transitions": request_history[request["request_id"]],
            "goal_receipts": goal_receipts.get(request.get("goal_id"), []),
        } for request in after.get("social_requests", [])]
        person_activity = {}
        for actor_id in sorted(people | choices_by_person.keys()):
            choices = [
                choice | revisions.get(choice["plan_id"], {"status": "no_revision", "executed_steps": 0})
                for choice in choices_by_person[actor_id]
            ]
            person_activity[actor_id] = {
                "name": after["entities"][actor_id]["name"], "reviews": dict(reviews_by_person[actor_id]),
                "plans_by_selected_condition": dict(conditions_by_actor[actor_id]),
                "purchases_by_resource": dict(purchases_by_buyer[actor_id]),
                "first_step_capabilities": dict(families_by_actor[actor_id]),
                "choices": choices, "blockers": failures[actor_id],
            }
        return {
            "action_diversity_by_actor_and_goal_conditions": [
                {"actor_id": actor, "conditions": conditions, "sample": sum(options.values()),
                 "first_step_counts": dict(options), "entropy_bits": entropy(options)}
                for (actor, conditions), options in sorted(contextual_choices.items())
            ],
            "cross_month_dialogue_threads": {
                "distinct_roots": len({item["origin_seq"] for item in parent_examples}),
                "verified_window_tokens": verified_tokens,
                "roots_per_10000_tokens": round(10000 * len({x["origin_seq"] for x in parent_examples}) / verified_tokens, 3)
                if verified_tokens else None,
                "scope": "Delivered cross-month reply threads only; review downstream choices and material changes separately.",
            },
            "inspection_report_failures": inspect_report_failures(after, goals_by_id),
            "individual_plan_receipts": person_activity, "social_requests": requests,
            "active_end_npcs_without_plan_in_window": sorted(after["entities"][p]["name"] for p in people - plan_actors.keys()),
            "world_id":evidence["world_id"], "pack":evidence["pack"], "head":head,"hash":digest,
            "world_days":(after["current_tick"]-before["current_tick"])/day,
            "net_material_changes":material_changes(before, after),
            "opening":state_summary(before),"terminal":state_summary(after),
            "monthly_event_counts":dict(monthly),"private_speech":graph_summary(people,speech_pairs),
            "all_conversation":graph_summary(people,speech_pairs.keys() | brief_pairs.keys()),
            "npc_plan_first_steps":sum(first_steps.values()),
            "plans_by_selected_condition": dict(selected_conditions),
            "executed_trades_by_resource": dict(purchased_resources),
            "first_step_capabilities": dict(sum(families_by_actor.values(), Counter())),
            "actors_by_distinct_first_capabilities": dict(Counter(len(families_by_actor[p]) for p in people)),
            "first_steps_repeated_after_first":sum(n-1 for n in first_steps.values()),
            "repeats_same_actor_capability_and_core_target":sum(n-1 for n in stable_steps.values()),
            "directed_relation_net_changes":dict(changed_dimensions),
            "reply_evidence":dict(progress),"cross_month_reply_examples":parent_examples,
            "ambient_outcomes":dict(reasons),"organization_review_receipts":dict(strategies),
        }
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verified-window-tokens", type=int, help="Total model tokens independently verified for this exact world, branch and window.")
    options = parser.parse_args()
    print(json.dumps(audit(options.directory, options.verified_window_tokens), ensure_ascii=False, indent=2))

