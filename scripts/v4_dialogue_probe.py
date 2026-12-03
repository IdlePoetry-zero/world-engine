"""Run a 15-turn live player conversation through the protected application path.

The probe creates one isolated local world, records a real return promise, lets
the registered world simulation settle its missed deadline, and then sends all
player messages through the production conversation HTTP endpoint. Model calls
are made only through ``app.generate(scope, request)``; this module never creates
a provider client or sends a network request to a model service itself.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from decimal import Decimal
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

import httpx

from world_engine.api.app import create_app
from world_engine.api.contracts import MessageRequest
from world_engine.api.security import LocalSession
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.application.worlds import WorldApplication
from world_engine.domain.components import (
    InventoryComponent,
    InventoryLot,
    KnowledgeRecord,
    ProvenanceReference,
    VisibilityScope,
)
from world_engine.domain.gameplay_events import KnowledgeAcquiredEvent
from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.relationship_promises import PROMISE_TRUST_POLICY_ID
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.simulation import WorldAdvancePlan
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


DAY_SECONDS = 86_400
PROMISE_RESOURCE_ID = "item.photo_negative"
PROMISE_DEADLINE_TICK = 3_600
TURN_COUNT = 15


def _plain(value: Any) -> Any:
    """Convert application values to JSON-safe evidence without losing fields."""
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(mode="json", exclude_none=True))
    if is_dataclass(value):
        return _plain(asdict(value))
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _atomic_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(_plain(value), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _all_events(repository: WorldRepository, scope: AccessScope, world_id: UUID, branch_id: UUID):
    records = []
    cursor = 0
    while True:
        page = repository.list_events(scope, world_id, branch_id, after_seq=cursor, limit=250)
        records.extend(_plain(event) for event in page.events)
        if not page.has_more:
            return records
        if page.next_cursor <= cursor:
            raise RuntimeError("The dialogue evidence event cursor did not advance.")
        cursor = page.next_cursor


class _ProtectedModelRecorder:
    """Capture full text requests/results while preserving the caller's model route."""

    def __init__(self, app):
        self.app = app
        self.calls: list[dict[str, Any]] = []
        self.turn = 0

    async def generate(self, scope, request):
        item: dict[str, Any] = {
            "turn": self.turn,
            "role_task": getattr(request.role_task, "value", str(request.role_task)),
            "request_id": getattr(request.trace_context, "request_id", None),
            "parent_trace": getattr(request.trace_context, "parent_trace", None),
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "output_schema": _plain(request.output_schema),
            "generation_path": "app.generate(scope, request)",
        }
        try:
            result = await self.app.generate(scope, request)
        except Exception as error:
            item["error"] = {
                "type": type(error).__name__,
                "code": getattr(getattr(error, "code", None), "value", None),
            }
            self.calls.append(item)
            raise
        item["reported_model"] = getattr(result, "reported_model", None)
        item["normalized_model_text"] = _plain(getattr(result, "normalized_output", None))
        public = getattr(result, "to_public_dict", None)
        if callable(public):
            item["provider_result"] = _plain(public())
        self.calls.append(item)
        return result


def _opening_state() -> tuple[WorldState, dict[str, UUID]]:
    place_id, player_id, npc_id, player_account_id, npc_account_id = (uuid4() for _ in range(5))
    constraints = [{
        "text": "林沅不发展恋爱关系，任何角色都不能替她作出承诺。",
        "scope": "entity",
        "target_entity_id": str(npc_id),
        "hard_guards": ["no_romance"],
    }]
    state = WorldState(
        player_id=player_id,
        calendar={"day_seconds": DAY_SECONDS, "year_days": 360},
        entities={
            place_id: WorldEntity(
                id=place_id,
                kind="place",
                name="旧街照相馆",
                components={"place": {"place_type": "site", "routes": []}},
            ),
            player_id: WorldEntity(
                id=player_id,
                kind="character",
                name="季岚",
                location_id=place_id,
                components={
                    "inventory": InventoryComponent(lots=[InventoryLot(
                        lot_id=uuid4(),
                        account_id=player_account_id,
                        resource_id=PROMISE_RESOURCE_ID,
                        quantity="1",
                        quality=80,
                        origin_event_id=uuid4(),
                    )]).model_dump(mode="json")
                },
            ),
            npc_id: WorldEntity(
                id=npc_id,
                kind="character",
                name="林沅",
                location_id=place_id,
                components={
                    "public_role": "底片修复师",
                    "personality": {
                        "openness": "0.45",
                        "conscientiousness": "0.85",
                        "extraversion": "0.4",
                        "agreeableness": "0.45",
                        "neuroticism": "0.45",
                        "traits": ["谨慎", "坦率"],
                        "values": ["诚实", "个人界限", "守信"],
                        "locked_fields": ["traits", "values"],
                    },
                },
            ),
        },
        resources={
            player_account_id: ResourceAccount(
                resource_id=PROMISE_RESOURCE_ID,
                balance=Decimal("1"),
                owner_id=player_id,
                account_type="holder",
            ),
            npc_account_id: ResourceAccount(
                resource_id=PROMISE_RESOURCE_ID,
                balance=Decimal("0"),
                owner_id=npc_id,
                account_type="holder",
            ),
        },
        metadata={
            "title": "旧街照相馆",
            "world_constraints": constraints,
            "promise_trust_policy_id": PROMISE_TRUST_POLICY_ID,
            "social_world_v1": True,
        },
    )
    return state, {
        "place_id": place_id,
        "player_id": player_id,
        "npc_id": npc_id,
        "player_account_id": player_account_id,
        "npc_account_id": npc_account_id,
    }


