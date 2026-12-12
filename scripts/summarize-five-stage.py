"""Read-only analysis of the synthetic paired trials created by play-five-stage.py.

Raw messages, identities and model payloads stay local. Event sequence numbers
refer to each run independently. Stop counting at the pre-question snapshot.
"""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from math import ceil
import json
from pathlib import Path
import sqlite3
import sys
import zlib
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / ".runtime/five-stage-play"
sys.path.insert(0, str(ROOT / "backend"))


def read(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def events(db, branch, stop):
    for seq, tick, kind, eid, data, compressed in db.execute(
        """SELECT e.sequence,e.tick,e.event_type,e.event_id,e.payload_json,p.compressed_bytes
           FROM world_events e LEFT JOIN world_event_payloads p ON e.event_id=p.event_id
           WHERE e.branch_id=? AND e.sequence<=? ORDER BY e.sequence""", (branch, stop),
    ):
        payload = json.loads(zlib.decompress(compressed) if compressed else data)
        yield seq, tick, kind.split(".")[1], str(UUID(eid)), payload


def describe(start, end, log, day):
    source, people = start["entities"], end["entities"]
    onstage = {i: v for i, v in people.items() if v["status"] == "active" and i != end["player_id"]}
    cast = {i: v for i, v in onstage.items() if v["kind"] in ("person", "character")}
    groups = {i: v for i, v in onstage.items()
              if v["kind"] in ("organization", "company", "polity", "faction", "government")}
    by_person = {i: defaultdict(list) for i in cast}
    initiatives = defaultdict(list)
    causes = []
    review_history = defaultdict(list)
    first_due = defaultdict(list)
    assigned = {}
    for entry in start.get("scheduled_events", []):
        if entry["status"] != "queued" or entry["handler_id"] not in {
            "world.living_npc_beat", "npc.goal_review", "organization.strategy_review",
        }:
            continue
        actor = entry["payload"].get("actor_id") or entry["payload"].get("organization_id")
        if actor:
            first_due[actor].append(entry["due_tick"])
            if entry["handler_id"] == "world.living_npc_beat":
                assigned[entry["id"]] = actor
    opportunities = defaultdict(list)
    full = {eid: seq for seq, _, _, eid, _ in log}
    recall = {row["id"]: row for row in end["knowledge"]}
    memory_seq = {row["record"]["id"]: seq for seq, _, kind, _, row in log if kind == "knowledge_acquired"}
    for entry in end.get("scheduled_events", []):
        if entry["status"] != "queued":
            continue
        actor = entry["payload"].get("actor_id") or entry["payload"].get("organization_id")
        if actor and entry["handler_id"] in {"npc.goal_review", "world.living_npc_beat", "organization.strategy_review"}:
            opportunities[actor].append(entry["due_tick"])
    for seq, tick, kind, eid, body in log:
        actor = body.get("actor_id")
        if kind == "scheduled_event_completed" and (member := assigned.get(body["scheduled_event_id"])) in cast:
            by_person[member]["processed_initial_beat"].append([seq, tick])
        if kind == "npc_plan_review_resolved" and actor in cast:
            by_person[actor]["review"].append([seq, tick, body["outcome"], body.get("reason")])
        if kind == "npc_plan_created" and actor in cast:
            plan = body["plan"]
            initiatives[actor].append([seq, *[step["capability_id"] for step in plan["steps"]]])
        if kind == "travel_journey_changed" and body["journey"]["actor_id"] in cast:
            by_person[body["journey"]["actor_id"]][body["operation"]].append(seq)
        if kind == "open_action_resolved" and actor in cast:
            by_person[actor]["action"].append([seq, tick, body["category"], body["outcome"]])
        if kind == "social_contact_settled":
            for choice in body["choices"]:
                for member in choice["opportunity"]["participant_ids"]:
                    if member in cast:
                        by_person[member]["social"].append([seq, choice["outcome"]])
        if kind == "private_gift_changed":
            offer = body["offer"]
            sender, recipient = offer["giver_id"], offer["recipient_id"]
            for person, role in ((sender, "giver"), (recipient, "recipient")):
                if person in cast:
                    by_person[person]["gift"].append([seq, tick, role, body["operation"]])
        if kind == "social_request_changed":
            request = body["resulting_request"]
            for person, role in ((request["requester_id"], "asker"), (request["recipient_id"], "addressee")):
                if person in cast:
                    by_person[person]["request"].append([seq, tick, role, body["operation"]])
        if kind == "npc_plan_revised" and actor in cast:
            plan = body["plan"]
            by_person[actor]["latest_revision"] = [seq, tick, plan["status"], plan.get("last_failure")]
        if kind == "knowledge_acquired":
            row = body["record"]
            if row.get("holder_id") in cast and row["kind"] == "memory" and row.get("owner_id") in cast:
                if row["owner_id"] == row["holder_id"]:
                    by_person[row["owner_id"]]["self_note"].append(seq)
                else:
                    by_person[row["owner_id"]]["said"].append(seq)
                    by_person[row["holder_id"]]["heard"].append(seq)
            if row.get("decision_basis_ids"):
                for basis in row["decision_basis_ids"]:
                    earlier = recall.get(basis)
                    assert earlier and (earlier.get("holder_id") or earlier["owner_id"]) == row["owner_id"]
                    origin = memory_seq.get(basis, 0)
                    assert origin < seq and earlier["received_tick"] <= row["received_tick"]
                    causes.append(dict(actor=people[row["owner_id"]]["name"], recalled=origin,
                                       acted=full[row["source_event_id"]], observed=seq,
                                       source_kind=earlier["kind"], result=row["action_outcome"]))
        if kind == "organization_strategy_review_resolved":
            review = body["review"]
            effect = {}
            for field, value in review.items():
                if not field.endswith("_offer") or not isinstance(value, dict):
                    continue
                target = value.get("recipient_id")
                goal = value.get("offered_goal") or {}
                if target in people and goal.get("id"):
                    current = next((g for g in end["goals"] if g["id"] == goal["id"]), {})
                    effect = dict(kind=field, recipient=people[target]["name"], status=current.get("status"),
                                  related_plans=[s for s, _, k, _, data in log if s > seq
                                                 and k == "npc_plan_created"
                                                 and goal["id"] in data["plan"]["goal_ids"]])
            review_history[review["organization_id"]].append({
                "offer": effect or None,
                "event": seq, "tick": tick, "reason": review["reason"], "selected": review["selected_goal_id"],
                "transfer": bool(review.get("transfer")),
                "unmet": sorted({x["kind"] for g in review["goal_evaluations"]
                                 for x in g["conditions"] if not x["satisfied"]}),
            })
    for key in cast:
        row = by_person[key]
        row["name"] = people[key]["name"]
        row["first_due_at_opening"] = min(first_due[key], default=None)
        row["next_tick"] = min(opportunities[key], default=None)
        if initiatives[key]:
            row["planned"] = initiatives[key]
        start_loc = source.get(key, {}).get("location_id")
        end_loc = people[key].get("location_id")
        if start_loc != end_loc:
            row["locations"] = [source.get(start_loc, {}).get("name"), people.get(end_loc, {}).get("name")]
        ticks = [e[1] for k in ("review", "action") for e in row.get(k, [])]
        # Report only actual reviews and adjudicated actions. A chat, a movement or
        # passive account maintenance cannot stand in for a choice opportunity.
        if ticks:
            marks = sorted([start["current_tick"], *ticks, end["current_tick"]])
            row["longest_observed_gap_seconds"] = max(b - a for a, b in zip(marks, marks[1:]))
        else:
            row["no_observed_review_or_action"] = (
                "queued_at_stop" if row.get("next_tick") == end["current_tick"] else
                "beat_processed_no_settled_action" if row.get("processed_initial_beat") else
                "due_without_adjudicated_result" if any(t <= end["current_tick"] for t in first_due[key]) else
                "no_next_schedule" if row["next_tick"] is None else
                "not_yet_due" if row["next_tick"] > end["current_tick"] else "check_overdue"
            )
    org_rows = []
    for actor, entity in groups.items():
        row = dict(name=entity["name"], next_tick=min(opportunities[actor], default=None),
                   first_due_at_opening=min(first_due[actor], default=None), reviews=review_history[actor])
        if not review_history[actor]:
            row["no_review"] = (
                "no_governance" if "governance" not in entity["components"] else
                "no_strategy" if actor not in end.get("organizational_strategies", {}) else
                "no_next_schedule" if not opportunities[actor] else
                "not_yet_due" if row["next_tick"] > end["current_tick"] else "check_overdue"
            )
        org_rows.append(row)
    before = {r["id"]: r for r in start["relations"]}
    changed = [row for row in end["relations"] if row["dimensions"] != before.get(row["id"], {}).get("dimensions")]
    private_changed = [row for row in end["relations"] if
                       row.get("private_dimensions", {}) != before.get(row["id"], {}).get("private_dimensions", {})]
    for row in [*changed, *private_changed]:
        actor = row["from_id"]
        if actor in cast:
            by_person[actor]["changed_directed_relations"].append(people.get(row["to_id"], {}).get("name"))
    for key in cast:
        if "changed_directed_relations" in by_person[key]:
            by_person[key]["changed_directed_relations"] = sorted(
                set(by_person[key]["changed_directed_relations"]), key=str,
            )
    tags = ("public_role", "open_state_tags", "appearance", "health", "skills")
    def changed_people(field):
        return sum(people[k]["components"].get(field) != source[k]["components"].get(field)
                   for k in cast.keys() & source.keys())
    def changes(field):
        old = {row["id"]: row for row in start[field]}
        return sum(row["id"] not in old or old[row["id"]].get("status") != row.get("status")
                   for row in end[field])
    return dict(
        ticks=[start["current_tick"], end["current_tick"]], day_seconds=day,
        event_types=Counter(x[2] for x in log), people=len(cast), institutions=len(groups),
        inactive_reviews=Counter(row["reason"] for key, rows in review_history.items()
                                 if key not in groups for row in rows),
        residents_with_review_or_open_action=sum(bool(row.get("action") or row.get("review")) for row in by_person.values()),
        residents_with_plan=len([v for v in initiatives.values() if v]),
        evidence_changed_location=sum("locations" in row for row in by_person.values()),
        person_component_changes={key: changed_people(key) for key in tags},
        mood_changed=sum(people[k]["components"].get("inner_state", {}).get("mood")
                         != source[k]["components"].get("inner_state", {}).get("mood")
                         for k in cast.keys() & source.keys()),
        private_modifier_changes=len(private_changed),
        active_organizations_reviewed=sum(bool(v["reviews"]) for v in org_rows),
        relation_dimensions_changed=len(changed), new_relations=sum(x["id"] not in before for x in changed),
        goal_created_or_status_changed=changes("goals"),
        new_items=sum(k not in source and v["kind"] == "item" for k, v in people.items()),
        changed_asset_accounts=sum(row["balance"] != start["resources"].get(key, {}).get("balance")
                                   for key, row in end["resources"].items()),
        linked_recollections=causes, residents=list(by_person.values()), organizations=org_rows,
    )


def analyze(folder, *, include_stopped=False):
    from world_engine.runtime import local_identity
    from world_engine.storage.database import Database
    from world_engine.storage.repository import WorldRepository

    data = json.loads((folder / "report.json").read_bytes())
    meta = data["source"]
    world, branch = UUID(meta["world"]), UUID(meta["branch"])
    phase = "interview_complete" if data.get("finished") else "interview_incomplete"
    if not data.get("finished") and not include_stopped:
        raise RuntimeError(f"Not complete: {folder.name}")
    if "finish_head" not in data:
        # Take a separate observation at a real stopped window. Never mark a
        # paused trip returned or mutate the saved target, jobs, or interview.
        from world_engine.application.worlds import WorldApplication
        from world_engine.content import ContentCatalog

        if not data.get("windows") or data["windows"][-1]["status"] != "paused":
            raise RuntimeError("No stopped simulation checkpoint")
        db = Database("sqlite:///" + (folder / "world.db").as_posix())
        try:
            repo = WorldRepository(db)
            identity = local_identity(ROOT / ".data")
            now = repo.read_world(identity, world, branch)
            if (now.branch.head_seq != data["windows"][-1]["head"]
                    or now.state.current_tick != data["windows"][-1]["tick"]):
                raise RuntimeError("World advanced beyond the recorded pause")
            projection = WorldApplication(repo, ContentCatalog()).player_projection_for_view(
                identity, now, UUID(meta["player"]),
            )
            location = projection["entities"][meta["player"]].get("location_id")
            data.update(finish_head=now.branch.head_seq, finish_hash=now.state_hash, finish={
                "place": projection["entities"].get(location, {}).get("name"),
                "scene_revisit": projection.get("scene_revisit"),
            })
            phase = "paused_before_target"
        finally:
            db.dispose()
    with read(folder / "world.db") as con:
        start, = con.execute("select initial_state_json from world_branches where branch_id=?", (branch.hex,)).fetchone()
        log = list(events(con, branch.hex, data["finish_head"]))
        timings = Counter()
        for row, in con.execute("select payload_json from world_jobs"):
            timings.update(json.loads(row).get("window_timings", {}))
    db = Database("sqlite:///" + (folder / "world.db").as_posix())
    try:
        view = WorldRepository(db).replay(local_identity(ROOT / ".data"), world, branch,
                                          through_seq=data["finish_head"], from_genesis=True)
        assert data["finish_hash"] == view.state_hash
        summary = describe(json.loads(start), view.state.model_dump(mode="json"), log, meta["day"])
    finally:
        db.dispose()
    with read(folder / "ops.db") as con:
        calls = [json.loads(t[0]) for t in con.execute("select document from calls")]
        records = [json.loads(t[0]) for t in con.execute("select document from model_attempts")]
    elapsed = sorted((datetime.fromisoformat(r["ended_at"]) - datetime.fromisoformat(r["started_at"])).total_seconds()
                     for r in calls if r.get("ended_at") and r.get("started_at"))
    def latency_summary(values):
        if not values:
            return None
        return {f"p{p}": round(values[ceil(p / 100 * len(values)) - 1], 3) for p in (50, 95)}
    summary.update(
        initial_hash=meta["state_hash"], replayed_hash=view.state_hash, steps=data["windows"],
        phase=phase, place_at_stop=data["finish"].get("place"),
        theme=data["theme"], line=data["line"], version=meta["version"], before_questions=data["finish_head"],
        visible_changes=[row["title"] for row in (data["finish"].get("scene_revisit") or {}).get("observations", [])],
        interviews=[item["kind"] for item in [*data["answers"], data.get("follow_up"), data.get("clarification")] if item],
        model_calls=len(calls), attempts=len(records),
        elapsed_seconds_per_call=latency_summary(elapsed),
        first_token_seconds=latency_summary(sorted(x["first_token_seconds"] for x in calls
                                                   if x.get("first_token_seconds") is not None)),
        attempt_status=Counter(x["status"] for x in records),
        total_attempt_seconds=round(sum(float(x.get("elapsed_seconds") or 0) for x in records), 3),
        calls_by_role=Counter(c["role_task"] for c in calls),
        providers=Counter(str(c["reported_model"]) for c in calls),
        errors=Counter(c["error_code"] for c in calls if c.get("error_code")),
        timing=timings, tokens={key:sum((c.get("usage") or {}).get(key) or 0 for c in calls)
                               for key in ("input_tokens", "output_tokens", "cached_input_tokens")},
    )
    return summary


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--include-stopped", action="store_true", help="Replay and label paused checkpoints separately")
    args = parser.parse_args()
    for session in sorted(D.glob("**/runs/five-*")):
        if not args.include_stopped and not json.loads((session / "report.json").read_bytes()).get("finished"):
            print(session.name, "pending")
            continue
        result = analyze(session, include_stopped=args.include_stopped)
        (session / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf8")
        print(session.name, result["ticks"], result["people"], result["model_calls"], result["replayed_hash"])
