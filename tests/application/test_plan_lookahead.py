from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import time
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.adapters.models.contracts import ChatMessage, ModelRequest, RoleTask, TraceContext
from world_engine.application import plan_lookahead
from world_engine.application.plan_lookahead import PlanLookahead, _Draft, _next_reviews, _prepare
from world_engine.domain.components import (
    GoalCondition,
    GoalRecord,
    KnowledgeRecord,
    VisibilityScope,
)
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_plan_review import build_npc_plan_review_schedule
from world_engine.simulation.prefetch import NpcBeatPrefetchPolicy


def _scene(*, same_place: bool = False):
    world_id = uuid4()
    place_a, place_b, place_c = uuid4(), uuid4(), uuid4()
    actor_a, actor_b, actor_c = uuid4(), uuid4(), uuid4()
    entities = {
        place_a: WorldEntity(id=place_a, kind="place", name="Workshop A"),
        place_b: WorldEntity(id=place_b, kind="place", name="Workshop B"),
        place_c: WorldEntity(id=place_c, kind="place", name="Workshop C"),
        actor_a: WorldEntity(id=actor_a, kind="character", name="Ari", location_id=place_a),
        actor_b: WorldEntity(
            id=actor_b, kind="character", name="Bea", location_id=place_a if same_place else place_b,
        ),
        actor_c: WorldEntity(id=actor_c, kind="character", name="Cy", location_id=place_c),
    }
    goals = []
    resources = {}
    for actor in (actor_a, actor_b, actor_c):
        account_id = uuid4()
        resources[account_id] = ResourceAccount(
            resource_id="currency.coin", owner_id=actor, account_type="holder", balance="0",
        )
        goals.append(GoalRecord(
            id=uuid4(),
            owner_id=actor,
            title="Save one coin",
            created_tick=0,
            updated_tick=0,
            conditions=[GoalCondition(
                kind="resource_balance_minimum",
                subject_id=actor,
                resource_id="currency.coin",
                quantity="1",
            )],
        ))
    state = WorldState(
        current_tick=100,
        entities=entities,
        resources=resources,
        goals=goals,
    )
    schedules = [
        build_npc_plan_review_schedule(state, world_id, actor_a, 100),
        build_npc_plan_review_schedule(state, world_id, actor_b, 200),
        build_npc_plan_review_schedule(state, world_id, actor_c, 300),
    ]
    state = state.model_copy(update={"scheduled_events": schedules})
    return world_id, (actor_a, actor_b, actor_c), (place_a, place_b, place_c), state


def _decision(world_id, branch_id, job_id, actor_id, schedule, *, at_tick=100, version=7):
    return SimpleNamespace(
        kind="npc.plan_review",
        actor_id=actor_id,
        causal_subject_id=schedule.id,
        at_tick=at_tick,
        state_version=version,
        world_id=world_id,
        branch_id=branch_id,
        job_id=job_id,
    )


def _namespace_with(value, **changes):
    return SimpleNamespace(**(vars(value) | changes))


def _request(world_id, branch_id, job_id, *, request_id="request", parent_trace="parent", prompt="visible"):
    return ModelRequest(
        role_task=RoleTask.NPC_DECISION,
        messages=(ChatMessage("system", "system instructions"), ChatMessage("user", prompt)),
        output_schema={"type": "object"},
        trace_context=TraceContext(
            request_id=request_id,
            parent_trace=parent_trace,
            world_id=str(world_id),
            branch_id=str(branch_id),
            job_id=str(job_id),
        ),
    )


def _view(world_id, branch_id, state, version=7):
    return SimpleNamespace(
        state=state,
        branch=SimpleNamespace(branch_id=branch_id, state_version=version),
        world=SimpleNamespace(world_id=world_id, ruleset_version="test.lookahead.v1"),
    )


class _Repository:
    def __init__(self, view, controlled=()):
        self.view = view
        self.controlled = set(controlled)
        self.marked = []

    def borrow_simulation_input(self, _scope, _world_id, _branch_id):
        return self.view

    def world_actor_control_ids(self, _scope, _world_id):
        return frozenset(self.controlled)

    def mark_living_npc_prefetch_attempt(self, lease):
        self.marked.append(lease)


