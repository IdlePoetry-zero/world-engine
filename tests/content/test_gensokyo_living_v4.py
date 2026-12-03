from __future__ import annotations

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.visibility import project_player_state
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.worlds import WorldApplication
from world_engine.content import ContentCatalog
from world_engine.content.gensokyo_chronology import CHAPTERS
from world_engine.content.gensokyo_living_v4 import (
    LIVING_V4_PACK_ID,
    LIVING_V4_PACK_VERSION,
    build_living_v4_archive,
    build_living_v4_opening,
)
from world_engine.content.gensokyo_reference import _id
from world_engine.content.gensokyo_world import actor_id
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION
from world_engine.domain.combat import combat_death_protection_enabled
from world_engine.domain.components import NpcInnerStateComponent
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    read_world_constraints,
)
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_gensokyo_living_v4_opening_has_tiers_constraints_macro_artifacts_and_echoes():
    opening = build_living_v4_opening(CHAPTERS[0])
    state = WorldState.model_validate(opening["scenario"])

    assert state.metadata["pack_id"] == LIVING_V4_PACK_ID
    assert state.metadata["pack_version"] == LIVING_V4_PACK_VERSION
    assert LIVING_WORLD_TIER_PROMOTION_METADATA_KEY in state.metadata

    # Spell-card non-lethal guardrail protects Tier-1 core NPCs automatically.
    constraints = read_world_constraints(state)
    assert len(constraints) == 3
    reimu = state.entities[actor_id("reimu")]
    reimu_inner = NpcInnerStateComponent.model_validate(reimu.components["inner_state"])
    assert reimu_inner.simulation_tier == "core"
    assert reimu_inner.home_location_id == _id("place:shrine")
    assert len(reimu_inner.pending_echoes) == 1
    assert combat_death_protection_enabled(state, reimu) is True

    marisa = state.entities[actor_id("marisa")]
    marisa_inner = NpcInnerStateComponent.model_validate(marisa.components["inner_state"])
    assert marisa_inner.simulation_tier == "core"
    assert marisa_inner.home_location_id == _id("place:forest")
    assert len(marisa_inner.pending_echoes) == 1

    # Tier-1 (3-day) and Tier-2 (10-day) living NPC beats + staggered monthly macro beats are scheduled.
    npc_beats = [row for row in state.scheduled_events if row.handler_id == LIVING_NPC_BEAT_HANDLER]
    macro_beats = [row for row in state.scheduled_events if row.handler_id == MACRO_EVOLUTION_BEAT_HANDLER]
    assert any(row.payload["check_every_days"] == 3 for row in npc_beats)
    assert any(row.payload["check_every_days"] == 10 for row in npc_beats)
    assert len(macro_beats) >= 4
    assert len({row.due_tick for row in macro_beats}) == len(macro_beats)

    # Tracked physical narrative artifacts exist and carry held_item_location.v1.
    sketch = state.entities[_id("v4:artifact:village-lakeshore-sketch")]
    assert sketch.kind == "item"
    assert sketch.components["narrative_artifact"]["holder_id"] == str(state.player_id)
    assert sketch.components["narrative_artifact"]["tracking_version"] == ARTIFACT_TRACKING_VERSION

    # Player projection & open-action context surface pulses, rumors, org stances, and constraints cleanly.
    projected = project_player_state(state.model_dump(mode="json"), str(state.player_id))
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
