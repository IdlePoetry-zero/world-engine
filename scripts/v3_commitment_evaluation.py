"""Live, replay-checked acceptance runs for known-commitment long actions.

This module deliberately has no model fallback or scripted choice. Every
commitment decision is sent through the caller's protected ``app.generate``
path by the regular worker decision dispatcher.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from world_engine.domain.components import LifeComponent
from world_engine.domain.models import (
    AccessScope,
    CommandEnvelope,
    JobStatus,
    NewWorld,
    ResourceAccount,
    WorldEntity,
    WorldState,
)
from world_engine.rules import RuleContext, RuleEngine
from world_engine.runtime import _invoke_worker_model_decision
from world_engine.simulation import LongActionPlan
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


DAY_SECONDS = 86_400
HERB_RESOURCE_ID = "core.herb"
COMMITMENT_OPTIONS = {
    "settle_commitment_interrupt",
    "settle_commitment_proceed",
}

# Each scenario passes its explicit, structured player preference through the
# same LongActionPlan used by the production job. The freeform sentence is kept
# as evidence only; no authorization is inferred from it or from duration.
# Expected model choices are never inputs.
SCENARIOS = (
    {
        "scenario_id": "remind_before_meeting",
        "duration_days": 7,
        "boundary_days": 3,
        "commitment_conflict_preference": "remind",
        "authorization_statement": "会面开始时提醒我，并在边界停下让我决定是否继续。",
    },
    {
        "scenario_id": "explicitly_accept_missing_meeting",
        "duration_days": 400,
        "boundary_days": 180,
        "commitment_conflict_preference": "allow_miss",
        "authorization_statement": "我明确接受错过会面及其可能后果，请继续原定长行动。",
    },
)


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf8",
    )


def _append_jsonl(path: Path, value: object) -> None:
    with path.open("a", encoding="utf8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")


def _all_event_records(repository, scope, world_id, branch_id):
    records = []
    cursor = 0
    while True:
        page = repository.list_events(
            scope,
            world_id,
            branch_id,
            after_seq=cursor,
            limit=250,
        )
        records.extend(page.events)
        if not page.has_more:
            return records
        if page.next_cursor <= cursor:
            raise RuntimeError("The event evidence cursor did not advance.")
        cursor = page.next_cursor


def _seed_state() -> tuple[WorldState, dict[str, object]]:
    place_id, player_id, companion_id, companion_account_id = (
        uuid4() for _ in range(4)
    )
    year_seconds = 360 * DAY_SECONDS

    def character(entity_id, name):
        return WorldEntity(
            id=entity_id,
            kind="character",
            name=name,
            location_id=place_id,
            components={
                "life": LifeComponent(
                    birth_tick=-20 * year_seconds,
                    lifespan_ticks=80 * year_seconds,
                    life_stage="adult",
                ).model_dump(mode="json")
            },
        )

    state = WorldState(
        player_id=player_id,
        current_tick=0,
        calendar={"day_seconds": DAY_SECONDS, "year_days": 360},
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="会面地点"),
            player_id: character(player_id, "玩家"),
            companion_id: character(companion_id, "同伴"),
        },
        resources={
            companion_account_id: ResourceAccount(
                resource_id=HERB_RESOURCE_ID,
                balance="0",
                owner_id=companion_id,
                account_type="holder",
            ),
        },
    )
    return state, {
        "place_id": place_id,
        "player_id": player_id,
        "companion_id": companion_id,
        "companion_account_id": companion_account_id,
    }


def _commit_rule_action(
    repository: WorldRepository,
    scope: AccessScope,
    world_id,
    branch_id,
    actor_id,
    intent: dict,
    *,
    idempotency_key: str,
) -> tuple[dict, ...]:
    view = repository.read_world(scope, world_id, branch_id)
    command_id = uuid4()
    context = RuleContext(
        world_id=world_id,
        branch_id=branch_id,
        command_id=command_id,
        actor_id=actor_id,
        ruleset_version=view.world.ruleset_version,
    )
    resolution = RuleEngine().evaluate(view.state, intent, context)
    if resolution.outcome.status != "succeeded":
        raise RuntimeError(
            f"Setup action {intent.get('kind')} failed: {resolution.outcome.model_dump(mode='json')}"
        )
    repository.commit_command(
        scope,
        world_id,
        branch_id,
        CommandEnvelope(
            command_id=command_id,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            expected_state_version=view.branch.state_version,
            command_type=f"action.{intent['kind']}",
            payload=intent,
        ),
        resolution.events,
    )
    return tuple(event.model_dump(mode="json") for event in resolution.events)


def _setup_accepted_commitments(
    repository: WorldRepository,
    scope: AccessScope,
    world_id,
    branch_id,
    ids: dict[str, object],
    boundary_tick: int,
) -> dict[str, object]:
    player_id = ids["player_id"]
    companion_id = ids["companion_id"]
    meeting_start = boundary_tick
    proposed = _commit_rule_action(
        repository,
        scope,
        world_id,
        branch_id,
        player_id,
        {
            "kind": "propose_relationship_invitation",
            "target_id": str(companion_id),
            "meeting": {
                "venue_id": str(ids["place_id"]),
                "start_tick": meeting_start,
                "end_tick": meeting_start + 3_600,
            },
        },
        idempotency_key="commitment-evaluation:meeting-proposed",
    )
    invitation_id = proposed[0]["resulting_invitation"]["invitation_id"]
    accepted = _commit_rule_action(
        repository,
        scope,
        world_id,
        branch_id,
        companion_id,
        {
            "kind": "resolve_relationship_invitation",
            "invitation_id": invitation_id,
            "operation": "accept",
        },
        idempotency_key="commitment-evaluation:meeting-accepted",
    )
    promise_events = _commit_rule_action(
        repository,
        scope,
        world_id,
        branch_id,
        player_id,
        {
            "kind": "record_return_promise",
            "promisee_id": str(companion_id),
            "resource_id": HERB_RESOURCE_ID,
            "quantity": "1",
            # Promise deadlines are inclusive; its registered breach schedule
            # becomes due one tick after this boundary, so set the deadline to
            # the preceding tick.
            "deadline_tick": boundary_tick - 1,
            "private_text": "答应在约定会面时把借来的灵草还给同伴。",
        },
        idempotency_key="commitment-evaluation:promise-recorded",
    )
    promise_event = next(
        (
            event
            for event in promise_events
            if event["type"] == "core.relationship_promise_recorded.v1"
        ),
        None,
    )
    if promise_event is None:
        raise RuntimeError(
            "The promise setup did not produce its registered creation event."
        )
    promise = promise_event["promise"]
    view = repository.read_world(scope, world_id, branch_id)
    invitation = next(
        row
        for row in view.state.relationship_invitations
        if str(row.invitation_id) == invitation_id
    )
    saved_promise = next(
        row for row in view.state.relationship_promises if str(row.id) == promise["id"]
    )
    schedule = next(
        row
        for row in view.state.scheduled_events
        if row.id == saved_promise.deadline_schedule_id
    )
    if (
        invitation.status != "accepted"
        or invitation.meeting is None
        or invitation.meeting.start_tick != boundary_tick
        or saved_promise.status != "active"
        or schedule.due_tick != boundary_tick
        or schedule.status != "queued"
    ):
        raise RuntimeError(
            "The setup did not leave both valid commitments active at the shared boundary."
        )
    return {
        "meeting_proposed_events": list(proposed),
        "meeting_accepted_events": list(accepted),
        "promise_recorded_events": list(promise_events),
        "invitation_id": invitation_id,
        "promise_id": str(saved_promise.id),
        "promise_schedule_id": str(schedule.id),
    }


async def _run_scenario(
    app, repository, scope, evidence_dir: Path, scenario: dict
) -> dict:
    scenario_id = scenario["scenario_id"]
    duration_ticks = scenario["duration_days"] * DAY_SECONDS
    boundary_tick = scenario["boundary_days"] * DAY_SECONDS
    state, ids = _seed_state()
    world = repository.create_world(
        scope, NewWorld(title=f"V3 commitment {scenario_id}", state=state)
    )
    world_id, branch_id = world.world.world_id, world.branch.branch_id
    setup = _setup_accepted_commitments(
        repository,
        scope,
        world_id,
        branch_id,
        ids,
        boundary_tick,
    )
    head = repository.read_world(scope, world_id, branch_id)
    plan = LongActionPlan(
        actor_id=ids["player_id"],
        started_tick=head.state.current_tick,
        target_tick=head.state.current_tick + duration_ticks,
        activity="wait",
        commitment_conflict_preference=scenario["commitment_conflict_preference"],
    )
    jobs = SimulationJobs(repository)
    job = jobs.enqueue(
        scope,
        world_id,
        branch_id,
        plan,
        idempotency_key=f"v3-commitment:{scenario_id}",
        speed="balanced",
        depth="deep",
        expected_state_version=head.branch.state_version,
    )
    lease = repository.claim_job(
        f"v3-commitment:{scenario_id}", job_type="simulation.long_action"
    )
    if lease is None or lease.job_id != job.job_id:
        raise RuntimeError(
            "The actual long-action job could not be claimed by the evaluation worker."
        )

    input_record = {
        "kind": "scenario_input",
        "scenario_id": scenario_id,
        "authorization": {
            "activity": "wait",
            "duration_seconds": duration_ticks,
            "duration_days": scenario["duration_days"],
            "target_tick": plan.target_tick,
            "commitment_conflict_preference": plan.commitment_conflict_preference,
            "preference_transmitted_to_job": True,
            "statement": scenario["authorization_statement"],
            "statement_transmitted_to_job": False,
        },
        "authorization_visibility_limit": (
            "The explicit enum preference is persisted in the queued plan and presented in the model decision "
            "context; the freeform statement is evidence only. Runtime enforcement follows the persisted enum, "
            "never model text or duration."
        ),
        "commitment_boundary": {
            "tick": boundary_tick,
            "meeting_start_tick": boundary_tick,
            "promise_deadline_tick": boundary_tick - 1,
            "promise_breach_due_tick": boundary_tick,
        },
        "choice_policy": "raw model choice recorded; persisted player preference controls runtime",
        "world_id": str(world_id),
        "branch_id": str(branch_id),
        "job_id": str(job.job_id),
        "setup": setup,
    }
    _append_jsonl(evidence_dir / "evidence.jsonl", input_record)
    interruptions = []
    model_choices = []
    model_judgments = []
    ancillary_decisions = []
    model_preference_mismatches = []
    reached_final = False

    for attempt in range(256):
        current_job = repository.read_job(scope, job.job_id)
        if current_job.status is JobStatus.SUCCEEDED:
            reached_final = True
            break
        if current_job.status is not JobStatus.RUNNING:
            raise RuntimeError(
                f"Unexpected job status {current_job.status.value} for {scenario_id}; evidence saved."
            )
        resolution = jobs.advance(scope, lease)
        _append_jsonl(
            evidence_dir / "evidence.jsonl",
            {
                "kind": "simulation_step",
                "scenario_id": scenario_id,
                "attempt": attempt,
                "outcome": resolution.outcome,
                "next_tick": resolution.next_tick,
                "interruption": resolution.interruption.model_dump(mode="json")
                if resolution.interruption
                else None,
                "events": [
                    event.model_dump(mode="json") for event in resolution.events
                ],
            },
        )

        if resolution.outcome == "decision_required":
            if len(resolution.decision_requests) != 1:
                raise RuntimeError(
                    "The simulation decision step returned an unexpected number of model requests."
                )
            (request,) = resolution.decision_requests
            is_commitment_choice = request.kind == "player.commitment_conflict"
            if is_commitment_choice and request.at_tick != boundary_tick:
                raise RuntimeError(
                    "The long-action job paused at an unexpected decision boundary: "
                    f"kind={request.kind}, at_tick={request.at_tick}, expected_tick={boundary_tick}."
                )
            if is_commitment_choice:
                offered = {option.option_id for option in request.options}
                if offered != COMMITMENT_OPTIONS:
                    raise RuntimeError(
                        f"Unexpected commitment decision options: {sorted(offered)}"
                    )
                expected_evidence = {setup["invitation_id"], setup["promise_id"]}
                actual_evidence = {str(item) for item in request.evidence_ids}
                if actual_evidence != expected_evidence:
                    raise RuntimeError(
                        "The boundary decision did not identify both accepted commitments: "
                        f"expected={sorted(expected_evidence)}, actual={sorted(actual_evidence)}."
                    )
            elif request.decision_owner != "model":
                raise RuntimeError(
                    f"The job reached unsupported user input: {request.kind}."
                )

            # The worker dispatcher builds the bound ModelRequest and invokes
            # app.generate(scope, request), retaining its configured provider,
            # credentials, budget ledger, and output validation.
            if hasattr(app, "case"):
                app.case = f"commitment-{scenario_id}"
            if hasattr(app, "tick"):
                app.tick = request.at_tick
            answer = await _invoke_worker_model_decision(
                app,
                repository,
                scope,
                lease,
                repository.read_job(scope, job.job_id),
                request,
            )
            if is_commitment_choice:
                if answer.source != "model" or answer.option_id not in offered:
                    raise RuntimeError(
                        "The protected model path did not return a selectable model decision."
                    )
                model_choices.append(answer.option_id)
                enforced_option = (
                    "settle_commitment_proceed"
                    if plan.commitment_conflict_preference == "allow_miss"
                    else "settle_commitment_interrupt"
                )
                judgment = {
                    "tick": request.at_tick,
                    "raw_model_choice": answer.option_id,
                    "enforced_preference": plan.commitment_conflict_preference,
                    "enforced_option": enforced_option,
                    "model_choice_overridden": answer.option_id != enforced_option,
                }
                model_judgments.append(judgment)
                if judgment["model_choice_overridden"]:
                    model_preference_mismatches.append({
                        "tick": request.at_tick,
                        "raw_model_choice": answer.option_id,
                        "enforced_preference": plan.commitment_conflict_preference,
                        "enforced_option": enforced_option,
                    })
            else:
                ancillary_decisions.append(
                    {
                        "kind": request.kind,
                        "source": answer.source,
                        "option_id": answer.option_id,
                    }
                )
            _append_jsonl(
                evidence_dir / "evidence.jsonl",
                {
                    "kind": "model_boundary_decision"
                    if is_commitment_choice
                    else "worker_model_decision",
                    "scenario_id": scenario_id,
                    "request": request.model_dump(mode="json"),
                    "response": answer.model_dump(mode="json", exclude_none=True),
                    "generation_path": "app.generate(scope, request)",
                },
            )
            if hasattr(app, "ledger"):
                ledger_summary = app.ledger.summary()
                if app.ledger.was_rejected_in_this_process() or ledger_summary.get(
                    "uncertain_calls", 0
                ) > getattr(app, "starting_uncertain", 0):
                    raise RuntimeError(
                        "The protected model budget guard stopped the acceptance run."
                    )
            resolution = jobs.advance(scope, lease, model_decision=answer)
            _append_jsonl(
                evidence_dir / "evidence.jsonl",
                {
                    "kind": "model_decision_applied",
                    "scenario_id": scenario_id,
                    "choice": answer.option_id,
                    "enforced_preference": plan.commitment_conflict_preference
                    if is_commitment_choice
                    else None,
                    "enforced_option": enforced_option if is_commitment_choice else None,
                    "outcome": resolution.outcome,
                    "next_tick": resolution.next_tick,
                    "events": [
                        event.model_dump(mode="json") for event in resolution.events
                    ],
                },
            )
            if is_commitment_choice:
                should_pause = plan.commitment_conflict_preference != "allow_miss"
                if (resolution.outcome == "stopped") != should_pause:
                    raise RuntimeError(
                        "The runtime did not enforce the persisted commitment preference."
                    )

        if resolution.outcome == "stopped":
            interruption = resolution.interruption
            if (
                interruption is None
                or interruption.reason_code != "known_commitment_interrupt"
            ):
                raise RuntimeError(
                    "The long action stopped for a reason other than its known commitment."
                )
            paused = repository.read_job(scope, job.job_id)
            if (
                paused.status is not JobStatus.PAUSED
                or paused.committed_through_tick != boundary_tick
            ):
                raise RuntimeError(
                    "Interrupt did not pause the actual job at its exact boundary tick."
                )
            if not model_choices or paused.payload.get("last_decision", {}).get("option_id") != model_choices[-1]:
                raise RuntimeError(
                    "The raw model judgment was not persisted with the paused job."
                )
            replay_at_pause = repository.replay(
                scope, world_id, branch_id, from_genesis=True
            )
            paused_head = repository.read_world(scope, world_id, branch_id)
            pause_replay_ok = replay_at_pause.state_hash == paused_head.state_hash
            if not pause_replay_ok:
                raise RuntimeError(
                    "The paused boundary did not replay to the same state hash."
                )
            paused_commitment = next(
                row
                for row in paused_head.state.relationship_promises
                if str(row.id) == setup["promise_id"]
            )
            if paused_commitment.status != "active":
                raise RuntimeError(
                    "The interrupt path settled the promise before the player resumed."
                )
            interruptions.append(
                {
                    "tick": boundary_tick,
                    "reason_code": interruption.reason_code,
                    "replay_verified": pause_replay_ok,
                    "promise_still_active": True,
                }
            )
            _append_jsonl(
                evidence_dir / "evidence.jsonl",
                {
                    "kind": "interrupt_paused_and_replayed",
                    "scenario_id": scenario_id,
                    "tick": boundary_tick,
                    "job_status": paused.status.value,
                    "last_decision": paused.payload.get("last_decision"),
                    "handled_commitment_ticks": paused.payload.get(
                        "handled_commitment_ticks", []
                    ),
                    "replay_verified": pause_replay_ok,
                },
            )
            repository.control_job(scope, job.job_id, "resume")
            lease = repository.claim_job(
                f"v3-commitment-resume:{scenario_id}",
                job_type="simulation.long_action",
            )
            if lease is None or lease.job_id != job.job_id:
                raise RuntimeError(
                    "The interrupted long-action job did not resume under a new lease."
                )
            _append_jsonl(
                evidence_dir / "evidence.jsonl",
                {
                    "kind": "job_resumed",
                    "scenario_id": scenario_id,
                    "job_id": str(job.job_id),
                    "tick": boundary_tick,
                },
            )

        if resolution.outcome not in {"advanced", "completed", "stopped"}:
            raise RuntimeError(f"Unexpected simulation outcome {resolution.outcome}.")

    final_job = repository.read_job(scope, job.job_id)
    final_view = repository.read_world(scope, world_id, branch_id)
    replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
    replay_verified = replay.state_hash == final_view.state_hash
    promise = next(
        row
        for row in final_view.state.relationship_promises
        if str(row.id) == setup["promise_id"]
    )
    invitation = next(
        row
        for row in final_view.state.relationship_invitations
        if str(row.invitation_id) == setup["invitation_id"]
    )
    breach_events = [
        record
        for record in _all_event_records(repository, scope, world_id, branch_id)
        if record.type in {"core.promise_breached.v1", "core.promise_breached.v2"}
        and (
            record.payload.get("promise_id")
            or record.payload.get("settlement", {}).get("promise_id")
        )
        == setup["promise_id"]
    ]
    result = {
        "kind": "scenario_result",
        "scenario_id": scenario_id,
        "world_id": str(world_id),
        "branch_id": str(branch_id),
        "job_id": str(job.job_id),
        "job_status": final_job.status.value,
        "target_tick": plan.target_tick,
        "final_tick": final_view.state.current_tick,
        "meeting_status": invitation.status,
        "meeting_start_tick": invitation.meeting.start_tick
        if invitation.meeting
        else None,
        "promise_status": promise.status,
        "promise_due_tick": boundary_tick,
        "player_authorization_statement": scenario["authorization_statement"],
        "commitment_conflict_preference": plan.commitment_conflict_preference,
        "preference_transmitted_to_job": True,
        "authorization_statement_transmitted_to_job": False,
        "breach_event_ids": [str(row.event_id) for row in breach_events],
        "model_choices": model_choices,
        "model_judgments": model_judgments,
        "ancillary_decisions": ancillary_decisions,
        "model_preference_mismatches": model_preference_mismatches,
        "interruptions": interruptions,
        "replay_verified": replay_verified,
        "head_state_hash": final_view.state_hash,
        "replay_state_hash": replay.state_hash,
        "head_sequence": final_view.branch.head_seq,
    }
    if (
        not reached_final
        or final_job.status is not JobStatus.SUCCEEDED
        or final_view.state.current_tick != plan.target_tick
        or promise.status != "breached"
        or invitation.status != "accepted"
        or len(breach_events) != 1
        or not replay_verified
        or not model_choices
        or bool(interruptions) != (plan.commitment_conflict_preference != "allow_miss")
    ):
        raise RuntimeError(f"Long-action acceptance result failed validation: {result}")
    _append_jsonl(evidence_dir / "evidence.jsonl", result)
    return result


async def evaluate_commitment_scenarios(app, theme: str) -> Path:
    """Run two protected-model scenarios and save structured event/replay evidence.

    ``app`` must expose the evaluator's protected ``generate(scope, request)``
    method, ``scope`` and ``folder``. This function itself never performs an
    HTTP request or create a provider client; when explicitly invoked, model
    output is requested only through the normal worker dispatcher and the
    evaluator's protected ``app.generate(scope, request)`` method.
    """
    if not callable(getattr(app, "generate", None)):
        raise TypeError(
            "The evaluator must expose its protected app.generate(scope, request) method."
        )
    scope = getattr(app, "scope", None)
    if not isinstance(scope, AccessScope):
        raise TypeError("The evaluator must provide its local AccessScope.")
    base_folder = Path(getattr(app, "folder"))
    run_id = uuid4().hex
    evidence_dir = base_folder / "commitments" / run_id
    evidence_dir.mkdir(parents=True, exist_ok=False)
    database = Database("sqlite:///" + (evidence_dir / "world.db").as_posix())
    database.create_schema()
    repository = WorldRepository(database)
    results = []
    try:
        for scenario in SCENARIOS:
            results.append(
                await _run_scenario(app, repository, scope, evidence_dir, scenario)
            )
        summary = {
            "theme": theme,
            "run_id": run_id,
            "evidence_file": str(evidence_dir / "evidence.jsonl"),
            "model_generation_path": "app.generate(scope, request)",
            "model_choice_was_not_preselected": True,
            "structured_preference_transmitted_to_job": True,
            "freeform_authorization_statement_transmitted_to_job": False,
            "authorization_visibility_limit": (
                "The production job stores only the explicit remind/allow_miss preference, not a freeform "
                "authorization sentence. The model's raw choice is recorded; the simulation runtime hard-enforces "
            "the stored preference independently of model text and action duration. Explicit travel preferences "
            "pause at the actual in-transit tick without moving the traveler; recurring work can pause at shift "
            "start/end boundaries but not in the middle of an active shift."
            ),
            "scenarios": results,
        }
        _write_json(evidence_dir / "summary.json", summary)
        return evidence_dir
    except Exception as error:
        _append_jsonl(
            evidence_dir / "evidence.jsonl",
            {
                "kind": "evaluation_error",
                "error_type": type(error).__name__,
                "message": str(error),
            },
        )
        raise
    finally:
        database.dispose()
