from collections import Counter

from world_engine.content.catalog import ContentCatalog
from world_engine.domain.npc_goal_completion import npc_goal_conditions_met


def test_seeded_modern_residents_have_role_conditioned_goals():
    world = ContentCatalog().build_world("modern_city", "City", "Traveler", pack_version="2.16.0", seed=19)
    state = world.state
    residents = set(state.metadata["content_index"]["other_resident_ids"])
    goals = [goal for goal in state.goals if str(goal.owner_id) in residents]
    condition_counts = Counter(condition.kind for goal in goals for condition in goal.conditions)

    assert {str(goal.owner_id) for goal in goals} == residents
    assert condition_counts.keys() == {
        "relationship_dimension_minimum", "resource_balance_minimum", "reach_location", "skill_practice_minimum",
    }
    assert condition_counts["resource_balance_minimum"] < len(residents) // 2

    practice = next(goal for goal in goals if goal.conditions[0].kind == "skill_practice_minimum")
    actor = state.entities[practice.owner_id]
    condition = practice.conditions[0]
    assert condition.skill_id in actor.components["skills"]["skills"]
    assert not npc_goal_conditions_met(state, practice)

    state = state.model_copy(deep=True)
    skill = state.entities[practice.owner_id].components["skills"]["skills"][condition.skill_id]
    skill["trained_ticks"] = int(condition.quantity)
    assert npc_goal_conditions_met(state, practice)