class _Jobs:
    def __init__(self, repository, *, policy=None, reserve_limit=None):
        self.repository = repository
        self.prefetch_policy = policy or NpcBeatPrefetchPolicy(
            enabled=True,
            max_concurrency=3,
            max_batch_size=4,
            max_window_days=7,
            max_total_prefetch_calls=12,
            deadline_seconds=20,
        )
        self.reserve_limit = reserve_limit
        self.reservations = []
        self.settlements = []

    def reserve_prefetch_budget(self, _lease, *, requested):
        self.reservations.append(requested)
        return requested if self.reserve_limit is None else min(requested, self.reserve_limit)

    def settle_prefetch_budget(self, _lease):
        self.settlements.append(len(self.repository.marked))
        return len(self.repository.marked)


class _Operations:
    def __init__(self, config=None):
        self.config = {"provider": "local-test", "model": "fixture"} if config is None else config
        self.store = SimpleNamespace(settings=lambda _scope: self.config)
        self.requests = []

    async def generate(self, _scope, request):
        self.requests.append(request)
        return SimpleNamespace(normalized_output={"kind": "defer", "reason": "fixture"})


class _BlockingOperations(_Operations):
    def __init__(self, *, block_primary):
        super().__init__()
        self.block_primary = block_primary
        self.primary_started = asyncio.Event()
        self.future_started = asyncio.Event()
        self.release_primary = asyncio.Event()
        self.release_future = asyncio.Event()
        self.primary_cancelled = False
        self.future_cancelled = False

    async def generate(self, _scope, request):
        self.requests.append(request)
        request_id = request.trace_context.request_id
        if request_id == "current":
            self.primary_started.set()
            if self.block_primary:
                try:
                    await self.release_primary.wait()
                except asyncio.CancelledError:
                    self.primary_cancelled = True
                    raise
        elif request_id == "future":
            self.future_started.set()
            try:
                await self.release_future.wait()
            except asyncio.CancelledError:
                self.future_cancelled = True
                raise
        return SimpleNamespace(normalized_output={"kind": "defer", "reason": request_id})


class _BlockingReservationJobs(_Jobs):
    def __init__(self, repository):
        super().__init__(repository)
        self.reserve_started = threading.Event()
        self.release_reserve = threading.Event()

    def reserve_prefetch_budget(self, _lease, *, requested):
        self.reservations.append(requested)
        self.reserve_started.set()
        assert self.release_reserve.wait(timeout=3)
        return requested


def test_next_reviews_requires_distinct_people_at_distinct_places_and_contiguous_schedule():
    world_id, (actor_a, actor_b, actor_c), (_place_a, _place_b, _place_c), state = _scene(same_place=True)
    branch_id, job_id = uuid4(), uuid4()
    schedule_a, schedule_b, schedule_c = state.scheduled_events
    decision = _decision(world_id, branch_id, job_id, actor_a, schedule_a)

    # A different person at the same place blocks the whole contiguous batch.
    assert _next_reviews(state, decision, world_id, set(), 1_000, 3) == []

    # A different person at a different place can be speculated about.
    disjoint = state.model_copy(update={"scheduled_events": [schedule_a, schedule_c]})
    future = _next_reviews(disjoint, decision, world_id, set(), 1_000, 3)
    assert [(who, place, row.id) for who, place, row in future] == [
        (actor_c, _place_c, schedule_c.id),
    ]

    # A controlled actor, too-short horizon, stale clock, wrong first row,
    # or a malformed earlier schedule stops the scan instead of skipping ahead.
    assert _next_reviews(disjoint, decision, world_id, {actor_c}, 1_000, 3) == []
    assert _next_reviews(disjoint, decision, world_id, set(), 250, 3) == []
    assert _next_reviews(
        disjoint, _namespace_with(decision, at_tick=101), world_id, set(), 1_000, 3,
    ) == []
    assert _next_reviews(
        disjoint, _namespace_with(decision, causal_subject_id=schedule_c.id), world_id, set(), 1_000, 3,
    ) == []

    malformed_c = schedule_c.model_copy(update={"dependencies": [uuid4()]})
    malformed = state.model_copy(update={"scheduled_events": [schedule_a, malformed_c]})
    assert _next_reviews(malformed, decision, world_id, set(), 1_000, 3) == []


