"""Compare fresh-world supply-choice priority policies using aggregate data only.

Run from the project root with the supported runtime::

    .runtime/venv313/Scripts/python.exe -B scripts/check-supply-priority.py

The disabled-policy rows are an in-memory counterfactual over the same fresh
world. They remove only ``npc_need_supply_priority_v1``; no state is saved and
no model provider is called.
"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import sys
from uuid import UUID


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT_ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from world_engine.content import ContentCatalog
from world_engine.domain.npc_goal_completion import build_npc_goal_ignition_candidates
from world_engine.domain.npc_personal_initiative import (
    NPC_NEED_SUPPLY_PRIORITY_POLICY,
    npc_need_supply_forecasts,
    npc_need_supply_goals,
)


PACK_ID = "modern_city"
PACK_VERSION = "2.18.0"
WORLD_NAME = "初来街区"
PLAYER_NAME = "林禾"
SEEDS = (1, 40837)
EXPECTED_NPC_COUNT = 272


def _top_candidate_type(goal, supply_goal_ids: set[UUID]) -> str:
    if goal.id in supply_goal_ids:
        return "supply"
    if not goal.conditions:
        return "condition:none"
    capabilities = sorted({row.capability_id for row in goal.conditions if row.capability_id})
    if capabilities:
        return "action:" + "+".join(capabilities)
    kinds = sorted({row.kind for row in goal.conditions})
    return "condition:" + "+".join(kinds)


def _measure(state, actor_ids: tuple[UUID, ...], *, priority_enabled: bool) -> dict[str, object]:
    metadata = dict(state.metadata)
    if priority_enabled:
        metadata[NPC_NEED_SUPPLY_PRIORITY_POLICY] = True
    else:
        metadata.pop(NPC_NEED_SUPPLY_PRIORITY_POLICY, None)
    measured_state = state.model_copy(update={"metadata": metadata})

    actors_with_forecast = 0
    supply_top_count = 0
    top_types: Counter[str] = Counter()
    choice_context: Counter[str] = Counter()
    for actor_id in actor_ids:
        if npc_need_supply_forecasts(measured_state, actor_id):
            actors_with_forecast += 1

        supply_goals = npc_need_supply_goals(measured_state, actor_id)
        supply_goal_ids = {goal.id for goal in supply_goals}
        candidates = build_npc_goal_ignition_candidates(
            measured_state,
            actor_id,
            allow_goal_less=True,
            limit=8,
        )
        current = any(goal.owner_id == actor_id and goal.status == "active" and goal.conditions
                      for goal in measured_state.goals)
        if not candidates:
            choice_context["no_new_offer_with_existing_goal" if current else "no_offer_or_concrete_goal"] += 1
        elif all(g.id in supply_goal_ids for g in candidates):
            choice_context["only_supply_with_existing_goal" if current else "only_supply_no_other_goal"] += 1
        elif any(g.id in supply_goal_ids for g in candidates):
            choice_context["mixed"] += 1
        else:
            choice_context["non_supply_only"] += 1
        top = candidates[0] if candidates else None
        if top is None:
            top_types["none"] += 1
        else:
            top_type = _top_candidate_type(top, supply_goal_ids)
            top_types[top_type] += 1
            if top_type == "supply":
                supply_top_count += 1

    return {
        "priority_policy": "enabled" if priority_enabled else "legacy_default",
        "npc_need_supply_priority_v1": priority_enabled,
        "people_with_supply_forecast": actors_with_forecast,
        "people_with_supply_as_top_candidate": supply_top_count,
        "top_candidate_type_distribution": dict(sorted(top_types.items())),
        "distribution_total": sum(top_types.values()),
        "candidate_context": dict(sorted(choice_context.items())),
    }


def main() -> None:
    results = []
    for seed in SEEDS:
        draft = ContentCatalog().build_world(
            PACK_ID,
            WORLD_NAME,
            PLAYER_NAME,
            seed=seed,
            pack_version=PACK_VERSION,
        )
        state = draft.state
        content_index = state.metadata["content_index"]
        actor_ids = tuple(sorted({
            UUID(value)
            for value in (*content_index["key_npc_ids"], *content_index["other_resident_ids"])
        }, key=str))
        if len(actor_ids) != EXPECTED_NPC_COUNT:
            raise RuntimeError(
                f"expected {EXPECTED_NPC_COUNT} indexed NPCs for seed {seed}, found {len(actor_ids)}"
            )
        if state.metadata.get(NPC_NEED_SUPPLY_PRIORITY_POLICY) is not True:
            raise RuntimeError("the fresh 2.18.0 modern-city world must enable supply priority")

        results.append({
            "seed": seed,
            "world_name": WORLD_NAME,
            "player_name": PLAYER_NAME,
            "pack_id": PACK_ID,
            "pack_version": PACK_VERSION,
            "people_count": len(actor_ids),
            "comparisons": [
                _measure(state, actor_ids, priority_enabled=True),
                _measure(state, actor_ids, priority_enabled=False),
            ],
        })

    print(json.dumps({
        "schema_version": 1,
        "method": "fresh 2.18.0 modern_city world (world_name=初来街区, player_name=林禾); toggle only npc_need_supply_priority_v1 in memory",
        "highest_candidate": "first item returned by build_npc_goal_ignition_candidates(limit=8)",
        "results": results,
    }, ensure_ascii=True, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()