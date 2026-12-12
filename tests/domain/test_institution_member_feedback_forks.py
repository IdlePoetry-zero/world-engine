"""Replay both sides of one vacancy after a member applies or takes no action."""

from uuid import uuid4, uuid5

from test_organization_strategy_skill_development import (
    _context,
    _strategy_world_with_open_job,
)
from world_engine.content import ContentCatalog
from world_engine.content.organization_practices import (
    install_versioned_organization_strategies,
)
from world_engine.domain.components import (
    GovernanceComponent,
    InventoryComponent,
    NeedsComponent,
    NeedValue,
)
from world_engine.domain.models import (
    ResourceAccount,
    TimeAdvancedEvent,
    WorldEntity,
    WorldState,
)
from world_engine.domain.npc_plan_review import NPC_REVIEW_DISPATCH_POLICY
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.organization_strategy import (
    build_organization_strategy_schedule,
    organization_strategy_schedule_id,
)
from world_engine.domain.reducers import apply_event, ledger_postings, state_hash
from world_engine.rules import RuleEngine
from world_engine.simulation import SimulationEngine, WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse, SimulationContext


def _opening():
    base, org, member, posting = _strategy_world_with_open_job()
    peer = WorldEntity(
        id=uuid4(),
        kind="person",
        name="Another apprentice",
        location_id=base.entities[member].location_id,
        components=base.entities[member].components,
    )
    base = WorldState.model_validate(
        base.model_dump(mode="python")
        | {
            "entities": base.entities | {peer.id: peer},
            "metadata": base.metadata | {NPC_REVIEW_DISPATCH_POLICY: True},
            "resources": base.resources
            | {
                uuid4(): ResourceAccount(
                    resource_id="currency.coin", owner_id=peer.id, balance="20"
                ),
            },
        }
    )
    state = install_versioned_organization_strategies(
        base, pack_version="2.19.0", pack_id="modern_city"
    )
    return state, org, posting, {member, peer.id}


def _review(state, org, context):
    ident = organization_strategy_schedule_id(state.organizational_strategies[org])
    schedule = next(row for row in state.scheduled_events if row.id == ident)
    (event,) = (
        RuleEngine()
        .resolve_scheduled(
            state,
            schedule,
            context.model_copy(update={"command_id": uuid4()}),
        )
        .events
    )
    return event


def _choose(state, context, offer, horizon, apply_now):
    """Inject just one bounded, fixed response, then use normal simulation windows."""
    sim = SimulationEngine()
    ctx = SimulationContext(
        world_id=context.world_id,
        branch_id=context.branch_id,
        command_id=uuid4(),
        world_seed="one-vacancy",
        state_version=2,
    )
    advance = WorldAdvancePlan(started_tick=state.current_tick, target_tick=horizon)
    (decision,) = sim.plan_window(state, advance, ctx).decision_requests
    assert (
        decision.actor_id == offer.recipient_id and decision.kind == "npc.plan_review"
    )
    proposal = None
    if apply_now:
        proposal = NpcPlan(
            plan_id=uuid5(
                decision.request_id,
                f"npc.plan.v1:{decision.actor_id}:{decision.state_version}",
            ),
            actor_id=decision.actor_id,
            goal_ids=[offer.offered_goal.id],
            revision=1,
            status="ready",
            created_tick=state.current_tick,
            updated_tick=state.current_tick,
            next_review_tick=state.current_tick,
            current_step=0,
            reason="Apply to this posting.",
            steps=[
                NpcPlanStep(
                    capability_id="world.action.take_job.v1",
                    arguments={"posting_id": str(offer.posting_id)},
                )
            ],
        )
    response = DecisionResponse(
        request_id=decision.request_id,
        state_version=decision.state_version,
        at_tick=decision.at_tick,
        source="model",
        option_id="plan",
        npc_plan_state_hash=state_hash(state),
        npc_model_call_id="fixed-response",
        npc_planning_status="ready" if apply_now else "defer",
        npc_plan=proposal,
    )
    events = []
    ctx = ctx.model_copy(update={"decision_responses": (response,)})
    for _ in range(8):
        frame = sim.plan_window(state, advance, ctx)
        assert frame.events and not frame.decision_requests
        events.extend(frame.events)
        for event in frame.events:
            state = apply_event(state, event)
        if state.current_tick == horizon:
            return state, events
        ctx = ctx.model_copy(
            update={
                "command_id": uuid4(),
                "state_version": ctx.state_version + 1,
                "decision_responses": (),
            }
        )
        advance = WorldAdvancePlan(started_tick=state.current_tick, target_tick=horizon)
    raise AssertionError("The bounded appointment did not reach the next review.")