def test_prepare_projects_only_visible_prompt_clock_and_preserves_schema():
    world_id, (actor_a, actor_b, _actor_c), _places, state = _scene()
    branch_id, job_id = uuid4(), uuid4()
    row_b = state.scheduled_events[1]
    own_note = KnowledgeRecord(
        id=uuid4(),
        owner_id=actor_b,
        holder_id=actor_b,
        claim="Bea remembers the blue awning at the market.",
        received_tick=90,
        kind="memory",
        visibility=VisibilityScope(policy="private"),
    )
    private_other_note = KnowledgeRecord(
        id=uuid4(),
        owner_id=actor_a,
        holder_id=actor_a,
        claim="PRIVATE_OTHER_ACTOR_FACT_7319",
        received_tick=90,
        kind="memory",
        visibility=VisibilityScope(policy="author_only"),
    )
    state = state.model_copy(update={"knowledge": [own_note, private_other_note]})
    view = _view(world_id, branch_id, state, version=12)
    job = SimpleNamespace(
        job_id=job_id,
        world_id=world_id,
        branch_id=branch_id,
        payload={"speed": "balanced", "depth": "standard"},
    )
    request = asyncio.run(_prepare(view, object(), frozenset(), job, actor_b, row_b))
    assert request is not None
    assert request.role_task is RoleTask.NPC_DECISION
    assert request.profile.speed.value == "balanced"
    assert request.profile.depth.value == "standard"
    assert request.trace_context.world_id == str(world_id)
    assert request.trace_context.branch_id == str(branch_id)
    assert request.trace_context.job_id == str(job_id)

    data = json.loads(request.messages[1].content)
    assert data["actor"]["id"] == str(actor_b)
    assert data["known_view"]["tick"] == row_b.due_tick
    assert data["known_view"]["dialogue_clock"] == {
        "now": row_b.due_tick,
        "one_hour_later": row_b.due_tick + 3600,
        "one_day_later": row_b.due_tick + state.calendar.day_seconds,
        "one_week_later": row_b.due_tick + 7 * state.calendar.day_seconds,
    }
    world_clock = data["known_view"]["temporal_context"]["world_clock"]
    assert world_clock["tick"] == row_b.due_tick
    assert world_clock["elapsed_days_since_world_start"] == round(
        row_b.due_tick / state.calendar.day_seconds, 3,
    )
    serialized_prompt = json.dumps(data, ensure_ascii=False)
    assert "PRIVATE_OTHER_ACTOR_FACT_7319" not in serialized_prompt
    assert "Bea remembers the blue awning at the market." in serialized_prompt

    options = request.output_schema["oneOf"]
    plan_schema = next(option for option in options if option["properties"]["kind"]["const"] == "plan")
    goal_ids = plan_schema["properties"]["goal_ids"]["items"]["enum"]
    assert any(goal.owner_id == actor_b and str(goal.id) in goal_ids for goal in state.goals)
    action_options = plan_schema["properties"]["steps"]["items"]["oneOf"]
    assert action_options
    assert all("capability_id" in option["properties"] for option in action_options)


