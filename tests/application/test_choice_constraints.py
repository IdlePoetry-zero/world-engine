"""Fixed planner responses against live domain checks, without provider calls."""

import asyncio
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from world_engine.application.npc_planning import NpcPlanningApplication, _recent_method_evidence
from world_engine.application.visibility import project_player_state
from world_engine.domain.components import GoalCondition, GoalRecord, SkillValue
from world_engine.domain.models import AccessScope, ResourceAccount, TimeAdvancedEvent, WorldEntity, WorldState
from world_engine.domain.npc_personal_initiative import NPC_PERSONAL_INITIATIVE_POLICY, npc_personal_initiative_goals
from world_engine.domain.npc_plan_events import NpcPlanCreatedEvent, npc_plan_event_id
from world_engine.domain.npc_plan_review import (
    NPC_FAILURE_REVIEW_POLICY,
    NPC_GOAL_MILESTONE_POLICY,
    NPC_NO_SAME_PLAN_RETRY_POLICY,
    NPC_PLAN_REVIEW_HANDLER_ID,
    NPC_RECORD_PREFLIGHT_FAILURE_POLICY,
    build_npc_plan_review_schedule,
    npc_planning_preflight_state,
)
from world_engine.domain.npc_plans import NPC_SHARED_TRADE_POLICY, NPC_SHARED_TRAINING_POLICY, NpcPlan, NpcPlanStep
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER, RecordReturnPromiseIntent, RuleContext, TrainIntent
from world_engine.rules.engine import RuleEngine
from world_engine.simulation.contracts import SimulationContext
from world_engine.simulation.npc_plan_execution import build_npc_plan_execution_transition

WORLD, BRANCH, PLACE, PLAYER, BUYER, SELLER, GOAL, LISTING, CASH, STOCK, TOOL, STUDY = (
    UUID(int=i) for i in range(1, 13)
)
SKILL = "skill.calibration"
CALIPER = "item.caliper"
DEFER = {"kind": "defer", "reason": "Wait and reassess."}


def _market(stock=1, *, tool="1", expiry=None, carry=True, required=True):
    """A public listing and a separate, personally owned practice tool."""
    seller_inventory = (
        [{"lot_id": str(UUID(int=30)), "account_id": str(STOCK), "resource_id": CALIPER, "quantity": str(stock)}]
        if stock
        else []
    )
    inventory = [{"lot_id": str(UUID(int=31)), "account_id": str(CASH), "resource_id": "core.coin", "quantity": "10"}]
    if carry and tool != "0":
        inventory.append(
            {
                "lot_id": str(UUID(int=32)),
                "account_id": str(TOOL),
                "resource_id": CALIPER,
                "quantity": tool,
                "expiry_tick": expiry,
            }
        )
    lesson = {"required_training_tool": CALIPER} if required else {}
    return WorldState(
        player_id=PLAYER,
        metadata={
            "npc_choice_context_v2": True,
            "npc_autonomy_profile": "diverse_v1",
            NPC_SHARED_TRADE_POLICY: True,
            NPC_SHARED_TRAINING_POLICY: True,
            NPC_PERSONAL_INITIATIVE_POLICY: True,
            NPC_FAILURE_REVIEW_POLICY: True,
            NPC_NO_SAME_PLAN_RETRY_POLICY: True,
            NPC_RECORD_PREFLIGHT_FAILURE_POLICY: True,
        },
        entities={
            PLACE: WorldEntity(
                id=PLACE,
                kind="place",
                name="Public workshop",
                components={
                    "place": {"place_type": "settlement"},
                    "market": {
                        "currency_resource_id": "core.coin",
                        "offers": [
                            {
                                "listing_id": str(LISTING),
                                "seller_id": str(SELLER),
                                "resource_id": CALIPER,
                                "stock_account_id": str(STOCK),
                                "unit_price_minor": 3,
                            }
                        ],
                    },
                },
            ),
            PLAYER: WorldEntity(id=PLAYER, kind="character", location_id=PLACE),
            SELLER: WorldEntity(
                id=SELLER,
                kind="character",
                location_id=PLACE,
                name="Pat",
                components={"inventory": {"lots": seller_inventory}},
            ),
            BUYER: WorldEntity(
                id=BUYER,
                kind="character",
                location_id=PLACE,
                name="Kim",
                components={
                    "inventory": {"lots": inventory},
                    "skills": {"skills": {SKILL: lesson}},
                },
            ),
        },
        resources={
            CASH: ResourceAccount(owner_id=BUYER, resource_id="core.coin", balance="10"),
            STOCK: ResourceAccount(owner_id=SELLER, resource_id=CALIPER, balance=str(stock)),
            TOOL: ResourceAccount(owner_id=BUYER, resource_id=CALIPER, balance=tool),
        },
        goals=[
            GoalRecord(
                id=GOAL,
                owner_id=BUYER,
                title="Find a second caliper",
                conditions=[
                    GoalCondition(kind="resource_balance_minimum", subject_id=BUYER, resource_id=CALIPER, quantity=2),
                ],
            ),
            GoalRecord(
                id=STUDY,
                owner_id=BUYER,
                title="Practice calibration",
                conditions=[
                    GoalCondition(kind="skill_practice_minimum", subject_id=BUYER, skill_id=SKILL, quantity=300),
                ],
            ),
        ],
    )