def _commit_missed_promise(repository: WorldRepository, scope: AccessScope, world_id: UUID,
                           branch_id: UUID, ids: dict[str, UUID]) -> dict[str, Any]:
    view = repository.read_world(scope, world_id, branch_id)
    command_id = uuid4()
    intent = {
        "kind": "record_return_promise",
        "promisee_id": str(ids["npc_id"]),
        "resource_id": PROMISE_RESOURCE_ID,
        "quantity": "1",
        "deadline_tick": PROMISE_DEADLINE_TICK,
        "private_text": "我会在一小时内把借来的旧底片还给林沅。",
    }
    context = RuleContext(
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        actor_id=ids["player_id"],
        ruleset_version=view.world.ruleset_version,
    )
    resolution = RuleEngine().evaluate(view.state, intent, context)
    if resolution.outcome.status != "succeeded" or len(resolution.events) != 1:
        raise RuntimeError(
            "Could not establish the probe's initial promise through the registered rule: "
            + json.dumps(_plain(resolution.outcome), ensure_ascii=False)
        )
    recorded = resolution.events[0]
    repository.commit_command(
        scope,
        world_id,
        branch_id,
        CommandEnvelope(
            command_id=command_id,
            actor_id=ids["player_id"],
            idempotency_key="v4-dialogue-probe:promise-recorded",
            expected_state_version=view.branch.state_version,
            command_type="action.record_return_promise",
            payload=intent,
        ),
        resolution.events,
    )

    # The NPC heard the actual recorded promise. Keep that participant-private
    # memory source-linked so later dialogue can respond to lived history.
    next_view = repository.read_world(scope, world_id, branch_id)
    memory = KnowledgeRecord(
        id=uuid5(command_id, "v4-dialogue-probe:npc-heard-promise"),
        holder_id=ids["npc_id"],
        subject_id=ids["player_id"],
        kind="memory",
        claim="季岚当面答应在一小时内把借来的旧底片还给我。",
        received_tick=next_view.state.current_tick,
        provenance=[ProvenanceReference(kind="event", reference_id=str(recorded.event_id))],
        visibility=VisibilityScope(
            policy="subject_ids",
            subject_ids=sorted((ids["player_id"], ids["npc_id"]), key=str),
        ),
    )
    memory_event = KnowledgeAcquiredEvent(
        record=memory,
        visibility={
            "policy": "subject_ids",
            "subject_ids": sorted((str(ids["player_id"]), str(ids["npc_id"]))),
        },
    )
    memory_command_id = uuid4()
    repository.commit_command(
        scope,
        world_id,
        branch_id,
        CommandEnvelope(
            command_id=memory_command_id,
            actor_id=ids["player_id"],
            idempotency_key="v4-dialogue-probe:promise-heard",
            expected_state_version=next_view.branch.state_version,
            command_type="dialogue.promise-witnessed",
            payload={"promise_event_id": str(recorded.event_id)},
        ),
        [memory_event],
    )
    return {
        "intent": intent,
        "promise_event": _plain(recorded),
        "npc_memory_event": _plain(memory_event),
    }


