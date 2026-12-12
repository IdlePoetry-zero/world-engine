"""Advance an existing Gensokyo save with the production leased simulation worker.

The public ``advance`` function accepts a caller-owned, cost-protected model
operations object and repository. It never creates a world or calls a model
provider on its own. A returned ``resume_token`` is the durable simulation job
ID and can be used by a later process to continue the same absolute target.

Examples::

    result = await advance(app, repo, scope, world_id, branch_id, Decimal("14"))
    if result["status"] == "waiting_input":
        # Return result["authorization_boundary"] to the player.
        ...
    await advance(app, repo, scope, world_id, branch_id, None,
                  resume_job_id=result["resume_token"])

    # Or resume by an absolute world-calendar day, even after the current tick
    # has moved, because the default idempotency key is target-bound.
    await advance(app, repo, scope, world_id, branch_id, None, target_day=720)

    # A player-visible, currently traversable route is required for travel.
    await advance(app, repo, scope, world_id, branch_id, Decimal("3"),
                  activity="travel", route_id=route_id,
                  commitment_conflict_preference="remind")
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND = PROJECT_ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


INTERNAL_PAUSE_REASONS = {
    "play_advance_checkpoint",
    "play_advance_model_unavailable",
    "play_advance_budget_rejected",
}
MAX_LEDGER_EVENTS = 20_000
MAX_RETURNED_CHANGES = 16


def _world_id(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _exact_duration_ticks(days: int | Decimal, day_seconds: int) -> int:
    if isinstance(days, bool) or not isinstance(days, (int, Decimal)):
        raise TypeError("days must be an int or Decimal; binary floats are not accepted")
    try:
        amount = Decimal(days) if isinstance(days, int) else days
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("days is not a valid decimal duration") from error
    if not amount.is_finite() or amount <= 0:
        raise ValueError("days must be a finite positive duration")
    # Decimal multiplication by the calendar scale is exact when the context
    # precision covers both operands. Reject fractions of a tick instead of
    # silently rounding the player's requested duration.
    precision = max(28, len(amount.as_tuple().digits) + len(str(day_seconds)) + 8)
    with localcontext() as context:
        context.prec = precision
        ticks = amount * day_seconds
    integral = ticks.to_integral_value()
    if ticks != integral:
        raise ValueError("days must resolve to a whole number of world ticks")
    result = int(integral)
    if result < 1 or result > 2**63 - 1:
        raise ValueError("duration is outside the supported world-clock range")
    return result


def _target_from_request(view, days, target_tick, target_day) -> tuple[int, int, str]:
    if sum(value is not None for value in (target_tick, target_day)) > 1:
        raise ValueError("choose only one of target_tick or target_day")
    if target_tick is not None:
        if isinstance(target_tick, bool) or type(target_tick) is not int:
            raise TypeError("target_tick must be an absolute integer tick")
        absolute = target_tick
        requested = "absolute_tick"
    elif target_day is not None:
        if isinstance(target_day, bool) or type(target_day) is not int or target_day < 0:
            raise TypeError("target_day must be a nonnegative absolute integer calendar day")
        absolute = target_day * view.state.calendar.day_seconds
        requested = "absolute_day"
    else:
        if days is None:
            raise ValueError("supply relative days, an absolute target, or a resume token")
        absolute = view.state.current_tick + _exact_duration_ticks(days, view.state.calendar.day_seconds)
        requested = "relative_days"
    if absolute <= view.state.current_tick:
        raise ValueError("the target must be later than the current branch tick")
    if absolute > 2**63 - 1:
        raise ValueError("target exceeds the supported world-clock range")
    return view.state.current_tick, absolute, requested


def _absolute_target_from_request(view, target_tick, target_day) -> tuple[int, str] | None:
    """Resolve an absolute target without requiring it to be in the future.

    This keeps a completed target-bound job idempotent when a fresh process
    retries the same target after the branch has reached or passed that tick.
    """
    if target_tick is not None and target_day is not None:
        raise ValueError("choose only one of target_tick or target_day")
    if target_tick is not None:
        if isinstance(target_tick, bool) or type(target_tick) is not int:
            raise TypeError("target_tick must be an absolute integer tick")
        return target_tick, "absolute_tick"
    if target_day is not None:
        if isinstance(target_day, bool) or type(target_day) is not int or target_day < 0:
            raise TypeError("target_day must be a nonnegative absolute integer calendar day")
        absolute = target_day * view.state.calendar.day_seconds
        if absolute > 2**63 - 1:
            raise ValueError("target exceeds the supported world-clock range")
        return absolute, "absolute_day"
    return None


def _generated_idempotency_key(branch_id: UUID, target_tick: int, *, activity: str | None,
                               route_id: UUID | str | None, preference: str | None,
                               actor_id: UUID | None) -> str:
    identity = {
        "activity": activity or "world_advance",
        "route_id": str(_world_id(route_id)) if route_id is not None else None,
        "commitment_conflict_preference": preference,
        "actor_id": str(actor_id) if actor_id is not None else None,
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()[:12]
    return f"gpa:{branch_id.hex}:{target_tick}:{fingerprint}"


def _ledger_rejection_count(app: Any) -> int | None:
    ledger = getattr(app, "ledger", None)
    summary = getattr(ledger, "summary", None)
    if not callable(summary):
        return None
    try:
        value = summary().get("rejected_calls")
        return int(value) if value is not None else None
    except Exception:
        return None


def _ledger_rejected_since(app: Any, baseline: int | None) -> bool:
    current = _ledger_rejection_count(app)
    return baseline is not None and current is not None and current > baseline


def _route_is_player_visible(view, actor_id: UUID, route_id: UUID) -> bool:
    from world_engine.application.visibility import project_player_state
    from world_engine.application.worlds import WorldApplication

    actor = view.state.entities.get(actor_id)
    if actor is None or actor.location_id is None:
        return False
    projection = project_player_state(view.state.model_dump(mode="json"), str(actor_id))
    options = WorldApplication.itinerary_route_options(view.state, actor, projection.get("entities", {}))
    return any(
        row.get("route_id") == str(route_id)
        and row.get("from_place_id") == str(actor.location_id)
        for row in options
    )


def _new_plan(view, *, target_tick: int, activity: str | None, route_id: UUID | str | None,
              commitment_conflict_preference: str | None):
    from world_engine.simulation import LongActionPlan, WorldAdvancePlan

    if activity is None:
        if route_id is not None or commitment_conflict_preference is not None:
            raise ValueError("route and commitment options require a long-action activity")
        return WorldAdvancePlan(started_tick=view.state.current_tick, target_tick=target_tick)

    if view.state.player_id is None:
        raise ValueError("this branch has no active player character for a long action")
    selected_route = _world_id(route_id) if route_id is not None else None
    if activity == "travel":
        if selected_route is None:
            raise ValueError("travel requires a route_id from the player's current visible routes")
        if not _route_is_player_visible(view, view.state.player_id, selected_route):
            raise ValueError("route_id is not currently available in the player's route projection")
    elif selected_route is not None:
        raise ValueError("route_id is only valid for activity='travel'")

    return LongActionPlan(
        actor_id=view.state.player_id,
        started_tick=view.state.current_tick,
        target_tick=target_tick,
        activity=activity,
        route_id=selected_route,
        depart_immediately=selected_route is not None,
        commitment_conflict_preference=commitment_conflict_preference,
    )


def _plan_start_target(job) -> tuple[int, int, dict[str, Any]]:
    raw = job.payload.get("plan")
    if not isinstance(raw, dict):
        raise ValueError("persisted simulation job has no validated plan")
    started_tick, target_tick = raw.get("started_tick"), raw.get("target_tick")
    if type(started_tick) is not int or type(target_tick) is not int or target_tick <= started_tick:
        raise ValueError("persisted simulation job has an invalid time range")
    return started_tick, target_tick, raw


def _event_payload_summary(payload: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    interesting = {
        "operation", "action", "decision", "status", "name", "title", "summary",
        "reason", "amount", "quantity", "resource_id", "currency_resource_id",
        "from_place_id", "to_place_id", "destination_id", "target_id", "actor_id",
        "subject_id", "organization_id", "listing_id", "route_id", "choice",
        "value", "old_value", "new_value", "outcome", "code", "clock_id",
    }

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 2 or len(result) >= 8:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if len(result) >= 8:
                    return
                if key in interesting and isinstance(item, (str, int, bool, float)):
                    rendered = str(item)
                    result[key] = rendered[:160] if len(rendered) > 160 else item
                elif isinstance(item, (dict, list)):
                    visit(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:8]:
                visit(item, depth + 1)

    visit(payload)
    return result


def _payload_entity_ids(payload: Any) -> set[UUID]:
    names = {
        "actor_id", "entity_id", "subject_id", "target_id", "person_id", "organization_id",
        "place_id", "from_place_id", "to_place_id", "owner_id", "holder_id", "recipient_id",
        "candidate_id", "voter_id", "initiator_id", "participant_id",
    }
    found: set[UUID] = set()

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if key in names and isinstance(item, str):
                    try:
                        found.add(UUID(item))
                    except (ValueError, AttributeError):
                        pass
                elif isinstance(item, (dict, list)):
                    visit(item, depth + 1)
        elif isinstance(value, list):
            for item in value[:500]:
                visit(item, depth + 1)

    visit(payload)
    return found


def _read_job_events(
    repo, scope, job, day_seconds: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[UUID], bool]:
    """Read only this job's commits, starting near its persisted input version."""
    cursor = max(0, int(job.payload.get("initial_state_version", 0)))
    counters: Counter[str] = Counter()
    recent: list[dict[str, Any]] = []
    touched: set[UUID] = set()
    scanned = 0
    truncated = False
    while scanned < MAX_LEDGER_EVENTS:
        page = repo.list_events(
            scope, job.world_id, job.branch_id,
            after_seq=cursor, limit=min(500, MAX_LEDGER_EVENTS - scanned),
        )
        if not page.events:
            break
        scanned += len(page.events)
        cursor = page.next_cursor
        for event in page.events:
            if event.correlation_id != job.job_id:
                continue
            counters[event.type] += 1
            touched.update(_payload_entity_ids(event.payload))
            recent.append({
                "tick": event.tick,
                "day": str(Decimal(event.tick) / Decimal(day_seconds)),
                "type": event.type,
                "details": _event_payload_summary(event.payload),
            })
        if not page.has_more:
            break
        if cursor == 0:
            break
    else:
        truncated = True
    return (
        recent,
        [{"type": key, "count": value} for key, value in sorted(counters.items())],
        sorted(touched, key=str),
        truncated,
    )


