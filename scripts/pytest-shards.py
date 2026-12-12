"""Partition pytest's actual collection, including root-level and newly added tests."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

import pytest

# Relative scheduling weights from the Windows acceptance run. They affect order
# and distribution only. Unlisted files are always included.
SLOW = {
    'test_gensokyo_live_play.py': 350,
    'test_npc_plan_backup_replay.py': 210,
    'test_npc_exploration_leased_flow.py': 190,
    'test_gensokyo_world_pack.py': 130,
    'test_modern_opening_goal.py': 120,
    'test_routine_opening_packs.py': 90,
    'test_npc_plan_validation.py': 85,
    'test_gensokyo_disciplines.py': 80,
    'test_npc_speech_leased_flow.py': 60,
    'test_npc_private_gift_plan_commit.py': 55,
    'test_event_payload_storage.py': 50,
}


def partition(nodes: list[str], count: int) -> list[list[str]]:
    if count <= 0 or not nodes or len(set(nodes)) != len(nodes):
        raise ValueError("Expected a nonempty unique collection and a positive shard count")
    suites = defaultdict(list)
    for node in nodes:
        suites[node.partition("::")[0]].append(node)
    loads = [0] * count
    shards = [[] for _ in loads]

    def weight(path):
        return SLOW.get(Path(path).name, 2 + len(suites[path]) / 3)

    for path in sorted(suites, key=lambda path: (-weight(path), path)):
        index = min(range(count), key=loads.__getitem__)
        shards[index].extend(suites[path])
        loads[index] += weight(path)
    if Counter(node for group in shards for node in group) != Counter(nodes) or not all(shards):
        raise RuntimeError("Missing, duplicate or empty test shard")
    return shards


class Selection:
    def __init__(self, index: int, count: int, output: Path):
        self.index, self.count, self.output = index, count, output
        self.remaining = set()

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        nodes = [x.nodeid for x in items]
        groups = partition(nodes, self.count)
        digest = hashlib.sha256(json.dumps(sorted(nodes)).encode()).hexdigest()
        chosen = groups[self.index]
        self.remaining = set(chosen)
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text(json.dumps({"all": len(nodes), "sha256": digest,
            "groups": [len(g) for g in groups], "selected": chosen}, indent=2), "utf8")
        by_id = {x.nodeid: x for x in items}
        config.hook.pytest_deselected(items=[x for x in items if x.nodeid not in self.remaining])
        items[:] = [by_id[key] for key in chosen]
        print(f"Full collection {len(nodes)} nodes, SHA256 {digest}. Shards {[len(g) for g in groups]}", flush=True)

    def pytest_runtest_logfinish(self, nodeid, location):
        self.remaining.discard(nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        if session.config.option.collectonly:
            return
        if self.remaining:
            print("Incomplete nodes:", sorted(self.remaining), flush=True)
            if exitstatus == 0:
                session.exitstatus = 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--count", type=int, required=True)
    p.add_argument("--collect-only", action="store_true")
    args, extra = p.parse_known_args()
    if not 0 <= args.index < args.count:
        p.error("Invalid zero-based shard index")
    if sys.version_info[:2] != (3, 13):
        p.error("Use the project Python 3.13 environment")
    import sqlite3
    if sqlite3.sqlite_version_info < (3, 51, 3):
        p.error("SQLite 3.51.3 or later is required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    target = Path(".runtime") / "ci" / f"shard-{args.index}.json"
    plugin = Selection(args.index, args.count, target)
    opts = ["--collect-only", "-q"] if args.collect_only else ["-v", "--durations=25", "--tb=short"]
    return pytest.main([*opts, *extra], plugins=[plugin])


if __name__ == "__main__":
    raise SystemExit(main())