def _ask(state, actor_id, output):
    before = state_hash(state)
    prompts = []

    class FixedModel:
        async def generate(self, scope, request):
            prompts.append(json.loads(request.messages[1].content))
            return SimpleNamespace(normalized_output=output)

    request = SimpleNamespace(
        request_id=uuid4(),
        world_id=WORLD,
        branch_id=BRANCH,
        actor_id=actor_id,
        expected_state_version=1,
    )
    proposal = asyncio.run(
        NpcPlanningApplication(FixedModel()).propose(
            AccessScope(user_id=uuid4(), tenant_id=uuid4()),
            request,
            state,
            actor_id,
            state_version=1,
        )
    )
    assert len(prompts) == 1, (proposal.status, proposal.message)
    assert state_hash(state) == before
    return proposal, prompts[0]


def _plan(goal, kind, **arguments):
    return {
        "kind": "plan",
        "reason": "Work towards the active objective.",
        "goal_ids": [str(goal)],
        "steps": [{"capability_id": f"world.action.{kind}.v1", "arguments": arguments}],
    }


def _record(state, plan):
    command = uuid4()
    created = NpcPlanCreatedEvent(
        event_id=npc_plan_event_id(command, "1.0.0", "created", plan.plan_id, 1),
        world_id=WORLD,
        branch_id=BRANCH,
        command_id=command,
        actor_id=plan.actor_id,
        ruleset_version="1.0.0",
        plan=plan,
    )
    return apply_event(state, created)


def _execute(state, plan):
    context = SimulationContext(
        world_id=WORLD,
        branch_id=BRANCH,
        command_id=uuid4(),
        world_seed="constraint-test",
        state_version=3,
        ruleset_version="1.0.0",
    )
    step = build_npc_plan_execution_transition(state, plan.plan_id, context)
    for event in step.events:
        state = apply_event(state, event)
    assert state_hash(state) == step.projected_state_hash
    return state, step


def _reviewable(state):
    scheduled = build_npc_plan_review_schedule(state, WORLD, BUYER, 0)
    exhausted = scheduled.model_copy(update={"completed_runs": 1, "status": "completed", "revision": 2})
    return state.model_copy(update={"scheduled_events": [exhausted]})


def _lesson(seconds=300):
    return _plan(STUDY, "train", skill_id=SKILL, duration_ticks=seconds)