def _authorization_boundary(job) -> dict[str, Any] | None:
    if job.status.value != "waiting_input":
        return None
    requests = (job.result or {}).get("decision_requests", [])
    player_requests = [
        request for request in requests
        if isinstance(request, dict) and request.get("decision_owner") == "user"
    ]
    return {
        "kind": "player_authorization_required",
        "message": "世界已推进到需要玩家决定的边界；先展示候选并取得明确选择，再恢复同一作业。",
        "requests": player_requests,
    }


def _result(repo, scope, job, *, requested_kind: str, worker_windows: int,
            boundary_override: dict[str, Any] | None = None) -> dict[str, Any]:
    from world_engine.domain.models import JobStatus

    job = repo.read_job(scope, job.job_id)
    view = repo.read_world(scope, job.world_id, job.branch_id)
    start_tick, target_tick, raw_plan = _plan_start_target(job)
    day_seconds = view.state.calendar.day_seconds
    current_tick = view.state.current_tick
    changes, event_types, touched_ids, truncated = _read_job_events(
        repo, scope, job, day_seconds,
    )
    entities = []
    for entity_id in touched_ids:
        entity = view.state.entities.get(entity_id)
        if entity is None:
            continue
        location = view.state.entities.get(entity.location_id) if entity.location_id is not None else None
        entities.append({
            "id": str(entity.id),
            "name": entity.name,
            "kind": entity.kind,
            "status": entity.status,
            "location": location.name if location is not None else None,
        })
    status = job.status.value
    boundary = boundary_override or _authorization_boundary(job)
    if status == JobStatus.FAILED.value and boundary and boundary.get("kind") == "worker_error":
        boundary = {**boundary, "message": "作业已失败并保留最后提交的状态。请先核对当前世界时刻和在途行程，再从该处新建后续作业。"}
    if boundary is None and status == JobStatus.PAUSED.value:
        reason = (job.result or {}).get("reason_code") or (job.result or {}).get("error")
        boundary = {"kind": "paused", "reason_code": reason} if reason else {"kind": "paused"}
    elif boundary is None and status == JobStatus.FAILED.value:
        reason = (job.result or {}).get("reason_code") or (job.result or {}).get("error")
        boundary = {"kind": "failed", "reason_code": reason} if reason else {"kind": "failed"}
    from world_engine.domain.travel_journeys import needs_fresh_departure

    replan = needs_fresh_departure(raw_plan, (boundary or {}).get("reason_code"))
    requested_ticks = target_tick - start_tick
    progressed_ticks = current_tick - start_tick
    return {
        "status": status,
        "job_id": str(job.job_id),
        "resume_token": str(job.job_id),
        "can_resume": status in {"paused", "queued", "running"} and not replan,
        "world": {"world_id": str(job.world_id), "title": view.world.title},
        "branch_id": str(job.branch_id),
        "requested_kind": requested_kind,
        "plan": {
            "activity": raw_plan.get("activity") or "world_advance",
            "route_id": raw_plan.get("route_id"),
            "commitment_conflict_preference": raw_plan.get("commitment_conflict_preference"),
        },
        "progress": {
            "start_tick": start_tick,
            "target_tick": target_tick,
            "current_tick": current_tick,
            "committed_through_tick": job.committed_through_tick,
            "day_seconds": day_seconds,
            "requested_days": str(Decimal(requested_ticks) / Decimal(day_seconds)),
            "advanced_days": str(Decimal(progressed_ticks) / Decimal(day_seconds)),
            "remaining_ticks": max(0, target_tick - current_tick),
            "absolute_target_day": target_tick // day_seconds,
            "target_day_remainder_ticks": target_tick % day_seconds,
            "windows_processed_this_call": worker_windows,
        },
        "ledger": {
            "event_count": sum(item["count"] for item in event_types),
            "event_types": event_types,
            "changes": changes[-MAX_RETURNED_CHANGES:],
            "touched_entities": entities[:MAX_RETURNED_CHANGES],
            "omitted_entity_count": max(0, len(entities) - MAX_RETURNED_CHANGES),
            "omitted_change_count": max(0, len(changes) - MAX_RETURNED_CHANGES),
            "truncated": truncated,
        },
        "authorization_boundary": boundary,
    }


