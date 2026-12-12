from __future__ import annotations

from uuid import UUID

import pytest

from world_engine.content import ContentCatalog
from world_engine.content.npc_autonomy_opening import add_standing_npc_reviews
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import WorldState
from world_engine.domain.organization_strategy import (
    StrategyWorkApplicationOfferReceipt,
    evaluate_organizational_strategy_review,
    organization_strategy_review_event_id,
    organization_strategy_schedule_id,
)
from world_engine.domain.organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from world_engine.domain.npc_plan_review import NPC_PLAN_REVIEW_HANDLER_ID
from world_engine.domain.npc_personal_initiative import work_application_opportunity_for_posting
from world_engine.domain.reducers import apply_event
from world_engine.domain.components import DailyRoutineComponent, RoutineMobilityComponent
from world_engine.simulation.npc_routine_schedule import next_npc_routine_tick


_PACKS = ("modern_city", "low_magic_feudal", "long_life_cultivation")


@pytest.mark.parametrize("pack_id", _PACKS)
def test_fresh_218_world_has_reachable_jobs_distinct_routines_and_optional_mobility(pack_id: str) -> None:
    draft = ContentCatalog().build_world(pack_id, "Cross-pack autonomy", "Player", seed=1, pack_version="2.18.0")
    state = draft.state
    index = state.metadata["content_index"]
    npc_ids = {UUID(value) for value in (*index["key_npc_ids"], *index["other_resident_ids"])}

    assert state.metadata["living_rules_revision"] == "2026.12.12"
    assert state.metadata["ambient_opportunity_v1"] is True
    assert state.metadata["harvest_delivery_policy"] == "local_pickup_v1"
    assert state.metadata["npc_cross_pack_autonomy_v1"] is True
    assert state.metadata["npc_goal_milestones_v1"] is True
    assert all("daily_routine" in state.entities[actor_id].components for actor_id in npc_ids)
    assert "daily_routine" not in state.entities[state.player_id].components
    assert "routine_mobility" not in state.entities[state.player_id].components

    routine_signatures = set()
    mobility_count = 0
    for actor_id in npc_ids:
        actor = state.entities[actor_id]
        routine = DailyRoutineComponent.model_validate(actor.components["daily_routine"])
        routine_signatures.add((
            tuple(sorted({window.activity for window in routine.windows})),
            tuple(sorted(window.start_second for window in routine.windows)),
        ))
        if "routine_mobility" in actor.components:
            mobility = RoutineMobilityComponent.model_validate(actor.components["routine_mobility"])
            assert mobility.enabled is True
            mobility_count += 1
    assert len(routine_signatures) > 8
    assert mobility_count > 0
    assert next_npc_routine_tick(state, 14 * state.calendar.day_seconds) is not None

    assert len(state.work_postings) == 12
    assert all(work_application_opportunity_for_posting(state, posting.posting_id) is not None
               for posting in state.work_postings)
    assert not state.work_assignments
    assert not state.npc_plans

    reviewed = add_standing_npc_reviews(state, world_id=draft.world_id)
    goal_less = [row for row in reviewed.scheduled_events
                 if row.handler_id == NPC_PLAN_REVIEW_HANDLER_ID
                 and row.payload.get("allow_goal_less") is True]
    assert len(goal_less) == len(npc_ids) == 272

    application_reviews = []
    for strategy in state.organizational_strategies.values():
        if not any(goal.action.kind == "offer_work_application" for goal in strategy.goals):
            continue
        at_review = state.model_copy(update={"current_tick": strategy.first_review_tick})
        review = evaluate_organizational_strategy_review(at_review, strategy, 1)
        if review.work_application_offer is not None:
            application_reviews.append((at_review, strategy, review))
    assert len(application_reviews) == 12

    at_review, strategy, review = application_reviews[0]
    schedule_id = organization_strategy_schedule_id(strategy)
    # Evaluate one organization in isolation so the test does not jump world
    # time past unrelated organizations' still-queued review schedules.
    at_review = WorldState.model_validate(state.model_dump(mode="python") | {
        "current_tick": strategy.first_review_tick,
        "organizational_strategies": {strategy.organization_id: strategy},
        "organizational_strategy_reviews": {},
        "scheduled_events": [
            row for row in state.scheduled_events
            if row.handler_id != "organization.strategy_review" or row.id == schedule_id
        ],
    })
    schedule = next(row for row in at_review.scheduled_events if row.id == schedule_id)
    event = OrganizationStrategyReviewResolvedEvent(
        event_id=organization_strategy_review_event_id(schedule_id, review.review_index),
        schedule_id=schedule_id,
        world_id=draft.world_id,
        expected_schedule_revision=schedule.revision,
        review=review,
    )
    accepted = apply_event(at_review, event)
    offer = review.work_application_offer
    assert offer is not None
    recipient = state.entities[offer.recipient_id]
    assert recipient.kind in {"character", "person"}
    assert recipient.status == "active"
    assert offer.recipient_id != state.player_id
    assert offer.offered_goal.owner_id == offer.recipient_id
    assert offer.offered_goal.conditions[0].argument_value == str(offer.posting_id)
    assert any(goal.id == offer.offered_goal.id for goal in accepted.goals)
    assert accepted.organizational_strategy_reviews[strategy.organization_id] == review
    assert accepted.work_assignments == at_review.work_assignments

    forged_goal_data = offer.offered_goal.model_dump(mode="python")
    forged_goal_data["owner_id"] = state.player_id
    forged_goal_data["conditions"] = [
        forged_goal_data["conditions"][0] | {"subject_id": state.player_id}
    ]
    forged_goal = type(offer.offered_goal).model_validate(forged_goal_data)
    forged_offer = StrategyWorkApplicationOfferReceipt.model_validate(
        offer.model_dump(mode="python") | {
            "recipient_id": state.player_id,
            "offered_goal": forged_goal,
        }
    )
    forged_review = type(review).model_validate(
        review.model_dump(mode="python") | {"work_application_offer": forged_offer}
    )
    forged_event = type(event).model_validate(event.model_dump(mode="python") | {"review": forged_review})
    with pytest.raises(InvalidEvent, match="does not match current state"):
        apply_event(at_review, forged_event)