def test_draft_is_invalidated_by_location_schedule_prompt_route_and_ttl_changes():
    world_id, (actor_a, _actor_b, _actor_c), (place_a, place_b, _place_c), state = _scene()
    branch_id, job_id = uuid4(), uuid4()
    row = state.scheduled_events[0]
    view = _view(world_id, branch_id, state)
    config = {"provider": "local-test", "model": "fixture"}
    base_request = _request(world_id, branch_id, job_id, request_id="forecast", parent_trace="forecast-parent")
    actual_request = replace(base_request, trace_context=replace(
        base_request.trace_context, request_id="current", parent_trace="current-parent",
    ))
    draft = _Draft(
        issued=time.monotonic(),
        location=place_a,
        revision=row.revision,
        config=config,
        request=base_request,
        answer=object(),
    )
    assert draft.matches(view, row, actor_a, config, actual_request, 60)

    moved_actor = state.entities[actor_a].model_copy(update={"location_id": place_b})
    moved_view = _view(
        world_id, branch_id,
        state.model_copy(update={"entities": {**state.entities, actor_a: moved_actor}}),
    )
    assert not draft.matches(moved_view, row, actor_a, config, actual_request, 60)
    assert not draft.matches(view, row.model_copy(update={"revision": row.revision + 1}),
                             actor_a, config, actual_request, 60)
    assert not draft.matches(view, row.model_copy(update={"status": "completed"}),
                             actor_a, config, actual_request, 60)
    assert not draft.matches(view, row.model_copy(update={"due_tick": row.due_tick + 1}),
                             actor_a, config, actual_request, 60)
    assert not draft.matches(view, row, actor_a, {**config, "model": "changed"}, actual_request, 60)
    changed_prompt = replace(actual_request, messages=(
        actual_request.messages[0], ChatMessage("user", "different visible prompt"),
    ))
    assert not draft.matches(view, row, actor_a, config, changed_prompt, 60)

    expired = replace(draft, issued=time.monotonic() - 61)
    assert not expired.matches(view, row, actor_a, config, actual_request, 60)


def test_resolve_consumes_a_ready_draft_once_and_discards_it_after_lease_fence_changes():
    world_id, (actor_a, _actor_b, _actor_c), (place_a, _place_b, _place_c), state = _scene()
    branch_id, job_id, worker_id = uuid4(), uuid4(), uuid4()
    row = state.scheduled_events[0]
    view = _view(world_id, branch_id, state, version=7)
    repository = _Repository(view)
    jobs = _Jobs(repository)
    operations = _Operations()
    lookahead = PlanLookahead(operations, jobs, object())
    lease = SimpleNamespace(
        world_id=world_id, branch_id=branch_id, job_id=job_id, worker_id=worker_id, fencing_token=1,
    )
    lookahead.fence = (world_id, branch_id, job_id, worker_id, lease.fencing_token)
    job = SimpleNamespace(
        job_id=job_id, world_id=world_id, branch_id=branch_id, job_type="simulation.world_advance",
        payload={
            "living_npc_prefetch_budget_remaining": 8,
            "living_npc_prefetch_horizon_tick": row.due_tick,
        },
    )
    decision = _decision(world_id, branch_id, job_id, actor_a, row)
    base = _request(world_id, branch_id, job_id, request_id="forecast", parent_trace="forecast-parent")
    actual = replace(base, trace_context=replace(base.trace_context, request_id="actual", parent_trace="actual-parent"))
    answer = SimpleNamespace(normalized_output={"kind": "defer", "reason": "cached"})
    draft = _Draft(
        time.monotonic(), place_a, row.revision, operations.config, base, answer,
    )
    assert lookahead._fresh(lease, decision, draft, actual)
    lookahead.queue[(actor_a, row.id, row.due_tick)] = draft

    async def invoke(models):
        return await models.generate(object(), actual)

    first = asyncio.run(lookahead.resolve(lease, job, decision, invoke))
    assert first is answer
    assert operations.requests == []
    assert lookahead.queue == {}

    second = asyncio.run(lookahead.resolve(lease, job, decision, invoke))
    assert second is not answer
    assert len(operations.requests) == 1
    assert lookahead.queue == {}

    # A worker takeover gets a new fencing token. Any draft created under the
    # old lease is cleared before it can be consumed.
    lookahead.queue[(actor_a, row.id, row.due_tick)] = _Draft(
        time.monotonic(), place_a, row.revision, operations.config, base, answer,
    )
    replacement_lease = _namespace_with(lease, fencing_token=2)
    third = asyncio.run(lookahead.resolve(replacement_lease, job, decision, invoke))
    assert third is not answer
    assert len(operations.requests) == 2
    assert lookahead.queue == {}


