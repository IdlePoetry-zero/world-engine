from uuid import uuid4

from world_engine.domain.models import WorldState
from world_engine.domain.story_nodes import (
    StoryReaction,
    ready_story_reaction,
    settle_story_reaction,
)


def test_reaction_can_wait_for_authored_npc_organization_and_environment_facts():
    player_id, npc_id, organization_id, place_id, reaction_id = (uuid4() for _ in range(5))
    reaction = StoryReaction.model_validate({
        "reaction_id": reaction_id,
        "when": [
            {"kind": "entity_status", "entity_id": npc_id, "status": "incapacitated"},
            {
                "kind": "organization_active_member_count", "organization_id": organization_id,
                "comparison": "at_most", "threshold": 0,
            },
            {"kind": "environment", "place_id": place_id, "field": "weather", "equals": "storm"},
        ],
        "node": {
            "title": "A locally triggered response",
            "visibility": "author_only",
            "fallback": {"key": "response", "effect": "occurred", "summary": "The authored response is recorded."},
        },
    })
    state = WorldState.model_validate({
        "player_id": player_id,
        "entities": {
            str(player_id): {"id": player_id, "kind": "character", "name": "Player"},
            str(npc_id): {"id": npc_id, "kind": "character", "name": "Mira"},
            str(organization_id): {
                "id": organization_id, "kind": "organization", "name": "Canal Wardens",
                "components": {"governance": {"members": [npc_id]}},
            },
            str(place_id): {
                "id": place_id, "kind": "place", "name": "Canal Bridge",
                "components": {"place": {"place_type": "site", "environment": {"weather": "clear"}}},
            },
        },
        "story_reactions": [reaction],
    })
    assert ready_story_reaction(state) is None

    npc = state.entities[npc_id].model_copy(update={"status": "incapacitated"})
    organization = state.entities[organization_id]
    place = state.entities[place_id].model_copy(update={
        "components": {"place": {"place_type": "site", "environment": {"weather": "storm"}}},
    })
    triggered = state.model_copy(update={
        "entities": {
            **state.entities,
            npc_id: npc,
            organization_id: organization,
            place_id: place,
        },
    })
    assert ready_story_reaction(triggered) == reaction
    event = settle_story_reaction(triggered, reaction, uuid4())
    assert event.milestone.outcome == "response"


def test_organization_member_gate_rejects_non_organization_targets():
    player_id, place_id, reaction_id = (uuid4() for _ in range(3))
    try:
        WorldState.model_validate({
            "player_id": player_id,
            "entities": {
                str(player_id): {"id": player_id, "kind": "character"},
                str(place_id): {
                    "id": place_id, "kind": "place", "components": {"place": {"place_type": "site"}},
                },
            },
            "story_reactions": [{
                "reaction_id": reaction_id,
                "when": [{
                    "kind": "organization_active_member_count", "organization_id": place_id,
                    "comparison": "at_most", "threshold": 0,
                }],
                "node": {
                    "title": "Invalid target",
                    "visibility": "author_only",
                    "fallback": {"key": "response", "effect": "occurred", "summary": "No effect."},
                },
            }],
        })
    except ValueError as exc:
        assert "governed organization" in str(exc)
    else:
        raise AssertionError("organization member gates must be bound to governed organizations")
