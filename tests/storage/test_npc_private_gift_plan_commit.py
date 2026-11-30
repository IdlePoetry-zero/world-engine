from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4, uuid5

from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.content import ContentCatalog
from world_engine.domain.components import GoalCondition, GoalRecord, InventoryComponent
from world_engine.domain.models import AccessScope, NewJob, WorldState
from world_engine.domain.npc_goal_completion import build_npc_goal_ignition_candidates
from world_engine.domain.npc_plan_review import build_npc_plan_review_schedule
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.reducers import state_hash
from world_engine.rules import RuleContext
from world_engine.simulation import WorldAdvancePlan
from world_engine.simulation.contracts import DecisionResponse
from world_engine.simulation.npc_capabilities import preflight_npc_plan_step
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def _private_gift_fixture():
    draft = ContentCatalog().build_world(
        "modern_city", "NPC private gift transaction", "Player", seed=421, pack_version="2.18.0",
    )
    state = draft.state
    goals_by_actor = {}
    for goal in state.goals:
        if goal.status == "active" and goal.created_tick <= state.current_tick:
            goals_by_actor.setdefault(goal.owner_id, goal)

    actor_ids = sorted(goals_by_actor, key=str)
    for actor_id in actor_ids:
        actor = state.entities.get(actor_id)
        if (actor is None or actor.id == state.player_id or actor.kind not in {"character", "person"}
                or actor.status != "active" or actor.location_id is None):
            continue
        try:
            inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
        except (TypeError, ValueError):
            continue
        recipients = sorted((
            row for row in state.entities.values()
            if row.id != actor_id and row.id != state.player_id
            and row.kind in {"character", "person"} and row.status == "active"
            and row.location_id == actor.location_id
        ), key=lambda row: str(row.id))
        for recipient in recipients:
            for lot in inventory.lots:
                account = state.resources.get(lot.account_id)
                if (account is None or account.account_type != "holder" or account.owner_id != actor_id
                        or account.resource_id != lot.resource_id or account.balance < 1 or lot.quantity < 1
                        or lot.expiry_tick is not None and lot.expiry_tick <= state.current_tick):
                    continue
                step = NpcPlanStep(
                    capability_id="world.action.offer_private_gift.v1",
                    arguments={
                        "recipient_id": str(recipient.id),
                        "resource_id": lot.resource_id,
                        "quantity": "1",
                    },
                )
                preflight = preflight_npc_plan_step(
                    state, actor_id, step, RuleContext(
                        world_id=draft.world_id, branch_id=draft.branch_id, command_id=uuid4(),
                        actor_id=actor_id, ruleset_version=draft.ruleset_version,
                    ),
                )
                if preflight.status == "instant":
                    recipient_balance = sum((
                        row.balance for row in state.resources.values()
                        if row.owner_id == recipient.id and row.account_type == "holder"
                        and row.resource_id == lot.resource_id
                    ), Decimal("0"))
                    schedule = build_npc_plan_review_schedule(
                        state, draft.world_id, actor_id, 0, max_runs=1,
                    )
                    receipt_goal = GoalRecord(
                        id=uuid5(recipient.id, f"test.received:{lot.resource_id}"),
                        owner_id=recipient.id,
                        title=f"Keep {lot.resource_id} in stock",
                        auto_complete=True,
                        conditions=[GoalCondition(
                            kind="resource_balance_minimum", subject_id=recipient.id,
                            resource_id=lot.resource_id, quantity=recipient_balance + Decimal("1"),
                        )],
                    )
                    initial = state.model_copy(update={
                        "scheduled_events": [*state.scheduled_events, schedule],
                        "goals": [*state.goals, receipt_goal],
                    })
                    return (draft, initial, actor_id, recipient.id, goals_by_actor[actor_id].id,
                            receipt_goal.id, step,
                            lot.account_id, account.balance, recipient_balance)
    raise AssertionError("The 2.18 modern-city seed must contain a valid, co-located NPC gift choice.")


