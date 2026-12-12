"""Institutional opportunities use the same real planner clock as the recipient."""

from uuid import uuid4

import pytest
from test_npc_commitment_review_dispatch import _skipped_review_event
from test_organization_strategy_skill_development import (
    _context,
    _strategy_world,
    _strategy_world_with_open_job,
)
from world_engine.content.organization_practices import (
    install_versioned_organization_strategies,
)
from world_engine.domain.components import GoalRecord
from world_engine.domain.models import CalendarConfig, TimeAdvancedEvent, WorldState
from world_engine.domain.npc_plan_review import (
    NPC_REVIEW_DISPATCH_POLICY,
    build_npc_plan_review_schedule,
    build_npc_provider_unavailable_review,
    npc_plan_review_schedule_id,
    schedule_npc_commitment_review,
)
from world_engine.domain.organization_strategy import (
    build_organization_strategy_schedule,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules import RuleEngine


def _review(*, kind, day, night, prior, valid_until=None):
    base, organization, actor, *_ = (
        _strategy_world_with_open_job() if kind == "job" else _strategy_world()
    )
    context = _context()
    person = base.entities[actor]
    if night:
        windows = [
            {"start_second": 0, "duration_seconds": 3600},
            {"start_second": day - 3600, "duration_seconds": 3600},
        ]
    else:
        windows = [{"start_second": 8 * 3600, "duration_seconds": 3600}]
    availability = {"version": "decision_availability.v1", "windows": windows}
    member = person.model_dump(mode="python") | {
        "components": person.components | {"decision_availability": availability},
    }
    state = WorldState.model_validate(
        base.model_dump(mode="python")
        | {
            "calendar": CalendarConfig(day_seconds=day),
            "metadata": base.metadata | {NPC_REVIEW_DISPATCH_POLICY: {"version": 1}},
            "entities": base.entities | {actor: member},
            "goals": [
                GoalRecord(id=uuid4(), owner_id=actor, title="A personal project")
            ],
            "work_postings": [
                p.model_copy(update={"valid_until_tick": valid_until})
                for p in base.work_postings
            ],
        }
    )
    state = install_versioned_organization_strategies(
        state, pack_id="modern_city", pack_version="2.19.0"
    )
    strategy = state.organizational_strategies[organization].model_copy(
        update={"review_interval_ticks": day * 30}
    )
    schedule = build_organization_strategy_schedule(strategy)
    state = WorldState.model_validate(
        state.model_dump(mode="python")
        | {
            "organizational_strategies": {organization: strategy},
            "scheduled_events": [schedule],
        }
    )
    previous = None
    if prior:
        previous = build_npc_plan_review_schedule(
            state,
            context.world_id,
            actor,
            day,
            repeat_ticks=7 * day,
            max_runs=prior,
        )
        if prior != 3:
            previous = previous.model_copy(
                update={
                    "status": "completed",
                    "completed_runs": prior,
                    "due_tick": -day + (0 if night else 8 * 3600),
                    "revision": prior + 1,
                }
            )
        state = WorldState.model_validate(
            state.model_dump(mode="python")
            | {
                "scheduled_events": [*state.scheduled_events, previous],
            }
        )
    (decision,) = RuleEngine().resolve_scheduled(state, schedule, context).events
    offered = (
        decision.review.work_application_offer
        if kind == "job"
        else decision.review.skill_development_offer
    )
    assert offered is not None and offered.recipient_id == actor
    assert offered.offered_goal.revision == 1
    after = apply_event(state, decision)
    assert state_hash(after) == state_hash(
        apply_event(WorldState.model_validate_json(state.model_dump_json()), decision)
    )
    assert (
        offered.offered_goal in after.goals and offered.offered_goal.status == "active"
    )
    assert after.work_assignments == [] and after.npc_plans == []
    assert (
        after.resources == state.resources
        and after.entities[actor] == state.entities[actor]
    )
    return after, context.world_id, actor, offered.offered_goal, previous


@pytest.mark.parametrize("kind", ["job", "skill"])
@pytest.mark.parametrize("day,night", [(86_400, False), (64_800, True)])
@pytest.mark.parametrize("prior", [None, 3, 13])
def test_institution_wake_preserves_personal_windows_and_never_duplicates_an_exhausted_series(
    kind,
    day,
    night,
    prior,
):
    state, world, actor, goal, old = _review(
        kind=kind, day=day, night=night, prior=prior
    )
    (wake,) = [
        row
        for row in state.scheduled_events
        if row.id == npc_plan_review_schedule_id(world, actor)
    ]
    assert wake.status == "queued"
    assert wake.due_tick == (1 if night else 8 * 3600)
    assert wake.due_tick <= goal.deadline
    assert schedule_npc_commitment_review(state, world, actor, goal.deadline) is None
    if prior == 13:
        assert wake.completed_runs == prior and wake.max_runs == prior + 1
    if prior is None:
        assert wake.max_runs <= 3
        assert wake.repeat_ticks % day == 0
        assert wake.due_tick + wake.repeat_ticks * (wake.max_runs - 1) <= goal.deadline
    # Resolve the actual wake. A skipped proposal must not count as appointment or acceptance.
    due = apply_event(state, TimeAdvancedEvent(to_tick=wake.due_tick))
    reviewed = apply_event(due, _skipped_review_event(due, world, actor, wake))
    (followup,) = [row for row in reviewed.scheduled_events if row.id == wake.id]
    if prior == 13:
        assert followup.status == "completed"
        assert build_npc_provider_unavailable_review(reviewed, world, actor) is None
    else:
        assert followup.status == "queued" and followup.due_tick > wake.due_tick
        assert followup.due_tick % day in ({0, 1} if night else {8 * 3600})
        if old is not None:
            assert (
                followup.due_tick == old.due_tick
                and followup.completed_runs == old.completed_runs
            )
            assert (
                followup.repeat_ticks == old.repeat_ticks
                and followup.payload == old.payload
            )
    assert not reviewed.work_assignments and reviewed.resources == state.resources


@pytest.mark.parametrize("offset", [0, 1])
def test_posting_end_is_exclusive_when_the_only_window_is_at_expiry(offset):
    first = 8 * 3600
    state, world, actor, goal, _ = _review(
        kind="job",
        day=86_400,
        night=False,
        prior=None,
        valid_until=first + offset,
    )
    assert goal.deadline == first + offset - 1
    wakes = [
        row
        for row in state.scheduled_events
        if row.id == npc_plan_review_schedule_id(world, actor)
    ]
    if offset:
        (wake,) = wakes
        assert wake.due_tick == first and wake.max_runs == 1
    else:
        assert wakes == []


def test_new_invitations_cannot_exceed_the_schedule_storage_limit():
    state, world, actor, goal, old = _review(
        kind="skill", day=86_400, night=False, prior=1_000_000
    )
    assert old in state.scheduled_events
    assert schedule_npc_commitment_review(state, world, actor, goal.deadline) is None
