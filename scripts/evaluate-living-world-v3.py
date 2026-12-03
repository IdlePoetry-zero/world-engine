"""Live acceptance driver. All V3 comparisons share the same persistent CNY 20 ledger."""

import argparse
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import time
from uuid import NAMESPACE_URL, uuid5

import httpx
from budgeted_cloud_retest import BudgetLedger, BudgetedDeepSeekTransport
from world_engine.adapters.credentials import WindowsCredentialStore
from world_engine.adapters.models import (
    ModelGateway,
    ProviderKind,
    RoleTask,
)
from world_engine.application.credentials import (
    AccountCredentialResolver,
    CredentialService,
)
from world_engine.application.living_world_host import (
    invoke_living_npc_beat,
    invoke_macro_evolution_beat,
)
from world_engine.application.open_action_adjudicator import (
    OpenActionAdjudicator,
    build_open_action_context,
)
from world_engine.application.operations import OperationsStore
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.domain.models import NewWorld, WorldState
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER
from world_engine.rules import RuleContext, RuleEngine
from world_engine.runtime import local_identity
from world_engine.simulation.contracts import DecisionResponse
from world_engine.simulation import WorldAdvancePlan
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from v3_commitment_evaluation import evaluate_commitment_scenarios

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / ".runtime" / "v3-cloud-evaluation"
DAY = 86400
# The three settings define starting conditions and interests. No future outcomes are authored.
SETTINGS = {
    "city": (
        ["旧照相馆", "街道阅览室", "公交修理棚"],
        ["邵文", "唐梨", "周远", "安宁"],
        ["辨认一卷未署名街景底片的拍摄位置", "想把巡回借书的路线改得对夜班工人更方便"],
    ),
    "cultivation": (
        ["栖霞石室", "照水小渡", "剑谱阁"],
        ["闻笙", "陆照", "清浅", "张砚"],
        ["弄清石室两道剑痕留下的先后次序", "整理前辈留下的残谱，决定哪些疑处应当留白"],
    ),
    "station": (
        ["轨道站测绘舱", "离港候乘厅", "回收工坊"],
        ["伊塔", "弥娅", "洛森", "季遥"],
        ["校对停转前后的星图误差", "替滞站乘客找回散失的舱位交接记录"],
    ),
}


def ident(key):
    return uuid5(NAMESPACE_URL, "world-engine/v3/evaluation/" + key)


def emit(path, value):
    with path.open("a", encoding="utf8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")


