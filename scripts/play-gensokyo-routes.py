"""Play three independent Gensokyo saves through normal player and simulation services.

All routed requests, including the simulated human player's choices, share a
single round budget. Only the player projection and earlier public responses
are passed to the player. The run directory can be resumed between turns.
"""

from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sqlite3
import time
from uuid import UUID, uuid4

from budgeted_cloud_retest import BudgetLedger
from world_engine.adapters.models.contracts import (
    ChatMessage,
    GenerationProfile,
    ModelRequest,
    RoleTask,
    SpeedProfile,
)
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import (
    ConversationApplication,
    ConversationStore,
)
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.operations import OperationsStore
from world_engine.application.recommended_world_packs import (
    GENSOKYO_COLLECTOR_ID,
    RecommendedWorldPackApplication,
)
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.world_packs import OpeningPlayerSetup
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.domain.contests import AdvanceContest, InviteContest
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".runtime/gensokyo-journeys"
ROUTES = {
    "A": (
        "scarlet-mist",
        "village-visitor",
        "阿芦",
        "我喜欢画地图，想循街坊的见闻追查红雾。出门访人、核实线索、展示或借物；我的地图可以交给信任的人。",
    ),
    "B": (
        "late-spring",
        "village-visitor",
        "阿棠",
        "我想在集市安顿，与合得来的人交朋友，无意解决异变。试着邀约三天后见面，愿为自己的失约解释；朋友外出就留信，逛市集或帮人。",
    ),
    "C": (
        "mountain-shrine",
        "food-independent",
        "山雀",
        "我是不用普通食物的妖怪，来拜山走亲访友。想把一地的见闻带去其他地方；也好奇外界手机能否用、藏书能否借和弹幕切磋的规矩。",
    ),
}
CHOICE = {
    "type": "object",
    "properties": {
        "mode": {
            "type": "string",
            "enum": ["roleplay", "action", "ask_gm", "read", "reply", "move", "option"],
        },
        "text": {"type": "string"},
        "destination": {"type": "string"},
    },
    "required": ["mode", "text", "destination"],
    "additionalProperties": False,
}


def dump(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), "utf8")
    tmp.replace(path)


def scene(worlds, scope, wid, bid, player):
    view = worlds.view_world(scope, wid, bid)
    state = view["state"]
    entities = state["entities"]
    loc = entities[str(player)]["location_id"]
    place = entities[loc]
    macro = place["components"].get("macro_state", {})
    return {
        "地点": place["name"],
        "当场": [
            e["name"]
            for e in entities.values()
            if e.get("location_id") == loc
            and e["kind"] == "character"
            and e["id"] != str(player)
            and e.get("status") == "active"
        ],
        "物件": [
            e["name"]
            for e in entities.values()
            if e["kind"] == "item" and e.get("location_id") == loc
        ],
        "出口": [r["destination_name"] for r in state.get("travel_options", [])],
        "来信": [
            {
                k: r.get(k)
                for k in (
                    "sender_name",
                    "recipient_name",
                    "text",
                    "can_read",
                    "can_reply",
                    "letter_id",
                )
            }
            for r in state.get("own_private_letters", [])
        ][-6:],
        "听闻": [r["text"] for r in macro.get("local_rumors", [])][-4:],
        "公告": [r["summary"] for r in macro.get("org_stances", [])][-3:],
        "现场选项": list(scene_buttons(state)),
    }


def scene_buttons(state):
    buttons = {
        r["title"]: UUID(r["challenge_id"])
        for r in state.get("local_challenges", [])
        if r["can_attempt_skill"] and not r.get("passed")
    }
    for contest in state.get("local_contests", []):
        pending = [
            r for r in contest["recent"] if r["status"] in {"invited", "accepted"}
        ]
        if contest["can_invite"] and not pending:
            for rival in contest["opponents"]:
                for style in contest["routines"]:
                    buttons[f"邀请{rival['name']}切磋，声明{style['title']}"] = (
                        InviteContest(
                            operation="invite",
                            definition_id=contest["definition_id"],
                            recipient_id=rival["id"],
                            routine=style["key"],
                        )
                    )
        for row in pending:
            if row.get("can_ask_npc"):
                buttons["请受邀者答复切磋邀约"] = AdvanceContest(
                    operation="ask_npc", contest_id=row["contest_id"]
                )
            if row["status"] == "accepted":
                buttons["开始双方同意的切磋"] = AdvanceContest(
                    operation="settle", contest_id=row["contest_id"]
                )
    return buttons