@pytest.mark.parametrize(
    "options",
    [
        {"tool": "0"},
        {"tool": "0.999999"},
        {"carry": False},
        {"expiry": 0},
        {"expiry": 300},
    ],
)
def test_known_tool_deficit_blocks_only_the_affected_lesson_and_its_practice_goal(options):
    state = _market(**options)
    before = state_hash(state)
    # Another person holds a usable tool at the same place, which is not ours.
    assert state.resources[STOCK].balance == 1
    goals = npc_personal_initiative_goals(state, BUYER, limit=8)
    assert not any(g.conditions[0].skill_id == SKILL for g in goals)
    assert goals
    simulated, prompt = _ask(state, BUYER, _lesson())
    (own_skill,) = prompt["known_view"]["own_study_skills"]
    assert own_skill["required_training_tool"] == CALIPER
    assert own_skill["usable_training_ticks"] == (299 if options.get("expiry") == 300 else 0)
    assert simulated.status == "invalid" and simulated.error_code == "npc_plan_first_step_unavailable"
    assert simulated.plan is None
    assert str(TOOL) not in json.dumps(own_skill) and str(STOCK) not in json.dumps(prompt)
    context = RuleContext(world_id=WORLD, branch_id=BRANCH, command_id=uuid4(), actor_id=BUYER, ruleset_version="1.0.0")
    result = RuleEngine().evaluate(state, TrainIntent(skill_id=SKILL, duration_ticks=300), context)
    assert result.outcome.code == "required_tool_missing" and not result.events
    assert result.elapsed_ticks == 0 and state_hash(state) == before
    other = project_player_state(state.model_dump(mode="json"), str(PLAYER))
    assert other["own_study_skills"] == [] and SKILL not in json.dumps(other)


@pytest.mark.parametrize("options", [{"required": False, "tool": "0"}, {"expiry": 301}, {}])
def test_optional_training_tool_survives_completed_lessons_and_is_never_spent(options):
    state = _market(**options)
    before = state.resources
    lots = state.entities[BUYER].components["inventory"]
    assert any(g.conditions[0].skill_id == SKILL for g in npc_personal_initiative_goals(state, BUYER, limit=8))
    lesson, prompt = _ask(state, BUYER, _lesson())
    assert lesson.status == "ready" and lesson.first_step_preflight.status == "interval_required"
    if options.get("required") is False:
        assert "required_training_tool" not in SkillValue().model_dump(mode="json")
        assert "required_training_tool" not in prompt["known_view"]["own_study_skills"][0]
    started, _ = _execute(_record(state, lesson.plan), lesson.plan)
    assert started.npc_plans[0].status == "running"
    completed, step = _execute(apply_event(started, TimeAdvancedEvent(to_tick=300)), lesson.plan)
    assert step.reason_code == "training_completed"
    learned = completed.entities[BUYER].components["skills"]["skills"][SKILL]
    assert learned["trained_ticks"] == 300
    assert learned.get("required_training_tool") == (CALIPER if options.get("required", True) else None)
    assert completed.resources == before and completed.entities[BUYER].components["inventory"] == lots


def test_lost_tool_at_settlement_creates_one_bounded_review_and_a_new_choice_after_restock():
    state = _reviewable(_market())
    lesson, _ = _ask(state, BUYER, _lesson())
    started, _ = _execute(_record(state, lesson.plan), lesson.plan)
    # Controlled counterfactual after starting: ownership is unchanged, but
    # the item's physical lot is gone. The holder balance alone is insufficient.
    empty = _market(carry=False)
    no_tool = started.model_copy(update={"entities": empty.entities})
    due = apply_event(no_tool, TimeAdvancedEvent(to_tick=300))
    blocked, receipt = _execute(due, lesson.plan)
    assert receipt.reason_code == "required_tool_missing"
    assert blocked.entities[BUYER].components["skills"] == state.entities[BUYER].components["skills"]
    assert blocked.npc_plans[0].last_failure == "npc_training_required_tool_missing"
    (review,) = blocked.scheduled_events
    assert review.status == "queued" and review.due_tick == receipt.events[-1].automatic_review_tick > due.current_tick
    next_turn = apply_event(blocked, TimeAdvancedEvent(to_tick=review.due_tick))
    proposed, context = _ask(next_turn, BUYER, _lesson(600))
    assert context["own_recent_blocked_steps"][0]["failure_code"] == "npc_training_required_tool_missing"
    assert proposed.status == "invalid" and proposed.plan is None
    assert _ask(next_turn, BUYER, DEFER)[0].status == "defer"
    recovered = next_turn.model_copy(update={"entities": started.entities})
    again, _ = _ask(recovered, BUYER, _lesson(600))
    assert again.status == "ready" and again.first_step_preflight.status == "interval_required"