async def advance(
    app: Any,
    repo: Any,
    scope: Any,
    world_id: UUID | str,
    branch_id: UUID | str,
    days: int | Decimal | None,
    *,
    target_tick: int | None = None,
    target_day: int | None = None,
    resume_job_id: UUID | str | None = None,
    idempotency_key: str | None = None,
    activity: str | None = None,
    route_id: UUID | str | None = None,
    commitment_conflict_preference: str | None = None,
    speed: str = "balanced",
    depth: str = "standard",
    worker_id: str | None = None,
    lease_seconds: int = 180,
    max_windows: int | None = None,
    resume_paused: bool = False,
) -> dict[str, Any]:
    """Advance an existing world through real leased SimulationJobs windows.

    ``days`` is a relative, exact duration in calendar days.  Alternatively,
    use ``target_tick`` (an absolute tick) or ``target_day`` (an absolute day
    from tick zero).  Store the returned ``resume_token`` and pass it as
    ``resume_job_id`` from a later process; the persisted plan keeps the same
    absolute destination while the current clock moves.

    For normal background simulation, omit ``activity``.  A player long action
    can supply e.g. ``activity="travel"`` and a ``route_id`` from the current
    player projection.  User-owned worker decisions are returned as an explicit
    authorization boundary and are never answered by this function.
    """
    from world_engine.application.simulation_jobs import SimulationJobs
    from world_engine.domain.models import JobStatus
    from world_engine.simulation import WorldAdvancePlan

    selected_world = _world_id(world_id)
    selected_branch = _world_id(branch_id)
    if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) or not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    if max_windows is not None and (type(max_windows) is not int or max_windows < 1):
        raise ValueError("max_windows must be a positive integer or None")
    if commitment_conflict_preference not in {None, "remind", "allow_miss"}:
        raise ValueError("commitment_conflict_preference must be 'remind' or 'allow_miss'")

    jobs = SimulationJobs(repo)
    view = await asyncio.to_thread(repo.read_world, scope, selected_world, selected_branch)
    requested_kind = "world_advance"

    job = None
    if resume_job_id is not None:
        job = await asyncio.to_thread(repo.read_job, scope, _world_id(resume_job_id))
        if (job.world_id, job.branch_id) != (selected_world, selected_branch):
            raise ValueError("resume token belongs to another world branch")
        if job.job_type not in {"simulation.world_advance", "simulation.long_action"}:
            raise ValueError("resume token is not a simulation job")
        requested_kind = job.payload.get("plan", {}).get("kind", "world_advance")
    elif idempotency_key is not None:
        job = await asyncio.to_thread(
            repo.find_job_by_key, scope, selected_world, selected_branch, idempotency_key,
        )
        if job is not None:
            requested_kind = job.payload.get("plan", {}).get("kind", "world_advance")

    if job is None:
        absolute_request = _absolute_target_from_request(view, target_tick, target_day)
        if absolute_request is not None:
            absolute_target, requested_kind = absolute_request
            selected_key = idempotency_key or _generated_idempotency_key(
                selected_branch,
                absolute_target,
                activity=activity,
                route_id=route_id,
                preference=commitment_conflict_preference,
                actor_id=view.state.player_id if activity is not None else None,
            )
            if not selected_key.strip() or len(selected_key) > 120:
                raise ValueError("idempotency_key must contain 1 to 120 characters")
            job = await asyncio.to_thread(
                repo.find_job_by_key, scope, selected_world, selected_branch, selected_key,
            )

        if job is None:
            _, absolute_target, requested_kind = _target_from_request(
                view, days, target_tick, target_day,
            )
            plan = _new_plan(
                view,
                target_tick=absolute_target,
                activity=activity,
                route_id=route_id,
                commitment_conflict_preference=commitment_conflict_preference,
            )
            selected_key = idempotency_key or _generated_idempotency_key(
                selected_branch,
                absolute_target,
                activity=activity,
                route_id=route_id,
                preference=commitment_conflict_preference,
                actor_id=view.state.player_id if activity is not None else None,
            )
            if not selected_key.strip() or len(selected_key) > 120:
                raise ValueError("idempotency_key must contain 1 to 120 characters")
            if isinstance(plan, WorldAdvancePlan):
                job = await asyncio.to_thread(
                    jobs.enqueue_world_advance,
                    scope, selected_world, selected_branch, plan,
                    idempotency_key=selected_key, speed=speed, depth=depth,
                )
            else:
                job = await asyncio.to_thread(
                    jobs.enqueue,
                    scope, selected_world, selected_branch, plan,
                    idempotency_key=selected_key, speed=speed, depth=depth,
                )
            requested_kind = plan.kind

    if (job.world_id, job.branch_id) != (selected_world, selected_branch):
        raise ValueError("simulation job belongs to another world branch")
    _, _, raw_plan = _plan_start_target(job)
    requested_kind = raw_plan.get("kind", requested_kind)

    if job.status == JobStatus.PAUSED:
        reason = (job.result or {}).get("reason_code")
        if resume_paused or reason in INTERNAL_PAUSE_REASONS:
            job = await asyncio.to_thread(repo.control_job, scope, job.job_id, "resume")
        else:
            return _result(repo, scope, job, requested_kind=requested_kind, worker_windows=0)
    if job.status in {JobStatus.WAITING_INPUT, JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}:
        return _result(repo, scope, job, requested_kind=requested_kind, worker_windows=0)

    selected_worker = worker_id or f"gensokyo-play:{uuid4().hex}"
    lease = await asyncio.to_thread(
        repo.claim_job, selected_worker, lease_seconds=1, job_type=job.job_type,
    )
    if lease is None:
        current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
        override = None
        if current.status == JobStatus.RUNNING:
            override = {"kind": "worker_active", "message": "另一个正式 worker 持有租约；可用同一 resume_token 稍后续算。"}
        return _result(repo, scope, current, requested_kind=requested_kind, worker_windows=0,
                       boundary_override=override)
    if lease.job_id != job.job_id:
        # claim_job is intentionally branch-agnostic.  Give a different queue
        # item only a one-second probe lease and leave its saved job untouched.
        return _result(
            repo, scope, job, requested_kind=requested_kind, worker_windows=0,
            boundary_override={"kind": "worker_queue_contention", "message": "队列中有更早的作业；稍后用同一 resume_token 重试。"},
        )

    lease = await asyncio.to_thread(repo.renew_job, lease, lease_seconds=lease_seconds)
    windows = 0
    boundary_override = None
    rejected_calls_before = _ledger_rejection_count(app)
    try:
        while True:
            if max_windows is not None and windows >= max_windows:
                current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
                if current.status == JobStatus.RUNNING:
                    job = await asyncio.to_thread(
                        repo.finish_job,
                        lease,
                        JobStatus.PAUSED,
                        committed_through_tick=current.committed_through_tick,
                        result={"reason_code": "play_advance_checkpoint"},
                    )
                else:
                    job = current
                break

            lease = await asyncio.to_thread(repo.renew_job, lease, lease_seconds=lease_seconds)
            outcome = await asyncio.to_thread(jobs.advance, scope, lease)
            windows += 1

            pending = getattr(outcome, "decision_requests", ())
            if pending:
                if any(request.decision_owner == "user" for request in pending):
                    # SimulationJobs has persisted the waiting-input status and
                    # its exact options. Never turn a player decision into an
                    # autonomous policy choice.
                    job = await asyncio.to_thread(repo.read_job, scope, job.job_id)
                    break
                if (
                    len(pending) == 1
                    and not getattr(outcome, "events", ())
                    and pending[0].decision_owner == "model"
                    and (pending[0].kind == "npc.plan_review" or pending[0].options)
                ):
                    lease = await asyncio.to_thread(repo.renew_job, lease, lease_seconds=lease_seconds)
                    current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
                    try:
                        from world_engine.runtime import _invoke_worker_model_decision

                        decision = await _invoke_worker_model_decision(
                            app, repo, scope, lease, current, pending[0],
                        )
                        # Reflection writes its receipt under the lease; the next
                        # normal window consumes it without a DecisionResponse.
                        if decision is None and pending[0].kind != "npc.reflection":
                            raise RuntimeError("worker model decision returned no receipt")
                    except Exception as error:
                        current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
                        budget_rejected = _ledger_rejected_since(app, rejected_calls_before)
                        if current.status == JobStatus.RUNNING:
                            job = await asyncio.to_thread(
                                repo.finish_job,
                                lease,
                                JobStatus.PAUSED,
                                committed_through_tick=current.committed_through_tick,
                                result={"reason_code": "play_advance_budget_rejected" if budget_rejected
                                        else "play_advance_model_unavailable",
                                        "error_type": type(error).__name__},
                            )
                        boundary_override = {
                            "kind": "budget_guard_rejected" if budget_rejected else "model_decision_unavailable",
                            "message": (
                                "成本保护拒绝了本轮模型调用；作业停在本轮开始前最后一个已提交边界，"
                                "没有提交规则代理决定。恢复预算后可用同一 resume_token 继续。"
                                if budget_rejected else
                                "模型决定未能在当前成本保护应用中完成；作业已暂停，可稍后用同一 resume_token 恢复。"
                            ),
                            "error_type": type(error).__name__,
                        }
                        break
                    if _ledger_rejected_since(app, rejected_calls_before):
                        current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
                        if current.status == JobStatus.RUNNING:
                            job = await asyncio.to_thread(
                                repo.finish_job,
                                lease,
                                JobStatus.PAUSED,
                                committed_through_tick=current.committed_through_tick,
                                result={"reason_code": "play_advance_budget_rejected"},
                            )
                        boundary_override = {
                            "kind": "budget_guard_rejected",
                            "message": (
                                "成本保护拒绝了本轮模型调用；作业停在本轮开始前最后一个已提交边界，"
                                "没有提交规则代理决定。恢复预算后可用同一 resume_token 继续。"
                            ),
                        }
                        break
                    outcome = await asyncio.to_thread(
                        jobs.advance, scope, lease, model_decision=decision,
                    )
                    windows += 1

            job = await asyncio.to_thread(repo.read_job, scope, job.job_id)
            if job.status != JobStatus.RUNNING:
                break
            following = getattr(outcome, "decision_requests", ())
            if (pending and len(pending) == 1 and getattr(outcome, "outcome", None) == "decision_required"
                    and len(following) == 1 and following[0].decision_owner == "model"
                    and (following[0].kind == "npc.plan_review" or following[0].options)
                    and following[0].request_id != pending[0].request_id):
                # A persisted reflection can expose the next actor at the
                # same tick. Match the production worker, without resending
                # an identical request or consuming a player's choice.
                continue
            if isinstance(outcome, dict):
                # JobRecord is a Pydantic object, not a dict. Keep this branch
                # for compatible repository wrappers that return plain maps.
                outcome_status = outcome.get("status")
                if outcome_status and outcome_status != JobStatus.RUNNING.value:
                    break
            elif getattr(outcome, "outcome", "advanced") not in {"advanced"}:
                # An unhandled model-only boundary is paused explicitly below.
                if job.status == JobStatus.RUNNING:
                    job = await asyncio.to_thread(
                        repo.finish_job,
                        lease,
                        JobStatus.PAUSED,
                        committed_through_tick=job.committed_through_tick,
                        result={"reason_code": "play_advance_model_unavailable"},
                    )
                    boundary_override = {
                        "kind": "model_decision_unavailable",
                        "message": "worker 暂停在尚未解析的模型决定边界。",
                    }
                break
    except asyncio.CancelledError:
        try:
            current = await asyncio.shield(asyncio.to_thread(repo.read_job, scope, job.job_id))
            if current.status == JobStatus.RUNNING:
                await asyncio.shield(asyncio.to_thread(
                    repo.finish_job,
                    lease,
                    JobStatus.PAUSED,
                    committed_through_tick=current.committed_through_tick,
                    result={"reason_code": "play_advance_checkpoint"},
                ))
        except Exception:
            # A hard process kill is still recoverable when this durable lease
            # expires; the next process can reclaim the running job.
            pass
        raise
    except Exception as error:
        current = await asyncio.to_thread(repo.read_job, scope, job.job_id)
        job = current
        budget_rejected = _ledger_rejected_since(app, rejected_calls_before)
        if current.status == JobStatus.RUNNING:
            # The worker has not committed this window. A short explicit pause
            # keeps the last durable checkpoint available for a later retry.
            try:
                job = await asyncio.to_thread(
                    repo.finish_job,
                    lease,
                    JobStatus.PAUSED,
                    committed_through_tick=current.committed_through_tick,
                    result={"reason_code": "play_advance_budget_rejected" if budget_rejected
                            else "play_advance_model_unavailable",
                            "error_type": type(error).__name__},
                )
            except Exception:
                pass
        boundary_override = {
            "kind": "budget_guard_rejected" if budget_rejected else "worker_error",
            "message": (
                "成本保护拒绝后，作业保留在最后一个已提交边界；没有提交规则代理决定。恢复预算后可用同一 resume_token 继续。"
                if budget_rejected else
                "作业已保留在最后一个已提交边界；可用同一 resume_token 重试。"
            ),
            "error_type": type(error).__name__,
        }

    return _result(
        repo, scope, job, requested_kind=requested_kind,
        worker_windows=windows, boundary_override=boundary_override,
    )


