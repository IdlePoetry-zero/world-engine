from uuid import uuid4

from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.reducers import apply_event
from world_engine.rules import RuleEngine, RuleContext
from world_engine.rules.contracts import TrainIntent


def _train(chunks):
    actor = uuid4()
    state = WorldState(player_id=actor, entities={
        actor: WorldEntity(id=actor, kind="character", components={
            "skills": {"skills": {"skill.repair": {"level": "5"}}},
        }),
    })
    for duration in chunks:
        context = RuleContext(world_id=uuid4(), branch_id=uuid4(), actor_id=actor,
                              command_id=uuid4(), ruleset_version="1.0.0")
        resolution = RuleEngine().evaluate(state, TrainIntent(skill_id="skill.repair", duration_ticks=duration), context)
        assert resolution.outcome.code == "training_completed"
        for event in resolution.events:
            state = apply_event(state, event)
    skill = state.entities[actor].components["skills"]["skills"]["skill.repair"]
    return skill["experience"], skill["trained_ticks"]


def test_identical_practice_time_cannot_multiply_experience_by_resubmission():
    assert _train([300]) == _train([60] * 5) == _train([30] * 10) == (1, 300)
    assert _train([600]) == _train([10, 20, 570]) == (2, 600)
