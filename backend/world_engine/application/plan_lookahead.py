"""Bounded look-ahead for independent NPC goal reviews.

Only the first model generation can overlap another review. Private context
is compiled by the normal planner from the current verified branch. Only the
clock in the resulting prompt may be projected. All corrections, rule checks
and semantic reviews run at the actual decision boundary.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
import json
import logging
import time
from types import SimpleNamespace
from uuid import uuid5

from world_engine.adapters.models.contracts import RoleTask
from world_engine.domain.npc_plan_review import npc_review_dispatch_enabled, validate_npc_plan_review_schedule
from world_engine.simulation.windows.shared import _PHASE_ORDER

log = logging.getLogger("world_engine.runtime")


def _next_reviews(state, decision, world_id, controlled, horizon, limit):
    """Contiguous, disjoint, ordinary reviews within one simulated hour."""
    if (
        limit < 1
        or type(horizon) is not int
        or state.current_tick != decision.at_tick
        or horizon < state.current_tick
    ):
        return []
    ordered = sorted(
        (
            r
            for r in state.scheduled_events
            if r.status == "queued"
            and state.current_tick
            <= r.due_tick
            <= min(horizon, state.current_tick + state.calendar.day_seconds // 24)
        ),
        key=lambda r: (r.due_tick, _PHASE_ORDER[r.phase], r.priority, str(r.id)),
    )
    if not ordered or ordered[0].id != decision.causal_subject_id:
        return []
    seen, places, future = set(), set(), []
    for row in ordered[: limit + 1]:
        if (
            row.handler_id != "npc.goal_review"
            or row.dependencies
            or set(row.payload) - {"actor_id", "allow_goal_less"}
        ):
            break
        try:
            who = validate_npc_plan_review_schedule(state, row, world_id)
        except (ValueError, TypeError):
            break
        actor = state.entities.get(who)
        if (
            not actor
            or actor.status != "active"
            or who == state.player_id
            or who in controlled
            or who in seen
            or actor.location_id in places
            or (not seen and decision.actor_id != who)
        ):
            break
        place = state.entities.get(actor.location_id)
        if (
            not place
            or place.kind not in {"place", "location"}
            or place.status != "active"
            or any(p.actor_id == who and p.status in {"ready", "running"} for p in state.npc_plans)
        ):
            break
        if seen:
            if not any(
                g.owner_id == who
                and g.status == "active"
                and g.created_tick <= state.current_tick
                and (g.deadline is None or g.deadline >= row.due_tick)
                for g in state.goals
            ):
                if npc_review_dispatch_enabled(state) or not row.payload.get("allow_goal_less"):
                    break
            future.append((who, actor.location_id, row))
        seen.add(who)
        places.add(actor.location_id)
    return future


class _Captured(Exception):
    pass


class _PromptOnly:
    request = None

    async def generate(self, scope, request):
        self.request = request
        raise _Captured


async def _prepare(view, scope, controlled, job, who, row):
    from .npc_planning import NpcPlanningApplication

    planned = SimpleNamespace(
        request_id=uuid5(job.job_id, f"forecast:{row.id}:{row.revision}:{row.due_tick}"),
        world_id=job.world_id,
        branch_id=job.branch_id,
        job_id=job.job_id,
        actor_id=who,
        expected_state_version=view.branch.state_version,
        causal_subject_id=row.id,
        profile=SimpleNamespace(speed=job.payload["speed"], depth=job.payload["depth"]),
        repair_managed_externally=view.state.metadata.get("npc_proposal_repair_v1") is True,
    )
    out = _PromptOnly()
    try:
        await NpcPlanningApplication(out).propose(
            scope,
            planned,
            view.state,
            who,
            state_version=view.branch.state_version,
            externally_controlled_actor_ids=controlled,
            ruleset_version=view.world.ruleset_version,
        )
    except _Captured:
        request = out.request
        if request.role_task != RoleTask.NPC_DECISION:
            return None
        system, message = request.messages
        data = json.loads(message.content)
        if data["actor"]["id"] != str(who) or data["known_view"]["tick"] != view.state.current_tick:
            return None
        # Advance only clock anchors already present in the authorized
        # prompt. No projected statements, world facts or other actors' plans.
        visible = data["known_view"]
        visible["tick"] = row.due_tick
        delta = row.due_tick - view.state.current_tick
        for key in ("now", "one_hour_later", "one_day_later", "one_week_later"):
            visible["dialogue_clock"][key] += delta
        clock = visible["temporal_context"]["world_clock"]
        clock["tick"] = row.due_tick
        clock["elapsed_days_since_world_start"] = round(row.due_tick / view.state.calendar.day_seconds, 3)
        content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return replace(request, messages=(system, replace(message, content=content)))
    return None


@dataclass(frozen=True)
class _Draft:
    issued: float
    location: object
    revision: int
    config: dict
    request: object
    answer: object

    def matches(self, view, row, who, config, request, ttl):
        # Parent trace is specific to the speculative call. The actual
        # generation ID is retained on the response and in the spend ledger.
        actual = replace(
            request,
            trace_context=replace(
                request.trace_context,
                request_id=self.request.trace_context.request_id,
                parent_trace=self.request.trace_context.parent_trace,
            ),
        )
        actor = view.state.entities.get(who)
        return (
            time.monotonic() - self.issued <= ttl
            and actor is not None
            and actor.location_id == self.location
            and actor.status == "active"
            and row is not None
            and self.revision == row.revision
            and row.status == "queued"
            and row.due_tick == view.state.current_tick
            and config == self.config
            and actual == self.request
        )


class PlanLookahead:
    """One runtime worker, one active lease, at most three uncommitted drafts."""

    def __init__(self, operations, jobs, scope):
        self.operations, self.jobs, self.scope = operations, jobs, scope
        self.repository = jobs.repository
        self.policy = jobs.prefetch_policy
        self.queue = {}
        self.fence = None

    def clear(self):
        if self.queue:
            log.info("Plan prefetch unused=%d", len(self.queue))
        self.queue.clear()

    async def resolve(self, lease, job, decision, invoke):
        fence = (lease.world_id, lease.branch_id, lease.job_id, lease.worker_id, lease.fencing_token)
        if self.fence != fence:
            self.clear()
            self.fence = fence
        if decision.kind != "npc.plan_review":
            return await invoke(self.operations)
        if not self.policy.enabled or job.job_type != "simulation.world_advance":
            return await invoke(self.operations)
        key = (decision.actor_id, decision.causal_subject_id, decision.at_tick)
        for expires in list(self.queue):
            if expires[2] < decision.at_tick:
                self.queue.pop(expires)
                log.info("Plan prefetch unused=1")
        ready = self.queue.pop(key, None)
        first = True
        task = None

        async def generate(scope, request):
            nonlocal first, task
            if first and request.role_task == RoleTask.NPC_DECISION:
                first = False
                if ready is not None:
                    try:
                        ok = await asyncio.to_thread(self._fresh, lease, decision, ready, request)
                    except Exception as exc:
                        # A failed optional lookup cannot make an NPC defer.
                        log.info("Plan prefetch validation unavailable type=%s", type(exc).__name__)
                        ok = False
                    log.info("Plan prefetch hits=%d discarded=%d", int(ok), int(not ok))
                    if ok:
                        return ready.answer
                elif not self.queue and self._capacity(job) > 0:
                    task = asyncio.create_task(self._fill(lease, job, decision))
            return await self.operations.generate(scope, request)

        succeeded = False
        try:
            result = await invoke(SimpleNamespace(generate=generate))
            succeeded = True
            return result
        finally:
            if task is not None:
                if not succeeded:
                    task.cancel()
                outcomes = await asyncio.gather(task, return_exceptions=True)
                if isinstance(outcomes[0], BaseException):
                    self.clear()
                    log.info("Plan prefetch cancelled or unavailable type=%s", type(outcomes[0]).__name__)

    def _capacity(self, job):
        payload = job.payload
        remaining = payload.get("living_npc_prefetch_budget_remaining", 0)
        if type(remaining) is not int or payload.get("plan", {}).get("stop_conditions"):
            return 0
        # Leave a third of the common budget for scheduled living beats.
        return min(
            self.policy.max_concurrency - 1,
            self.policy.max_batch_size - 1,
            remaining - (self.policy.max_total_prefetch_calls + 2) // 3,
        )

    def _fresh(self, lease, decision, ready, request):
        view = self.repository.borrow_simulation_input(self.scope, lease.world_id, lease.branch_id)
        row = next((r for r in view.state.scheduled_events if r.id == decision.causal_subject_id), None)
        return (
            view.branch.state_version == decision.state_version
            and decision.actor_id not in self.repository.world_actor_control_ids(self.scope, lease.world_id)
            and ready.matches(
                view,
                row,
                decision.actor_id,
                self.operations.store.settings(self.scope),
                request,
                self.policy.deadline_seconds,
            )
        )

    def _snapshot(self, lease, decision, job):
        view = self.repository.borrow_simulation_input(self.scope, lease.world_id, lease.branch_id)
        if view.branch.state_version != decision.state_version:
            return None
        controlled = self.repository.world_actor_control_ids(self.scope, lease.world_id)
        horizon = job.payload.get("living_npc_prefetch_horizon_tick", decision.at_tick)
        candidates = _next_reviews(
            view.state, decision, lease.world_id, controlled, horizon, self._capacity(job)
        )
        return view, controlled, candidates, self.operations.store.settings(self.scope)

    async def _fill(self, lease, job, decision):
        async def candidate(who, location, row):
            request = await _prepare(view, self.scope, controlled, job, who, row)
            if request is None:
                return
            await asyncio.to_thread(self.repository.mark_living_npc_prefetch_attempt, lease)
            start = time.monotonic()
            answer = await self.operations.generate(self.scope, request)
            self.queue[(who, row.id, row.due_tick)] = _Draft(
                start, location, row.revision, config, request, answer
            )

        snapshot = await asyncio.to_thread(self._snapshot, lease, decision, job)
        if snapshot is None:
            return
        view, controlled, candidates, config = snapshot
        if not candidates:
            return
        # A SQLite call running in a thread cannot be cancelled. Wait for
        # its exact result and release the reservation even on shutdown.
        reservation = asyncio.create_task(
            asyncio.to_thread(self.jobs.reserve_prefetch_budget, lease, requested=len(candidates))
        )
        try:
            reserved = await asyncio.shield(reservation)
        except asyncio.CancelledError:
            if await reservation:
                await asyncio.to_thread(self.jobs.settle_prefetch_budget, lease)
            raise
        if not reserved:
            return
        try:
            async with asyncio.timeout(min(20, self.policy.deadline_seconds)):
                results = await asyncio.gather(
                    *(candidate(*args) for args in candidates[:reserved]), return_exceptions=True
                )
                for outcome in results:
                    if isinstance(outcome, BaseException):
                        log.info("Plan prefetch candidate unavailable type=%s", type(outcome).__name__)
        finally:
            sent = await asyncio.to_thread(self.jobs.settle_prefetch_budget, lease)
            log.info("Plan prefetch attempts=%d failed=%d", sent, sent - len(self.queue))