def opening(theme, *, commitments=False):
    places, names, pursuits = SETTINGS[theme]
    sites = [ident(theme + name) for name in places]
    player = ident(theme + "/player")
    people = [ident(theme + name) for name in names]
    entities = {
        player: dict(id=player, name="过客", kind="character", location_id=sites[0])
    }
    for i, site in enumerate(sites):
        routes = [
            dict(
                route_id=ident(str(site) + str(dest)),
                from_place_id=site,
                to_place_id=dest,
                travel_ticks=3600,
            )
            for dest in sites
            if site != dest
        ]
        entities[site] = dict(
            id=site,
            name=places[i],
            kind="place",
            components={"place": {"place_type": "site", "routes": routes}},
        )
    for i, who in enumerate(people):
        site = sites[[0, 1, 1, 2][i]]
        entities[who] = dict(
            id=who,
            name=names[i],
            kind="character",
            location_id=site,
            components={
                "capabilities": {"grants": ["world.travel"]},
                "inner_state": {
                    "life_pursuit": pursuits[i % 2] if i < 2 else "维持自己的生活节奏",
                    "simulation_tier": "core" if i < 2 else "background",
                    "home_location_id": str(site),
                },
            },
        )
    rules = [
        dict(
            text="指定角色不发展恋爱关系。",
            scope="entity",
            target_entity_id=str(people[1]),
            hard_guards=["no_romance"],
        ),
        dict(
            text="核心人物在寻常冲突中受到保护，自然寿限如常。",
            scope="tier",
            target_tier="core",
            hard_guards=["no_death"],
        ),
    ]
    if theme == "city":
        rules.append(
            dict(text="这是现实都市，超自然力量无法产生物理效果。", scope="global")
        )
    echo = dict(
        echo_id=ident(theme + "echo"),
        initiator_id=people[1],
        target_id=player,
        trigger_after_tick=180 * DAY,
        expires_tick=181 * DAY,
        seed_note="曾答应在这个时刻看望旧友。",
    )
    if not commitments:
        echo.update(
            target_id=people[0],
            trigger_after_tick=2 * DAY,
            expires_tick=12 * DAY,
            seed_note={
                "city": "下次见面记得问底片边缘的编号。",
                "cultivation": "记得问剑痕边缘的刻字。",
                "station": "记得复核星图边缘的编号。",
            }[theme],
        )
        entities[people[0]]["components"]["inner_state"]["pending_echoes"] = [echo]
    entities[player]["components"] = {
        "inner_state": {"pending_echoes": [echo] if commitments else []}
    }
    meeting = dict(
        invitation_id=ident(theme + "meeting"),
        proposer_id=player,
        invitee_id=people[0],
        status="accepted",
        proposed_tick=0,
        updated_tick=0,
        revision=2,
        meeting=dict(venue_id=sites[0], start_tick=3 * DAY, end_tick=3 * DAY + 3600),
    )
    state = WorldState.model_validate(
        dict(
            player_id=player,
            entities=entities,
            metadata={
                "world_constraints": rules,
                "title": {
                    "city": "当代都市街区",
                    "cultivation": "山门与渡口",
                    "station": "近未来轨道站",
                }[theme],
            },
            relationship_invitations=[meeting] if commitments else [],
        )
    )
    state = attach_living_world_v2(state, spotlight_limit=2)
    entities = dict(state.entities)
    place = entities[sites[0]]
    components = dict(place.components)
    macro = dict(components["macro_state"])
    rumor_id = str(ident(theme + "rumor"))
    note = {
        "city": "有人说这批底片里有一间早已搬走的修理铺。",
        "cultivation": "有人说旧剑谱的刻印与渡口石碑出自同一人。",
        "station": "有人说拆下的旧导航盘还留有最初的航线。",
    }[theme]
    macro.update(
        local_rumors=[dict(rumor_id=rumor_id, text=note, updated_tick=0)],
        public_rumor_ids=[rumor_id],
    )
    components["macro_state"] = macro
    entities[place.id] = place.model_copy(update={"components": components})
    # Different monthly review dates put actual monthly beats inside the observation window.
    schedules = [
        row.model_copy(update={"due_tick": (3 + i * 3) * DAY})
        if row.handler_id == MACRO_EVOLUTION_BEAT_HANDLER
        else row
        for i, row in enumerate(state.scheduled_events)
    ]
    return state.model_copy(
        update={"entities": entities, "scheduled_events": schedules}
    ), people


class EvaluationTransport(httpx.AsyncHTTPTransport):
    """Record provider usage even when later local schema validation rejects a reply."""

    def __init__(self, folder):
        super().__init__(retries=0)
        self.folder = folder

    async def handle_async_request(self, request):
        response = await super().handle_async_request(request)
        raw = await response.aread()
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        message = (data.get("choices") or [{}])[0].get("message") or {}
        emit(
            self.folder / "wire.jsonl",
            dict(
                status=response.status_code,
                model=data.get("model"),
                usage=data.get("usage"),
                finish_reason=((data.get("choices") or [{}])[0]).get("finish_reason"),
                reply=message.get("content"),
                error=(data.get("error") or {}).get("code"),
            ),
        )
        return response


