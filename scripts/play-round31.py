"""Opt-in, low intervention, isolated CNY and USD budgets across all lines. Logs stay in .runtime.

Prepare both independent starting points with --prepare, then choose a theme
and line with --cloud. Re-running the same line resumes its persisted jobs.
Only synthetic saves are permitted in this experiment.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from round31_spend import ATTEMPT, Guard, Ledger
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
    GENSOKYO_COLLECTOR_ID,
    RecommendedWorldPackApplication,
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


LEDGER = ROOT / ".runtime/round31/cloud/ceiling.sqlite3"
D = LEDGER.parent
THEMES = ("gensokyo", "modern")
DAYS = 53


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
                user,
                GENSOKYO_COLLECTOR_ID,
                "round31-start",
                "late-spring",
                OpeningPlayerSetup(profile_id="village-visitor", name="阿棠"),
            )
        else:
            opening = worlds.create_world(
                user,
                "modern_city",
                "初来街区",
                "林禾",
                "round31-start",
                seed=40837,
                pack_version="2.19.0",
                enable_living_world_v2=True,
            )
        wid, bid = (UUID(str(opening[k])) for k in ("world_id", "active_branch_id"))
        view = repo.read_world(user, wid, bid)
        state = view.state
        data = dict(
            world=wid,
            branch=bid,
            player=state.player_id,
            tick=state.current_tick,
            day=state.calendar.day_seconds,
            state_hash=view.state_hash,
            head=view.branch.head_seq,
            version=view.world.pack_version,
        )
        dump(home / "base.json", data)
        print(theme, view.world.pack_version, len(state.entities), len(state.scheduled_events))
    finally:
        db.dispose()


class PlayOperations(ModelOperations):
    """Keep synthetic review material local. Published identifiers are digests."""

    inspect_dialogue = False

    async def generate(self, scope, request):
        from round31_spend import tag

        trace = request.trace_context
        row = dict(
            request=tag(trace.request_id),
            role=request.role_task.value,
            parent=tag(trace.parent_trace) if trace.parent_trace else None,
        )
        if request.role_task == RoleTask.NPC_DECISION:
            try:
                payload = json.loads(request.messages[-1].content)
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict):
                row["actor"] = (payload.get("actor") or {}).get("id")
                row["sections"] = {k: len(json.dumps(v, ensure_ascii=False)) for k, v in payload.items()}
                row["mode"] = "planning" if "active_goals" in payload else "other"
                row["situation"] = payload.get("own_recent_blocked_steps", [])
                row["offered"] = [
                    {
                        "goal": item.get("id"),
                        "priority": item.get("priority"),
                        "kinds": [x.get("kind") for x in item.get("conditions", [])],
                    }
                    for item in payload.get("active_goals", [])
                    if isinstance(item, dict)
                ]
                row["has_blocker"] = bool(payload.get("own_recent_blocked_steps"))
                row["prior_methods"] = len(payload.get("own_methods_last_month", []))
        try:
            result = await super().generate(scope, request)
            answer = result.normalized_output
            if self.inspect_dialogue and isinstance(answer, dict):
                # Never export raw dialogue. Local comparison only.
                row["readback"] = {
                    key: answer[key]
                    for key in (
                        "utterance",
                        "text",
                        "reply",
                        "requested_facets",
                        "testimony_focus",
                        "declines",
                        "sentences",
                    )
                    if key in answer
                }
            if request.role_task == RoleTask.NPC_DECISION and isinstance(answer, dict):
                row["decision"] = {
                    key: answer[key] for key in ("kind", "goal_ids", "reason", "steps") if key in answer
                }
            row["result"] = "generated"
            return result
        except Exception as error:
            row["result"] = type(error).__name__
            raise
        finally:
            with (self.store.path.parent / "review-local.jsonl").open("a", encoding="utf8") as log:
                log.write(json.dumps(row, default=str, ensure_ascii=False) + "\n")


_reserve_samples = ContextVar("reserve_samples", default=None)


class _ReservationTiming:
    """Measure SQLite writer acquisition separately from the entire reservation."""

    def __init__(self, db, measurements):
        self.db = db
        self.measurements = measurements

    def __getattr__(self, key):
        return getattr(self.db, key)

    def execute(self, query, *args, **kwargs):
        if query != "BEGIN IMMEDIATE":
            return self.db.execute(query, *args, **kwargs)
        start = time.perf_counter_ns()
        try:
            return self.db.execute(query, *args, **kwargs)
        finally:
            self.measurements.append(time.perf_counter_ns() - start)


class ScopedStore(OperationsStore):
    @contextmanager
    def connect(self):
        samples = _reserve_samples.get()
        with super().connect() as db:
            yield db if samples is None else _ReservationTiming(db, samples)

    def reserve_attempt(self, scope, config, request, *, attempt_id, attempt_number, **kwargs):
        measurements = []
        marker = _reserve_samples.set(measurements)
        start = time.perf_counter()
        try:
            super().reserve_attempt(
                scope, config, request, attempt_id=attempt_id, attempt_number=attempt_number, **kwargs
            )
        finally:
            _reserve_samples.reset(marker)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
            with (self.path.parent / "store-reserve.jsonl").open("a", encoding="utf8") as log:
                from round31_spend import tag

                timing = dict(attempt=tag(attempt_id), reserve_ms=elapsed_ms)
                if measurements:
                    timing["begin_immediate_ns"] = sum(measurements)
                log.write(json.dumps(timing) + "\n")
        ATTEMPT.set((attempt_id, request.trace_context.request_id, attempt_number, request.role_task.value))


class Keys:
    def __init__(self, ops, user):
        self.windows = AccountCredentialResolver(CredentialService(ops, WindowsCredentialStore()), user)

    def resolve(self, ref):
        if ref == "os:round31-openai":
            import os
            import re

            text = Path(os.environ["WORLD_ENGINE_OPENAI_KEY_FILE"]).read_text(encoding="utf-8-sig")
            keys = set(re.findall(r"sk-[a-zA-Z0-9_-]{40,}", text))
            if len(keys) != 1:
                raise ValueError("Expected one official API credential")
            return next(iter(keys))
        return self.windows.resolve(ref)


def models(user, folder, ledger, theme, *, gpt="gpt-6-luna", vendor=None):
    from world_engine.application.pricing import PriceCatalog

    ops = ScopedStore(folder / "ops.db")
    with readonly(ROOT / ".data/operations.db") as source:
        identity = (*ops.identity(user), "deepseek")
        row = source.execute(
            "SELECT document FROM providers WHERE tenant=? AND principal=? AND id=?", identity
        ).fetchone()
    if not row:
        raise RuntimeError("Missing local DeepSeek connection")
    provider = json.loads(row[0])
    if (
        not provider["enabled"]
        or provider["kind"] != ProviderKind.DEEPSEEK.value
        or provider["base_url"].rstrip("/") != "https://api.deepseek.com"
    ):
        raise ValueError("An enabled official DeepSeek connection is required")
    provider["max_retries"] = 0
    official = dict(
        name="OpenAI",
        provider_id="openai",
        kind="openai_compatible",
        base_url="https://api.openai.com/v1",
        enabled=True,
        default_model=gpt,
        max_retries=0,
        secret_ref="os:round31-openai",
        capability_overrides={"json_mode": True},
    )
    with ops.connect() as db:
        db.execute("INSERT OR REPLACE INTO providers VALUES(?,?,?,?)", (*identity, json.dumps(provider)))
        db.execute(
            "INSERT OR REPLACE INTO providers VALUES(?,?,?,?)",
            (*ops.identity(user), "openai", json.dumps(official)),
        )
    routes = {}
    for role in RoleTask:
        if role == RoleTask.EMBEDDING:
            continue
        # Keep both lines on equivalent routes. The lightest calls also
        # exercise a second provider in each world without extra sampling.
        use_ds = (
            theme == "gensokyo"
            and role not in (RoleTask.MEMORY_SUMMARY, RoleTask.INTENT)
            or theme == "modern"
            and role in (RoleTask.INTENT, RoleTask.SOCIAL_ADJUDICATION)
        )
        if vendor is not None:
            use_ds = vendor == "deepseek"
        routes[role.value] = dict(
            provider_id="deepseek" if use_ds else "openai",
            model="deepseek-flash" if use_ds else gpt,
            max_output_tokens=3072,
        )
    ops.save_settings(
        user, dict(cloud_allowed=True, routes=routes), expected_revision=ops.settings(user)["revision"]
    )
    gateway = ModelGateway(
        secret_resolver=Keys(ops, user),
        price_resolver=PriceCatalog(),
        transports={
            ProviderKind.DEEPSEEK: Guard(ledger, httpx.AsyncHTTPTransport(retries=0), "deepseek-flash"),
            ProviderKind.OPENAI_COMPATIBLE: Guard(ledger, httpx.AsyncHTTPTransport(retries=0), gpt),
        },
    )
    app = PlayOperations(ops, gateway)
    app.ledger = ledger
    return app


def resume_fixture(line):
    """Copy the previous artificial M1 checkpoint once, including unresolved attempts."""
    old = ROOT / ".runtime/five-stage-play"
    target = D / "runs" / f"five-modern-{line}"
    for dest, source in ((target, old / "runs" / target.name), (D / "sources/modern", old / "sources/modern")):
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("world.db", "ops.db", "report.json", "base.json"):
            if not (source / name).is_file() or (dest / name).exists():
                continue
            if name.endswith(".db"):
                with readonly(source / name) as origin, closing(sqlite3.connect(dest / name)) as db:
                    origin.backup(db)
            else:
                dump(dest / name, read(source / name))


def repeat_question(theme, line, *, legacy, from_arrival=False):
    """Keep the first actual utterance and fork *before* the follow-up."""
    home = LEDGER.parent
    source = home / "continuation" if legacy else home
    if D.name in {"clarify", "anchor"} or (not legacy and D.name in {"retell", "reword"}):
        source=home/"arrival"
    if args.recheck_first:
        source = home / args.repetition
    label = f"five-{theme}-{line}" if legacy else f"month-{theme}-{line}"
    origin = source / "runs" / label
    target = D / "runs" / label
    meta_folder = D / "sources" / theme
    if (target / "report.json").exists():
        return
    data = read(origin / "report.json")
    if not data.get("finished") or len(data["answers"]) != 2:
        raise ValueError("A completed original interview is required")
    boundary = data["answers"][0]["after"]
    assert data["answers"][1]["before"] == boundary
    if from_arrival:
        boundary = data["finish_head"]
        assert data["answers"][0]["before"]==boundary
        for key in ("look","focus","follow_up","clarification","fresh_look"):
            data.pop(key,None)
    target.mkdir(parents=True, exist_ok=True)
    meta_folder.mkdir(parents=True, exist_ok=True)
    with readonly(origin / "world.db") as source_db, closing(sqlite3.connect(target / "world.db")) as copy_db:
        source_db.backup(copy_db)
    meta = dict(data["source"])
    db = Database("sqlite:///" + (target / "world.db").as_posix())
    try:
        repo = WorldRepository(db)
        user = local_identity(ROOT / ".data")
        name = "从观察前继续" if from_arrival else "从首问后继续"
        if args.recheck_first:
            name += " · " + D.name
        branch = repo.fork(user, UUID(meta["world"]), UUID(meta["branch"]), boundary, name)
        meta["branch"] = str(branch.branch_id)
    finally:
        db.dispose()
    data.update(source=meta, answers=[] if from_arrival else data["answers"][:1], finished=False)
    dump(meta_folder / "base.json", meta)
    dump(target / "report.json", data)


def snapshot(state):
    people = []
    pid = str(state["player_id"])
    entities = state["entities"]
    loc = entities[pid].get("location_id")
    for key, person in entities.items():
        if (
            key != pid
            and loc
            and person.get("location_id") == loc
            and person["kind"] in ("person", "character")
            and person.get("status") == "active"
        ):
            people.append(dict(id=key, name=person["name"]))
    return dict(
        place=entities.get(loc, {}).get("name"),
        place_id=loc,
        people=people,
        links=state.get("itinerary_route_options", []),
        routes=state.get("travel_options", []),
        **{
            k: v
            for k, v in state.items()
            if k.startswith(("scene_", "local_", "ongoing_matter", "market_offers", "visible_"))
        },
    )


async def trial(theme, line, *, replan=None, follow_up=False, clarify=False):
    label = f"five-{theme}-{line}" if args.resume_m1 else f"month-{theme}-{line}"
    folder = D / "runs" / label
    if args.retry_question:
        label = D.name + "-" + label
    elif args.interview_control or args.verify_interview:
        if not args.resume_m1:
            raise ValueError("An M1 fork is required")
        label = (args.verify_interview + "-" if args.verify_interview else "control-") + label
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
    if (
        report.get("finished")
        and (not follow_up or "follow_up" in report)
        and (not clarify or "clarification" in report)
    ):
        return
    user = local_identity(ROOT / ".data")
    ledger = Ledger(LEDGER, label)
    app = models(user, folder, ledger, theme, gpt=args.gpt, vendor=args.vendor)
    db = Database("sqlite:///" + (folder / "world.db").as_posix())
    repo = WorldRepository(db)
    worlds = WorldApplication(repo, ContentCatalog())
    wid, bid, pid = (UUID(meta[key]) for key in ("world", "branch", "player"))
    conversation = ConversationApplication(
        worlds,
        app,
        ConversationStore(app.store),
        actions=RulesActionDispatcher(
            repo,
            app,
            RuleEngine(),
            ACTION_INTENT_ADAPTER,
            RuleContext,
            open_action_adjudicator=OpenActionAdjudicator(app),
        ),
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
        if prior.get("status") == "failed":
            checkpoint = view()
            old_job = repo.read_job(user, UUID(prior["job_id"]))
            if (not args.recover_failed or route or old_job.status.value != "failed"
                or not report.get("windows") or report["windows"][-1]["head"] != checkpoint.branch.head_seq
                or int(prior["progress"]["target_tick"]) != target
                or int(prior["progress"]["committed_through_tick"]) != checkpoint.state.current_tick):
                raise RuntimeError("Inspect the failed job and unchanged checkpoint before continuing.")
            # A terminal worker job cannot be resumed. Start a new command on
            # the same head with the original absolute target and budget.
            report.setdefault("failed_jobs",{}).setdefault(key,[]).append(prior)
            del report["jobs"][key]
            prior = {}
            save()
        reason = (prior.get("authorization_boundary") or {}).get("reason_code")
        if reason in {
            "travel_not_started_before_target",
            "route_hazard",
            "travel_interrupted",
            "travel_exceeds_requested_window",
        }:
            if replan != key or not route:
                raise RuntimeError("Inspect current location and condition before choosing --replan.")
            second = key in report.get("replans", {})
            if second and (
                reason != "travel_not_started_before_target"
                or key in report.get("departures", {})
                or not args.confirm_departure
            ):
                raise RuntimeError("Another attempt requires a reviewed failure to depart.")
            available = next((e for e in get()["routes"] if e["route_id"] == route), None)
            if not available:
                raise RuntimeError("The route is no longer available here.")
            old_id = UUID(prior["job_id"])
            if repo.read_job(user, old_id).status.value == "paused":
                repo.control_job(user, old_id, "cancel")
            report.setdefault("departures" if second else "replans", {})[key] = prior
            target = view().state.current_tick + int(available["travel_ticks"])
            report.setdefault("new_destinations", {})[key] = target
            del report["jobs"][key]
            save()
            prior = {}
        target = report.get("new_destinations", {}).get(key, target)
        retry = "-replan" if key in report.get("replans", {}) else ""
        if key in report.get("departures", {}):
            retry += "-depart"
        if key in report.get("failed_jobs", {}):
            retry += "-recovery-" + str(len(report["failed_jobs"][key]))
        plan_args = (
            dict(resume_job_id=prior["job_id"], resume_paused=True)
            if prior.get("can_resume")
            else dict(
                idempotency_key=label + key + retry,
                target_tick=target,
                activity="travel" if route else None,
                route_id=route,
            )
        )
        start = time.monotonic()
        result = await advance(app, repo, user, wid, bid, None, speed="fast", depth="standard", **plan_args)
        report["jobs"][key] = result
        report.setdefault("windows", []).append(
            dict(
                name=key,
                seconds=round(time.monotonic() - start, 3),
                tick=view().state.current_tick,
                status=result["status"],
                head=view().branch.head_seq,
            )
        )
        save()
        print(label, report["windows"][-1], ledger.summary(), flush=True)
        if result["status"] != "succeeded":
            raise RuntimeError("Review the recorded authorization boundary or worker failure.")

    async def ask(key, text, person=None, *, focus=None):
        before = view()
        if args.retry_unsent and key == "press":
            if not report["answers"] or before.branch.head_seq != report["answers"][-1]["after"]:
                raise ValueError("Cannot resubmit across another committed turn")
            prior_id = uuid5(NAMESPACE_URL, "round31-" + label + key)
            with readonly(folder / "ops.db") as store:
                attempts = [
                    json.loads(x[0])
                    for x in store.execute(
                        "SELECT document FROM model_attempts WHERE json_extract(document, '$.parent_trace')=? ORDER BY started_at",
                        (str(prior_id),),
                    )
                ]
            if not attempts or attempts[-1]["status"] != "not_sent":
                raise ValueError("The last send must be known not to have left the client")
            key += "-confirmed-unsent"
        app.inspect_dialogue = True
        res = await conversation.send(
            user,
            MessageRequest(
                world_id=wid,
                branch_id=bid,
                actor_id=pid,
                session_id=uuid5(NAMESPACE_URL, label),
                request_id=uuid5(NAMESPACE_URL, "round31-" + label + key),
                expected_state_version=str(before.branch.state_version),
                mode="roleplay" if person else "ask_gm",
                text=text,
                scene_observation=None if person else {"focus_id": focus} if focus else True,
                dialogue_target_id=person,
                profile={"speed": "fast", "depth": "standard"},
            ),
        )
        if not person and view().state_hash != before.state_hash:
            raise RuntimeError("Observation changed the world")
        return dict(
            text=text,
            kind=res["kind"],
            reply=res.get("content", ""),
            tick=before.state.current_tick,
            person=person,
            before=before.branch.head_seq,
            after=view().branch.head_seq,
        )

    try:
        if clarify:
            here = get()
            person = next(
                (p for p in here["people"] if report["follow_up"]["text"].startswith(p["name"] + "，")), None
            )
            if person:
                report["clarification"] = await ask(
                    "clarify-person", person["name"] + "，最近你在忙些什么呢？", person["id"]
                )
                save()
            return
        if follow_up:
            if "fresh_look" not in report:
                report["fresh_look"] = await ask("review-look", "我停下来环顾四周，能看出什么变化吗？")
                save()
            here = get()
            changed = {row["id"] for row in (here.get("scene_revisit") or {}).get("observations", ())}
            person = next(
                (row for row in here["people"] if row["id"] in changed), next(iter(here["people"]), None)
            )
            report["follow_up"] = (
                None
                if person is None
                else await ask("review-person", person["name"] + "，你这几天做了些什么？", person["id"])
            )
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
                options = [
                    (out, back)
                    for out in start["links"]
                    for back in start["links"]
                    if out["from_place_id"] == home
                    and back["to_place_id"] == home
                    and out["to_place_id"] == back["from_place_id"]
                ]
                out, back = min(options, key=lambda pair: sum(int(x["travel_ticks"]) for x in pair))
                await job("out", meta["tick"] + int(out["travel_ticks"]), out["route_id"])
                report.setdefault("away_place", get()["place"])
                save()
                await job("daily_life", end - int(back["travel_ticks"]))
                await job("return", end, back["route_id"])
            else:
                await job("daily_life", end)
            report.update(
                finish=get(),
                finish_hash=view().state_hash,
                finish_head=view().branch.head_seq,
                tick=view().state.current_tick,
            )
            save()
        if args.observe_only:
            return
        if "look" not in report:
            # The original arrival image remains available after projection fixes.
            # Reopen at exactly that state before any interview.
            if view().branch.head_seq != report["finish_head"] or view().state_hash != report["finish_hash"]:
                raise ValueError("Opening scene changed before the first interview")
            report.setdefault("arrival_image", report["finish"])
            report["finish"] = get()
            save()
            report["look"] = await ask("look", "我停下来环顾四周，能看出什么变化吗？")
            save()
        here = report["finish"]
        matters = (here.get("scene_continuity") or {}).get("continuing_matters", [])
        if "focus" not in report and matters:
            clue = matters[0]
            report["focus"] = await ask("inspect", "我注意到这个变化，能核实什么？", focus=clue["id"])
            save()
        changed = {row["id"] for row in (here.get("scene_revisit") or {}).get("observations", ())}
        named = {row["person_id"] for row in here.get("scene_followups", ())}
        known = {row["id"] for row in start["people"]}
        # A player who stayed can still notice someone who wasn't initially here.
        order = sorted(
            here["people"], key=lambda p: (p["id"] not in changed, p["id"] not in named, p["id"] in known)
        )
        first_words = "，最近你自己在忙什么？有什么你愿意说的吗？"
        second_words = "刚才提到的事，哪些是你亲历的？你知道后来影响到谁了吗？"
        if args.retry_question:
            # Only vary the player's words on isolated copies. The person
            # still comes from the saved public scene or its actual first reply.
            if args.repetition == "alternate":
                first_words = "，你这阵子过得怎样？挑一件愿意聊的近况说说吧。"
                second_words = "你刚才说的，哪些是自己做的，哪些是听来的？后来谁受了影响，你清楚吗？"
            elif args.repetition == "retell":
                second_words = "就你刚才说的，你本人做过什么？后来还牵涉到谁，你知道吗？"
            elif args.repetition == "reword":
                second_words = "回到刚才那件事，你亲眼见到或亲手做了哪些？有没有人后来因此改了主意？"
        if order and not report["answers"]:
            # Never use the author ledger to pick an informant or give away an answer.
            person = order[0]
            report["answers"].append(
                await ask("ask", person["name"] + first_words, person["id"])
            )
            save()
        if len(report["answers"]) == 1 and report["answers"][0]["kind"] == "dialogue":
            person = next(p for p in order if p["id"] == report["answers"][0]["person"])
            report["answers"].append(
                await ask("press", second_words, person["id"])
            )
            save()
        report["finished"] = True
        save()
    finally:
        db.dispose()
        await app.gateway.aclose()
        print(label, ledger.summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    op = parser.add_mutually_exclusive_group(required=True)
    op.add_argument("--prepare", action="store_true")
    op.add_argument("--cloud", choices=THEMES)
    parser.add_argument("--line", choices=["stay", "away"], default="stay")
    parser.add_argument("--confirm-departure", action="store_true")
    parser.add_argument(
        "--replan", choices=["out", "return"], help="Confirm one fresh departure after a stopped journey"
    )
    parser.add_argument("--gpt", choices=["gpt-6-luna", "gpt-4.1-mini"], default="gpt-6-luna")
    parser.add_argument("--vendor", choices=["deepseek", "openai"])
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--retry-unsent", action="store_true")
    parser.add_argument("--recover-failed",action="store_true")
    parser.add_argument("--resume-m1", action="store_true")
    parser.add_argument("--retry-question", action="store_true")
    parser.add_argument("--recheck-first", type=int, choices=range(2, 10), help="Repeat on the exact saved first reply")
    parser.add_argument("--repetition", choices=["repeat", "recheck", "arrival", "clarify", "anchor", "alternate", "retell", "reword"], default="repeat")
    parser.add_argument("--verify-interview", choices=["verify", "scope", "voice"])
    parser.add_argument(
        "--interview-control",
        action="store_true",
        help="Use a separate fixed M1-stay fork for a changed interview pipeline",
    )
    parser.add_argument("--follow-up", action="store_true")
    parser.add_argument("--clarify", action="store_true")
    args = parser.parse_args()
    if args.recheck_first and not args.retry_question:
        parser.error("Choose an existing question repetition to recheck")
    if args.resume_m1:
        if args.cloud != "modern":
            parser.error("M1 is the urban checkpoint")
        DAYS = 7
        if (args.interview_control or args.verify_interview) and args.line != "stay":
            parser.error("The second interview requires a completed stay")
        D = LEDGER.parent / (
            args.verify_interview
            if args.verify_interview
            else "control"
            if args.interview_control
            else "continuation"
        )
        if not args.retry_question:
            resume_fixture(args.line)
    if args.retry_question:
        if not args.cloud or args.interview_control or args.verify_interview:
            parser.error("Select an existing line without control flags")
        D = LEDGER.parent / (args.repetition + str(args.recheck_first or ""))
        repeat_question(
            args.cloud, args.line, legacy=args.resume_m1,
            from_arrival=not args.recheck_first and args.repetition in {"arrival", "alternate"},
        )
    if args.prepare:
        for theme in THEMES:
            setup(theme)
    else:
        asyncio.run(
            trial(args.cloud, args.line, replan=args.replan, follow_up=args.follow_up, clarify=args.clarify)
        )
