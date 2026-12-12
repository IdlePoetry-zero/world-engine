from world_engine.application.npc_planning import _semantic_review_steps
from world_engine.domain.npc_plans import NpcPlanStep


def test_route_review_anchors_one_exact_known_leg_without_adding_ambient_facts():
    route = {"route_id": "one", "destination_id": "a", "destination_name": "A", "travel_ticks": 10,
             "access_allowed_now": False}
    other = {"route_id": "two", "destination_id": "a", "destination_name": "B"}
    context = {
        "actor": {"role": "courier", "personality": {"private": 1}},
        "known_routes": [route | {"private": 1}, other],
    }
    step = NpcPlanStep(capability_id="world.action.move.v1", arguments={"route_id": "one", "destination_id": "a"})
    projected, = _semantic_review_steps([step], context)
    assert projected["supporting_facts"] == {"public_role": "courier", "known_leg": route}
    for args in ({"destination_id": "a"}, {"route_id": "two", "destination_id": "b"}):
        projected, = _semantic_review_steps([step.model_copy(update={"arguments": args})], context)
        assert "supporting_facts" not in projected


def test_practice_review_only_sees_the_relevant_skill_not_an_assumed_result():
    skill = {"skill_id": "craft", "level": "4", "required_training_tool": "chisel"}
    context = {
        "known_view": {"own_study_skills": [{"skill_id": "other"}, skill | {"note": "private"}]},
    }
    step = NpcPlanStep(capability_id="world.action.train.v1", arguments={"skill_id": "craft", "duration_ticks": 120})
    projected, = _semantic_review_steps([step], context)
    assert projected["supporting_facts"] == {"own_skill": skill}
    assert projected["arguments"]["duration_ticks"] == 120
