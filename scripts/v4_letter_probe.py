"""Exercise private letter delivery through the guarded V4 production path.

This module has no command-line entry point. A caller supplies the configured
evaluation app and explicitly awaits ``run(app)``. The first letter is authored
by the real open-action adjudicator, while the recipient reads and replies via
the ordinary player conversation API. All model traffic remains behind
``app.generate(scope, request)``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from typing import Any
from uuid import UUID, uuid4, uuid5

import httpx

from world_engine.api.app import create_app
from world_engine.api.contracts import MessageRequest
from world_engine.api.security import LocalSession
from world_engine.application.actions import RulesActionDispatcher, action_command_payload
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.open_action_adjudicator import OpenActionAdjudicator
from world_engine.application.visibility import project_player_state
from world_engine.application.worlds import WorldApplication
from world_engine.domain.async_letters import AsyncLetterChangedEvent, known_letter_recipient_ids
from world_engine.domain.components import KnowledgeRecord, PlaceComponent
from world_engine.domain.gameplay_events import MovementCompletedEvent
from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, WorldState
from world_engine.domain.open_actions import OpenActionResolvedEvent
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, MoveIntent
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return _plain(value.model_dump(mode="json", exclude_none=True))
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if isinstance(value, (UUID,)):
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


def _city_opening() -> tuple[WorldState, list[UUID]]:
    scripts = Path(__file__).resolve().parent
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    source = scripts / "evaluate-living-world-v3.py"
    spec = importlib.util.spec_from_file_location("_living_world_v3_letter_opening", source)
    if spec is None or spec.loader is None:
        raise RuntimeError("The V3 city opening helper is unavailable.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    state, cast = module.opening("city")
    return state, cast


class _ProtectedModelRecorder:
    """Record requests/results while preserving the evaluator's protected route."""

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


