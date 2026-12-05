"""Replay case-specific player inputs on isolated copies of the three original saves.

The input databases are opened read-only. Reusing a label continues its own
copy. Each cloud request uses the same guarded budget for this retest round.
"""

from contextlib import closing
import argparse
import asyncio
import gzip
import json
from pathlib import Path
import runpy
import sqlite3
from time import monotonic
from uuid import UUID, uuid4

from budgeted_cloud_retest import BudgetLedger
from gensokyo_play_advance import advance
from world_engine.api.contracts import MessageRequest
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import (
    ConversationApplication,
    ConversationStore,
)
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.operations import OperationsStore
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".runtime/old-save-followups"
ORIGINAL = ROOT / ".runtime/gensokyo-journeys"
EVIDENCE = ROOT / "docs/development/evidence/gensokyo-pack-playtest"


def backup(source, destination):
    temp = destination.with_suffix(".copying")
    with (
        closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(temp)) as local,
    ):
        original.backup(local)
    temp.replace(destination)


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
    temp.replace(path)


async def run(args):
    if args.trial < 1:
        raise ValueError("Trial number must be positive")
    label = args.label if args.trial == 1 else f"{args.label}-{args.trial}"
    revisit = args.label in {"intervene", "away"}
    work = ROOT / ".runtime/revisit-comparison" if revisit else WORK
    folder = work / label
    folder.mkdir(parents=True, exist_ok=True)
    with gzip.open(
        EVIDENCE / f"route-{args.route.lower()}.json.gz", "rt", encoding="utf8"
    ) as stream:
        source = json.load(stream)
    for name in ("world.db", "conversation.db"):
        if not (folder / name).exists():
            backup(ORIGINAL / args.route / name, folder / name)
    ledger = BudgetLedger(
        work / "budget.sqlite3",
        cap_micro_yuan=20_000_000,
        scope_name="revisit_comparison" if revisit else "old_save_followups",
    )
    evaluator = runpy.run_path(str(ROOT / "scripts/evaluate-living-world-v3.py"))[
        "Evaluator"
    ]
    app = evaluator("old-save-" + label, "flash", budget_ledger=ledger)
    app.case = label
    database = Database("sqlite:///" + (folder / "world.db").as_posix())
    try:
        repo = WorldRepository(database)
        worlds = WorldApplication(repo, ContentCatalog())
        wid = UUID(source["world_id"])
        original_bid = UUID(source["branch_id"])
        path = folder / "result.json"
        if path.exists():
            result = json.loads(path.read_text("utf8"))
            if result["source_route"] != args.route or result["fork_seq"] != args.seq:
                raise ValueError("Label belongs to a different original checkpoint")
            bid = UUID(result["branch_id"])
        else:
            original_head = repo.read_world(app.scope, wid, original_bid)
            if original_head.state_hash != source["state_hash"]:
                raise ValueError(
                    "Original save hash does not match the published evidence"
                )
            bid = (
                repo.fork(app.scope, wid, original_bid, args.seq, args.label).branch_id
                if args.seq is not None
                else original_bid
            )
            initial = repo.read_world(app.scope, wid, bid)
            result = {
                "source_route": args.route,
                "original_end_hash": source["state_hash"],
                "fork_seq": args.seq,
                "branch_id": str(bid),
                "initial_hash": initial.state_hash,
                "initial_seq": initial.last_seq,
                "initial_tick": initial.state.current_tick,
                "observations": [],
            }
            save(path, result)
        before = repo.read_world(app.scope, wid, bid)
        app.tick = before.state.current_tick
        player = before.state.player_id
        started = monotonic()
        def player_scene():
            return worlds.view_world(app.scope, wid, bid)["state"]

        if args.ask_topic:
            topic = next(row for row in player_scene()["scene_followups"] if row["id"] == args.ask_topic)
            args.text = topic["question"]
        if args.text:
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
            view = player_scene()
            session = UUID(conv.default_conversation(app.scope, wid, bid)["session_id"])
            reply = await conv.send(
                app.scope,
                MessageRequest(
                    request_id=uuid4(),
                    world_id=wid,
                    branch_id=bid,
                    session_id=session,
                    actor_id=player,
                    expected_state_version=str(before.branch.state_version),
                    profile={"speed": "fast", "depth": "standard"},
                    mode="roleplay",
                    text=args.text,
                ),
            )
            observation = {
                "input": args.text,
                **({"scene_topic_id": args.ask_topic} if args.ask_topic else {}),
                "reply": reply.get("content"),
                "kind": reply.get("kind"),
                "navigation_guidance": reply.get("navigation_guidance"),
                "player_visible_routes": [
                    r["destination_name"] for r in view.get("travel_options", [])
                ],
            }
        elif args.day is not None or args.until_tick is not None or args.go:
            route_id = None
            target_tick = args.until_tick
            if args.go:
                options = worlds.view_world(app.scope, wid, bid)["state"][
                    "travel_options"
                ]
                edge = next(r for r in options if r["destination_name"] == args.go)
                route_id = edge["route_id"]
                target_tick = before.state.current_tick + int(edge["travel_ticks"])
            job = await advance(
                app,
                repo,
                app.scope,
                wid,
                bid,
                None,
                target_day=args.day,
                target_tick=target_tick,
                speed="fast",
                activity="travel" if args.go else None,
                route_id=route_id,
                idempotency_key=f"{args.label}-{args.day or args.go or args.until_tick}",
                resume_job_id=args.resume,
                resume_paused=bool(args.resume),
            )
            observation = {"destination": args.go, "simulation": job}
        elif args.verify:
            replay = repo.replay(app.scope, wid, bid, from_genesis=True)
            if replay.state_hash != before.state_hash:
                raise ValueError("Replay hash differs from the stored snapshot")
            observation = {"replay_matches": True, "state_hash": replay.state_hash}
        else:
            observation = {"initialized": True}
        after = repo.read_world(app.scope, wid, bid)
        if revisit:
            view = player_scene()
            location_id = str(after.state.entities[player].location_id)
            local_state = view["entities"].get(location_id, {}).get("components", {}).get("macro_state", {})
            observation["visible_scene"] = {
                "people": [row["name"] for row in view["entities"].values()
                           if row.get("kind") in {"character", "person"} and row.get("location_id") == location_id
                           and str(row.get("id")) != str(player)],
                "followups": view.get("scene_followups", []),
                "revisit": view.get("scene_revisit"),
                "exits": [row["destination_name"] for row in view.get("travel_options", [])],
                "local_rumors": local_state.get("local_rumors", []),
                "posted_stances": local_state.get("org_stances", []),
            }
            observation["wall_seconds"] = round(monotonic() - started, 2)
        observation.update(
            seq_before=before.last_seq,
            seq_after=after.last_seq,
            tick=after.state.current_tick,
            location=after.state.entities[player].location_id
            and after.state.entities[after.state.entities[player].location_id].name,
        )
        result["observations"].append(observation)
        result.update(
            end_hash=after.state_hash,
            end_seq=after.last_seq,
            end_tick=after.state.current_tick,
        )
        save(path, result)
        print(str(observation)[:1300], flush=True)
    finally:
        database.dispose()
        await app.gateway.aclose()
        await app.inner.aclose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("route", choices=list("ABC"))
    p.add_argument(
        "label", choices=["mist-control", "chronology", "directions", "mail", "intervene", "away"]
    )
    p.add_argument("--seq", type=int)
    p.add_argument("--trial", type=int, default=1, help="Use a fresh copy for an independent repeat")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--text")
    mode.add_argument("--ask-topic", help="Send the editable question from a currently visible scene topic")
    mode.add_argument("--day", type=int)
    mode.add_argument("--until-tick", type=int, help="Compare branches at exactly the same world time")
    mode.add_argument("--go")
    mode.add_argument("--verify", action="store_true")
    p.add_argument("--resume")
    asyncio.run(run(p.parse_args()))
