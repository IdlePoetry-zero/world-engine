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


def test_relationship_observation_enforces_holder_subject_observer_and_author_scopes():
    from world_engine.domain.relationship_policy import relationship_observation_for_viewer

    holder_id, subject_id, bystander_id, player_id = (uuid4() for _ in range(4))
    observations = []
    cases = (
        ("public", (), subject_id, Decimal("12")),
        ("public", (), bystander_id, Decimal("12")),
        ("private", (), subject_id, None),
        ("private", (), bystander_id, None),
        ("subject_ids", (subject_id,), subject_id, Decimal("12")),
        ("subject_ids", (subject_id,), bystander_id, None),
        ("participants_and_observers", (subject_id, bystander_id), subject_id, Decimal("12")),
        ("participants_and_observers", (subject_id, bystander_id), bystander_id, Decimal("12")),
        ("author_only", (), holder_id, None),
        ("author_only", (), subject_id, None),
    )
    for index, (policy, subjects, viewer_id, expected_trust) in enumerate(cases):
        relation = RelationRecord(
            id=uuid5(holder_id, f"scope:{index}"),
            from_id=holder_id,
            to_id=subject_id,
            dimensions={"trust": Decimal("12")},
            private_dimensions={"trust": Decimal("2")},
            visibility=VisibilityScope(policy=policy, subject_ids=list(subjects)),
        )
        state = WorldState(
            player_id=player_id,
            metadata={SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY: True},
            entities={
                holder_id: WorldEntity(id=holder_id, kind="character", name="Holder"),
                subject_id: WorldEntity(id=subject_id, kind="character", name="Subject"),
                bystander_id: WorldEntity(id=bystander_id, kind="character", name="Bystander"),
                player_id: WorldEntity(id=player_id, kind="character", name="Player"),
            },
            relations=[relation],
        )
        observation = relationship_observation_for_viewer(state, relation, viewer_id)
        observations.append(observation)
        if expected_trust is None:
            assert observation is None
        else:
            assert observation is not None
            assert observation.perceived_dimensions["trust"] == expected_trust
            assert observation.private_adjustments == {}

    for index, policy in enumerate(("public", "private", "subject_ids", "participants_and_observers")):
        relation = RelationRecord(
            id=uuid5(holder_id, f"holder:{index}"),
            from_id=holder_id,
            to_id=subject_id,
            dimensions={"trust": Decimal("12")},
            private_dimensions={"trust": Decimal("2")},
            visibility=VisibilityScope(policy=policy, subject_ids=[subject_id, bystander_id]),
        )
        state = WorldState(
            player_id=player_id,
            metadata={SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY: True},
            entities={
                holder_id: WorldEntity(id=holder_id, kind="character", name="Holder"),
                subject_id: WorldEntity(id=subject_id, kind="character", name="Subject"),
                player_id: WorldEntity(id=player_id, kind="character", name="Player"),
            },
            relations=[relation],
        )
        held = relationship_observation_for_viewer(state, relation, holder_id)
        assert held is not None
        assert held.base_dimensions["trust"] == Decimal("12")
        assert held.perceived_dimensions["trust"] == Decimal("14")
        assert held.private_adjustments["trust"] == Decimal("2")

    author_only = RelationRecord(
        id=uuid5(holder_id, "authorized-author"),
        from_id=holder_id,
        to_id=subject_id,
        dimensions={"trust": Decimal("12")},
        private_dimensions={"trust": Decimal("2")},
        visibility=VisibilityScope(policy="author_only"),
    )
    state = WorldState(
        player_id=player_id,
        metadata={SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY: True},
        entities={
            holder_id: WorldEntity(id=holder_id, kind="character", name="Holder"),
            subject_id: WorldEntity(id=subject_id, kind="character", name="Subject"),
            bystander_id: WorldEntity(id=bystander_id, kind="character", name="Bystander"),
            player_id: WorldEntity(id=player_id, kind="character", name="Player"),
        },
        relations=[author_only],
    )
    authorized = relationship_observation_for_viewer(
        state, author_only, bystander_id, author_authorized=True,
    )
    assert authorized is not None
    assert authorized.perceived_dimensions == {"trust": Decimal("12")}
    assert authorized.private_adjustments == {"trust": Decimal("2")}
    assert observations[-1] is None


