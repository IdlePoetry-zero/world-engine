from __future__ import annotations

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.visibility import project_player_state
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.content.gensokyo_cast_habitats import HABITATS
from world_engine.content.gensokyo_chronology import CHAPTERS
from world_engine.content.gensokyo_living_v4 import (
    LIVING_V4_PACK_ID,
    LIVING_V4_PACK_VERSION,
    build_living_v4_archive,
    build_living_v4_opening,
)
from world_engine.content.gensokyo_living_v4_cast import CANON_CAST_PROFILES
from world_engine.content.gensokyo_reference import _id
from world_engine.content.gensokyo_world import actor_id
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION
from world_engine.domain.combat import combat_death_protection_enabled
from world_engine.domain.components import NpcInnerStateComponent, PersonalityComponent
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    read_world_constraints,
)
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_gensokyo_living_v4_promotes_all_active_canon_cast_to_core_with_full_personas():
    opening = build_living_v4_opening(CHAPTERS[0])
    state = WorldState.model_validate(opening["scenario"])

    assert state.metadata["pack_id"] == LIVING_V4_PACK_ID
    assert state.metadata["pack_version"] == LIVING_V4_PACK_VERSION
    assert LIVING_WORLD_TIER_PROMOTION_METADATA_KEY in state.metadata
    assert len(read_world_constraints(state)) == 3

    # Every active canon named character in HABITATS / CANON_CAST_PROFILES is Tier-1 `core`
    # with appearance/haunts, personality values, home anchor, and spell-card `no_death` protection.
    checked_canon = 0
    for key in set(HABITATS) | set(CANON_CAST_PROFILES):
        ent = state.entities.get(actor_id(key))
        if ent is None or ent.status != "active" or ent.id == state.player_id:
            continue
        checked_canon += 1
        inner = NpcInnerStateComponent.model_validate(ent.components["inner_state"])
        assert inner.simulation_tier == "core", f"{key} should be Tier-1 core"
        assert inner.home_location_id is not None
        assert inner.life_pursuit
        assert ent.components.get("public_description")
        personality = PersonalityComponent.model_validate(ent.components["personality"])
        assert personality.values
        assert combat_death_protection_enabled(state, ent) is True

    assert checked_canon >= 8
    reimu_desc = state.entities[actor_id("reimu")].components["public_description"]
    assert "红白巫女服" in reimu_desc and "博丽神社" in reimu_desc

    # All active canon characters have staggered living_npc_beat schedules, and active hubs have macro beats.
    npc_beats = [row for row in state.scheduled_events if row.handler_id == LIVING_NPC_BEAT_HANDLER]
    macro_beats = [row for row in state.scheduled_events if row.handler_id == MACRO_EVOLUTION_BEAT_HANDLER]
    assert len(npc_beats) >= checked_canon
    assert len(macro_beats) >= 5
    assert len({row.due_tick for row in macro_beats}) == len(macro_beats)

    # Tracked narrative artifacts (`held_item_location.v1`) and player's opening unread welcome note.
    tracked_items = [
        ent for ent in state.entities.values()
        if ent.kind == "item"
        and (ent.components.get("narrative_artifact") or {}).get("tracking_version") == ARTIFACT_TRACKING_VERSION
    ]
    assert len(tracked_items) >= 4

    projected = project_player_state(state.model_dump(mode="json"), str(state.player_id))
    player_proj_inner = projected["entities"][str(state.player_id)]["components"]["inner_state"]
    assert len(player_proj_inner["unread_notes"]) == 1
    assert "博丽神社" in player_proj_inner["unread_notes"][0]["text"]

    player_loc = state.entities[state.player_id].location_id
    loc_macro = projected["entities"][str(player_loc)]["components"]["macro_state"]
    assert loc_macro["active_pulses"]
    assert loc_macro["local_rumors"]
    assert loc_macro["org_stances"]
    assert loc_macro["clocks"]

    ctx = build_open_action_context(state, actor_id("reimu"))
    assert len(ctx["world_constraints"]) == 3
    assert ctx["actor"]["inner_state"]["simulation_tier"] == "core"
    assert ctx["actor"]["inner_state"]["home_location"]["currently_at_home"] is True


def test_gensokyo_living_v4_archive_previews_cleanly():
    archive = build_living_v4_archive()
    database = Database("sqlite:///:memory:")
    try:
        service = WorldPackApplication(WorldApplication(WorldRepository(database), ContentCatalog()))
        preview = service.preview(archive)
    finally:
        database.dispose()
    assert preview["can_import"] is True
    assert preview["blockers"] == []
    assert preview["pack_id"] == LIVING_V4_PACK_ID
    assert preview["version"] == LIVING_V4_PACK_VERSION
