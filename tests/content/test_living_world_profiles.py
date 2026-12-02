from __future__ import annotations

from uuid import uuid4

import pytest

from world_engine.content import ContentCatalog
from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.content.living_world_profiles import GENERIC_LIVING_WORLD_PROFILE
from world_engine.domain.cultivation_breakthrough import cultivation_breakthrough_policies
from world_engine.domain.components import NpcInnerStateComponent
from world_engine.domain.living_world_profiles import LivingWorldProfile
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
)


@pytest.mark.parametrize("pack_id", ["low_magic_feudal", "modern_city", "long_life_cultivation"])
def test_shipped_backgrounds_supply_distinct_living_profiles_and_authored_clocks(pack_id: str):
    opening = ContentCatalog().build_world(
        pack_id, "Profile test", "Player", pack_version="2.18.0",
    ).state
    attached = attach_living_world_v2(opening, spotlight_limit=4)
    profile = LivingWorldProfile.model_validate(attached.metadata["living_world_profile"])
    pursuit_values = {
        attached.entities[entity_id].components["inner_state"]["life_pursuit"]
        for entity_id in profiled_npcs(attached)
    }

    assert pursuit_values
    assert pursuit_values <= set(profile.life_pursuits)
    assert profile.regional_questions and profile.growth_tracks
    player = attached.entities[attached.player_id]
    place = attached.entities[player.location_id]
    clocks = place.components["macro_state"]["clocks"]
    assert len(clocks) == 1
    assert clocks[0]["title"] == profile.macro_clock.title
    assert clocks[0]["category"] == profile.macro_clock.category

    policies = {policy.policy_id for policy in cultivation_breakthrough_policies(attached)}
    assert policies == set(profile.special_ability_policy_ids)


def profiled_npcs(state):
    return [
        entity.id for entity in state.entities.values()
        if entity.kind in {"character", "person"}
        and entity.status == "active"
        and entity.id != state.player_id
        and "inner_state" in entity.components
    ]


def test_missing_profile_uses_generic_content_without_pack_id_theme_detection():
    opening = ContentCatalog().build_world("modern_city", "Generic profile test", "Player").state
    metadata = dict(opening.metadata)
    metadata.pop("living_world_profile", None)
    metadata["pack_id"] = "author.gensokyo-inspired"
    generic = attach_living_world_v2(opening.model_copy(update={"metadata": metadata}), spotlight_limit=2)

    assert generic.metadata["living_world_profile"]["profile_id"] == GENERIC_LIVING_WORLD_PROFILE.profile_id
    player = generic.entities[generic.player_id]
    place = generic.entities[player.location_id]
    assert generic.entities[profiled_npcs(generic)[0]].components["inner_state"]["life_pursuit"] in (
        GENERIC_LIVING_WORLD_PROFILE.life_pursuits
    )
    assert not generic.entities[place.id].components["macro_state"]["clocks"]


def test_pack_profile_is_authoritative_for_breakthrough_policies():
    opening = ContentCatalog().build_world(
        "long_life_cultivation", "Policy profile test", "Player", pack_version="2.18.0",
    ).state
    profile = dict(opening.metadata["living_world_profile"])
    profile["special_ability_policy_ids"] = []
    metadata = dict(opening.metadata) | {"living_world_profile": profile}
    modified = opening.model_copy(update={"metadata": metadata})

    assert cultivation_breakthrough_policies(modified) == ()


def test_catalog_profile_is_opted_in_by_the_latest_background_version():
    catalog = ContentCatalog()
    default = catalog.build_world("modern_city", "Default profile test", "Player").state
    latest = catalog.build_world(
        "modern_city", "Latest profile test", "Player", pack_version="2.18.0",
    ).state

    assert "living_world_profile" not in default.metadata
    assert latest.metadata["living_world_profile"]["profile_id"] == "modern_city"


def test_spotlight_selection_keeps_authored_core_before_local_background():
    home_id, remote_id = uuid4(), uuid4()
    player_id, local_core_id, remote_core_id, local_background_id = (uuid4() for _ in range(4))
    opening = WorldState.model_validate({
        "player_id": str(player_id),
        "entities": {
            str(home_id): {"id": str(home_id), "kind": "place", "name": "人里"},
            str(remote_id): {"id": str(remote_id), "kind": "place", "name": "远方"},
            str(player_id): {
                "id": str(player_id), "kind": "character", "name": "玩家",
                "location_id": str(home_id),
            },
            str(local_core_id): {
                "id": str(local_core_id), "kind": "character", "name": "本地关键人物",
                "location_id": str(home_id),
                "components": {"inner_state": NpcInnerStateComponent(
                    simulation_tier="core",
                ).model_dump(mode="json")},
            },
            str(remote_core_id): {
                "id": str(remote_core_id), "kind": "character", "name": "远方关键人物",
                "location_id": str(remote_id),
                "components": {"inner_state": NpcInnerStateComponent(
                    simulation_tier="core",
                ).model_dump(mode="json")},
            },
            str(local_background_id): {
                "id": str(local_background_id), "kind": "character", "name": "本地街坊",
                "location_id": str(home_id),
            },
        },
    })

    attached = attach_living_world_v2(opening, spotlight_limit=2)
    assert LIVING_WORLD_TIER_PROMOTION_METADATA_KEY not in opening.metadata
    assert attached.metadata[LIVING_WORLD_TIER_PROMOTION_METADATA_KEY] == LIVING_WORLD_TIER_PROMOTION_POLICY
    schedules_by_actor = {
        row.payload["actor_id"]: row
        for row in attached.scheduled_events
        if row.handler_id == LIVING_NPC_BEAT_HANDLER
    }
    assert set(schedules_by_actor) == {str(local_core_id), str(remote_core_id)}
    assert schedules_by_actor[str(local_core_id)].due_tick < schedules_by_actor[str(remote_core_id)].due_tick
    assert schedules_by_actor[str(local_core_id)].repeat_ticks == 3 * 86_400
    assert attached.entities[local_core_id].components["inner_state"]["simulation_tier"] == "core"
    assert attached.entities[remote_core_id].components["inner_state"]["simulation_tier"] == "core"
    assert attached.entities[local_background_id].components.get("inner_state", {}).get(
        "simulation_tier", "background",
    ) == "background"