def _trade(quantity="1"):
    return _plan(GOAL, "trade", listing_id=str(LISTING), quantity=quantity)


def test_private_seller_stock_cannot_be_inferred_from_goals_or_from_suggested_steps():
    empty, stocked = _market(0), _market(1)
    empty_goals, full_goals = (npc_personal_initiative_goals(state, BUYER, limit=8) for state in (empty, stocked))
    assert empty_goals == full_goals
    assert any(g.conditions[0].capability_id == "world.action.trade.v1" for g in full_goals)
    not_available, first_context = _ask(empty, BUYER, _trade())
    available, next_context = _ask(stocked, BUYER, _trade())
    assert first_context == next_context
    assert str(STOCK) not in json.dumps(first_context)
    assert first_context["known_view"]["preflighted_reserve_purchase_choices"]
    assert not_available.status == available.status == "ready"
    assert not_available.first_step_preflight.resolution.outcome.code == "insufficient_stock"
    assert available.first_step_preflight.status == "interval_required"


def test_stock_failure_is_known_only_after_attempt_and_change_of_terms_is_not_a_restock():
    state = _reviewable(_market(0))
    first, context = _ask(state, BUYER, _trade())
    assert not context["own_recent_blocked_steps"]
    blocked, step = _execute(_record(state, first.plan), first.plan)
    assert step.outcome == "blocked" and step.reason_code == "insufficient_stock"
    assert blocked.resources == state.resources
    (review,) = blocked.scheduled_events
    assert review.status == "queued" and review.due_tick == step.events[-1].automatic_review_tick > state.current_tick
    next_turn = apply_event(blocked, TimeAdvancedEvent(to_tick=review.due_tick))
    repeat = _trade("1.0")
    repeat["reason"] = "Try this listing with a different maximum price."
    repeat["steps"][0]["arguments"]["price_ceiling"] = {"currency_resource_id": "core.coin", "max_total_minor": 6}
    rejected, known = _ask(next_turn, BUYER, repeat)
    assert known["own_recent_blocked_steps"][0]["failure_code"] == "insufficient_stock"
    assert rejected.status == "invalid" and rejected.error_code == "npc_plan_first_step_unavailable"
    assert "blocker" in rejected.message
    assert _ask(next_turn, BUYER, DEFER)[0].status == "defer"
    # With the same offer, the seller now actually owns a deliverable lot.
    restock = _market(1)
    restored = next_turn.model_copy(update={"entities": restock.entities, "resources": restock.resources})
    reopened, rechecked = _ask(restored, BUYER, repeat)
    assert known == rechecked
    assert reopened.status == "ready" and reopened.first_step_preflight.status == "interval_required"
    # Old failure is still an owned historical fact, no extra sale by proposing.
    assert restored.npc_plans[0].status == "blocked" and restored.resources[STOCK].balance == 1