def _events_after(repository: WorldRepository, scope: AccessScope, world_id: UUID, branch_id: UUID,
                  after_seq: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    cursor = after_seq
    while True:
        page = repository.list_events(scope, world_id, branch_id, after_seq=cursor, limit=250)
        fresh = [event for event in page.events if event.sequence > after_seq]
        records.extend(_plain(event) for event in fresh)
        if not page.has_more:
            return records
        if page.next_cursor <= cursor:
            raise RuntimeError("The letter evidence event cursor did not advance.")
        cursor = page.next_cursor


def _commit_resolution(repository: WorldRepository, scope: AccessScope, world_id: UUID, branch_id: UUID,
                       actor_id: UUID, ruleset_version: str, expected_state_version: int,
                       command_id: UUID, command_type: str, payload: dict[str, Any], events) -> Any:
    return repository.commit_command(
        scope,
        world_id,
        branch_id,
        CommandEnvelope(
            command_id=command_id,
            actor_id=actor_id,
            idempotency_key=f"v4-letter-probe:{command_type}:{command_id}",
            expected_state_version=expected_state_version,
            command_type=command_type,
            payload=payload,
        ),
        events,
    )


async def run(app) -> Path:
    """Send a real private letter, deliver it by arrival, then read and reply.

    The recipient begins away from the pickup point. The actual player action
    API receives both the read and reply requests. Evidence is always written
    to ``app.folder/letter.json``, including incomplete runs.
    """
    if not callable(getattr(app, "generate", None)):
        raise TypeError("The probe requires the protected app.generate(scope, request) method.")
    scope = getattr(app, "scope", None)
    if not isinstance(scope, AccessScope):
        raise TypeError("The probe requires app.scope to be an AccessScope.")
    folder = Path(getattr(app, "folder")).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    report_path = folder / "letter.json"
    historical_runs: list[dict[str, Any]] = []
    if report_path.exists():
        try:
            previous_report = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(previous_report, dict):
                prior = previous_report.get("historical_runs", [])
                if isinstance(prior, list):
                    historical_runs.extend(item for item in prior if isinstance(item, dict))
                historical_runs.append({
                    key: value for key, value in previous_report.items() if key != "historical_runs"
                })
        except (OSError, json.JSONDecodeError):
            pass
    report: dict[str, Any] = {
        "probe": "living-world-v4-private-letter",
        "schema_version": 1,
        "status": "running",
        "model_generation_path": "app.generate(scope, request)",
        "steps": [],
        "historical_runs": historical_runs,
    }
    database: Database | None = None
    stage = "opening"
    recorder = _ProtectedModelRecorder(app)
    try:
        state, cast = _city_opening()
        player_id = state.player_id
        if player_id is None or len(cast) < 4:
            raise RuntimeError("The V3 city opening is missing the expected player and cast.")
        sender_id = cast[3]  # 安宁 starts at 公交修理棚; the player starts at 旧照相馆.
        observer_id = cast[0]
        sender = state.entities[sender_id]
        player = state.entities[player_id]
        pickup_place_id = sender.location_id
        if pickup_place_id is None or player.location_id == pickup_place_id:
            raise RuntimeError("The letter recipient must start away from the sender's pickup place.")
        pickup_place = state.entities[pickup_place_id]
        knowledge = KnowledgeRecord(
            id=uuid4(),
            holder_id=sender_id,
            subject_id=player_id,
            claim="安宁认识过客，知道可以把信交给他。",
            kind="memory",
            received_tick=state.current_tick,
        )
        metadata = {
            **state.metadata,
            "async_letter_delivery": {
                "mode": "local_pickup",
                "pickup_place_id": str(pickup_place_id),
            },
        }
        entities = dict(state.entities)
        entities[player_id] = player.model_copy(update={
            "components": {
                **player.components,
                "capabilities": {"grants": ["world.travel"]},
            },
        })
        state = WorldState.model_validate(state.model_dump(mode="json") | {
            "entities": {str(entity_id): entity.model_dump(mode="json") for entity_id, entity in entities.items()},
            "knowledge": [*state.knowledge, knowledge],
            "metadata": metadata,
        })
        known_recipients = known_letter_recipient_ids(state, sender_id)
        if player_id not in known_recipients:
            raise RuntimeError("The authored address book did not make the player a knowable recipient.")

        world_id, branch_id = uuid4(), uuid4()
        ruleset_version = "1.0.0"
        database_path = folder / "letter-probe.sqlite3"
        database = Database("sqlite:///" + database_path.as_posix())
        repository = WorldRepository(database)
        repository.create_schema()
        repository.create_world(scope, NewWorld(
            world_id=world_id,
            branch_id=branch_id,
            title=f"V4 private letter probe {uuid4().hex[:8]}",
            ruleset_version=ruleset_version,
            state=state,
        ))
        adjudicator = OpenActionAdjudicator(recorder)
        engine = RuleEngine()

        stage = "send"
        initial = repository.read_world(scope, world_id, branch_id)
        if hasattr(app, "case"):
            app.case = "letter-send"
        if hasattr(app, "tick"):
            app.tick = initial.state.current_tick
        # Bind this actual action attempt before the protected model call. The
        # RuleEngine will use its real command-seeded result without seed search.
        command_id = uuid4()
        adjudication = await adjudicator.adjudicate_player_action(
            scope,
            initial.state,
            sender_id,
            f"安宁在{pickup_place.name}给不在场的过客写一封私信并留在这里，信中写：‘底片我已经洗好了，你到修理棚时来找我。’",
        )
        send_step: dict[str, Any] = {
            "phase": "send",
            "decision": adjudication.decision,
            "reason": adjudication.reason,
            "command_id": str(command_id),
            "known_recipient_ids": [str(value) for value in sorted(known_recipients, key=str)],
        }
        if adjudication.decision != "execute" or adjudication.intent is None:
            raise _ProbeFailure("model_did_not_authorize_letter_action", send_step)
        intent = adjudication.intent
        intended_notes = [
            (outcome, branch.leave_note)
            for outcome, branch in (
                ("succeeded", intent.on_success),
                ("partial", intent.on_partial),
                ("failed", intent.on_failure),
            )
            if branch.leave_note is not None
        ]
        matching_note = next((note for _, note in intended_notes if note.recipient_id == player_id), None)
        if matching_note is None:
            raise _ProbeFailure("model_did_not_address_known_recipient", send_step)
        send_step["action_summary"] = intent.action_summary
        send_step["intended_recipient_id"] = str(matching_note.recipient_id)
        send_step["authored_text"] = matching_note.text
        context = RuleContext(
            world_id=world_id,
            branch_id=branch_id,
            actor_id=sender_id,
            command_id=command_id,
            ruleset_version=initial.world.ruleset_version,
        )
        resolution = engine.evaluate(initial.state, intent, context)
        letter_event = next(
            (event for event in resolution.events if isinstance(event, AsyncLetterChangedEvent)), None,
        )
        action_event = next(
            (event for event in resolution.events if isinstance(event, OpenActionResolvedEvent)), None,
        )
        if resolution.outcome.status in {"succeeded", "partial", "failed"} and resolution.events:
            _commit_resolution(
                repository, scope, world_id, branch_id, sender_id, initial.world.ruleset_version,
                initial.branch.state_version, command_id, "action.open_action",
                action_command_payload(intent), resolution.events,
            )
        if resolution.outcome.status not in {"succeeded", "partial", "failed"} or letter_event is None:
            send_step.update({
                "rule_status": resolution.outcome.status,
                "rule_code": resolution.outcome.code,
                "actual_outcome": action_event.outcome if action_event is not None else None,
                "action_event_committed": bool(action_event is not None and resolution.events),
                "action_event_summary": action_event.action_summary if action_event is not None else None,
                "letter_committed": False,
            })
            raise _ProbeFailure("letter_send_not_selected_by_actual_outcome", send_step)
        sent_view = repository.read_world(scope, world_id, branch_id)
        sent_letter = next(
            (item for item in sent_view.state.async_letters if item.letter_id == letter_event.resulting_letter.letter_id),
            None,
        )
        if sent_letter is None or sent_letter.delivered_tick is not None:
            raise _ProbeFailure("letter_was_not_left_for_physical_pickup", send_step)
        before_delivery_projection = project_player_state(
            sent_view.state.model_dump(mode="json"), str(player_id),
        )
        observer_before = project_player_state(sent_view.state.model_dump(mode="json"), str(observer_id))
        if before_delivery_projection["own_private_letters"]:
            raise _ProbeFailure("pending_incoming_letter_was_projected", send_step)
        if sent_letter.text in json.dumps(observer_before, ensure_ascii=False):
            raise _ProbeFailure("private_letter_leaked_to_observer_before_delivery", send_step)
        send_step.update({
            "rule_status": resolution.outcome.status,
            "rule_code": resolution.outcome.code,
            "committed": True,
            "letter_id": str(sent_letter.letter_id),
            "origin_place_id": str(sent_letter.origin_place_id),
            "delivery_place_id": str(sent_letter.delivery_place_id),
            "delivered_before_arrival": False,
            "recipient_projection_before_arrival": before_delivery_projection["own_private_letters"],
            "observer_projection_contains_text": False,
            "open_action_event_has_note_body": action_event.leave_note is not None if action_event else None,
        })
        report["steps"].append(send_step)

        stage = "arrival"
        current = repository.read_world(scope, world_id, branch_id)
        origin = current.state.entities[player.location_id]
        route = next((
            route for route in PlaceComponent.model_validate(origin.components.get("place", {})).routes
            if route.to_place_id == sent_letter.delivery_place_id
        ), None)
        if route is None:
            raise RuntimeError("The player's registered route to the pickup place was not found.")
        move_command_id = uuid5(world_id, f"v4-letter-probe:arrival:{sent_letter.letter_id}")
        move_context = RuleContext(
            world_id=world_id, branch_id=branch_id, actor_id=player_id,
            command_id=move_command_id, ruleset_version=current.world.ruleset_version,
        )
        movement_resolution = engine.evaluate(
            current.state,
            MoveIntent(destination_id=sent_letter.delivery_place_id, route_id=route.route_id),
            move_context,
        )
        if movement_resolution.outcome.status != "succeeded":
            raise _ProbeFailure("player_could_not_reach_pickup_place", {
                "phase": "arrival",
                "rule_status": movement_resolution.outcome.status,
                "rule_code": movement_resolution.outcome.code,
            })
        _commit_resolution(
            repository, scope, world_id, branch_id, player_id, current.world.ruleset_version,
            current.branch.state_version, move_command_id, "action.move",
            {"kind": "move", "destination_id": str(sent_letter.delivery_place_id), "route_id": str(route.route_id)},
            movement_resolution.events,
        )
        arrived = repository.read_world(scope, world_id, branch_id)
        delivered = next(item for item in arrived.state.async_letters if item.letter_id == sent_letter.letter_id)
        if delivered.delivered_tick != arrived.state.current_tick:
            raise _ProbeFailure("letter_did_not_deliver_on_arrival", {
                "phase": "arrival",
                "arrival_tick": arrived.state.current_tick,
                "delivered_tick": delivered.delivered_tick,
            })
        arrived_projection = project_player_state(arrived.state.model_dump(mode="json"), str(player_id))
        recipient_view = next((row for row in arrived_projection["own_private_letters"]
                               if row["letter_id"] == str(delivered.letter_id)), None)
        observer_after = project_player_state(arrived.state.model_dump(mode="json"), str(observer_id))
        if recipient_view is None or recipient_view.get("text") != delivered.text or recipient_view.get("can_read") is not True:
            raise _ProbeFailure("delivered_letter_missing_from_private_projection", {"phase": "arrival"})
        if delivered.text in json.dumps(observer_after, ensure_ascii=False):
            raise _ProbeFailure("private_letter_leaked_to_observer_after_delivery", {"phase": "arrival"})
        report["steps"].append({
            "phase": "arrival",
            "movement_rule_status": movement_resolution.outcome.status,
            "recipient_arrived_at": str(sent_letter.delivery_place_id),
            "arrival_tick": arrived.state.current_tick,
            "delivery_tick": delivered.delivered_tick,
            "recipient_can_read": recipient_view["can_read"],
            "observer_projection_contains_text": False,
        })

        operations = OperationsStore(folder / "letter-operations.db")
        worlds = WorldApplication(repository, None)
        actions = RulesActionDispatcher(
            repository,
            recorder,
            engine,
            ACTION_INTENT_ADAPTER,
            RuleContext,
            open_action_adjudicator=adjudicator,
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
        session_id: UUID | None = None
        request_steps = (
            ("read", "我阅读安宁留给我的信。"),
            ("reply", "请按我写下的内容回复安宁：「我到了修理棚，底片洗好后我们一起看。」"),
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            bootstrap = await client.get("/api/v1/session")
            bootstrap.raise_for_status()
            conversation = await client.get(f"/api/v1/worlds/{world_id}/conversation?branch_id={branch_id}")
            conversation.raise_for_status()
            session_id = UUID(conversation.json()["session_id"])
            for index, (operation, player_text) in enumerate(request_steps, start=1):
                stage = operation
                before = repository.read_world(scope, world_id, branch_id)
                recorder.turn = index
                if hasattr(app, "case"):
                    app.case = f"letter-{operation}"
                if hasattr(app, "tick"):
                    app.tick = before.state.current_tick
                request = MessageRequest(
                    request_id=uuid4(),
                    world_id=world_id,
                    branch_id=branch_id,
                    session_id=session_id,
                    actor_id=player_id,
                    expected_state_version=str(before.branch.state_version),
                    mode="action",
                    text=player_text,
                )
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
                letter_after = next((
                    item for item in after.state.async_letters if item.letter_id == delivered.letter_id
                ), None)
                if letter_after is None:
                    raise _ProbeFailure("letter_disappeared_from_world_state", {
                        "phase": operation,
                        "http_status": response.status_code,
                        "response": _plain(payload),
                    })
                new_event_rows = _events_after(
                    repository, scope, world_id, branch_id, before.last_seq,
                )
                step = {
                    "phase": operation,
                    "player_request": {
                        "request_id": str(request.request_id),
                        "session_id": str(session_id),
                        "mode": "action",
                        "text": player_text,
                    },
                    "http_status": response.status_code,
                    "response": _plain(payload),
                    "state_version_before": str(before.branch.state_version),
                    "state_version_after": str(after.branch.state_version),
                    "events": new_event_rows,
                }
                report["steps"].append(step)
                if response.status_code >= 400:
                    raise _ProbeFailure(f"{operation}_request_failed", step)
                if operation == "read" and letter_after.read_tick is None:
                    raise _ProbeFailure("player_read_action_was_not_committed", step)
                if operation == "reply" and letter_after.reply_letter_id is None:
                    raise _ProbeFailure("player_reply_action_was_not_committed", step)
                if not any(event.get("type") == "core.async_letter_changed.v1" for event in new_event_rows):
                    raise _ProbeFailure(f"{operation}_event_missing", step)

        head = repository.read_world(scope, world_id, branch_id)
        replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
        final_letter = next(item for item in head.state.async_letters if item.letter_id == delivered.letter_id)
        reply_letter = next((item for item in head.state.async_letters
                             if item.reply_to_letter_id == final_letter.letter_id), None)
        sender_projection = project_player_state(head.state.model_dump(mode="json"), str(sender_id))
        observer_projection = project_player_state(head.state.model_dump(mode="json"), str(observer_id))
        reply_received = any(
            row.get("reply_received") is True and row.get("reply_text") == reply_letter.text
            for row in sender_projection["own_private_letters"]
        ) if reply_letter is not None else False
        privacy_ok = (
            final_letter.text not in json.dumps(observer_projection, ensure_ascii=False)
            and (reply_letter is None or reply_letter.text not in json.dumps(observer_projection, ensure_ascii=False))
        )
        replay_matches = replay.state_hash == head.state_hash
        status = "passed" if (
            replay_matches and privacy_ok and reply_received
            and final_letter.read_tick is not None and reply_letter is not None
            and reply_letter.delivered_tick is not None
        ) else "failed"
        report.update({
            "status": status,
            "world_id": str(world_id),
            "branch_id": str(branch_id),
            "session_id": str(session_id) if session_id is not None else None,
            "model_calls": recorder.calls,
            "event_ledger": _events_after(repository, scope, world_id, branch_id, 0),
            "verification": {
                "known_recipient": str(player_id) in [str(value) for value in known_recipients],
                "letter_id": str(final_letter.letter_id),
                "delivery_method": final_letter.delivery_method,
                "delivery_place_id": str(final_letter.delivery_place_id),
                "read_tick": final_letter.read_tick,
                "reply_letter_id": str(reply_letter.letter_id) if reply_letter is not None else None,
                "reply_delivered_tick": reply_letter.delivered_tick if reply_letter is not None else None,
                "sender_received_reply": reply_received,
                "private_projection_ok": privacy_ok,
                "head_state_hash": head.state_hash,
                "replay_state_hash": replay.state_hash,
                "replay_matches_head": replay_matches,
            },
        })
        if status != "passed":
            report["error"] = "delivery_privacy_reply_or_replay_mismatch"
    except _ProbeFailure as error:
        if error.step is not None:
            report["steps"].append(error.step)
        report.update({"status": "incomplete", "stage": stage, "error": error.code})
    except Exception as error:
        report.update({
            "status": "incomplete",
            "stage": stage,
            "error": {"type": type(error).__name__, "message": str(error)},
            "model_calls": recorder.calls,
        })
    finally:
        report.setdefault("model_calls", recorder.calls)
        if database is not None:
            try:
                if "repository" in locals() and "world_id" in locals() and "branch_id" in locals():
                    head = repository.read_world(scope, world_id, branch_id)
                    replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
                    report.setdefault("verification", {}).update({
                        "head_state_hash": head.state_hash,
                        "replay_state_hash": replay.state_hash,
                        "replay_matches_head": replay.state_hash == head.state_hash,
                    })
            except Exception as error:
                report.setdefault("verification", {})["replay_error"] = type(error).__name__
            database.dispose()
        _atomic_json(report_path, report)
    if report["status"] != "passed":
        raise RuntimeError(f"V4 letter probe stopped in {stage}; inspect {report_path}.")
    return report_path


class _ProbeFailure(RuntimeError):
    def __init__(self, code: str, step: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.step = step
