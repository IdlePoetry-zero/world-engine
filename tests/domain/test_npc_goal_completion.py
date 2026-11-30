from __future__ import annotations

from uuid import uuid4

from world_engine.domain.components import (
    GoalCondition,
    GoalRecord,
    HealthComponent,
    InjuryRecord,
    PlaceComponent,
)
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_goal_completion import (
    build_npc_injury_choice_goal,
    npc_goal_conditions_met,
)
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep


def _state_with_actor(components=None):
    actor_id, player_id, place_id = uuid4(), uuid4(), uuid4()
    actor = WorldEntity(
        id=actor_id, kind="character", name="Ari", location_id=place_id,
        components=components or {},
    )
    player = WorldEntity(id=player_id, kind="character", name="Traveler", location_id=place_id)
    place = WorldEntity(
        id=place_id, kind="place", name="Workshop",
        components={"place": PlaceComponent(place_type="site").model_dump(mode="json")},
    )
    return WorldState(
        current_tick=100,
        player_id=player_id,
        entities={actor_id: actor, player_id: player, place_id: place},
    ), actor_id, place_id


def _completed_plan(actor_id, goal_id, step, *, current_step=1, goal_ids=None):
    return NpcPlan(
        plan_id=uuid4(), actor_id=actor_id,
        goal_ids=goal_ids if goal_ids is not None else [goal_id],
        revision=1, status="completed", created_tick=1, updated_tick=100,
        next_review_tick=None, steps=[step], current_step=current_step,
        reason="A recorded action.", evidence_refs=[uuid4()],
    )


def test_npc_action_completion_requires_a_consumed_linked_evidence_bearing_exact_action():
    state, actor_id, place_id = _state_with_actor()
    goal_id = uuid4()
    goal = GoalRecord(
        id=goal_id, owner_id=actor_id, title="Check the workshop reading",
        auto_complete=True,
        conditions=[GoalCondition(
            kind="npc_action_completed", subject_id=actor_id, target_id=place_id,
            capability_id="world.action.explore.v1", argument_key="focus",
            argument_value="check the west gauge",
        )],
    )
    exact_step = NpcPlanStep(
        capability_id="world.action.explore.v1",
        arguments={"place_id": str(place_id), "focus": "check the west gauge"},
    )
    completed = _completed_plan(actor_id, goal_id, exact_step)
    state = state.model_copy(update={"goals": [goal], "npc_plans": [completed]})
    assert npc_goal_conditions_met(state, goal)

    unconsumed = completed.model_copy(update={"status": "ready", "current_step": 0, "next_review_tick": 100})
    state = state.model_copy(update={"npc_plans": [unconsumed]})
    assert not npc_goal_conditions_met(state, goal)

    wrong_goal = completed.model_copy(update={"goal_ids": [uuid4()]})
    state = state.model_copy(update={"npc_plans": [wrong_goal]})
    assert not npc_goal_conditions_met(state, goal)

    wrong_focus = completed.model_copy(update={"steps": [exact_step.model_copy(update={
        "arguments": {"place_id": str(place_id), "focus": "say hello"},
    })]})
    state = state.model_copy(update={"npc_plans": [wrong_focus]})
    assert not npc_goal_conditions_met(state, goal)

    travel_only = completed.model_copy(update={"steps": [NpcPlanStep(
        capability_id="world.action.move.v1", arguments={"destination_id": str(place_id)},
    )]})
    state = state.model_copy(update={"npc_plans": [travel_only]})
    assert not npc_goal_conditions_met(state, goal)