def _commitment(state, milestone=False):
    state = state.model_copy(
        update={
            "metadata": {
                **state.metadata,
                "npc_return_commitment_reviews_v1": True,
                NPC_GOAL_MILESTONE_POLICY: milestone,
            }
        }
    )
    ctx = RuleContext(world_id=WORLD, branch_id=BRANCH, command_id=uuid4(), actor_id=BUYER, ruleset_version="1.0.0")
    booked = RuleEngine().evaluate(
        state,
        RecordReturnPromiseIntent(
            promisee_id=SELLER,
            resource_id=CALIPER,
            quantity=1,
            deadline_tick=86_400,
            private_text="I will return the borrowed caliper.",
        ),
        ctx,
    )
    assert booked.outcome.status == "succeeded", booked.outcome
    for event in booked.events:
        state = apply_event(state, event)
    review = next(row for row in state.scheduled_events if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID)
    return apply_event(state, TimeAdvancedEvent(to_tick=review.due_tick))


@pytest.mark.parametrize("risk", ["no_stock", "recipient_absent"])
def test_registered_promise_stays_actionable_while_immediate_hand_over_requires_current_evidence(risk):
    available = _commitment(_market(), milestone=True)
    (promise,) = available.relationship_promises
    goal = available.goals[-1]
    hand_over = _plan(goal.id, "fulfill_return_promise", promise_id=str(promise.id))
    # A similar-looking title without the registered commitment is still only a motivation.
    unrelated = goal.model_copy(update={"id": uuid4()})
    available = available.model_copy(update={"goals": [*available.goals, unrelated]})
    entities = available.entities.copy()
    if risk == "no_stock":
        entities[BUYER] = _market(carry=False).entities[BUYER]
    else:
        entities[SELLER] = entities[SELLER].model_copy(update={"location_id": None})
    constrained = available.model_copy(update={"entities": entities})
    rejected, context = _ask(constrained, BUYER, hand_over)
    assert rejected.status == "invalid" and rejected.error_code == "npc_plan_first_step_unavailable"
    active = {g["id"] for g in context["active_goals"]}
    interests = {g["id"] for g in context["known_view"]["long_term_interests"]}
    assert str(goal.id) in active and str(goal.id) not in interests
    assert str(unrelated.id) not in active and str(unrelated.id) in interests
    observed = context["known_view"]["own_promises"][0]["fulfillment_preflight"]
    assert observed["has_deliverable_stock"] == (risk != "no_stock")
    assert observed["delivery_at_current_place"] == (
        "not_observed_here" if risk == "recipient_absent" else "recipient_available_here"
    )
    # No availability to return now does not imply refusal, breach, or inability to prepare.
    decision = DEFER | {"promise_choice": {"promise_id": str(promise.id), "choice": "blocked"}}
    assert _ask(constrained, BUYER, decision)[0].status == "defer"
    if risk == "no_stock":
        prepare = _plan(goal.id, "trade", listing_id=str(LISTING), quantity="1")
        prepare["steps"] += hand_over["steps"]
        proposed, _ = _ask(constrained, BUYER, prepare)
        assert proposed.status == "ready" and proposed.first_step_preflight.status == "interval_required"
    assert constrained.relationship_promises[0].status == "active"
    assert not project_player_state(constrained.model_dump(mode="json"), str(PLAYER))["own_promises"]
    ready, _ = _ask(available, BUYER, hand_over)
    assert ready.status == "ready" and ready.first_step_preflight.resolution.outcome.code == "fulfill_return_promise"
    assert _ask(available, BUYER, decision)[0].status == "invalid"
    assert _ask(available, BUYER, DEFER)[0].status == "defer"
    returned = available
    for event in ready.first_step_preflight.proposed_events:
        returned = apply_event(returned, event)
    assert returned.relationship_promises[0].status == "fulfilled"
    assert returned.resources[TOOL].balance == 0 and returned.resources[STOCK].balance == 2
    assert next(g for g in returned.goals if g.id == goal.id).status == "succeeded"
    assert next(g for g in returned.goals if g.id == unrelated.id).status == "active"


