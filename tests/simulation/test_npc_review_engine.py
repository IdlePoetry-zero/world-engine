from uuid import UUID, uuid4, uuid5
from decimal import Decimal

import pytest

from world_engine.content import ContentCatalog
from world_engine.content.npc_autonomy_opening import add_standing_npc_reviews
from world_engine.domain.components import (
    GoalCondition, GoalRecord, InventoryComponent, NeedPressureComponent, NeedsComponent, NeedValue,
)
from world_engine.domain.models import ResourceAccount, WorldState
from world_engine.domain.occupations import WorkPosting
from world_engine.domain.npc_goal_completion import build_npc_goal_ignition_candidates
from world_engine.domain.npc_plan_review import NPC_PLAN_REVIEW_HANDLER_ID, build_npc_plan_review_schedule
from world_engine.domain.npc_plan_review import NPC_MODEL_UNAVAILABLE_REASON
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import RuleContext
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse, SimulationContext
from world_engine.simulation.engine import StaleDecisionResponse
from world_engine.simulation.npc_capabilities import preflight_npc_plan_step


@pytest.fixture(scope="module")
def review_world():
    draft = ContentCatalog().build_world("modern_city", "NPC review engine", "Player", seed=23)
    state = draft.state
    for goal in state.goals:
        actor = state.entities[goal.owner_id]
        if actor.kind != "character" or actor.id == state.player_id or actor.location_id is None:
            continue
        place = state.entities[actor.location_id].components.get("place", {})
        for route in place.get("routes", []):
            step = NpcPlanStep(capability_id="world.action.move.v1", arguments={
                "destination_id": route["to_place_id"], "route_id": route["route_id"],
            })
            checked = preflight_npc_plan_step(state, actor.id, step, RuleContext(
                world_id=draft.world_id, branch_id=draft.branch_id, command_id=uuid4(), actor_id=actor.id,
                ruleset_version=draft.ruleset_version,
            ))
            if checked.status == "journey_start":
                schedule = build_npc_plan_review_schedule(state, draft.world_id, actor.id, 0,
                                                         repeat_ticks=3600, max_runs=2)
                payload = state.model_dump(mode="python")
                # This fixture isolates successful completion and exact clock
                # accounting. Hazard/interruption and retry behavior have
                # separate tests; a random interrupted trip must not be
                # mistaken for a broken arrival reducer.
                for authored_route in payload["entities"][actor.location_id]["components"]["place"]["routes"]:
                    if authored_route["route_id"] == route["route_id"]:
                        authored_route["risk"] = "0"
                payload["scheduled_events"] = [schedule, *state.scheduled_events]
                return draft, WorldState.model_validate(payload), actor.id, goal.id, step
    raise AssertionError("The full world must provide an NPC with a legal route.")


def _context(draft, **changes):
    return SimulationContext(
        world_id=draft.world_id, branch_id=draft.branch_id, command_id=uuid4(),
        command_actor_id=uuid4(), state_version=0, world_seed="23", **changes,
    )


def _apply_all(state, events):
    for event in events:
        state = apply_event(state, event)
    return state


def test_review_accepts_a_bound_registered_policy_plan_without_advancing_time(review_world):
    draft, state, actor_id, goal_id, step = review_world
    context = _context(draft)
    engine = SimulationEngine()
    advance = WorldAdvancePlan(started_tick=0, target_tick=7200)
    pending = engine.plan_window(state, advance, context)
    assert pending.outcome == "decision_required" and not pending.events
    request, = pending.decision_requests
    assert request.kind == "npc.plan_review" and request.actor_id == actor_id
    plan = NpcPlan(
        plan_id=uuid5(request.request_id, f"npc.plan.v1:{actor_id}:0"), actor_id=actor_id,
        goal_ids=[goal_id], revision=1, status="ready", created_tick=0, updated_tick=0,
        next_review_tick=0, steps=[step], current_step=0, reason="Deterministic policy fixture.",
    )
    response = DecisionResponse(
        request_id=request.request_id, state_version=0, at_tick=0, source="policy", option_id="plan",
        npc_planning_status="ready", npc_plan=plan, npc_plan_state_hash=state_hash(state),
    )
    before = state_hash(state)
    resolution = engine.plan_window(state, advance, context.model_copy(update={"decision_responses": (response,)}))
    assert [event.type for event in resolution.events] == [
        "core.npc_plan_created.v1", "core.npc_plan_review_resolved.v1",
    ]
    after = _apply_all(state, resolution.events)
    assert after.current_tick == state.current_tick == 0
    assert state_hash(state) == before
    assert after.npc_plans[0] == plan
    assert after.scheduled_events[0].due_tick == 3600
    assert resolution.events[-1].source == "policy" and resolution.events[-1].model_call_id is None