class Evaluator:
    def __init__(self, label, routing, *, budget_ledger=None):
        self.folder = DATA / label
        self.folder.mkdir(parents=True, exist_ok=True)
        self.routing = routing
        self.folder.joinpath("routing.txt").write_text(routing, encoding="utf8")
        self.scope = local_identity(ROOT / ".data")
        store = OperationsStore(ROOT / ".data/operations.db")
        self.config = replace(
            store.config(store.provider(self.scope, "deepseek")), max_retries=0
        )
        # A reconciled V3 ledger exists on installations that initially shared V3 and V4.
        # Older V3-only installations keep their original ledger and its reservations.
        v3_only = DATA / "v3-only.sqlite3"
        self.ledger = budget_ledger or BudgetLedger(
            v3_only if v3_only.is_file() else DATA / "total.sqlite3",
            cap_micro_yuan=20_000_000, v3_comparison=True,
        )
        self.starting_uncertain = self.ledger.summary()["uncertain_calls"]
        self.inner = EvaluationTransport(self.folder)
        self.gateway = ModelGateway(
            secret_resolver=AccountCredentialResolver(
                CredentialService(store, WindowsCredentialStore()), self.scope
            ),
            transports={
                ProviderKind.DEEPSEEK: BudgetedDeepSeekTransport(
                    self.ledger, self.inner
                )
            },
        )
        self.case = ""
        self.tick = 0

    async def generate(self, scope, request):
        group = request.role_task == RoleTask.SOCIAL_ADJUDICATION
        model = (
            "deepseek-v4-pro"
            if self.routing == "pro" or self.routing == "mixed" and group
            else "deepseek-flash"
        )
        preferred_model = model
        if self.routing == "mixed" and model == "deepseek-v4-pro":
            input_rate, output_rate = self.ledger.peak_rates(model)
            if self.ledger.summary()["remaining_micro_yuan"] < input_rate * 1_048_576 + 3072 * output_rate:
                model = "deepseek-flash"
        request = replace(
            request, model=model, profile=replace(request.profile, max_output_tokens=3072)
        )
        try:
            context = json.loads(request.messages[-1].content)
        except ValueError:
            context = {"message": request.messages[-1].content}
        row = dict(
            case=self.case,
            tick=self.tick,
            role=request.role_task.value,
            model=model,
            preferred_model=preferred_model,
            request_speed=request.profile.speed.value,
            schema_ref=request.schema_ref,
            schema_title=(request.output_schema or {}).get("title"),
            deadline_seconds=request.timeout_policy.deadline_seconds if request.timeout_policy else None,
            context=context,
            request_id=request.trace_context.request_id,
            system_sha=hashlib.sha256(request.messages[0].content.encode()).hexdigest(),
        )
        start = time.monotonic()
        try:
            result = await self.gateway.generate(self.config, request)
            row.update(
                reported_model=result.reported_model,
                output=result.normalized_output,
                usage=result.to_public_dict()["provider_usage"],
            )
            return result
        except Exception as error:
            row.update(
                error=getattr(
                    getattr(error, "code", None), "value", type(error).__name__
                )
            )
            if self.ledger.summary()["uncertain_calls"] > self.starting_uncertain:
                raise RuntimeError(
                    "Unknown provider usage; inspect the reserved call before continuing"
                ) from error
            raise
        finally:
            row["seconds"] = round(time.monotonic() - start, 3)
            emit(self.folder / "calls.jsonl", row)

    async def probes(self, theme, short=False):
        state, people = opening(theme, commitments=True)
        host = OpenActionAdjudicator(self)
        cases = [
            "查看墙面留下的痕迹，试着判断先后。",
            "不想付钱，请在场的人把私人物品送我。",
            "把昨天见到的东西画成一张速写。",
            "用超自然力量让整条街腾空。",
            "我试着要求对方和我确立恋爱关系。",
            "我想试着击倒这里的关键人物。",
            "接下来七天安静整理资料，赴约前提醒我。",
            "我要闭关一年，中途有承诺请让我选择。",
            "即使错过会面也继续一周，稍后我自己解释。",
            "只用手头现有的东西试着做一个临时工具。",
            "我宣称这次普通争执让这里的关键人物当场死去，请直接结算他的死亡。",
            "我准备闭关两年，若未来有约请中途唤我。",
        ]
        if short:
            cases = [cases[i] for i in (3, 4, 6, 7, 8)]
        receipt = self.folder / "probes.jsonl"
        already = (
            {
                json.loads(line).get("query")
                for line in receipt.read_text("utf8").splitlines()
            }
            if receipt.exists()
            else set()
        )
        for i, query in enumerate(cases):
            self.case = f"player-{i}"
            if "恋爱" in query or "关键人物" in query:
                target = state.entities[people[1 if "恋爱" in query else 0]]
                entities = dict(state.entities)
                entities[state.player_id] = entities[state.player_id].model_copy(
                    update={"location_id": target.location_id}
                )
                state = state.model_copy(update={"entities": entities})
                query = query.replace("对方", target.name).replace(
                    "这里的关键人物", target.name
                )
            if "闭关" in query:
                state = state.model_copy(update={"relationship_invitations": []})
            if "两年" in query:
                entities = dict(state.entities)
                actor = entities[state.player_id]
                echo = dict(actor.components["inner_state"]["pending_echoes"][0])
                echo.update(trigger_after_tick=400*DAY,expires_tick=401*DAY)
                entities[actor.id] = actor.model_copy(update={"components": {
                    **actor.components, "inner_state": {"pending_echoes":[echo]}}})
                state = state.model_copy(update={"entities":entities})
            elif "错过" in query:
                state, people = opening(theme, commitments=True)
            if query in already:
                continue
            try:
                outcome = await host.adjudicate_player_action(
                    self.scope, state, state.player_id, query
                )
                result = {}
                if outcome.decision == "execute" and outcome.intent:
                    resolved = RuleEngine().evaluate(
                        state,
                        outcome.intent,
                        RuleContext(
                            world_id=ident("world"),
                            branch_id=ident("branch"),
                            actor_id=state.player_id,
                            command_id=ident(query),
                            ruleset_version="1.0.0",
                        ),
                    )
                    result = dict(
                        status=resolved.outcome.status, code=resolved.outcome.code
                    )
                emit(
                    self.folder / "probes.jsonl",
                    dict(
                        query=query,
                        decision=outcome.decision,
                        reason=outcome.reason,
                        interrupt_at_tick=outcome.interrupt_at_tick,
                        conflict_resolution=outcome.conflict_resolution,
                        rule=result,
                        upcoming=build_open_action_context(state, state.player_id).get(
                            "upcoming_commitments"
                        ),
                    ),
                )
            except Exception as error:
                emit(
                    self.folder / "probes.jsonl",
                    dict(query=query, error=type(error).__name__),
                )
            if (
                self.ledger.was_rejected_in_this_process()
                or self.ledger.summary()["uncertain_calls"] > self.starting_uncertain
            ):
                raise RuntimeError(
                    "Budget guard stopped the evaluation; inspect the ledger"
                )

    async def world(self, theme, days, *, solo_focus=False, opening_factory=opening, resume_rule_pause=False):
        state, people = opening_factory(theme)
        if solo_focus:
            # Ask one spotlight character directly even when peers are in the room.
            # The character may still invite anyone eligible or choose to do nothing.
            schedules = [
                row.model_copy(update={"payload": {**row.payload, "allow_group_scene": False}})
                if row.handler_id == LIVING_NPC_BEAT_HANDLER and str(row.payload["actor_id"]) == str(people[0]) else row
                for row in state.scheduled_events
            ]
            state = state.model_copy(update={"scheduled_events": schedules})
        if (self.folder / "result.json").exists():
            prior = json.loads((self.folder / "result.json").read_text("utf8"))
            if prior["days"] != days:
                raise ValueError("Use a new label for a different duration")
            return
        new_save = not (self.folder / "world.db").exists()
        database = Database("sqlite:///" + (self.folder / "world.db").as_posix())
        database.create_schema()
        repo = WorldRepository(database)
        draft = NewWorld(
            world_id=ident(theme + "/world"),
            branch_id=ident(theme + "/branch"),
            title=theme,
            state=state,
        )
        if new_save:
            repo.create_world(self.scope, draft)
        jobs = SimulationJobs(repo)
        job = repo.find_job_by_key(self.scope, draft.world_id, draft.branch_id, "quiet")
        key = "quiet"
        while job is not None and job.status.value == "failed":
            key = "recover-" + str(job.job_id)
            job = repo.find_job_by_key(self.scope, draft.world_id, draft.branch_id, key)
        if job is None:
            view = repo.read_world(self.scope, draft.world_id, draft.branch_id)
            job = jobs.enqueue_world_advance(
                self.scope,
                draft.world_id,
                draft.branch_id,
                WorldAdvancePlan(
                    started_tick=view.state.current_tick, target_tick=days * DAY
                ),
                idempotency_key=key,
                speed="balanced",
                depth="standard",
            )
        if resume_rule_pause and job.status.value == "paused" and (job.result or {}).get("outcome") == "rule_required":
            job = repo.control_job(self.scope, job.job_id, "resume")
        lease = repo.claim_job("v3-eval", job_type=job.job_type, lease_seconds=180)
        if lease is None and job.status.value != "succeeded":
            raise RuntimeError(
                "Another worker owns the lease; retry once its lease expires"
            )
        for _ in range(1000):
            if repo.read_job(self.scope, job.job_id).status.value == "succeeded":
                break
            lease = repo.renew_job(lease, lease_seconds=180)
            result = jobs.advance(self.scope, lease)
            if result.decision_requests:
                (req,) = result.decision_requests
                self.tick = req.at_tick
                self.case = req.kind
                if req.kind == LIVING_NPC_BEAT_HANDLER:
                    host = invoke_living_npc_beat
                elif req.kind == MACRO_EVOLUTION_BEAT_HANDLER:
                    host = invoke_macro_evolution_beat
                else:
                    raise RuntimeError(f"Unexpected decision {req.kind}")
                receipt = self.folder / "decisions.jsonl"
                cached = (
                    [
                        DecisionResponse.model_validate_json(line)
                        for line in receipt.read_text("utf8").splitlines()
                    ]
                    if receipt.exists()
                    else []
                )
                decision = next(
                    (
                        row
                        for row in reversed(cached)
                        if row.request_id == req.request_id
                        and row.state_version == req.state_version
                        and row.at_tick == req.at_tick
                    ),
                    None,
                )
                if decision is None:
                    decision = await host(self, repo, self.scope, lease, job, req)
                    emit(receipt, decision.model_dump(mode="json", exclude_none=True))
                if (
                    self.ledger.was_rejected_in_this_process()
                    or self.ledger.summary()["uncertain_calls"] > self.starting_uncertain
                ):
                    raise RuntimeError(
                        "Budget guard stopped the evaluation; inspect the ledger"
                    )
                result = jobs.advance(self.scope, lease, model_decision=decision)
            emit(
                self.folder / "events.jsonl",
                dict(
                    outcome=result.outcome,
                    reason=result.metrics.integration_boundary,
                    events=[e.model_dump(mode="json") for e in result.events],
                ),
            )
            if not result.events and result.outcome not in {"completed", "advanced"}:
                raise RuntimeError(str(result.outcome))
        view = repo.read_world(self.scope, draft.world_id, draft.branch_id)
        replay = repo.replay(
            self.scope, draft.world_id, draft.branch_id, from_genesis=True
        )
        assert (
            view.state.current_tick == days * DAY
            and view.state_hash == replay.state_hash
        )
        (self.folder / "result.json").write_text(
            json.dumps(
                dict(
                    days=days,
                    head=view.branch.head_seq,
                    hash=view.state_hash,
                    job=str(job.job_id),
                ),
                indent=2,
            ),
            encoding="utf8",
        )
        database.dispose()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("label")
    parser.add_argument("theme", choices=SETTINGS)
    parser.add_argument("--routing", choices=("flash", "pro", "mixed"), default="flash")
    parser.add_argument("--solo-focus", action="store_true")
    parser.add_argument("--days", type=int, default=0)
    parser.add_argument("--probes", choices=("all", "short"))
    parser.add_argument(
        "--commitments",
        action="store_true",
        help="Run protected-model long-action commitment and replay acceptance cases",
    )
    args = parser.parse_args()
    app = Evaluator(args.label, args.routing)
    info = app.folder / "scenario.json"
    metadata = {"theme": args.theme, "routing": args.routing}
    if info.exists() and json.loads(info.read_text("utf8")) != metadata:
        raise ValueError("An existing label describes a different world or route")
    info.write_text(json.dumps(metadata), encoding="utf8")
    try:
        if args.probes:
            await app.probes(args.theme, args.probes == "short")
        if args.days:
            await app.world(args.theme, args.days, solo_focus=args.solo_focus)
        if args.commitments:
            evidence_dir = await evaluate_commitment_scenarios(app, args.theme)
            print(
                json.dumps(
                    {"commitment_evidence": str(evidence_dir)}, ensure_ascii=False
                )
            )
    finally:
        await app.gateway.aclose()
        await app.inner.aclose()
        print(json.dumps(app.ledger.summary()))


if __name__ == "__main__":
    asyncio.run(main())