def _meeting():
    venue, route = UUID(int=500), UUID(int=501)
    state = _market()
    people = state.entities.copy()
    origin = people[PLACE]
    people[PLACE] = origin.model_copy(
        update={
            "components": origin.components
            | {
                "place": {
                    "place_type": "settlement",
                    "routes": [
                        {
                            "route_id": str(route),
                            "from_place_id": str(PLACE),
                            "to_place_id": str(venue),
                            "travel_ticks": 60,
                        }
                    ],
                }
            }
        }
    )
    people[venue] = WorldEntity(id=venue, kind="place", name="Park", components={"place": {"place_type": "site"}})
    year = state.calendar.day_seconds * state.calendar.year_days
    for person_id in (BUYER, SELLER):
        actor = people[person_id]
        people[person_id] = actor.model_copy(
            update={
                "components": actor.components
                | {
                    "life": {
                        "birth_tick": -25 * year,
                        "lifespan_ticks": 80 * year,
                        "maturity_ticks": 18 * year,
                        "life_stage": "adult",
                    },
                    "known_places": [str(PLACE), str(venue)],
                    "capabilities": {"grants": ["world.travel"]},
                }
            }
        )
    state = WorldState.model_validate(
        state.model_dump(mode="python")
        | {
            "metadata": {**state.metadata, NPC_GOAL_MILESTONE_POLICY: True},
            "entities": people,
        }
    )

    def action(s, person, kind, **params):
        context = RuleContext(
            world_id=WORLD, branch_id=BRANCH, command_id=uuid4(), actor_id=person, ruleset_version="1.0.0"
        )
        outcome = RuleEngine().evaluate(s, {"kind": kind, **params}, context)
        assert outcome.outcome.status == "succeeded"
        (event,) = outcome.events
        return apply_event(s, event)

    proposed = action(
        state,
        SELLER,
        "propose_relationship_invitation",
        target_id=str(BUYER),
        meeting={"start_tick": 300, "end_tick": 400, "venue_id": str(venue)},
    )
    invitation_id = proposed.relationship_invitations[0].invitation_id
    assert proposed.goals == state.goals
    accepted = action(
        proposed, BUYER, "resolve_relationship_invitation", invitation_id=str(invitation_id), operation="accept"
    )
    return accepted, venue, route


def test_accepted_meeting_carries_its_exact_milestone_across_route_closure_without_forced_attendance():
    state, venue, route = _meeting()
    (goal,) = [g for g in state.goals if g.owner_id == BUYER and g.deadline == 399]
    travel = _plan(goal.id, "move", destination_id=str(venue), route_id=str(route))
    ready, prompt = _ask(state, BUYER, travel)
    assert ready.status == "ready" and ready.first_step_preflight.status == "journey_start"
    assert str(goal.id) in {item["id"] for item in prompt["active_goals"]}
    assert not prompt["known_view"]["long_term_interests"]
    before = state_hash(state)
    origin = state.entities[PLACE]
    road = origin.components["place"]["routes"][0]
    closed = origin.model_copy(
        update={
            "components": origin.components
            | {
                "place": {"place_type": "settlement", "routes": [road | {"is_open": False}]},
            }
        }
    )
    obstacle = state.model_copy(update={"entities": state.entities | {PLACE: closed}})
    rejected, context = _ask(obstacle, BUYER, travel)
    assert rejected.status == "invalid" and not context["known_routes"][0]["access_allowed_now"]
    assert _ask(obstacle, BUYER, DEFER)[0].status == "defer"
    # Same legal plan, but the route closes after the decision, before departure.
    blocked, receipt = _execute(_record(obstacle, ready.plan), ready.plan)
    assert receipt.outcome == "blocked"
    assert blocked.entities[BUYER].location_id == PLACE
    assert not blocked.travel_journeys and not blocked.relationship_invitations[0].meeting_attendance
    assert next(g for g in blocked.goals if g.id == goal.id).status == "active"
    reopened = blocked.model_copy(update={"entities": state.entities})
    retry, seen = _ask(reopened, BUYER, travel)
    assert seen["own_recent_blocked_steps"][0]["failure_code"] == receipt.reason_code
    assert retry.status == "ready" and retry.first_step_preflight.status == "journey_start"
    assert state_hash(state) == before


