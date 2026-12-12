"""Hold a real pack opening fixed, vary presence or treasury only, and inspect both parties."""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from world_engine.content import ContentCatalog
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.npc_attendance import plan_npc_attendance_start
from world_engine.domain.npc_personal_initiative import (
    work_application_opportunity_for_posting,
)
from world_engine.domain.npc_plans import NpcPlanStep
from world_engine.domain.organization_strategy import (
    evaluate_organizational_strategy_review,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.work_shift import registered_work_shift_terms
from world_engine.rules import RuleContext
from world_engine.simulation.npc_capabilities import preflight_npc_plan_step


@pytest.mark.parametrize(
    "pack", ["modern_city", "low_magic_feudal", "long_life_cultivation"]
)
def test_native_workplace_eligibility_follows_location_funding_and_real_shift_end(pack):
    state = (
        ContentCatalog()
        .build_world(
            pack,
            "Eligibility forks",
            "Visitor",
            seed=25,
            pack_version="2.19.0",
        )
        .state
    )
    original = state_hash(state)
    posting, candidate = next(
        (p, offer)
        for p in state.work_postings
        if (offer := work_application_opportunity_for_posting(state, p.posting_id))
        is not None
    )
    actor_id, goal = candidate
    actor = state.entities[actor_id]
    employer = state.entities[posting.employer_id]
    strategy = state.organizational_strategies[posting.employer_id]
    assert strategy.rules_version == "organization_strategy.v4"
    assert actor.location_id == posting.location_id
    terms = registered_work_shift_terms(state)[posting.posting_id]
    payout_id = UUID(employer.components["treasury"]["accounts"][terms.resource_id])
    route = next(
        row
        for row in state.entities[actor.location_id].components["place"]["routes"]
        if row["is_open"]
    )
    other_place = UUID(route["to_place_id"])
    assert other_place != actor.location_id and route["travel_ticks"] > 0

    def elsewhere(snapshot):
        relocated = actor.model_copy(update={"location_id": other_place})
        return snapshot.model_copy(
            update={"entities": snapshot.entities | {actor.id: relocated}}
        )

    def assessment(snapshot):
        # An isolated what-if, never persisted as a simulated review.
        probe = snapshot.model_copy(update={"current_tick": strategy.first_review_tick})
        return evaluate_organizational_strategy_review(probe, strategy, 1)

    assert assessment(state).work_application_offer.recipient_id == actor.id
    other_candidate = assessment(elsewhere(state)).work_application_offer
    assert other_candidate is not None and other_candidate.recipient_id != actor.id
    assert other_candidate.posting_id == posting.posting_id
    funds = state.resources[payout_id].model_copy(update={"balance": Decimal(0)})
    unfunded = state.model_copy(
        update={"resources": state.resources | {payout_id: funds}}
    )
    no_funding = assessment(unfunded)
    assert no_funding.work_application_offer is None
    assert no_funding.selected_goal_id == "institution.posting_close"
    assert (
        work_application_opportunity_for_posting(unfunded, posting.posting_id) is None
    )

    invited = state.model_copy(update={"goals": [*state.goals, goal]})
    step = NpcPlanStep(
        capability_id="world.action.take_job.v1",
        arguments={"posting_id": str(posting.posting_id)},
    )
    ctx = RuleContext(
        world_id=uuid4(),
        branch_id=uuid4(),
        command_id=uuid4(),
        actor_id=actor_id,
        ruleset_version="test.v1",
    )
    accepted = preflight_npc_plan_step(invited, actor_id, step, ctx)
    assert accepted.status == "instant"
    (appointment,) = accepted.proposed_events
    with pytest.raises(InvalidEvent):
        apply_event(elsewhere(invited), appointment)
    employed = apply_event(invited, appointment)
    (assignment,) = [
        row for row in employed.work_assignments if row.actor_id == actor_id
    ]
    assert assignment.posting_id == posting.posting_id
    assert employed.resources == state.resources
    with pytest.raises(InvalidEvent):
        apply_event(employed, appointment)

    work = next(
        window
        for window in actor.components["daily_routine"]["windows"]
        if window["activity"] == "work"
        and window["place_id"] == str(posting.location_id)
        and window["duration_seconds"] >= terms.duration_seconds
    )
    end = work["start_second"] + work["duration_seconds"]
    # Probe the attendance rule without processing unrelated world schedules.
    phase = end - terms.duration_seconds
    due = employed.model_copy(update={"current_tick": phase})
    present = plan_npc_attendance_start(due, assignment.assignment_id)
    assert present is not None and present.ends_at_tick == end
    assert plan_npc_attendance_start(elsewhere(due), assignment.assignment_id) is None
    assert (
        plan_npc_attendance_start(
            due.model_copy(update={"current_tick": phase + 1}), assignment.assignment_id
        )
        is None
    )
    assert state_hash(state) == original