class _NoNetworkOperations:
    async def generate(self, *_args, **_kwargs):
        raise AssertionError("offline verification must not call any model provider")


async def offline_check() -> dict[str, Any]:
    """Run a short, no-network check against the official Gensokyo V4 pack."""
    from world_engine.application.world_pack_import import WorldPackApplication
    from world_engine.application.worlds import WorldApplication
    from world_engine.application.visibility import project_player_state
    from world_engine.content import ContentCatalog
    from world_engine.content.gensokyo_living_v4 import LIVING_V4_PACK_VERSION, build_living_v4_archive
    from world_engine.domain.models import AccessScope
    from world_engine.storage.database import Database
    from world_engine.storage.repository import WorldRepository

    with tempfile.TemporaryDirectory(prefix="gensokyo-play-advance-") as directory:
        database_path = Path(directory) / "offline.sqlite3"
        database = Database(f"sqlite:///{database_path.as_posix()}")
        database.create_schema()
        scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
        repo = WorldRepository(database)
        archive = build_living_v4_archive()
        importer = WorldPackApplication(WorldApplication(repo, ContentCatalog()))
        created = importer.import_world(
            scope,
            archive,
            hashlib.sha256(archive).hexdigest(),
            "offline-gensokyo-play-advance",
            opening_id="scarlet-mist",
        )
        world_id = UUID(str(created["world_id"]))
        branch_id = UUID(str(created["active_branch_id"]))
        before = repo.read_world(scope, world_id, branch_id)

        result = await advance(
            _NoNetworkOperations(), repo, scope, world_id, branch_id,
            Decimal("0.01"), max_windows=1,
        )
        assert result["status"] in {"succeeded", "paused", "running", "waiting_input"}, result
        assert result["progress"]["target_tick"] == before.state.current_tick + 864
        assert result["progress"]["current_tick"] >= before.state.current_tick
        assert result["resume_token"]

        route_view = repo.read_world(scope, world_id, branch_id)
        player_id = route_view.state.player_id
        projection = project_player_state(route_view.state.model_dump(mode="json"), str(player_id))
        route_options = WorldApplication.itinerary_route_options(
            route_view.state,
            route_view.state.entities[player_id],
            projection.get("entities", {}),
        )
        if not route_options:
            raise AssertionError("the V4 opening should expose a player-visible travel route")
        selected_route = route_options[0]["route_id"]
        travel = await advance(
            _NoNetworkOperations(), repo, scope, world_id, branch_id,
            Decimal("0.01"), activity="travel", route_id=selected_route,
            commitment_conflict_preference="remind", max_windows=1,
        )
        assert travel["plan"]["activity"] == "travel"
        assert travel["plan"]["route_id"] == selected_route

        # A new repository handle simulates a fresh process reading only the
        # durable SQLite job and its absolute plan.
        resumed_repo = WorldRepository(Database(f"sqlite:///{database_path.as_posix()}"))
        resumed = await advance(
            _NoNetworkOperations(), resumed_repo, scope, world_id, branch_id,
            None, resume_job_id=result["resume_token"], max_windows=1,
        )
        resumed_travel = await advance(
            _NoNetworkOperations(), resumed_repo, scope, world_id, branch_id,
            None, resume_job_id=travel["resume_token"], max_windows=1,
        )
        assert resumed["job_id"] == result["job_id"]
        assert resumed["progress"]["target_tick"] == result["progress"]["target_tick"]
        assert resumed_travel["job_id"] == travel["job_id"]
        assert resumed_travel["progress"]["target_tick"] == travel["progress"]["target_tick"]
        final = resumed_repo.read_world(scope, world_id, branch_id)
        if resumed["status"] == "succeeded":
            assert final.state.current_tick == before.state.current_tick + 864
        database.dispose()
        resumed_repo.database.dispose()
        return {
            "offline": True,
            "world_title": created["title"],
            "job_id": resumed["job_id"],
            "status": resumed["status"],
            "target_tick": resumed["progress"]["target_tick"],
            "current_tick": resumed["progress"]["current_tick"],
            "event_count": resumed["ledger"]["event_count"],
            "travel_job_status": resumed_travel["status"],
            "route_id": selected_route,
            "network_calls": 0,
            "pack_version": LIVING_V4_PACK_VERSION,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline-check", action="store_true",
        help="validate the worker path on a temporary published Gensokyo pack without model calls",
    )
    args = parser.parse_args()
    if not args.offline_check:
        parser.print_help()
        return
    print(json.dumps(asyncio.run(offline_check()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