@pytest.mark.parametrize(
    ("decline_reason", "expected_reason"),
    [
        ("The late shift conflicts with caring for my child.", "The late shift conflicts with caring for my child."),
        (None, None),
    ],
)
def test_review_records_an_explicit_private_work_refusal_with_optional_reason(
    review_world, decline_reason, expected_reason,
):
    draft, original, actor_id, goal_id, _step = review_world
    actor = original.entities[actor_id]
    employer_id = next(
        entity.id for entity in original.entities.values()
        if entity.kind in {"organization", "company", "government", "faction", "polity"}
    )
    posting_id = uuid4()
    posting = WorkPosting(
        posting_id=posting_id, employer_id=employer_id,
        location_id=actor.location_id, title="Evening workshop shift", slots=1,
        valid_from_tick=original.current_tick,
    )
    application_goal = GoalRecord(
        id=goal_id, owner_id=actor_id, title="Consider an evening workshop shift",
        description="A current local posting is available to consider.", priority=42,
        created_tick=original.current_tick, updated_tick=original.current_tick,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=actor_id,
            capability_id="world.action.take_job.v1", argument_key="posting_id",
            argument_value=str(posting_id),
        )],
    )
    goals = [application_goal if item.id == goal_id else item for item in original.goals]
    state = WorldState.model_validate(original.model_dump(mode="python") | {
        "goals": goals,
        "work_postings": [*original.work_postings, posting],
    })
    context = _context(draft)
    engine = SimulationEngine()
    advance = WorldAdvancePlan(started_tick=0, target_tick=7200)
    pending = engine.plan_window(state, advance, context)
    request, = pending.decision_requests
    response = DecisionResponse(
        request_id=request.request_id, state_version=0, at_tick=state.current_tick,
        source="model", option_id="plan", npc_planning_status="declined",
        npc_declined_goal_id=goal_id, npc_decline_reason=decline_reason,
        npc_plan_state_hash=state_hash(state), npc_model_call_id="work-refusal-fixture",
    )

    resolution = engine.plan_window(state, advance, context.model_copy(update={"decision_responses": (response,)}))
    review, = [event for event in resolution.events if event.type == "core.npc_plan_review_resolved.v1"]
    after = _apply_all(state, resolution.events)

    assert review.outcome == "declined"
    assert review.declined_goal_id == goal_id
    assert review.decline_reason == expected_reason
    assert after.current_tick == state.current_tick
    declined = next(item for item in after.goals if item.id == goal_id)
    assert declined.status == "abandoned"
    assert declined.private_closure_kind == "work_application_declined"
    assert declined.private_closure_note == expected_reason
    assert declined.evidence_refs == [review.event_id]
    assert declined.revision == application_goal.revision + 1