async def choose(app, route, number, visible, turns):
    background = ROUTES[route][3]
    history = [
        [t["day"], t["place"], t["text"], t["response"][:230]] for t in turns[-6:]
    ]
    goals = {
        "A": [
            "先看是谁留信、怎么走。",
            "带着手里的物件当面求证或展示，确认消息来自谁。",
            "找当事人，愿意才交换物件。",
            "回访之前接触的人，看看哪些事已有下文。",
        ],
        "B": [
            "找个能认识朋友的地方，别只问主持人。",
            "想和相识的人正式约三天后碰面，在路上给熟人留信。",
            "想逛别处，若错过见面，对本人解释；若原本没约成则别说自己爽约。",
            "看看这段交情留下了什么。",
        ],
        "C": [
            "想知道外界手机在这里能不能用，找个当地人问问，接受拒绝。",
            "借书或找人切磋，不替别人同意。",
            "亲自把之前了解到的具体消息带到另一处，问当地人的看法。",
            "回访去过的地方，询问近来不同的动向。",
        ],
    }
    visible = dict(
        visible,
        来信=[
            {k: v for k, v in r.items() if k != "letter_id"} for r in visible["来信"]
        ],
    )
    available_modes = ["action", "ask_gm"]
    if visible["当场"]:
        available_modes.append("roleplay")
    if visible["出口"]:
        available_modes.append("move")
    if visible["现场选项"]:
        available_modes.append("option")
    for operation in ("read", "reply"):
        if any(letter.get("can_" + operation) for letter in visible["来信"]):
            available_modes.append(operation)
    schema = {
        **CHOICE,
        "properties": {
            **CHOICE["properties"],
            "mode": {"type": "string", "enum": available_modes},
        },
    }
    req = ModelRequest(
        role_task=RoleTask.INTENT,
        profile=GenerationProfile(speed=SpeedProfile.FAST),
        messages=(
            ChatMessage(
                "system",
                "你在玩文字RPG。只凭提供的当前玩家视野与自己的经历，用第一人称作一个具体选择；不可指定别人想法或结果。自由发挥，可以拒绝。只要移动就用move并从出口原样选地名；只要对话就用roleplay并直接点名在场的一人；选action是做具体事情；read/reply限自己收到的信，reply的text就是信的正文。避免反复确认同件事，受阻换办法。尽量走访多个地点，优先承接上一次的实际后果。",
            ),
            ChatMessage(
                "user",
                json.dumps(
                    {
                        "我": background,
                        "本轮可用操作": available_modes,
                        "按钮说明": "做一个现场选项可选option，将原样选项填destination。",
                        "这段时间的兴趣": goals[route][min((number - 1) // 5, 3)],
                        "回合": number,
                        "亲眼所见": visible,
                        "我的经历": history,
                    },
                    ensure_ascii=False,
                ),
            ),
        ),
        output_schema=schema,
    )
    app.case = "player-choice"
    return (await app.generate(app.scope, req)).normalized_output


async def main(args):
    route = args.route
    chapter, profile, name, _ = ROUTES[route]
    folder = DATA / route
    folder.mkdir(parents=True, exist_ok=True)
    ledger = BudgetLedger(
        DATA / "round-budget.sqlite3",
        cap_micro_yuan=20_000_000,
        scope_name="gensokyo_three_routes",
    )
    base = runpy.run_path(str(ROOT / "scripts/evaluate-living-world-v3.py"))
    app = base["Evaluator"](
        "gensokyo-pack-route-" + route.lower(), "flash", budget_ledger=ledger
    )
    database = Database("sqlite:///" + (folder / "world.db").as_posix())
    database.create_schema()
    repo = WorldRepository(database)
    worlds = WorldApplication(repo, ContentCatalog())
    path = folder / "play.json"
    try:
        if path.exists():
            report = json.loads(path.read_text("utf8"))
        else:
            packs = RecommendedWorldPackApplication(WorldPackApplication(worlds))
            created = packs.import_world(
                app.scope,
                GENSOKYO_COLLECTOR_ID,
                "gensokyo-three-route-" + route,
                chapter,
                OpeningPlayerSetup(profile_id=profile, name=name),
            )
            archive = repo.read_world_pack_archive(
                app.scope, UUID(str(created["world_id"]))
            )
            report = {
                "route": route,
                "chapter": chapter,
                "profile": profile,
                "archive_sha256": sha256(archive).hexdigest(),
                "world_id": str(created["world_id"]),
                "branch_id": str(created["active_branch_id"]),
                "turns": [],
                "advances": [],
            }
            dump(path, report)
        wid, bid = UUID(report["world_id"]), UUID(report["branch_id"])
        head = repo.read_world(app.scope, wid, bid)
        player = head.state.player_id
        day = head.state.calendar.day_seconds
        conv = ConversationApplication(
            worlds,
            app,
            ConversationStore(OperationsStore(folder / "conversation.db")),
            actions=RulesActionDispatcher(
                repo,
                app,
                RuleEngine(),
                ACTION_INTENT_ADAPTER,
                RuleContext,
                open_action_adjudicator=OpenActionAdjudicator(app),
            ),
        )
        session = UUID(conv.default_conversation(app.scope, wid, bid)["session_id"])

        def view():
            return repo.read_world(app.scope, wid, bid)

        async def send(mode, text, **extra):
            return await conv.send(
                app.scope,
                MessageRequest(
                    request_id=uuid4(),
                    world_id=wid,
                    branch_id=bid,
                    session_id=session,
                    actor_id=player,
                    expected_state_version=str(view().branch.state_version),
                    profile={"speed": "fast", "depth": "standard"},
                    mode=mode,
                    text=text,
                    **extra,
                ),
            )

        async def play_one(manual):
            turns = report["turns"]
            number = len(turns) + 1
            before = view()
            visible = scene(worlds, app.scope, wid, bid, player)
            app.tick = before.state.current_tick
            choice = manual or await choose(app, route, number, visible, turns)
            mode, text, destination = (
                choice.get(k, "") for k in ("mode", "text", "destination")
            )
            app.case = f"{route}-turn-{number}-{mode}"
            started = time.perf_counter()
            try:
                if mode == "option":
                    option = scene_buttons(
                        worlds.view_world(app.scope, wid, bid)["state"]
                    ).get(destination)
                    if option is None:
                        result = {"content": "现场没有这个选项。"}
                    elif isinstance(option, UUID):
                        receipt = worlds.perform_challenge(
                            app.scope,
                            wid,
                            bid,
                            player,
                            option,
                            before.branch.state_version,
                            str(uuid4()),
                        )
                        result = {
                            "kind": "challenge",
                            "world_effect": True,
                            "content": destination
                            + ("：达成。" if receipt["passed"] else "：这次没有达成。"),
                        }
                    else:
                        receipt = worlds.change_contest(
                            app.scope,
                            wid,
                            bid,
                            player,
                            option,
                            before.branch.state_version,
                            str(uuid4()),
                        )
                        result = {
                            "kind": "contest",
                            "world_effect": True,
                            "content": destination + "：" + str(receipt["status"]),
                        }
                elif mode in {"read", "reply"}:
                    letter = next(
                        (r for r in reversed(visible["来信"]) if r.get("can_" + mode)),
                        None,
                    )
                    if not letter:
                        result = {"content": "收件箱里没有可以进行这项操作的信件。"}
                    else:
                        action = {
                            "kind": "async_letter",
                            "operation": mode,
                            "letter_id": letter["letter_id"],
                        }
                        if mode == "reply":
                            action["reply_text"] = text[:320]
                        draft = await send(
                            "action",
                            text,
                            scene_action=action,
                            draft={"operation": "prepare"},
                        )
                        info = draft.get("action_draft", {})
                        if info.get("can_confirm"):
                            result = await send(
                                "action",
                                "确认",
                                draft={
                                    "operation": "confirm",
                                    "revision": info["revision"],
                                    "draft_id": info["draft_id"],
                                },
                            )
                        else:
                            result = draft
                elif mode == "move" and destination not in visible["出口"]:
                    result = {"content": "地图上没有这条可走的路线。"}
                elif mode == "move":
                    from gensokyo_play_advance import advance

                    routes = worlds.view_world(app.scope, wid, bid)["state"][
                        "travel_options"
                    ]
                    edge = next(
                        r for r in routes if r["destination_name"] == destination
                    )
                    text = f"我沿眼前的路前往{destination}。"
                    trip = await advance(
                        app,
                        repo,
                        app.scope,
                        wid,
                        bid,
                        None,
                        target_tick=before.state.current_tick
                        + int(edge["travel_ticks"]),
                        activity="travel",
                        speed="fast",
                        route_id=edge["route_id"],
                        idempotency_key=f"travel-{route}-{number}",
                    )
                    report["advances"].append(trip)
                    arrived = scene(worlds, app.scope, wid, bid, player)["地点"]
                    boundary = trip.get("authorization_boundary") or {}
                    result = {
                        "kind": "travel",
                        "world_effect": view().last_seq > before.last_seq,
                        "content": f"出发后身处{arrived}。"
                        + str(
                            boundary.get("reason_code") or boundary.get("message") or ""
                        ),
                    }
                else:
                    result = await send(mode, text)
                if result.get("job_id"):
                    from gensokyo_play_advance import advance

                    # The desktop server normally services the enqueued player
                    # action in its background worker. Drive the same saved job
                    # before asking the simulated player for their next move.
                    job = await advance(
                        app,
                        repo,
                        app.scope,
                        wid,
                        bid,
                        None,
                        resume_job_id=result["job_id"],
                    )
                    report["advances"].append(job)
                    where = scene(worlds, app.scope, wid, bid, player)["地点"]
                    result = dict(
                        result,
                        content=result["content"]
                        + f" 当前进度：{job['status']}，身处{where}。",
                    )
            except Exception as exc:
                result = {
                    "kind": "error",
                    "content": str(getattr(exc, "public_message", str(exc)))[:360],
                    "error_type": type(exc).__name__,
                }
            after = view()
            events = repo.list_events(
                app.scope, wid, bid, after_seq=before.last_seq, limit=250
            ).events
            turns.append(
                {
                    "turn": number,
                    "day": round(before.state.current_tick / day, 3),
                    "tick": after.state.current_tick,
                    "choice_source": "reviewer" if manual else "simulated_player",
                    "player_wait_seconds": round(time.perf_counter() - started, 3),
                    "place": visible["地点"],
                    "view": visible,
                    "mode": mode,
                    "text": text,
                    "response": str(result.get("content", "")),
                    "kind": result.get("kind"),
                    "world_effect": result.get("world_effect"),
                    "seq": [before.last_seq, after.last_seq],
                    "events": [e.type for e in events],
                }
            )
            dump(path, report)
            print(
                route,
                number,
                visible["地点"],
                text[:45],
                str(result.get("content", ""))[:60],
                flush=True,
            )

        manual = (
            {"mode": args.mode, "text": args.text, "destination": args.destination}
            if args.text
            else None
        )
        for _ in range(len(report["turns"]), args.turns):
            await play_one(manual)
            manual = None
        if args.day is not None and view().state.current_tick < args.day * day:
            from gensokyo_play_advance import advance

            app.case = f"{route}-advance-day-{args.day}"
            prior = next(
                (
                    r
                    for r in reversed(report["advances"])
                    if r["progress"]["target_tick"] == args.day * day
                    and r.get("status")
                    in {"paused", "queued", "running", "waiting_input"}
                ),
                None,
            )
            result = await advance(
                app,
                repo,
                app.scope,
                wid,
                bid,
                None,
                target_day=args.day,
                speed="fast",
                resume_job_id=prior["resume_token"] if prior else None,
                resume_paused=bool(prior),
                idempotency_key=f"{route}-day-{args.day}",
                activity="wait" if route == "B" else None,
                commitment_conflict_preference=(
                    "remind" if args.day <= 5 else "allow_miss"
                )
                if route == "B"
                else None,
            )
            report["advances"].append(result)
        final = view()
        report["end_tick"] = final.state.current_tick
        report["day_seconds"] = day
        report["end_seq"] = final.last_seq
        report["state_hash"] = final.state_hash
        report["replay_matches"] = (
            repo.replay(app.scope, wid, bid, from_genesis=True).state_hash
            == final.state_hash
        )
        dump(path, report)
        print(
            route,
            "tick",
            report["end_tick"],
            "sequence",
            final.last_seq,
            "replay",
            report["replay_matches"],
            flush=True,
        )
    finally:
        database.dispose()
        await app.gateway.aclose()
        await app.inner.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=list(ROUTES))
    parser.add_argument(
        "--turns", type=int, default=0, help="Total turns including previous sessions"
    )
    parser.add_argument(
        "--day", type=int, help="Advance to this absolute day after these turns"
    )
    parser.add_argument(
        "--mode", choices=CHOICE["properties"]["mode"]["enum"], default="roleplay"
    )
    parser.add_argument("--text", help="Use the reviewer's own words for the next turn")
    parser.add_argument(
        "--destination", default="", help="Visible route name for a manual move"
    )
    args = parser.parse_args()
    if not args.text and args.destination and args.mode == "move":
        args.text = f"我沿眼前的路前往{args.destination}。"
    folder = DATA / args.route
    folder.mkdir(parents=True, exist_ok=True)
    # A crashed runner releases its SQLite lock without deleting user progress.
    lock = sqlite3.connect(folder / "runner-lock.sqlite3", timeout=0)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            parser.exit(1, "该路线已有试玩程序在运行，请等待当前作业完成。\n")
        asyncio.run(main(args))
    finally:
        lock.close()
