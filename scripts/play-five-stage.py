"""Opt-in, low intervention, one budget across four runs. Logs stay in .runtime.

Prepare both independent starting points with --prepare, then choose a theme
and line with --cloud. Re-running the same line resumes its persisted jobs.
Only synthetic saves are permitted in this experiment.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from budgeted_cloud_retest import BudgetLedger, BudgetedDeepSeekTransport
from gensokyo_play_advance import advance
from world_engine.adapters.credentials import WindowsCredentialStore
from world_engine.adapters.models import ModelGateway, ProviderKind, RoleTask
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.credentials import AccountCredentialResolver, CredentialService
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.operations import ModelOperations, OperationsStore
from world_engine.application.recommended_world_packs import (
    GENSOKYO_COLLECTOR_ID, RecommendedWorldPackApplication,
)
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.world_packs import OpeningPlayerSetup
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.runtime import local_identity
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


LEDGER = ROOT / ".runtime/five-stage-play/cny.sqlite3"
D = LEDGER.parent
THEMES = ("gensokyo", "modern")
DAYS = 7


def dump(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), "utf8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text("utf8"))


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def setup(theme):
    home = D / "sources" / theme
    home.mkdir(exist_ok=True, parents=True)
    if (home / "base.json").exists():
        return
    user = local_identity(ROOT / ".data")
    db = Database("sqlite:///" + (home / "world.db").as_posix())
    db.create_schema()
    repo = WorldRepository(db)
    worlds = WorldApplication(repo, ContentCatalog())
    try:
        if theme == "gensokyo":
            opening = RecommendedWorldPackApplication(WorldPackApplication(worlds)).import_world(
                user, GENSOKYO_COLLECTOR_ID, "five-start", "late-spring",
                OpeningPlayerSetup(profile_id="village-visitor", name="阿棠"),
            )
        else:
            opening = worlds.create_world(
                user, "modern_city", "初来街区", "林禾", "five-start", seed=40837,
                pack_version="2.18.0", enable_living_world_v2=True,
            )
        wid, bid = (UUID(str(opening[k])) for k in ("world_id", "active_branch_id"))
        view = repo.read_world(user, wid, bid)
        state = view.state
        data = dict(world=wid, branch=bid, player=state.player_id, tick=state.current_tick,
                    day=state.calendar.day_seconds, state_hash=view.state_hash,
                    head=view.branch.head_seq, version=view.world.pack_version)
        dump(home / "base.json", data)
        print(theme, view.world.pack_version, len(state.entities), len(state.scheduled_events))
    finally:
        db.dispose()


def models(user, folder, ledger):
    # Copy just this account's provider descriptor, never the credentials,
    # message history, call logs or the user's settings.
    ops = OperationsStore(folder / "ops.db")
    with readonly(ROOT / ".data/operations.db") as source:
        identity = (*ops.identity(user), "deepseek")
        row = source.execute("SELECT document FROM providers WHERE tenant=? AND principal=? AND id=?",
                             identity).fetchone()
    if not row:
        raise RuntimeError("Configure DeepSeek in the local account before running.")
    provider = json.loads(row[0])
    if not provider["enabled"] or provider["kind"] != ProviderKind.DEEPSEEK.value:
        raise RuntimeError("A configured, enabled DeepSeek provider is required.")
    provider["max_retries"] = 0
    with ops.connect() as db:
        db.execute("INSERT OR REPLACE INTO providers VALUES(?,?,?,?)", (*identity, json.dumps(provider)))
    routes = {role.value: dict(provider_id="deepseek", model="deepseek-flash", max_output_tokens=3072)
              for role in RoleTask if role != RoleTask.EMBEDDING}
    ops.save_settings(user, dict(cloud_allowed=True, routes=routes),
                      expected_revision=ops.settings(user)["revision"])
    transport = httpx.AsyncHTTPTransport(retries=0)
    gateway = ModelGateway(
        secret_resolver=AccountCredentialResolver(CredentialService(ops, WindowsCredentialStore()), user),
        transports={ProviderKind.DEEPSEEK: BudgetedDeepSeekTransport(ledger, transport)},
    )
    return ModelOperations(ops, gateway), transport


def snapshot(state):
    people = []
    pid = str(state["player_id"])
    entities = state["entities"]
    loc = entities[pid].get("location_id")
    for key, person in entities.items():
        if (key != pid and loc and person.get("location_id") == loc
                and person["kind"] in ("person", "character") and person.get("status") == "active"):
            people.append(dict(id=key, name=person["name"]))
    return dict(place=entities.get(loc, {}).get("name"), place_id=loc, people=people,
                links=state.get("itinerary_route_options", []), routes=state.get("travel_options", []),
                **{k: v for k, v in state.items() if k.startswith(
                    ("scene_", "local_", "ongoing_matter", "market_offers", "visible_"))})


async def trial(theme, line, *, replan=None, follow_up=False, clarify=False):
    label = f"five-{theme}-{line}"
    folder = D / "runs" / label
    folder.mkdir(parents=True, exist_ok=True)
    source = D / "sources" / theme
    meta = read(source / "base.json")
    if not (folder / "world.db").exists():
        with readonly(source / "world.db") as base, closing(sqlite3.connect(folder / "world.db")) as dst:
            base.backup(dst)
    file = folder / "report.json"
    report = read(file) if file.exists() else dict(theme=theme, line=line, source=meta, jobs={}, answers=[])
    if clarify and not report.get("follow_up"):
        raise ValueError("An existing follow-up conversation is required.")
    if follow_up and not report.get("finished"):
        raise ValueError("Complete and save both the observation and first interview first.")
    if (report.get("finished") and (not follow_up or "follow_up" in report)
            and (not clarify or "clarification" in report)):
        return
    user = local_identity(ROOT / ".data")
    ledger = BudgetLedger(LEDGER, scope_name="five_stage_1212", cap_micro_yuan=20_000_000)
    if ledger.summary()["uncertain_calls"]:
        # BudgetLedger.reserve counts the entire uncertain quote under the
        # same cap before every new transmission. Never release or retry it.
        print("Unconfirmed provider usage remains fully reserved", ledger.summary())
    app, transport = models(user, folder, ledger)
    db = Database("sqlite:///" + (folder / "world.db").as_posix())
    repo = WorldRepository(db)
    worlds = WorldApplication(repo, ContentCatalog())
    wid, bid, pid = (UUID(meta[key]) for key in ("world", "branch", "player"))
    conversation = ConversationApplication(
        worlds, app, ConversationStore(app.store),
        actions=RulesActionDispatcher(repo, app, RuleEngine(), ACTION_INTENT_ADAPTER,
                                      RuleContext, open_action_adjudicator=OpenActionAdjudicator(app)),
    )

    def save():
        dump(file, report)

    def view():
        return repo.read_world(user, wid, bid)

    def get():
        return snapshot(worlds.view_world(user, wid, bid)["state"])

    async def job(key, target, route=None):
        prior = report["jobs"].get(key, {})
        if prior.get("status") == "succeeded":
            return
        reason = (prior.get("authorization_boundary") or {}).get("reason_code")
        if reason in {"route_hazard", "travel_interrupted", "travel_exceeds_requested_window"}:
            if replan != key or not route:
                raise RuntimeError("Inspect current location and condition before choosing --replan.")
            if key in report.get("replans", {}):
                raise RuntimeError("Stop after one explicit route retry.")
            available = next((e for e in get()["routes"] if e["route_id"] == route), None)
            if not available:
                raise RuntimeError("The route is no longer available here.")
            old_id = UUID(prior["job_id"])
            if repo.read_job(user, old_id).status.value == "paused":
                repo.control_job(user, old_id, "cancel")
            report.setdefault("replans", {})[key] = prior
            target = view().state.current_tick + int(available["travel_ticks"])
            report.setdefault("new_destinations", {})[key] = target
            del report["jobs"][key]
            save()
            prior = {}
        target = report.get("new_destinations", {}).get(key, target)
        retry = "-replan" if key in report.get("replans", {}) else ""
        args = (dict(resume_job_id=prior["job_id"], resume_paused=True) if prior.get("can_resume")
                else dict(idempotency_key=label + key + retry, target_tick=target,
                          activity="travel" if route else None, route_id=route))
        start = time.monotonic()
        result = await advance(app, repo, user, wid, bid, None, speed="fast", depth="standard", **args)
        report["jobs"][key] = result
        report.setdefault("windows", []).append(dict(
            name=key, seconds=round(time.monotonic() - start, 3), tick=view().state.current_tick,
            status=result["status"], head=view().branch.head_seq,
        ))
        save()
        print(label, report["windows"][-1], ledger.summary(), flush=True)
        if result["status"] != "succeeded":
            raise RuntimeError("Review the recorded authorization boundary or worker failure.")

    async def ask(key, text, person=None):
        before = view()
        res = await conversation.send(user, MessageRequest(
            world_id=wid, branch_id=bid, actor_id=pid, session_id=uuid5(NAMESPACE_URL, label),
            request_id=uuid5(NAMESPACE_URL, label + key),
            expected_state_version=str(before.branch.state_version),
            mode="roleplay" if person else "ask_gm", text=text, scene_observation=None if person else True,
            dialogue_target_id=person, profile={"speed": "fast", "depth": "standard"},
        ))
        if not person and view().state_hash != before.state_hash:
            raise RuntimeError("Observation changed the world")
        return dict(text=text, kind=res["kind"], reply=res.get("content", ""), tick=before.state.current_tick)

    try:
        if clarify:
            here = get()
            person = next((p for p in here["people"]
                           if report["follow_up"]["text"].startswith(p["name"] + "，")), None)
            if person:
                report["clarification"] = await ask(
                    "clarify-person", person["name"] + "，最近你在忙些什么呢？", person["id"])
                save()
            return
        if follow_up:
            if "fresh_look" not in report:
                report["fresh_look"] = await ask("review-look", "我停下来环顾四周，能看出什么变化吗？")
                save()
            here = get()
            changed = {row["id"] for row in (here.get("scene_revisit") or {}).get("observations", ())}
            person = next((row for row in here["people"] if row["id"] in changed),
                          next(iter(here["people"]), None))
            report["follow_up"] = None if person is None else await ask(
                "review-person", person["name"] + "，你这几天做了些什么？", person["id"])
            save()
            return
        if "start" not in report:
            if view().state_hash != meta["state_hash"]:
                raise RuntimeError("Unexpected source save")
            report["start"] = get()
            save()
        start = report["start"]
        home = start["place_id"]
        end = meta["tick"] + DAYS * meta["day"]
        if "finish" not in report:
            if line == "away":
                options = [(out, back) for out in start["links"] for back in start["links"]
                           if out["from_place_id"] == home and back["to_place_id"] == home
                           and out["to_place_id"] == back["from_place_id"]]
                out, back = min(options, key=lambda pair: sum(int(x["travel_ticks"]) for x in pair))
                await job("out", meta["tick"] + int(out["travel_ticks"]), out["route_id"])
                report.setdefault("away_place", get()["place"])
                save()
                await job("daily_life", end - int(back["travel_ticks"]))
                await job("return", end, back["route_id"])
            else:
                await job("daily_life", end)
            report.update(finish=get(), finish_hash=view().state_hash,
                          finish_head=view().branch.head_seq, tick=view().state.current_tick)
            save()
        if "look" not in report:
            report["look"] = await ask("look", "我停下来环顾四周，能看出什么变化吗？")
            save()
        here = report["finish"]
        if here["people"] and not report["answers"]:
            # Never use the author ledger to pick an informant or give away an answer.
            person = here["people"][0]
            report["answers"].append(await ask(
                "ask", person["name"] + "，最近你自己在忙什么？有什么你愿意说的吗？", person["id"]))
            save()
        if len(report["answers"]) == 1 and report["answers"][0]["kind"] == "dialogue":
            person = here["people"][0]
            report["answers"].append(await ask(
                "press", "刚才提到的事，哪些是你亲历的？你知道后来影响到谁了吗？", person["id"]))
            save()
        report["finished"] = True
        save()
    finally:
        db.dispose()
        await app.gateway.aclose()
        await transport.aclose()
        print(label, ledger.summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    op = parser.add_mutually_exclusive_group(required=True)
    op.add_argument("--prepare", action="store_true")
    op.add_argument("--cloud", choices=THEMES)
    parser.add_argument("--line", choices=["stay", "away"], default="stay")
    parser.add_argument("--replan", choices=["out", "return"], help="Confirm one fresh departure after a stopped journey")
    cohort = parser.add_mutually_exclusive_group()
    cohort.add_argument("--recheck", action="store_true", help="Separate corrected openings, same shared budget")
    cohort.add_argument("--final-check", action="store_true", help="Two days on a fresh release opening, same budget")
    parser.add_argument("--follow-up", action="store_true", help="One additional interview after the original run")
    parser.add_argument("--clarify", action="store_true", help="Clarify an interview once using a broad question")
    args = parser.parse_args()
    if args.recheck:
        D = D / "recheck"
    if args.final_check:
        D = D / "release"
        DAYS = 2
    if args.prepare:
        for theme in THEMES:
            setup(theme)
    else:
        asyncio.run(trial(args.cloud, args.line, replan=args.replan, follow_up=args.follow_up, clarify=args.clarify))