def test_injury_goal_only_resolves_after_treatment_and_full_recovery_not_unrelated_action():
    untreated = InjuryRecord(
        injury_id=uuid4(), injury_type="sprain", severity=2, started_tick=5,
    )
    health = HealthComponent(current=90, maximum=100, injuries=[untreated])
    state, actor_id, _ = _state_with_actor({"health": health.model_dump(mode="json")})
    unrelated_goal = GoalRecord(id=uuid4(), owner_id=actor_id, title="An unrelated intention")
    state = state.model_copy(update={"goals": [unrelated_goal]})
    goal = build_npc_injury_choice_goal(state, actor_id)
    assert goal is not None
    assert goal.conditions[0].kind == "injury_resolved"
    assert not npc_goal_conditions_met(state, goal)

    unrelated_action = _completed_plan(
        actor_id, goal.id,
        NpcPlanStep(capability_id="world.action.speak.v1", arguments={"utterance": "hello"}),
    )
    state = state.model_copy(update={"npc_plans": [unrelated_action]})
    assert not npc_goal_conditions_met(state, goal)

    healed_but_untreated = state.entities[actor_id].model_copy(update={
        "components": state.entities[actor_id].components | {
            "health": HealthComponent(current=100, maximum=100, injuries=[untreated]).model_dump(mode="json"),
        },
    })
    state = state.model_copy(update={"entities": state.entities | {actor_id: healed_but_untreated}})
    assert not npc_goal_conditions_met(state, goal)

    treated_but_not_recovered = state.entities[actor_id].model_copy(update={
        "components": state.entities[actor_id].components | {
            "health": HealthComponent(
                current=95, maximum=100, injuries=[untreated.model_copy(update={"treated": True})],
            ).model_dump(mode="json"),
        },
    })
    state = state.model_copy(update={"entities": state.entities | {actor_id: treated_but_not_recovered}})
    assert not npc_goal_conditions_met(state, goal)

    recovered = treated_but_not_recovered.model_copy(update={
        "components": treated_but_not_recovered.components | {
            "health": HealthComponent(
                current=100, maximum=100, injuries=[untreated.model_copy(update={"treated": True})],
            ).model_dump(mode="json"),
        },
    })
    state = state.model_copy(update={"entities": state.entities | {actor_id: recovered}})
    assert npc_goal_conditions_met(state, goal)


def test_injury_choice_requires_an_untreated_injury_or_severe_health_deficit():
    state, actor_id, _ = _state_with_actor({
        "health": HealthComponent(current=92, maximum=100).model_dump(mode="json"),
    })
    assert build_npc_injury_choice_goal(state, actor_id) is None

    minor_deficit = state.entities[actor_id].model_copy(update={
        "components": {"health": HealthComponent(current=51, maximum=100).model_dump(mode="json")},
    })
    state = state.model_copy(update={"entities": {**state.entities, actor_id: minor_deficit}})
    assert build_npc_injury_choice_goal(state, actor_id) is None

    severe_deficit = minor_deficit.model_copy(update={
        "components": {"health": HealthComponent(current=50, maximum=100).model_dump(mode="json")},
    })
    state = state.model_copy(update={"entities": {**state.entities, actor_id: severe_deficit}})
    goal = build_npc_injury_choice_goal(state, actor_id)
    assert goal is not None
    assert "severe current health deficit" in goal.description


def test_workshop_goal_requires_the_exact_completed_recipe_and_producer():
    state, actor_id, site = _state_with_actor()
    goal = GoalRecord(id=uuid4(), owner_id=actor_id, title="Bind a notebook", auto_complete=True,
                      conditions=[GoalCondition(kind="npc_action_completed", subject_id=actor_id,
                                                capability_id="world.action.produce.v1", target_id=site,
                                                argument_key="recipe_id", argument_value="craft.book")])
    for recipe_id, place_id, consumed, expected in (
        ("craft.paper", site, 1, False), ("craft.book", uuid4(), 1, False),
        ("craft.book", site, 0, False), ("craft.book", site, 1, True),
    ):
        step = NpcPlanStep(capability_id="world.action.produce.v1", arguments={
            "recipe_id": recipe_id, "producer_id": str(place_id), "batch_count": 1,
        })
        receipt = _completed_plan(actor_id, goal.id, step)
        if not consumed:
            receipt = receipt.model_copy(update={"status": "ready", "current_step": 0, "next_review_tick": 100})
        assert npc_goal_conditions_met(state.model_copy(update={"npc_plans": [receipt]}), goal) is expected