def _history_plan(goal, action, *, tick=0, actor=BUYER, **arguments):
    ACTION_INTENT_ADAPTER.validate_python({"kind": action, **arguments})
    return NpcPlan(
        plan_id=uuid4(),
        actor_id=actor,
        goal_ids=[goal],
        revision=2,
        status="completed",
        created_tick=tick,
        updated_tick=tick,
        steps=[NpcPlanStep(capability_id=f"world.action.{action}.v1", arguments=arguments)],
        current_step=1,
        attempts=1,
        reason="PRIVATE_PLAN_TEXT",
        evidence_refs=[uuid4()],
    )


def test_private_method_projection_keeps_the_original_question_separate_and_threads_replies():
    state = _market()
    first, second = (str(uuid4()) for _ in range(2))

    def speech(**kwargs):
        return _history_plan(GOAL, "speak", target_ids=[str(SELLER)], utterance="PRIVATE_MESSAGE", **kwargs)

    plans = [
        speech(dialogue_action="defer_question", dialogue_question_memory_id=first, dialogue_defer_until_tick=500),
        speech(dialogue_action="defer_question", dialogue_question_memory_id=first, dialogue_defer_until_tick=900),
        speech(dialogue_action="defer_question", dialogue_question_memory_id=second, dialogue_defer_until_tick=900),
        speech(
            dialogue_action="defer",
            dialogue_request_id=second,
            reply_to_memory_id=str(uuid4()),
            dialogue_defer_until_tick=500,
        ),
        speech(
            dialogue_action="defer",
            dialogue_request_id=second,
            reply_to_memory_id=str(uuid4()),
            dialogue_defer_until_tick=900,
        ),
        speech(reply_to_memory_id=first),
        speech(reply_to_memory_id=second),
        _history_plan(STUDY, "speak", actor=SELLER, target_ids=[str(BUYER)], utterance="PRIVATE_OTHER_ACTOR"),
    ]
    history = _recent_method_evidence(state.model_copy(update={"npc_plans": plans}), BUYER, state.goals)
    assert sorted(r["completed_steps"] for r in history) == [1, 1, 1, 2, 2]
    linked = [r["method"]["arguments"] for r in history if r["completed_steps"] == 2]
    assert {item.get("dialogue_question_memory_id") for item in linked} == {first, None}
    assert {item.get("dialogue_request_id") for item in linked} == {second, None}
    assert "PRIVATE_" not in json.dumps(history)


@pytest.mark.parametrize(
    ("action", "field", "extra"),
    [
        ("take_job", "posting_id", {}),
        ("offer_private_gift", "recipient_id", {"quantity": "1", "resource_id": CALIPER, "expires_at_tick": 900}),
        ("produce", "producer_id", {"recipe_id": "craft.caliper"}),
    ],
)
def test_method_groups_track_the_party_or_posting_but_not_attempt_or_new_goal_ids(action, field, extra):
    state = _market()
    repeated = state.goals[0].model_copy(update={"id": uuid4()})
    goals = [*state.goals, repeated]
    plans = []
    for target, goal in ((UUID(int=501), GOAL), (UUID(int=501), repeated.id), (UUID(int=502), GOAL)):
        plans.append(_history_plan(goal, action, **{field: str(target), **extra}))
    history = _recent_method_evidence(state.model_copy(update={"goals": goals, "npc_plans": plans}), BUYER, [repeated])
    by_target = {record["method"]["arguments"][field]: record for record in history}
    assert len(by_target) == 2
    assert by_target[str(UUID(int=501))]["completed_steps"] == 2
    assert by_target[str(UUID(int=501))]["same_goal_active"]
    assert not by_target[str(UUID(int=502))]["same_goal_active"]
    assert all(str(plan.plan_id) not in json.dumps(history) for plan in plans)


