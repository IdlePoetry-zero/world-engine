from __future__ import annotations

from decimal import Decimal
from uuid import uuid4, uuid5

from world_engine.application.relationship_decisions import _own_directed_relation
from world_engine.application.visibility import project_player_state
from world_engine.domain.components import (
    GoalCondition,
    GoalRecord,
    RelationRecord,
    VisibilityScope,
)
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.npc_goal_completion import npc_goal_conditions_met
from world_engine.domain.relationship_policy import relationship_dimensions_for_holder
from world_engine.domain.social_contact_settlement import (
    SOCIAL_CONTACT_PERSONALITY_POLICY,
    SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY,
    SOCIAL_CONTACT_PRIVATE_EXPERIENCE_POLICY,
    SocialContactChoice,
    _settle_contact_relations,
)
from world_engine.domain.social_contacts import plan_social_contact_candidates


def test_public_relation_keeps_identity_while_private_repeated_experience_changes_holder_decisions():
    world_id, place_id, first_id, second_id, player_id = (uuid4() for _ in range(5))
    public_edge = RelationRecord(
        id=uuid4(), from_id=first_id, to_id=second_id,
        dimensions={"familiarity": 12}, label="public neighbors",
        visibility=VisibilityScope(policy="public"),
    )
    state = WorldState(
        player_id=player_id,
        metadata={
            "social_world_v1": True,
            SOCIAL_CONTACT_PERSONALITY_POLICY: True,
            SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY: True,
        },
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Town square"),
            first_id: WorldEntity(id=first_id, kind="character", name="Ari", location_id=place_id),
            second_id: WorldEntity(id=second_id, kind="character", name="Bo", location_id=place_id),
            player_id: WorldEntity(id=player_id, kind="character", name="Player", location_id=place_id),
        },
        relations=[public_edge],
    )
    candidate, = plan_social_contact_candidates(state, stable_seed="private-experience")
    choice = SocialContactChoice(opportunity=candidate, outcome="exchanged_words")

    for occurrence in range(1, 32):
        _, relations = _settle_contact_relations(
            state, world_id, uuid5(world_id, f"routine-contact:{occurrence}"), [choice],
        )
        assert relations is not None
        state = state.model_copy(update={"relations": relations, "current_tick": occurrence * state.calendar.day_seconds})

    public_after = next(row for row in state.relations if row.id == public_edge.id)
    assert len({(row.from_id, row.to_id) for row in state.relations}) == len(state.relations)
    assert public_after.dimensions["familiarity"] == Decimal("12")
    assert public_after.routine_social_contacts == 29
    assert public_after.private_dimensions["familiarity"] > Decimal("1")
    assert len(public_after.private_evidence_refs) == 31
    assert public_after.evidence_refs == []
    holder_dimensions = relationship_dimensions_for_holder(
        public_after, first_id, additive_private_dimensions=True,
    )
    assert holder_dimensions["familiarity"] > Decimal("13")
    assert _own_directed_relation(state, first_id, second_id)["familiarity"] == str(
        holder_dimensions["familiarity"]
    )

    goal = GoalRecord(
        id=uuid4(), owner_id=first_id, title="Keep the familiar neighbor tie",
        description="Choose whether to maintain a connection based on personal experience.",
        conditions=[GoalCondition(
            kind="relationship_dimension_minimum", subject_id=first_id, target_id=second_id,
            dimension="familiarity", threshold="13",
        )],
    )
    assert npc_goal_conditions_met(state, goal)

    projected = project_player_state(state.model_dump(mode="json"), str(first_id))
    projected_edge = next(row for row in projected["relations"] if row["id"] == str(public_edge.id))
    assert projected_edge["dimensions"]["familiarity"] == "12"
    assert "private_dimensions" not in projected_edge
    assert "private_evidence_refs" not in projected_edge


def test_private_experience_v1_keeps_its_absolute_override_semantics():
    world_id, place_id, first_id, second_id, player_id = (uuid4() for _ in range(5))
    public_edge = RelationRecord(
        id=uuid4(), from_id=first_id, to_id=second_id,
        dimensions={"familiarity": 12}, label="public neighbors",
        visibility=VisibilityScope(policy="public"),
    )
    state = WorldState(
        player_id=player_id,
        metadata={
            "social_world_v1": True,
            SOCIAL_CONTACT_PERSONALITY_POLICY: True,
            SOCIAL_CONTACT_PRIVATE_EXPERIENCE_POLICY: True,
        },
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Town square"),
            first_id: WorldEntity(id=first_id, kind="character", name="Ari", location_id=place_id),
            second_id: WorldEntity(id=second_id, kind="character", name="Bo", location_id=place_id),
            player_id: WorldEntity(id=player_id, kind="character", name="Player", location_id=place_id),
        },
        relations=[public_edge],
    )
    candidate, = plan_social_contact_candidates(state, stable_seed="private-experience-v1")
    _, relations = _settle_contact_relations(
        state, world_id, uuid5(world_id, "routine-contact:v1"),
        [SocialContactChoice(opportunity=candidate, outcome="exchanged_words")],
    )
    assert relations is not None
    private_edge = next(row for row in relations if row.id == public_edge.id)

    assert private_edge.dimensions["familiarity"] == Decimal("12")
    assert private_edge.private_dimensions["familiarity"] == Decimal("0.5")
    assert relationship_dimensions_for_holder(private_edge, first_id)["familiarity"] == Decimal("0.5")
    assert private_edge.evidence_refs == []
    assert len(private_edge.private_evidence_refs) == 1


def test_legacy_public_contact_still_does_not_change_the_public_edge_without_opt_in():
    world_id, place_id, first_id, second_id = (uuid4() for _ in range(4))
    public_edge = RelationRecord(
        id=uuid4(), from_id=first_id, to_id=second_id,
        dimensions={"familiarity": 12}, visibility=VisibilityScope(policy="public"),
    )
    state = WorldState(
        metadata={"social_world_v1": True, SOCIAL_CONTACT_PERSONALITY_POLICY: True},
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Town square"),
            first_id: WorldEntity(id=first_id, kind="character", name="Ari", location_id=place_id),
            second_id: WorldEntity(id=second_id, kind="character", name="Bo", location_id=place_id),
        },
        relations=[public_edge],
    )
    candidate, = plan_social_contact_candidates(state, stable_seed="legacy-public")
    effects, relations = _settle_contact_relations(
        state, world_id, uuid4(), [SocialContactChoice(opportunity=candidate, outcome="exchanged_words")],
    )
    assert relations is not None
    public_after = next(row for row in relations if row.id == public_edge.id)
    assert public_after == public_edge
    assert all(row.visibility.policy != "public" for row in relations if row.id != public_edge.id)
    assert effects
