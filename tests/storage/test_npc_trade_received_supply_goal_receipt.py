from decimal import Decimal
from uuid import UUID, uuid4, uuid5

from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.components import (
    GoalCondition,
    GoalRecord,
    InventoryComponent,
    InventoryLot,
    MarketComponent,
    MarketOffer,
)
from world_engine.domain.models import AccessScope, NewWorld, ResourceAccount, WorldEntity
from world_engine.domain.npc_plan_review import build_npc_plan_review_schedule
from world_engine.domain.npc_plans import NPC_SHARED_TRADE_POLICY, NpcPlan, NpcPlanStep
from world_engine.domain.received_supply_goal_receipts import NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY
from world_engine.domain.reducers import state_hash
from world_engine.domain.models import WorldState
from world_engine.simulation import WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_leased_npc_purchase_closes_own_supply_goal_and_replays_from_genesis(tmp_path):
    world_id, player_id, buyer_id, seller_id, market_id = (uuid4() for _ in range(5))
    stock_id, buyer_cash_id = uuid4(), uuid4()
    listing_id, stock_lot_id = uuid4(), uuid4()
    supply_goal_id = uuid4()
    seller_inventory = InventoryComponent(lots=[InventoryLot(
        lot_id=stock_lot_id, account_id=stock_id, resource_id="core.water", quantity="2",
    )])
    market = WorldEntity(
        id=market_id, kind="place", name="Market", components={"market": MarketComponent(
            currency_resource_id="core.coin", offers=[MarketOffer(
                listing_id=listing_id, resource_id="core.water", stock_account_id=stock_id,
                seller_id=seller_id, unit_price_minor=2,
            )],
        ).model_dump(mode="json")},
    )
    buyer = WorldEntity(
        id=buyer_id, kind="character", name="Buyer", location_id=market_id,
        components={"inventory": InventoryComponent().model_dump(mode="json")},
    )
    seller = WorldEntity(
        id=seller_id, kind="character", name="Seller", location_id=market_id,
        components={"inventory": seller_inventory.model_dump(mode="json")},
    )
    player = WorldEntity(id=player_id, kind="character", name="Player", location_id=market_id)
    goal = GoalRecord(
        id=supply_goal_id, owner_id=buyer_id, title="Keep two units of water available", auto_complete=True,
        conditions=[GoalCondition(
            kind="resource_balance_minimum", subject_id=buyer_id,
            resource_id="core.water", quantity="2",
        )],
    )
    state = WorldState(
        player_id=player_id,
        metadata={NPC_SHARED_TRADE_POLICY: True, NPC_RECEIVED_SUPPLY_GOAL_RECEIPT_POLICY: True},
        entities={player_id: player, buyer_id: buyer, seller_id: seller, market_id: market},
        resources={
            stock_id: ResourceAccount(resource_id="core.water", balance="2", owner_id=seller_id),
            buyer_cash_id: ResourceAccount(resource_id="core.coin", balance="100", owner_id=buyer_id),
        },
        goals=[goal],
    )
    schedule = build_npc_plan_review_schedule(state, world_id, buyer_id, 0, max_runs=1)
    initial = state.model_copy(update={"scheduled_events": [schedule]})
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    database = Database(f"sqlite:///{(tmp_path / 'npc-supply-purchase.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        created = repository.create_world(scope, NewWorld(
            world_id=world_id, title="Leased NPC supply purchase", ruleset_version="1.0.0", state=initial,
        ))
        jobs = SimulationJobs(repository)
        job = jobs.enqueue_world_advance(
            scope, world_id, created.branch.branch_id,
            WorldAdvancePlan(started_tick=0, target_tick=360),
            idempotency_key="npc-supply-purchase", speed="balanced", depth="standard",
        )
        branch_id = job.branch_id
        lease = repository.claim_job("npc-supply-purchase-worker", job_type=job.job_type)
        assert lease is not None
        pending = jobs.advance(scope, lease)
        request, = [row for row in pending.decision_requests if row.actor_id == buyer_id]
        reviewed = repository.read_world(scope, world_id, branch_id)
        plan = NpcPlan(
            plan_id=uuid5(request.request_id, f"npc.plan.v1:{buyer_id}:{request.state_version}"),
            actor_id=buyer_id, goal_ids=[supply_goal_id], revision=1, status="ready",
            created_tick=0, updated_tick=0, next_review_tick=0, current_step=0,
            steps=[NpcPlanStep(
                capability_id="world.action.trade.v1",
                arguments={"listing_id": str(listing_id), "quantity": "2"},
            )],
            reason="Buy the requested stock from the registered market.",
        )
        response = DecisionResponse(
            request_id=request.request_id, state_version=request.state_version, at_tick=0,
            source="policy", option_id="plan", npc_planning_status="ready", npc_plan=plan,
            npc_plan_state_hash=state_hash(reviewed.state),
        )
        jobs.advance(scope, lease, model_decision=response)
        for _ in range(12):
            if repository.read_job(scope, job.job_id).status.value != "running":
                break
            jobs.advance(scope, lease)

        final = repository.read_world(scope, world_id, branch_id)
        assert repository.read_job(scope, job.job_id).status.value == "succeeded"
        trade, = [event for event in repository.list_events(scope, world_id, branch_id).events
                  if event.type == "core.market_trade_executed.v1"]
        closed_goal = next(goal for goal in final.state.goals if goal.id == supply_goal_id)
        buyer_resource_account_id = UUID(trade.payload["buyer_resource_account_id"])
        assert final.state.resources[buyer_resource_account_id].balance == Decimal("2")
        assert closed_goal.status == "succeeded"
        assert closed_goal.evidence_refs == [trade.event_id]

        replayed = repository.replay(scope, world_id, branch_id, from_genesis=True)
        assert replayed.state_hash == final.state_hash
        replayed_goal = next(goal for goal in replayed.state.goals if goal.id == supply_goal_id)
        assert replayed_goal.status == "succeeded"
        assert replayed_goal.evidence_refs == [trade.event_id]
    finally:
        database.dispose()