def test_standing_review_can_propose_a_resource_question_before_the_recorded_ration():
    draft = ContentCatalog().build_world(
        "modern_city", "Resident supply review", "Player", seed=20261201, pack_version="2.18.0",
    )
    state = add_standing_npc_reviews(draft.state, world_id=draft.world_id)
    roles = state.metadata["resource_roles"]
    water_resource_id = roles["water_resource_id"]
    actor_id = next(
        UUID(raw_id) for raw_id in state.metadata["content_index"]["other_resident_ids"]
        if (actor := state.entities[UUID(raw_id)])
        and NeedPressureComponent.model_validate(actor.components["need_pressure"]).rates_per_day.get("water", 0) > 30
        and any(row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
                and row.payload.get("actor_id") == raw_id for row in state.scheduled_events)
    )
    actor = state.entities[actor_id]
    schedule = next(
        row for row in state.scheduled_events
        if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID and row.payload.get("actor_id") == str(actor_id)
    )
    assert schedule.repeat_ticks == 14 * state.calendar.day_seconds
    assert schedule.due_tick < 14 * state.calendar.day_seconds

    water_account_id, water_account = next(
        (account_id, account) for account_id, account in state.resources.items()
        if account.owner_id == actor_id and account.account_type == "holder"
        and account.resource_id == water_resource_id
    )
    inventory = InventoryComponent.model_validate(actor.components["inventory"])
    water_lot = next(row for row in inventory.lots
                     if row.account_id == water_account_id and row.resource_id == water_resource_id)
    updated_lots = [
        row.model_copy(update={"quantity": Decimal("50")}) if row.lot_id == water_lot.lot_id else row
        for row in inventory.lots
    ]
    updated_actor = actor.model_copy(update={
        "components": {
            **actor.components,
            "needs": NeedsComponent(
                **(NeedsComponent.model_validate(actor.components["needs"]).model_dump(mode="python")
                   | {"water": NeedValue(value=20, critical_below=20)})
            ).model_dump(mode="json"),
            "inventory": inventory.model_copy(update={"lots": updated_lots}).model_dump(mode="json"),
        },
    })
    scheduled_events = [
        row.model_copy(update={"due_tick": 0}) if row.id == schedule.id else row
        for row in state.scheduled_events
    ]
    # Retain every other genesis schedule (including institutional reviews);
    # this fixture only moves the selected resident's review occurrence.
    assert {row.id for row in scheduled_events} == {row.id for row in state.scheduled_events}
    state = WorldState.model_validate(state.model_dump(mode="python") | {
        "entities": {**state.entities, actor_id: updated_actor},
        "resources": {
            **state.resources,
            water_account_id: water_account.model_copy(update={"balance": Decimal("50")}),
        },
        "scheduled_events": scheduled_events,
    })
    candidates = build_npc_goal_ignition_candidates(state, actor_id, allow_goal_less=True)
    supply_goal = next(
        goal for goal in candidates
        if any(condition.kind == "resource_balance_minimum"
               and condition.resource_id == water_resource_id for condition in goal.conditions)
    )

    context = SimulationContext(
        world_id=draft.world_id, branch_id=draft.branch_id, command_id=uuid4(),
        command_actor_id=uuid4(), state_version=0, world_seed="20261201",
    )
    engine = SimulationEngine()
    pending = engine.plan_window(
        state, WorldAdvancePlan(target_tick=1), context,
    )
    assert pending.decision_requests, str(pending)
    request = next(row for row in pending.decision_requests if row.actor_id == actor_id)
    proposed = NpcPlan(
        plan_id=uuid5(request.request_id, f"npc.plan.v1:{actor_id}:0"), actor_id=actor_id,
        goal_ids=[supply_goal.id], revision=1, status="ready", created_tick=0,
        updated_tick=0, next_review_tick=0,
        steps=[NpcPlanStep(capability_id="world.action.speak.v1", arguments={
            "target_ids": [str(next(entity_id for entity_id in state.entities
                                    if entity_id != actor_id and entity_id != state.player_id
                                    and state.entities[entity_id].kind in {"character", "person"}
                                    and state.entities[entity_id].location_id == actor.location_id))],
            "utterance": "Would you be willing to share drinking water if you have any?",
            "dialogue_action": "question",
        })],
        current_step=0, reason="Ask a known contact whether they can voluntarily share water.",
    )
    response = DecisionResponse(
        request_id=request.request_id, state_version=0, at_tick=0, source="model",
        option_id="plan", npc_planning_status="ready", npc_plan=proposed,
        npc_plan_state_hash=state_hash(state), npc_model_call_id="supply-review-test",
    )
    resolution = engine.plan_window(
        state, WorldAdvancePlan(target_tick=1),
        context.model_copy(update={"decision_responses": (response,)}),
    )
    assert any(event.type == "core.npc_plan_created.v1" for event in resolution.events)
    after = _apply_all(state, resolution.events)
    assert supply_goal.id in {goal.id for goal in after.goals}
    assert any(plan.actor_id == actor_id and supply_goal.id in plan.goal_ids for plan in after.npc_plans)