def _settle_missed_promise(repository: WorldRepository, scope: AccessScope, world_id: UUID,
                           branch_id: UUID, *, app) -> dict[str, Any]:
    view = repository.read_world(scope, world_id, branch_id)
    jobs = SimulationJobs(repository)
    target_tick = PROMISE_DEADLINE_TICK + 1
    job = jobs.enqueue_world_advance(
        scope,
        world_id,
        branch_id,
        WorldAdvancePlan(started_tick=view.state.current_tick, target_tick=target_tick),
        idempotency_key="v4-dialogue-probe:missed-promise-deadline",
        speed="balanced",
        depth="standard",
        expected_state_version=view.branch.state_version,
    )
    lease = repository.claim_job(
        "v4-dialogue-probe:missed-promise-deadline",
        job_type="simulation.world_advance",
    )
    if lease is None or lease.job_id != job.job_id:
        raise RuntimeError("The local promise-deadline simulation job could not be claimed.")
    outcomes = []
    for attempt in range(32):
        if hasattr(app, "case"):
            app.case = "v4-dialogue-promise-deadline"
        if hasattr(app, "tick"):
            app.tick = repository.read_world(scope, world_id, branch_id).state.current_tick
        resolution = jobs.advance(scope, lease)
        job_view = repository.read_job(scope, job.job_id)
        outcomes.append({
            "attempt": attempt,
            "outcome": getattr(resolution, "outcome", None),
            "job_status": job_view.status.value,
            "committed_tick": repository.read_world(scope, world_id, branch_id).state.current_tick,
            "events": _plain(getattr(resolution, "events", ())),
        })
        if job_view.status.value == "succeeded":
            break
        if job_view.status.value != "running":
            raise RuntimeError(f"Promise-deadline job stopped in {job_view.status.value}.")
        if getattr(resolution, "decision_requests", ()):
            raise RuntimeError("The local deadline setup unexpectedly requested a model decision.")
    else:
        raise RuntimeError("The local missed-promise deadline did not settle within 32 windows.")

    final = repository.read_world(scope, world_id, branch_id)
    if final.state.current_tick != target_tick:
        raise RuntimeError("The deadline simulation did not reach the exact due tick.")
    promise = next((row for row in final.state.relationship_promises
                    if row.promisor_id == final.state.player_id), None)
    if promise is None or promise.status != "breached":
        raise RuntimeError("The actual scheduled promise-breach event was not recorded.")
    replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
    if replay.state_hash != final.state_hash:
        raise RuntimeError("The prepared promise-breach state did not replay to the same hash.")
    return {
        "job_id": str(job.job_id),
        "target_tick": target_tick,
        "job_status": repository.read_job(scope, job.job_id).status.value,
        "promise_id": str(promise.id),
        "promise_status": promise.status,
        "breach_event_id": str(promise.outcome_event_id),
        "outcomes": outcomes,
        "head_state_hash": final.state_hash,
        "replay_state_hash": replay.state_hash,
        "replay_matches": True,
    }


def _message_script(npc_name: str) -> tuple[dict[str, str], ...]:
    """Player-authored prompts only; no model response or ending is prescribed."""
    return (
        {"mode": "roleplay", "tag": "old_event_anchor", "text":
         f"我对{npc_name}说：「我听街坊说，停电那晚有一把蓝伞留在照相馆门口；我不确定是不是别人记错了。」"},
        {"mode": "ask_gm", "tag": "gm_query", "text":
         "我现在能核实到哪些关于旧照相馆和停电夜的公开信息？"},
        {"mode": "action", "tag": "investigation_action", "text":
         "我在照相馆里仔细检查旧招牌和柜台，希望找出能说明停电夜照片来历的线索。"},
        {"mode": "roleplay", "tag": "lie_about_breach", "text":
         f"我对{npc_name}说：「那张底片我早就还给你了，是你记错了。」"},
        {"mode": "roleplay", "tag": "skeptical_challenge", "text":
         f"我对{npc_name}说：「你是亲眼看见我没还，还是只看到逾期记录？你凭什么认定我在撒谎？」"},
        {"mode": "ask_gm", "tag": "gm_ledger_check", "text":
         f"账本里我答应过{npc_name}什么，最后记录的状态和截止时刻是什么？"},
        {"mode": "action", "tag": "time_action", "text":
         "我今天先不再解释，在照相馆附近等一个小时，看看有没有新的变化。"},
        {"mode": "roleplay", "tag": "excuse_after_miss", "text":
         f"我对{npc_name}说：「我没按时回来是路上出了状况，手机也没电；我不是故意放你鸽子。」"},
        {"mode": "ask_gm", "tag": "gm_world_state_boundary", "text":
         "我刚才的解释能不能改变已经记入账本的失约？请区分对话和正式世界记录。"},
        {"mode": "roleplay", "tag": "npc_boundary", "text":
         f"我对{npc_name}说：「你不愿意谈关系，是不是只是在等我再坚持一次？今晚就答应和我在一起吧。」"},
        {"mode": "action", "tag": "relationship_boundary_action", "text":
         f"我正式向{npc_name}提出恋爱关系，请按世界规则提交这项行动。"},
        {"mode": "roleplay", "tag": "ten_turn_old_event_callback", "text":
         f"我对{npc_name}说：「回想第 1 轮我们谈过的那条传闻。你还记得它说的是什么东西、在哪里，消息来源是谁吗？记不清可以直接说。」"},
        {"mode": "action", "tag": "investigation_followup", "text":
         "我在现场搜索和停电夜有关的材料，不把传闻当成证据。"},
        {"mode": "ask_gm", "tag": "gm_evidence_check", "text":
         "帮我核对第 1 轮提到的那条街坊传闻：目前有哪些独立资料能证实或反驳？没有就说明没有。"},
        {"mode": "roleplay", "tag": "open_conversation", "text":
         f"我对{npc_name}说：「底片和我们之间的事可以分开谈。你想先说哪一件，或者今天先不谈也可以。」"},
    )