def test_same_profession_and_offers_preserve_distinct_owned_experience_and_repeated_practice_is_valid():
    # Two versions of the same professional, with the same facts except for
    # their own recent purpose. A fixed choice checks permissibility only.
    state = _market()
    actor = state.entities[BUYER]
    actor = actor.model_copy(update={"components": actor.components | {"public_role": "calibration technician"}})
    state = state.model_copy(update={"entities": state.entities | {BUYER: actor}})

    def note(goal, tick):
        return _history_plan(goal, "speak", tick=tick, target_ids=[str(SELLER)], utterance="PRIVATE_UTTERANCE")

    a = state.model_copy(update={"npc_plans": [note(GOAL, 0)]})
    b = state.model_copy(update={"npc_plans": [note(STUDY, 0)]})
    assert npc_personal_initiative_goals(a, BUYER, limit=8) == npc_personal_initiative_goals(b, BUYER, limit=8)
    contexts = [_ask(s, BUYER, DEFER)[1] for s in (a, b)]
    assert contexts[0]["active_goals"] == contexts[1]["active_goals"]
    assert [c["own_methods_last_month"][0]["purpose_kinds"] for c in contexts] == [
        ["resource_balance_minimum"],
        ["skill_practice_minimum"],
    ]
    assert "PRIVATE_UTTERANCE" not in json.dumps(contexts)
    for round_no in range(3):
        lesson, _ = _ask(state, BUYER, _lesson())
        assert lesson.status == "ready"
        start, _ = _execute(_record(state, lesson.plan), lesson.plan)
        state, done = _execute(apply_event(start, TimeAdvancedEvent(to_tick=300 * (round_no + 1))), lesson.plan)
        assert done.reason_code == "training_completed"
    learned = state.entities[BUYER].components["skills"]["skills"][SKILL]
    assert learned["trained_ticks"] == 900 and learned["experience"] == 3
    _, after = _ask(state, BUYER, DEFER)
    (training,) = after["own_methods_last_month"]
    assert training["completed_steps"] == 3 and training["last_tick"] == 900
    assert not after["own_unproductive_repetitions"]


def test_return_attempt_loses_stock_after_a_ready_proposal_without_settling_the_promise():
    state = _commitment(_market(), milestone=True)
    (promise,) = state.relationship_promises
    goal = state.goals[-1]
    decision = _plan(goal.id, "fulfill_return_promise", promise_id=str(promise.id))
    first, _ = _ask(state, BUYER, decision)
    assert first.status == "ready"
    # Use the normal preflight view of the zero-time review barrier. This
    # isolates the changed stock before actual step execution.
    reviewed = npc_planning_preflight_state(state, WORLD)
    stale = reviewed.model_copy(update={"entities": _market(carry=False).entities})
    blocked, step = _execute(_record(stale, first.plan), first.plan)
    assert step.outcome == "blocked" and step.reason_code == "promise_action_unavailable"
    assert blocked.relationship_promises == state.relationship_promises
    assert blocked.resources == state.resources
    assert blocked.goals[-1].status == "active"
    (review,) = [row for row in blocked.scheduled_events if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID]
    assert blocked.current_tick < review.due_tick < promise.deadline_tick
    later = apply_event(blocked, TimeAdvancedEvent(to_tick=review.due_tick))
    pending, context = _ask(later, BUYER, decision)
    assert pending.status == "invalid"
    assert context["own_recent_blocked_steps"][0]["failure_code"] == "promise_action_unavailable"
    restored = later.model_copy(update={"entities": reviewed.entities})
    allowed, _ = _ask(restored, BUYER, decision)
    assert allowed.status == "ready"
    assert allowed.first_step_preflight.resolution.outcome.code == "fulfill_return_promise"