def test_occupied_vacancy_changes_a_cooperatives_second_review_and_its_beneficiary():
    genesis, organization, posting, candidates = _opening()
    context = _context()
    strategy = genesis.organizational_strategies[organization]
    first = _review(genesis, organization, context)
    assert first.review.review_index == 1 and first.review.reason == "action_executed"
    offer = first.review.work_application_offer
    assert (
        offer is not None
        and offer.recipient_id in candidates
        and offer.posting_id == posting
    )
    informed = apply_event(genesis, first)
    assert not informed.work_assignments and informed.resources == genesis.resources
    (wake,) = [
        row for row in informed.scheduled_events if row.handler_id == "npc.goal_review"
    ]
    elapsed = TimeAdvancedEvent(to_tick=wake.due_tick)
    shared = apply_event(informed, elapsed)
    second_tick = strategy.first_review_tick + strategy.review_interval_ticks
    for apply_now in (True, False):
        branch, events = _choose(shared, context, offer, second_tick, apply_now)
        second = _review(branch, organization, context)
        assert second.review.review_index == 2
        followup = next(
            row
            for row in second.review.goal_evaluations
            if row.goal_id == "institution.followup_work_application"
        )
        prior = next(
            row
            for row in followup.conditions
            if row.kind == "previous_review_action_feedback_is"
        )
        assert prior.observed_previous_review_index == 1
        assert (
            prior.observed_previous_review_selected_goal_id
            == first.review.selected_goal_id
        )
        assert (
            prior.observed_previous_review_reason == first.review.reason
            and prior.satisfied
        )
        final = apply_event(branch, second)
        assert final.resources == genesis.resources
        if apply_now:
            (assignment,) = final.work_assignments
            assert (assignment.actor_id, assignment.posting_id) == (
                offer.recipient_id,
                posting,
            )
            assert not followup.action_fundable
            assert second.review.work_application_offer is None
            practice = second.review.skill_development_offer
            assert practice is not None and practice.offered_goal in final.goals
            assert (
                final.entities[practice.recipient_id].components["skills"]
                == (genesis.entities[practice.recipient_id].components["skills"])
            )
        else:
            assert not final.work_assignments and followup.action_fundable
            other = second.review.work_application_offer
            assert other is not None and other.recipient_id in candidates - {
                offer.recipient_id
            }
            assert (
                other.offered_goal in final.goals and offer.offered_goal in final.goals
            )
        replay = WorldState.model_validate_json(genesis.model_dump_json())
        for event in (first, elapsed, *events, second):
            replay = apply_event(replay, event)
        assert state_hash(final) == state_hash(replay)


def test_service_eligibility_observes_demand_staff_presence_and_stock_received_last_cycle():
    base = (
        ContentCatalog()
        .build_world(
            "modern_city",
            "Local service forks",
            "Visitor",
            seed=25,
            pack_version="2.19.0",
        )
        .state
    )
    registered, service = next(
        (profile, goal.action)
        for profile in base.organizational_strategies.values()
        for goal in profile.goals
        if goal.action.kind == "provide_existing_supply"
    )
    # Keep the registered service conditions, move only its two review times
    # into an isolated interval before unrelated world activity.
    strategy = registered.model_copy(
        update={"first_review_tick": 0, "review_interval_ticks": 10}
    )
    wake = build_organization_strategy_schedule(strategy)
    organization = base.entities[strategy.organization_id]
    distributor = next(
        office.holder_id
        for office in GovernanceComponent.model_validate(
            organization.components["governance"]
        ).offices
        if office.holder_id and strategy.authority_tag in office.authority
    )
    visitor_id, account = uuid4(), uuid4()
    context = _context()
    for need, staffed in ((10, True), (20, True), (10, False)):
        person = WorldEntity(
            id=visitor_id,
            kind="person",
            name="Visitor",
            location_id=service.service_site_id,
            components={
                "needs": NeedsComponent.model_validate(
                    {
                        service.need_name: NeedValue(value=need, critical_below=20),
                    }
                ).model_dump(mode="json"),
                "inventory": InventoryComponent().model_dump(mode="json"),
            },
        )
        worker = base.entities[distributor]
        if staffed:
            worker = worker.model_copy(update={"location_id": service.service_site_id})
        state = WorldState.model_validate(
            base.model_dump(mode="python")
            | {
                "organizational_strategies": base.organizational_strategies
                | {strategy.organization_id: strategy},
                "scheduled_events": [
                    wake if row.id == wake.id else row for row in base.scheduled_events
                ],
                "entities": base.entities | {person.id: person, worker.id: worker},
                "resources": base.resources
                | {
                    account: ResourceAccount(
                        resource_id=service.resource_id, owner_id=person.id, balance=0
                    ),
                },
            }
        )
        first = _review(state, organization.id, context)
        updated = apply_event(state, first)
        receipt = first.review.service_provision
        provision = staffed and need < 20
        if provision:
            assert receipt is not None and receipt.recipient_id == person.id
            assert (
                receipt.quantity == service.quantity == service.maximum_recipient_stock
            )
            assert {(row.account_id, row.delta) for row in ledger_postings(first)} == {
                (service.from_account_id, -service.quantity),
                (account, service.quantity),
            }
            stock = InventoryComponent.model_validate(
                updated.entities[person.id].components["inventory"]
            )
            assert (
                sum(lot.quantity for lot in stock.lots if lot.account_id == account)
                == service.quantity
            )
        else:
            assert receipt is None and not ledger_postings(first)
            assert state.resources == updated.resources
        due = apply_event(updated, TimeAdvancedEvent(to_tick=10))
        second = _review(due, organization.id, context)
        assert (
            second.review.review_index == 2 and second.review.service_provision is None
        )
        final = apply_event(due, second)
        assert final.resources[account].balance == (
            service.quantity if provision else 0
        )
        assert (
            final.resources[service.from_account_id].balance
            == updated.resources[service.from_account_id].balance
        )
