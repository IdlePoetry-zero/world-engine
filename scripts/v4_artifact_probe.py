"""Real adjudicator and repository probe for the v4 unique-item lifecycle.

This module intentionally has no command-line entry point. A caller supplies
the configured model app and explicitly awaits run(app); creating the helper
does not make any model calls.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from typing import Any, Callable
from uuid import UUID, uuid4, uuid5

from world_engine.adapters.models import TraceContext
from world_engine.application.open_action_adjudicator import (
    OpenActionAdjudicator,
    build_open_action_context,
)
from world_engine.domain.components import NarrativeArtifactComponent
from world_engine.domain.models import AccessScope, CommandEnvelope, NewWorld, WorldState
from world_engine.domain.open_actions import OpenActionResolvedEvent
from world_engine.rules.contracts import RuleContext
from world_engine.rules.engine import RuleEngine
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


_MAX_ATTEMPTS_PER_PHASE = 4
_CREATE_PROMPTS = (
    "我从自己的方纸中取一张来折书签，留下独特的折痕，完成后由我本人保管。",
    "我把一小张纸整理成带有独特记号的书签，做好后自己收起来。",
    "请我用手边文具做一个有识别记号的小物件，并由我本人保管。",
    "我想把可用材料折成一件独立的小物件，留下识别记号后由自己收好。",
)
_TRANSFER_PROMPTS = (
    "我把这件物件当面交给唐梨，请她替我保管。",
    "我向唐梨说明想交接这件物件，并亲手递给她。",
    "我和唐梨核对物件后，请她接过去保管。",
    "请我把物件交到唐梨手中，并确认由她接手保管。",
)
_INTERACTION_PROMPTS = (
    "周远也在场。我请他和唐梨一起看看这件物件，并听听他的发现。",
    "我请周远从另一个角度观察唐梨保管的物件，三个人交流细节。",
    "我把话题引到这件物件上，让周远和唐梨一起讨论它的特点。",
    "我请周远分享他对唐梨手中物件的看法，并和我们交流。",
)


def _city_opening():
    scripts = Path(__file__).resolve().parent
    scripts_text = str(scripts)
    if scripts_text not in sys.path:
        sys.path.insert(0, scripts_text)
    source = scripts / "evaluate-living-world-v3.py"
    spec = importlib.util.spec_from_file_location("_living_world_v3_opening", source)
    if spec is None or spec.loader is None:
        raise RuntimeError("The v3 city opening helper is unavailable.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.opening("city")


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


async def run(app: Any) -> dict[str, Any]:
    """Attempt create, transfer, and third-party interaction through production code.

    Every player request receives a fresh command UUID and idempotency key before
    adjudication. The adjudicator's single answer is evaluated as returned. Rule
    outcomes with events, including partial and failed rolls, are committed; each
    attempt and every non-committed failure receipt is written to artifact.json.
    Retries are limited and use distinct natural-language requests.

    The supplied app must expose generate(scope, request), scope and folder.
    generate is called only when the caller explicitly invokes this helper.
    """
    folder = Path(app.folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    report_path = folder / "artifact.json"
    report: dict[str, Any] = {
        "probe": "living-world-v4-unique-artifact",
        "status": "running",
        "steps": [],
    }
    database: Database | None = None
    repository: WorldRepository | None = None
    scope: AccessScope | None = None
    world_id: UUID | None = None
    branch_id: UUID | None = None
    artifact_id: UUID | None = None
    stage = "opening"

    try:
        state, people = _city_opening()
        actor_id = state.player_id
        if actor_id is None or len(people) < 3:
            raise RuntimeError("The city opening does not contain the expected participants.")
        holder_id, third_party_id = people[1], people[2]
        place_id = state.entities[actor_id].location_id
        if place_id is None:
            raise RuntimeError("The player character has no opening place.")

        entities = dict(state.entities)
        paper_account = uuid4()
        crafter = entities[actor_id]
        entities[actor_id] = crafter.model_copy(update={"components": {
            **crafter.components, "inventory": {"lots": [{
                "lot_id": str(uuid4()), "account_id": str(paper_account), "resource_id": "paper.sheet", "quantity": "4",
            }]},
        }})
        for participant_id in (holder_id, third_party_id):
            participant = entities[participant_id]
            entities[participant_id] = participant.model_copy(update={"location_id": place_id})
        state = WorldState.model_validate(state.model_dump(mode="json") | {
            "entities": {str(key): value.model_dump(mode="json") for key, value in entities.items()},
            "resources": {**state.model_dump(mode="json")["resources"], str(paper_account): {
                "resource_id":"paper.sheet", "owner_id":str(actor_id), "account_type":"holder", "balance":"4",
            }, str(uuid4()): {
                "resource_id":"paper.sheet", "account_type":"consumption_sink", "balance":"0",
            }},
        })

        scope = app.scope
        if not isinstance(scope, AccessScope):
            scope = AccessScope.model_validate(scope)
        world_id, branch_id = uuid4(), uuid4()
        ruleset_version = "1.0.0"
        draft = NewWorld(
            world_id=world_id,
            branch_id=branch_id,
            title="v4 artifact probe",
            ruleset_version=ruleset_version,
            state=state,
        )
        database_path = folder / "artifact-probe.sqlite3"
        database = Database("sqlite:///" + database_path.as_posix())
        repository = WorldRepository(database)
        repository.create_schema()
        repository.create_world(scope, draft)
        adjudicator = OpenActionAdjudicator(app)
        engine = RuleEngine()
        report.update({
            "world_id": str(world_id),
            "branch_id": str(branch_id),
            "participants": {
                "actor_id": str(actor_id),
                "holder_id": str(holder_id),
                "third_party_id": str(third_party_id),
                "place_id": str(place_id),
            },
        })
        _write_report(report_path, report)

        async def resolve_and_commit(
            phase: str,
            actor: UUID,
            prompt: str,
        ) -> tuple[WorldState, dict[str, Any], OpenActionResolvedEvent | None]:
            # Assign both durable command identifiers before asking the adjudicator.
            command_id = uuid4()
            idempotency_key = f"artifact-{phase}-{command_id}"
            current_view = repository.read_world(scope, world_id, branch_id)
            current_state = current_view.state
            if hasattr(app, "case"):
                app.case = f"artifact-{phase}"
            if hasattr(app, "tick"):
                app.tick = current_state.current_tick

            receipt: dict[str, Any] = {
                "phase": phase,
                "command_id": str(command_id),
                "idempotency_key": idempotency_key,
                "prompt": prompt,
                "committed": False,
            }
            if artifact_id is not None:
                try:
                    visible_items = build_open_action_context(current_state, actor)["local_items"]
                    receipt["artifact_visible_to_actor"] = any(
                        row.get("id") == str(artifact_id) for row in visible_items
                    )
                except Exception:
                    receipt["artifact_visible_to_actor"] = False

            try:
                adjudication = await adjudicator.adjudicate_player_action(
                    scope,
                    current_state,
                    actor,
                    prompt,
                    trace=TraceContext(
                        request_id=str(uuid4()),
                        world_id=str(world_id),
                        branch_id=str(branch_id),
                        correlation_id=str(command_id),
                    ),
                )
                receipt["decision"] = adjudication.decision
                receipt["reason"] = adjudication.reason
                if adjudication.decision != "execute" or adjudication.intent is None:
                    receipt["receipt"] = "adjudication_not_executable"
                    return current_state, receipt, None

                intent = adjudication.intent
                receipt["action_summary"] = intent.action_summary
                receipt["participants"] = [str(value) for value in intent.participant_ids]
                context = RuleContext(
                    world_id=world_id,
                    branch_id=branch_id,
                    command_id=command_id,
                    actor_id=actor,
                    ruleset_version=current_view.world.ruleset_version,
                )
                resolution = engine.evaluate(current_state, intent, context)
                receipt["rule_outcome"] = resolution.outcome.model_dump(mode="json")
                receipt["rolls"] = [roll.model_dump(mode="json") for roll in resolution.rolls]
                action_event = next(
                    (event for event in resolution.events if isinstance(event, OpenActionResolvedEvent)),
                    None,
                )
                receipt["event_types"] = [
                    getattr(event, "type", type(event).__name__) for event in resolution.events
                ]
                if action_event is not None:
                    receipt["resolved_event"] = {
                        "event_id": str(action_event.event_id),
                        "outcome": action_event.outcome,
                        "participants": [str(value) for value in action_event.participant_ids],
                        "created_artifact": action_event.create_artifact is not None,
                        "transferred_artifact": (
                            str(action_event.transfer_artifact.artifact_id)
                            if action_event.transfer_artifact is not None else None
                        ),
                    }
                if not resolution.events:
                    receipt["receipt"] = "rule_rejected_without_events"
                    return current_state, receipt, action_event

                command = CommandEnvelope(
                    command_id=command_id,
                    actor_id=actor,
                    idempotency_key=idempotency_key,
                    expected_state_version=current_view.branch.state_version,
                    command_type="action.open_action",
                    payload=intent.model_dump(mode="json"),
                )
                committed = repository.commit_command(
                    scope,
                    world_id,
                    branch_id,
                    command,
                    resolution.events,
                )
                receipt["committed"] = True
                receipt["state_version"] = committed.state_version
                receipt["state_hash"] = committed.state_hash
                receipt["receipt"] = "committed_rule_resolution"
                next_view = repository.read_world(scope, world_id, branch_id)
                return next_view.state, receipt, action_event
            except Exception as error:
                receipt["receipt"] = "attempt_error"
                receipt["error"] = type(error).__name__
                return current_state, receipt, None

        async def run_phase(
            phase: str,
            prompts: tuple[str, ...],
            complete: Callable[[WorldState, OpenActionResolvedEvent | None], bool],
        ) -> tuple[WorldState, dict[str, Any]]:
            phase_row: dict[str, Any] = {
                "phase": phase,
                "status": "running",
                "attempts": [],
            }
            report["steps"].append(phase_row)
            current_state = repository.read_world(scope, world_id, branch_id).state
            for index, prompt in enumerate(prompts[:_MAX_ATTEMPTS_PER_PHASE], start=1):
                next_state, receipt, event = await resolve_and_commit(phase, actor_id, prompt)
                receipt["attempt"] = index
                phase_row["attempts"].append(receipt)
                current_state = next_state
                _write_report(report_path, report)
                if complete(current_state, event):
                    phase_row["status"] = "completed"
                    phase_row["successful_attempt"] = index
                    _write_report(report_path, report)
                    return current_state, phase_row
            phase_row["status"] = "exhausted"
            phase_row["attempt_limit"] = min(len(prompts), _MAX_ATTEMPTS_PER_PHASE)
            _write_report(report_path, report)
            return current_state, phase_row

        def created_in_state(current_state: WorldState, event: OpenActionResolvedEvent | None) -> bool:
            nonlocal artifact_id
            if event is None or event.create_artifact is None:
                return False
            candidate_id = uuid5(event.event_id, "open_action.artifact")
            if candidate_id not in current_state.entities:
                return False
            artifact_id = candidate_id
            return True

        stage = "create"
        state, create_step = await run_phase(
            "create",
            _CREATE_PROMPTS,
            created_in_state,
        )
        if create_step["status"] != "completed":
            report.update({"status": "failed", "stage": stage, "error": "attempt_limit_exhausted"})
        else:
            create_step["artifact_id"] = str(artifact_id)
            stage = "transfer"

            def transferred_to_holder(
                current_state: WorldState,
                event: OpenActionResolvedEvent | None,
            ) -> bool:
                if (
                    event is None
                    or event.transfer_artifact is None
                    or event.transfer_artifact.artifact_id != artifact_id
                    or event.transfer_artifact.new_holder_id != holder_id
                ):
                    return False
                current_item = current_state.entities.get(artifact_id)
                if current_item is None:
                    return False
                try:
                    holder = NarrativeArtifactComponent.model_validate(
                        current_item.components.get("narrative_artifact"),
                    ).holder_id
                except Exception:
                    return False
                return holder == holder_id

            state, transfer_step = await run_phase(
                "transfer",
                _TRANSFER_PROMPTS,
                transferred_to_holder,
            )
            if transfer_step["status"] != "completed":
                report.update({"status": "failed", "stage": stage, "error": "attempt_limit_exhausted"})
            else:
                transfer_step.update({
                    "artifact_id": str(artifact_id),
                    "new_holder_id": str(holder_id),
                })
                stage = "third_party_interaction"

                def third_party_interacted(
                    current_state: WorldState,
                    event: OpenActionResolvedEvent | None,
                ) -> bool:
                    if event is None or third_party_id not in event.participant_ids:
                        return False
                    visible = build_open_action_context(current_state, third_party_id)["local_items"]
                    witness = any(record.owner_id == third_party_id and record.source_event_id == event.event_id
                                  for record in current_state.knowledge)
                    return any(row["id"] == str(artifact_id) for row in visible) and (
                        witness or event.outcome in {"succeeded", "partial"}
                    )

                state, interaction_step = await run_phase(
                    "third_party_interaction",
                    _INTERACTION_PROMPTS,
                    third_party_interacted,
                )
                if interaction_step["status"] != "completed":
                    report.update({"status": "failed", "stage": stage, "error": "attempt_limit_exhausted"})
                else:
                    interaction_step.update({
                        "artifact_id": str(artifact_id),
                        "third_party_id": str(third_party_id),
                    })

        head = repository.read_world(scope, world_id, branch_id)
        replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
        artifact = head.state.entities.get(artifact_id) if artifact_id is not None else None
        final_holder = None
        if artifact is not None:
            try:
                final_holder = str(NarrativeArtifactComponent.model_validate(
                    artifact.components.get("narrative_artifact"),
                ).holder_id)
            except Exception:
                pass
        replay_matches = head.state_hash == replay.state_hash
        all_steps_completed = all(step.get("status") == "completed" for step in report["steps"])
        status = (
            "passed"
            if all_steps_completed and replay_matches and final_holder == str(holder_id)
            else "failed"
        )
        report.update({
            "status": status,
            "world_id": str(world_id),
            "branch_id": str(branch_id),
            "artifact": {
                "id": str(artifact_id) if artifact_id is not None else None,
                "name": artifact.name if artifact is not None else None,
                "holder_id": final_holder,
                "expected_holder_id": str(holder_id),
                "location_id": (
                    str(artifact.location_id)
                    if artifact is not None and artifact.location_id is not None else None
                ),
            },
            "replay": {
                "head_seq": head.last_seq,
                "head_hash": head.state_hash,
                "replay_hash": replay.state_hash,
                "matches": replay_matches,
            },
        })
        if status == "failed" and report.get("error") is None:
            report["error"] = "final_holder_or_replay_mismatch"
    except Exception as error:
        report.update({
            "status": "failed",
            "stage": stage,
            "error": type(error).__name__,
        })
    finally:
        _write_report(report_path, report)
        if database is not None:
            database.dispose()
    return report