def test_leased_npc_private_gift_step_commits_and_replays_exactly(tmp_path):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    database = Database(f"sqlite:///{(tmp_path / 'npc-private-gift.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    try:
        (draft, initial, actor_id, recipient_id, goal_id, receipt_goal_id, step, source_account_id,
         source_balance, recipient_balance) = _private_gift_fixture()
        repository.create_world(scope, draft.model_copy(update={"state": initial}))
        jobs = SimulationJobs(repository)
        advance_plan = WorldAdvancePlan(started_tick=0, target_tick=1)
        # This leased job intentionally omits the optional reflection profile;
        # the test isolates the gift plan/action command commit and replay.
        job = repository.enqueue_job(
            scope,
            NewJob(
                world_id=draft.world_id, branch_id=draft.branch_id,
                job_type="simulation.world_advance", idempotency_key="leased-npc-private-gift",
                payload={
                    "plan": advance_plan.model_dump(mode="json"),
                    "speed": "balanced", "depth": "standard",
                    "initial_state_version": 0,
                },
            ),
            expected_state_version=0,
        )
        lease = repository.claim_job("npc-private-gift-worker", job_type=job.job_type)
        assert lease is not None

        pending = jobs.advance(scope, lease)
        request, = [row for row in pending.decision_requests if row.actor_id == actor_id]
        reviewed = repository.read_world(scope, draft.world_id, draft.branch_id)
        plan = NpcPlan(
            plan_id=uuid5(request.request_id, f"npc.plan.v1:{actor_id}:{request.state_version}"),
            actor_id=actor_id, goal_ids=[goal_id], revision=1, status="ready",
            created_tick=0, updated_tick=0, next_review_tick=0,
            steps=[step], current_step=0,
            reason="Consider a voluntary gift using resources I actually hold.",
        )
        response = DecisionResponse(
            request_id=request.request_id, state_version=request.state_version, at_tick=0,
            source="policy", option_id="plan", npc_planning_status="ready", npc_plan=plan,
            npc_plan_state_hash=state_hash(reviewed.state),
        )
        jobs.advance(scope, lease, model_decision=response)
        accepted_response = False
        for _ in range(30):
            if repository.read_job(scope, job.job_id).status.value != "running":
                break
            next_result = jobs.advance(scope, lease)
            if getattr(next_result, "outcome", None) != "decision_required":
                continue
            assert not accepted_response, (
                "unexpected second decision request: "
                f"{[(row.kind, str(row.actor_id), str(row.causal_subject_id)) for row in next_result.decision_requests]}"
            )
            gift_state = repository.read_world(scope, draft.world_id, draft.branch_id).state
            gift, = gift_state.private_gifts
            assert gift.status == "pending" and gift.recipient_id == recipient_id
            gift_goal = next(
                goal for goal in build_npc_goal_ignition_candidates(
                    gift_state, recipient_id, allow_goal_less=True,
                )
                if any(condition.capability_id == "world.action.resolve_private_gift.v1"
                       and condition.argument_value == str(gift.gift_id) for condition in goal.conditions)
            )
            recipient_request, = [row for row in next_result.decision_requests if row.actor_id == recipient_id]
            recipient_step = NpcPlanStep(
                capability_id="world.action.resolve_private_gift.v1",
                arguments={
                    "gift_id": str(gift.gift_id),
                    "expected_revision": gift.revision,
                    "operation": "accept",
                },
            )
            recipient_plan = NpcPlan(
                plan_id=uuid5(
                    recipient_request.request_id,
                    f"npc.plan.v1:{recipient_id}:{recipient_request.state_version}",
                ),
                actor_id=recipient_id, goal_ids=[gift_goal.id], revision=1, status="ready",
                created_tick=gift_state.current_tick, updated_tick=gift_state.current_tick,
                next_review_tick=gift_state.current_tick, steps=[recipient_step], current_step=0,
                reason="Choose whether to accept this voluntary gift.",
            )
            recipient_response = DecisionResponse(
                request_id=recipient_request.request_id, state_version=recipient_request.state_version,
                at_tick=gift_state.current_tick, source="policy", option_id="plan",
                npc_planning_status="ready", npc_plan=recipient_plan,
                npc_plan_state_hash=state_hash(gift_state),
            )
            jobs.advance(scope, lease, model_decision=recipient_response)
            accepted_response = True

        live = repository.read_world(scope, draft.world_id, draft.branch_id)
        assert repository.read_job(scope, job.job_id).status.value == "succeeded"
        assert live.state.current_tick == 1
        gift, = live.state.private_gifts
        assert accepted_response
        assert gift.status == "accepted"
        assert gift.giver_id == actor_id and gift.recipient_id == recipient_id
        assert gift.source_account_id == source_account_id
        assert live.state.resources[source_account_id].balance == source_balance - gift.quantity
        completed_giver_plan = next(plan for plan in live.state.npc_plans if plan.actor_id == actor_id)
        assert completed_giver_plan.status == "completed"
        gift_events = [event for event in repository.list_events(
            scope, draft.world_id, draft.branch_id,
        ).events if event.type == "core.private_gift_changed.v1"]
        assert len(gift_events) == 2
        offer_event, acceptance_event = gift_events
        assert offer_event.payload["offer"]["resource_id"] == step.arguments["resource_id"]
        assert offer_event.payload.get("transfer") is None
        assert acceptance_event.payload["transfer"]["resource_id"] == gift.resource_id
        destination_account_id = UUID(acceptance_event.payload["transfer"]["to_account_id"])
        assert live.state.resources[destination_account_id].balance == recipient_balance + gift.quantity
        receipt_goal = next(goal for goal in live.state.goals if goal.id == receipt_goal_id)
        assert receipt_goal.status == "succeeded"
        assert offer_event.event_id in completed_giver_plan.evidence_refs
        completed_recipient_plan = next(plan for plan in live.state.npc_plans if plan.actor_id == recipient_id)
        assert completed_recipient_plan.status == "completed"
        assert acceptance_event.event_id in completed_recipient_plan.evidence_refs
        assert receipt_goal.evidence_refs == [acceptance_event.event_id]

        replayed = repository.replay(scope, draft.world_id, draft.branch_id, from_genesis=True)
        assert replayed.state_hash == live.state_hash
        assert replayed.state.private_gifts == live.state.private_gifts
        replay_gift_plans = {plan.actor_id: plan for plan in replayed.state.npc_plans}
        assert replay_gift_plans[actor_id].status == "completed"
        assert offer_event.event_id in replay_gift_plans[actor_id].evidence_refs
        assert replay_gift_plans[recipient_id].status == "completed"
        assert acceptance_event.event_id in replay_gift_plans[recipient_id].evidence_refs
        replay_receipt_goal = next(goal for goal in replayed.state.goals if goal.id == receipt_goal_id)
        assert replay_receipt_goal.status == "succeeded"
        assert replay_receipt_goal.evidence_refs == [acceptance_event.event_id]
    finally:
        database.dispose()