def test_fill_reserves_only_allowed_budget_and_binds_attempts_to_the_lease(monkeypatch):
    world_id, (actor_a, actor_b, _actor_c), _places, state = _scene()
    branch_id, job_id, worker_id = uuid4(), uuid4(), uuid4()
    schedule_a, schedule_b, _schedule_c = state.scheduled_events
    view = _view(world_id, branch_id, state, version=7)
    repository = _Repository(view)
    jobs = _Jobs(repository)
    operations = _Operations()
    scope = object()
    lookahead = PlanLookahead(operations, jobs, scope)
    lease = SimpleNamespace(
        world_id=world_id, branch_id=branch_id, job_id=job_id, worker_id=worker_id, fencing_token=3,
    )
    job = SimpleNamespace(
        job_id=job_id, world_id=world_id, branch_id=branch_id, job_type="simulation.world_advance",
        payload={
            "living_npc_prefetch_budget_remaining": 6,
            "living_npc_prefetch_horizon_tick": 250,
            "speed": "balanced",
            "depth": "standard",
        },
    )
    decision = _decision(world_id, branch_id, job_id, actor_a, schedule_a)
    future_request = _request(world_id, branch_id, job_id, request_id="future", prompt="projected future")

    async def prepare(_view, _scope, _controlled, _job, who, row):
        assert who == actor_b and row.id == schedule_b.id
        return future_request

    monkeypatch.setattr(plan_lookahead, "_prepare", prepare)
    actual_request = _request(world_id, branch_id, job_id, request_id="current")

    async def invoke(models):
        return await models.generate(scope, actual_request)

    result = asyncio.run(lookahead.resolve(lease, job, decision, invoke))
    assert result is not None
    assert jobs.reservations == [1]
    assert repository.marked == [lease]
    assert jobs.settlements == [1]
    assert len(operations.requests) == 2  # current proposal and one future draft
    assert (actor_b, schedule_b.id, schedule_b.due_tick) in lookahead.queue

    # Four calls are withheld for scheduled living beats. A job with only that
    # remainder cannot reserve an additional speculative generation.
    low_budget = SimpleNamespace(
        job_type="simulation.world_advance",
        payload={"living_npc_prefetch_budget_remaining": 4},
    )
    assert lookahead._capacity(low_budget) == 0



def test_fill_timeout_cancels_blocked_candidate_and_settles_reserved_budget(monkeypatch):
    world_id, (actor_a, actor_b, _actor_c), _places, state = _scene()
    branch_id, job_id, worker_id = uuid4(), uuid4(), uuid4()
    schedule_a, schedule_b, _schedule_c = state.scheduled_events
    view = _view(world_id, branch_id, state, version=7)
    repository = _Repository(view)
    policy = NpcBeatPrefetchPolicy(
        enabled=True, max_concurrency=3, max_batch_size=4, max_window_days=7,
        max_total_prefetch_calls=12, deadline_seconds=1,
    )
    jobs = _Jobs(repository, policy=policy)
    operations = _BlockingOperations(block_primary=False)
    lookahead = PlanLookahead(operations, jobs, object())
    lease = SimpleNamespace(
        world_id=world_id, branch_id=branch_id, job_id=job_id, worker_id=worker_id, fencing_token=5,
    )
    job = SimpleNamespace(
        job_id=job_id, world_id=world_id, branch_id=branch_id, job_type="simulation.world_advance",
        payload={
            "living_npc_prefetch_budget_remaining": 6,
            "living_npc_prefetch_horizon_tick": 250,
            "speed": "balanced",
            "depth": "standard",
        },
    )
    decision = _decision(world_id, branch_id, job_id, actor_a, schedule_a)

    async def prepare(_view, _scope, _controlled, _job, who, row):
        assert who == actor_b and row.id == schedule_b.id
        return _request(world_id, branch_id, job_id, request_id="future")

    monkeypatch.setattr(plan_lookahead, "_prepare", prepare)
    actual_request = _request(world_id, branch_id, job_id, request_id="current")

    async def invoke(models):
        return await models.generate(object(), actual_request)

    result = asyncio.run(lookahead.resolve(lease, job, decision, invoke))
    assert result.normalized_output["reason"] == "current"
    assert operations.future_started.is_set()
    assert operations.future_cancelled
    assert jobs.reservations == [1]
    assert repository.marked == [lease]
    assert jobs.settlements == [1]
    assert lookahead.queue == {}