def test_relationship_decisions_gifts_continuity_and_goals_share_one_visible_impression():
    import asyncio
    import json
    from types import SimpleNamespace

    from world_engine.application.npc_continuation_context import build_npc_continuation_context
    from world_engine.application.private_gift_decisions import choose_private_gift_reply
    from world_engine.domain.models import AccessScope
    from world_engine.domain.npc_goal_completion import npc_goal_conditions_met
    from world_engine.domain.private_gifts import PrivateGiftOffer

    world_id, place_id, holder_id, other_id, player_id = (uuid4() for _ in range(5))
    relation = RelationRecord(
        id=uuid4(), from_id=holder_id, to_id=other_id,
        dimensions={"familiarity": Decimal("12")},
        private_dimensions={"familiarity": Decimal("2")},
        visibility=VisibilityScope(policy="public"),
    )
    state = WorldState(
        player_id=player_id,
        current_tick=10,
        metadata={SOCIAL_CONTACT_PRIVATE_EXPERIENCE_ADDITIVE_POLICY: True},
        entities={
            place_id: WorldEntity(id=place_id, kind="place", name="Square"),
            holder_id: WorldEntity(id=holder_id, kind="character", name="Ari", location_id=place_id),
            other_id: WorldEntity(id=other_id, kind="character", name="Bo", location_id=place_id),
            player_id: WorldEntity(id=player_id, kind="character", name="Player"),
        },
        relations=[relation],
    )
    own_relation = _own_directed_relation(state, holder_id, other_id)
    assert own_relation["familiarity"] == "14"
    continuation = build_npc_continuation_context(state, holder_id)
    assert continuation["own_relationships"][0]["dimensions"]["familiarity"] == "14"
    assert continuation["own_relationships"][0]["base_dimensions"]["familiarity"] == "12"
    goal = GoalRecord(
        id=uuid4(), owner_id=holder_id, title="Maintain a familiar connection",
        conditions=[GoalCondition(
            kind="relationship_dimension_minimum", subject_id=holder_id, target_id=other_id,
            dimension="familiarity", threshold="13",
        )],
    )
    assert npc_goal_conditions_met(state, goal)

    class CaptureModels:
        request = None

        async def generate(self, scope, model_request):
            self.request = model_request
            return SimpleNamespace(normalized_output={"choice": "defer"})

    offer = PrivateGiftOffer(
        gift_id=uuid4(), giver_id=other_id, recipient_id=holder_id, place_id=place_id,
        resource_id="item.water", quantity=Decimal("1"), offered_tick=0,
        expires_at_tick=100, revision=1, source_account_id=uuid4(),
    )
    request = SimpleNamespace(
        request_id=uuid4(), world_id=world_id, branch_id=uuid4(),
        profile=SimpleNamespace(speed="balanced", depth="standard"),
    )
    models = CaptureModels()
    response = asyncio.run(choose_private_gift_reply(
        models, AccessScope(tenant_id=uuid4(), user_id=uuid4()), request, state, offer,
    ))
    assert response == "defer"
    gift_context = json.loads(models.request.messages[1].content)
    assert gift_context["own_impression_of_giver"]["familiarity"] == "14"

    private = relation.model_copy(update={"visibility": VisibilityScope(policy="author_only")})
    private_state = state.model_copy(update={"relations": [private]})
    assert _own_directed_relation(private_state, holder_id, other_id) == {}
    assert build_npc_continuation_context(private_state, holder_id)["own_relationships"] == []
    assert not npc_goal_conditions_met(private_state, goal)
    hidden_models = CaptureModels()
    asyncio.run(choose_private_gift_reply(
        hidden_models, AccessScope(tenant_id=uuid4(), user_id=uuid4()), request, private_state, offer,
    ))
    hidden_context = json.loads(hidden_models.request.messages[1].content)
    assert hidden_context["own_impression_of_giver"] == {}