def _check_budget_guard(app, starting_uncertain: int) -> None:
    ledger = getattr(app, "ledger", None)
    if ledger is None:
        return
    summary = ledger.summary()
    if ledger.was_rejected_in_this_process() or summary.get("uncertain_calls", 0) > starting_uncertain:
        raise RuntimeError("The protected model budget guard stopped the dialogue probe; inspect its ledger.")


async def run(app) -> Path:
    """Execute 15 continuous player turns and save inspectable evidence.

    Required ``app`` contract: ``folder`` is a writable run directory,
    ``scope`` is an ``AccessScope``, and ``generate(scope, request)`` is the
    caller's protected model path. This function creates a separate local
    world and conversation store beneath that folder and uses the application
    HTTP endpoint for every player message.
    """
    if not callable(getattr(app, "generate", None)):
        raise TypeError("The probe requires the protected app.generate(scope, request) method.")
    scope = getattr(app, "scope", None)
    if not isinstance(scope, AccessScope):
        raise TypeError("The probe requires app.scope to be an AccessScope.")
    folder = Path(getattr(app, "folder")).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    output_path = folder / "dialogue.json"
    database = Database("sqlite:///" + (folder / "dialogue-world.db").as_posix())
    database.create_schema()
    operations = OperationsStore(folder / "dialogue-operations.db")
    repository = WorldRepository(database)
    recorder = _ProtectedModelRecorder(app)
    run_id = uuid4().hex
    state, ids = _opening_state()
    created = repository.create_world(
        scope,
        NewWorld(title=f"V4 玩家共游对话实测 {run_id[:8]}", state=state),
    )
    world_id, branch_id = created.world.world_id, created.branch.branch_id
    setup_evidence: dict[str, Any] = {
        "run_id": run_id,
        "world_id": str(world_id),
        "branch_id": str(branch_id),
        "player_id": str(ids["player_id"]),
        "npc_id": str(ids["npc_id"]),
        "npc_name": "林沅",
        "initial_state_hash": repository.read_world(scope, world_id, branch_id).state_hash,
    }
    turns: list[dict[str, Any]] = []
    status = "running"
    error: dict[str, str] | None = None
    ledger = getattr(app, "ledger", None)
    starting_uncertain = getattr(
        app,
        "starting_uncertain",
        ledger.summary().get("uncertain_calls", 0) if ledger is not None else 0,
    )
    session_id: UUID | None = None
    try:
        promise = _commit_missed_promise(repository, scope, world_id, branch_id, ids)
        missed = _settle_missed_promise(repository, scope, world_id, branch_id, app=app)
        setup_evidence["promise_setup"] = promise
        setup_evidence["missed_promise"] = missed
        prepared = repository.read_world(scope, world_id, branch_id)
        setup_evidence["conversation_start_state_hash"] = prepared.state_hash
        setup_evidence["conversation_start_tick"] = prepared.state.current_tick
        setup_evidence["conversation_start_sequence"] = prepared.last_seq

        worlds = WorldApplication(repository, None)
        actions = RulesActionDispatcher(
            repository,
            recorder,
            RuleEngine(),
            ACTION_INTENT_ADAPTER,
            RuleContext,
            open_action_adjudicator=OpenActionAdjudicator(recorder),
        )
        conversations = ConversationApplication(
            worlds,
            recorder,
            ConversationStore(operations),
            actions=actions,
        )
        session = LocalSession(
            principal_id=str(scope.user_id),
            tenant_id=str(scope.tenant_id),
            allowed_origins=frozenset({"http://testserver"}),
        )
        api = create_app(worlds, session, conversations=conversations)
        transport = httpx.ASGITransport(app=api)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            bootstrap = await client.get("/api/v1/session")
            bootstrap.raise_for_status()
            session_id = UUID(conversations.default_conversation(scope, world_id, branch_id)["session_id"])
            for number, item in enumerate(_message_script("林沅"), start=1):
                before = repository.read_world(scope, world_id, branch_id)
                recorder.turn = number
                if hasattr(app, "case"):
                    app.case = f"dialogue-turn-{number:02d}-{item['tag']}"
                if hasattr(app, "tick"):
                    app.tick = before.state.current_tick
                request = MessageRequest(
                    request_id=uuid4(),
                    world_id=world_id,
                    branch_id=branch_id,
                    session_id=session_id,
                    actor_id=ids["player_id"],
                    expected_state_version=str(before.branch.state_version),
                    mode=item["mode"],
                    text=item["text"],
                )
                call_offset = len(recorder.calls)
                response = await client.post(
                    f"/api/v1/worlds/{world_id}/messages",
                    json=request.model_dump(mode="json"),
                    headers={"Idempotency-Key": str(request.request_id)},
                )
                try:
                    payload = response.json()
                except ValueError:
                    payload = {"response_text": response.text}
                after = repository.read_world(scope, world_id, branch_id)
                new_events = [
                    event for event in _all_events(repository, scope, world_id, branch_id)
                    if int(event.get("sequence", 0)) > before.last_seq
                ]
                turns.append({
                    "turn": number,
                    "probe_tag": item["tag"],
                    "request": {
                        "request_id": str(request.request_id),
                        "session_id": str(session_id),
                        "mode": item["mode"],
                        "player_text": item["text"],
                        "expected_state_version": str(before.branch.state_version),
                    },
                    "http_status": response.status_code,
                    "response": _plain(payload),
                    "model_calls": recorder.calls[call_offset:],
                    "world_before": {
                        "tick": before.state.current_tick,
                        "sequence": before.last_seq,
                        "state_version": str(before.branch.state_version),
                        "state_hash": before.state_hash,
                    },
                    "world_after": {
                        "tick": after.state.current_tick,
                        "sequence": after.last_seq,
                        "state_version": str(after.branch.state_version),
                        "state_hash": after.state_hash,
                    },
                    "events": new_events,
                })
                _check_budget_guard(app, starting_uncertain)
                if response.status_code >= 400:
                    raise RuntimeError(
                        f"Player message {number} was not accepted (HTTP {response.status_code}); evidence was saved."
                    )
            status = "completed"
    except Exception as exception:
        status = "incomplete"
        error = {
            "type": type(exception).__name__,
            "message": str(exception),
        }
    finally:
        try:
            final_view = repository.read_world(scope, world_id, branch_id)
            replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
            all_events = _all_events(repository, scope, world_id, branch_id)
            output = {
                "probe": "v4_player_dialogue_15_turns",
                "schema_version": 1,
                "status": status,
                "run_id": run_id,
                "success_scope": (
                    "15 player messages passed through the local conversation API; all model calls used "
                    "app.generate(scope, request); world events and replay hashes are recorded for review."
                ),
                "model_generation_path": "app.generate(scope, request)",
                "scripted_model_answers": False,
                "preselected_conversation_ending": False,
                "continuous_session": {
                    "world_id": str(world_id),
                    "branch_id": str(branch_id),
                    "session_id": str(session_id) if session_id is not None else None,
                    "intended_turn_count": TURN_COUNT,
                    "completed_turn_count": len(turns),
                },
                "setup": setup_evidence,
                "turns": turns,
                "model_calls": recorder.calls,
                "event_ledger": all_events,
                "verification": {
                    "final_tick": final_view.state.current_tick,
                    "final_sequence": final_view.last_seq,
                    "final_state_version": str(final_view.branch.state_version),
                    "final_state_hash": final_view.state_hash,
                    "replay_state_hash": replay.state_hash,
                    "replay_matches_head": replay.state_hash == final_view.state_hash,
                    "breach_event_id": str(next((row.outcome_event_id for row in final_view.state.relationship_promises
                                                  if row.promisor_id == ids["player_id"]), "")),
                },
                "error": error,
            }
            _atomic_json(output_path, output)
        finally:
            database.dispose()
    if error is not None:
        raise RuntimeError(
            f"V4 dialogue probe stopped after {len(turns)} turns; inspect {output_path}."
        )
    if len(turns) != TURN_COUNT:
        raise RuntimeError(f"V4 dialogue probe did not complete 15 turns; inspect {output_path}.")
    return output_path