def test_cancelling_resolve_waits_for_budget_reservation_and_refunds_it(monkeypatch):
    world_id, (actor_a, actor_b, _actor_c), _places, state = _scene()
    branch_id, job_id, worker_id = uuid4(), uuid4(), uuid4()
    schedule_a, schedule_b, _schedule_c = state.scheduled_events
    view = _view(world_id, branch_id, state, version=7)
    repository = _Repository(view)
    jobs = _BlockingReservationJobs(repository)
    operations = _BlockingOperations(block_primary=True)
    lookahead = PlanLookahead(operations, jobs, object())
    lease = SimpleNamespace(
        world_id=world_id, branch_id=branch_id, job_id=job_id, worker_id=worker_id, fencing_token=8,
    )
    job = SimpleNamespace(
        job_id=job_id, world_id=world_id, branch_id=branch_id, job_type="simulation.world_advance",
        payload={
            "living_npc_prefetch_budget_remaining": 6,
            "living_npc_prefetch_horizon_tick": 250,
            "speed": "balanced",
            "depth": "standard",
        },
    )
    decision = _decision(world_id, branch_id, job_id, actor_a, schedule_a)

    async def prepare(_view, _scope, _controlled, _job, who, row):
        assert who == actor_b and row.id == schedule_b.id
        return _request(world_id, branch_id, job_id, request_id="future")

    monkeypatch.setattr(plan_lookahead, "_prepare", prepare)
    actual_request = _request(world_id, branch_id, job_id, request_id="current")

    async def invoke(models):
        return await models.generate(object(), actual_request)

    async def cancel_after_reservation_starts():
        task = asyncio.create_task(lookahead.resolve(lease, job, decision, invoke))
        for _ in range(300):
            if jobs.reserve_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert jobs.reserve_started.is_set()
        task.cancel()
        await asyncio.sleep(0.03)
        jobs.release_reserve.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_after_reservation_starts())
    assert operations.primary_cancelled
    assert jobs.reservations == [1]
    assert repository.marked == []
    assert jobs.settlements == [0]
    assert lookahead.queue == {}


def test_planner_reuses_only_the_public_schema_prefix_across_actors():
    import json
    from uuid import uuid4

    from world_engine.application.npc_planning import _output_schema
    from world_engine.simulation.npc_capabilities import build_default_npc_capability_registry

    first, second = uuid4(), uuid4()
    registry = build_default_npc_capability_registry()
    schemas = [_output_schema({goal}, registry) for goal in (first, second)]
    assert schemas[0]["$defs"] == schemas[1]["$defs"]
    messages = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in schemas]
    prefix = [row.partition('"oneOf":')[0] for row in messages]
    assert prefix[0] == prefix[1] and '"$defs":' in prefix[0]
    assert messages[0].replace(str(first), str(second)) == messages[1]
    assert str(first) not in messages[1] and str(second) not in messages[0]
    assert messages[0].index('"steps":') < messages[0].index(str(first))
    assert '"title":"Destination Id"' not in messages[0]
    assert '"destination_id":{"format":"uuid"' in messages[0]


def test_only_explicit_worker_reader_can_borrow():
    from world_engine.application.worker_lease import verified_worker_reader

    class Repository:
        def read_world(self):
            return "detached"

        def borrow_simulation_input(self):
            return "read only"

    class Extension(Repository):
        pass

    assert verified_worker_reader(Repository())() == "read only"
    assert verified_worker_reader(Extension())() == "detached"
