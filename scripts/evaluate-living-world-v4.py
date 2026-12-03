"""Run synthetic V4 acceptance saves against one persistent, independent CNY 20 budget."""
import argparse
import asyncio
import json
import runpy
from pathlib import Path

from world_engine.domain.models import WorldEntity
from world_engine.domain.macro_evolution import MacroProgressClock, MacroStateComponent
from v3_commitment_evaluation import evaluate_commitment_scenarios
from budgeted_cloud_retest import BudgetLedger

base = runpy.run_path(str(Path(__file__).with_name("evaluate-living-world-v3.py")))


def opening(theme):
    state, cast = base["opening"](theme)
    sites = base["SETTINGS"][theme][0]
    entities = dict(state.entities)
    for name, org, title, consequence in zip(
        sites, ("街景档案协会", "公共阅览室理事会", "巴士修造合作社"),
        ("底片档案整理", "夜班借阅窗口讨论", "修理棚工时调查"),
        ("新增档案可供查阅", "理事会需要决定如何回应夜间读者", "工时调查资料可供公开讨论"), strict=True
    ):
        place_id = base["ident"](theme + name)
        org_id = base["ident"](theme + org)
        entities[org_id] = WorldEntity(id=org_id, kind="organization", name=org, location_id=place_id)
        place = entities[place_id]
        clock = MacroProgressClock(clock_id=base["ident"](title), title=title, category="culture_and_ideology",
                                  progress=3, segments=6, consequence_summary=consequence)
        macro = MacroStateComponent.model_validate(place.components["macro_state"]).model_copy(
            update={"clocks": (clock,), "public_clock_ids": (clock.clock_id,)}
        )
        entities[place_id] = place.model_copy(update={"components": {**place.components, "macro_state":macro.model_dump(mode="json")}})
    return state.model_copy(update={"entities": entities}), cast


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=["world","artifact","letter","letter-followup","dialogue","commitments","cache"])
    parser.add_argument("--label", required=True)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--resume-rule-pause", action="store_true", help="Resume an existing rule interruption after fixing its cause")
    args = parser.parse_args()
    if not args.label.startswith("v4-") or not args.label.replace("-", "").isalnum():
        parser.error("Use a distinct v4- label")
    ledger = BudgetLedger(base["ROOT"] / ".runtime/v4-cloud-evaluation/total.sqlite3",
                          cap_micro_yuan=20_000_000, scope_name="living_world_v4")
    app = base["Evaluator"](args.label, "flash", budget_ledger=ledger)
    # Record start/end budget on each invocation, including incomplete or recovered runs.
    base["emit"](app.folder / "budget.jsonl", {"phase":"start","task":args.task, **app.ledger.summary()})
    app.case = args.task
    (app.folder/"scenario.json").write_text(json.dumps({"theme":"city", "routing":"flash"}),encoding="utf8")
    try:
        if args.task == "world":
            await app.world("city", args.days, opening_factory=opening, resume_rule_pause=args.resume_rule_pause)
        elif args.task == "commitments":
            await evaluate_commitment_scenarios(app, "city")
        elif args.task == "cache":
            from v4_commitment_cache_receipt_retest import run
            report = await run(app)
            if report["status"] != "completed":
                raise RuntimeError("Cache probe did not complete both decisions; inspect its receipts")
        else:
            import importlib
            probe = importlib.import_module("v4_" + args.task.replace("-", "_") + "_probe")
            result = await probe.run(app)
            if isinstance(result, dict) and result.get("status") == "failed":
                raise RuntimeError(f"{args.task} probe stopped at {result.get('stage')}; inspect the saved receipts")
    finally:
        await app.gateway.aclose()
        await app.inner.aclose()
        base["emit"](app.folder / "budget.jsonl", {"phase":"end","task":args.task, **app.ledger.summary()})
        print(json.dumps(app.ledger.summary()))


if __name__ == "__main__":
    asyncio.run(main())