def test_provider_unavailable_policy_defer_preserves_an_existing_blocked_plan(review_world):
    draft, state, actor_id, goal_id, step = review_world
    blocked = NpcPlan(
        plan_id=uuid4(), actor_id=actor_id, goal_ids=[goal_id], revision=2, status="blocked",
        created_tick=0, updated_tick=0, next_review_tick=3600, steps=[step], current_step=0,
        attempts=1, last_failure="A previous action could not proceed.", reason="Keep the existing plan for review.",
    )
    state = state.model_copy(update={"npc_plans": [blocked]})
    context = _context(draft)
    pending = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=0, target_tick=7200), context,
    )
    request, = pending.decision_requests
    response = DecisionResponse(
        request_id=request.request_id, state_version=0, at_tick=0, source="policy", option_id="plan",
        npc_planning_status="defer", npc_planning_policy_reason=NPC_MODEL_UNAVAILABLE_REASON,
        npc_plan_state_hash=state_hash(state),
    )

    resolution = SimulationEngine().plan_window(
        state, WorldAdvancePlan(started_tick=0, target_tick=7200),
        context.model_copy(update={"decision_responses": (response,)}),
    )

    assert len(resolution.events) == 1
    assert resolution.events[0].type == "core.npc_plan_review_resolved.v1"
    assert resolution.events[0].reason == NPC_MODEL_UNAVAILABLE_REASON
    after = _apply_all(state, resolution.events)
    assert after.npc_plans == [blocked]
    assert after.current_tick == state.current_tick


def test_user_controlled_actor_review_is_skipped_without_a_model_request(review_world):
    draft, state, actor_id, _, _ = review_world
    context = _context(draft, externally_controlled_actor_ids=frozenset({actor_id}))
    resolution = SimulationEngine().plan_window(state, WorldAdvancePlan(target_tick=100), context)
    assert resolution.outcome == "advanced" and not resolution.decision_requests
    event, = resolution.events
    assert event.outcome == "skipped" and event.source == "policy"
    assert event.reason == "npc_review_actor_user_controlled"
    assert not _apply_all(state, resolution.events).npc_plans


def test_defer_records_a_review_but_stale_snapshot_cannot_replace_it(review_world):
    draft, state, _, _, _ = review_world
    context = _context(draft)
    engine = SimulationEngine()
    advance = WorldAdvancePlan(target_tick=100)
    request, = engine.plan_window(state, advance, context).decision_requests
    response = DecisionResponse(
        request_id=request.request_id, state_version=0, at_tick=0, source="model", option_id="plan",
        npc_planning_status="defer", npc_plan_state_hash=state_hash(state), npc_model_call_id="fixture-call",
    )
    bad = response.model_copy(update={"npc_plan_state_hash": "0" * 64})
    with pytest.raises(StaleDecisionResponse, match="snapshot"):
        engine.plan_window(state, advance, context.model_copy(update={"decision_responses": (bad,)}))
    result = engine.plan_window(state, advance, context.model_copy(update={"decision_responses": (response,)}))
    after = _apply_all(state, result.events)
    assert not after.npc_plans and after.current_tick == 0
    assert result.events[0].outcome == "defer" and result.events[0].model_call_id == "fixture-call"
