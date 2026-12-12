from __future__ import annotations

from uuid import UUID

from world_engine.application.open_action_adjudicator import build_open_action_context
from world_engine.application.quoted_speech_guard import visible_dialogue_targets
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

    # The opening keeps every active canon character at Tier-1 with an individual persona.
    # Global tier membership does not grant death protection in ordinary combat.
    checked_canon = 0
    canon_ids = set()
    persona_signatures = set()
    for key in set(HABITATS) | set(CANON_CAST_PROFILES):
        ent = state.entities.get(actor_id(key))
        if ent is None or ent.status != "active" or ent.id == state.player_id:
            continue
        checked_canon += 1
        canon_ids.add(ent.id)
        inner = NpcInnerStateComponent.model_validate(ent.components["inner_state"])
        assert inner.simulation_tier == "core", f"{key} should be Tier-1 core"
        assert inner.home_location_id is not None
        assert inner.life_pursuit
        assert ent.components.get("public_description")
        personality = PersonalityComponent.model_validate(ent.components["personality"])
        assert personality.values
        persona_signatures.add((tuple(personality.traits), tuple(personality.values)))
        assert combat_death_protection_enabled(state, ent) is False

    assert checked_canon >= 8
    assert len(persona_signatures) == checked_canon
    assert not any("no_death" in constraint.hard_guards for constraint in read_world_constraints(state))
    shrine_contest = next(row for row in state.contest_definitions if row.definition_id == _id("world:contest:shrine"))
    assert "双方" in shrine_contest.terms and "不造成伤害" in shrine_contest.terms
    reimu_desc = state.entities[actor_id("reimu")].components["public_description"]
    assert "红白巫女服" in reimu_desc and "博丽神社" in reimu_desc

    # All active canon characters stay scheduled, with recurrent model opportunities spaced out.
    npc_beats = [row for row in state.scheduled_events if row.handler_id == LIVING_NPC_BEAT_HANDLER]
    canon_beats = [row for row in npc_beats if UUID(row.payload["actor_id"]) in canon_ids]
    macro_beats = [row for row in state.scheduled_events if row.handler_id == MACRO_EVOLUTION_BEAT_HANDLER]
    assert len(canon_beats) == checked_canon
    assert {row.payload["check_every_days"] for row in canon_beats} == {7, 12, 18, 24}
    assert all(
        row.payload["check_every_days"] == 7
        for row in canon_beats
        if UUID(row.payload["actor_id"]) in {actor_id("reimu"), actor_id("marisa"), actor_id("sakuya")}
    )
    assert len({row.due_tick for row in canon_beats}) == checked_canon
    assert max(row.due_tick for row in canon_beats) - min(row.due_tick for row in canon_beats) >= 7 * state.calendar.day_seconds
    assert len(macro_beats) >= 5
    assert len({row.due_tick for row in macro_beats}) == len(macro_beats)

    # Tracked artifacts stay unique; character-specific school records do not precede their keepers.
    tracked_items = [
        ent for ent in state.entities.values()
        if ent.kind == "item"
        and (ent.components.get("narrative_artifact") or {}).get("tracking_version") == ARTIFACT_TRACKING_VERSION
    ]
    assert len(tracked_items) >= 4
    assert _id("v4:artifact:village-old-chronicle") not in state.entities

    projected = project_player_state(state.model_dump(mode="json"), str(state.player_id))
    player_proj_inner = projected["entities"][str(state.player_id)]["components"].get("inner_state", {})
    assert not player_proj_inner.get("unread_notes")
    welcome, = projected["own_private_letters"]
    assert welcome["sender_id"] == str(actor_id(CHAPTERS[0].contact))
    assert welcome["can_read"] and welcome["can_reply"]
    assert "人间之里" in welcome["text"] and "红雾" in welcome["text"]
    assert "不是一份必须接下的委托" in welcome["text"]

    shopkeeper_id = _id("v4:resident:human-village:teahouse")
    shopkeeper = state.entities[shopkeeper_id]
    assert shopkeeper.kind == "character" and shopkeeper_id not in canon_ids
    assert NpcInnerStateComponent.model_validate(shopkeeper.components["inner_state"]).simulation_tier == "background"
    assert str(shopkeeper_id) in visible_dialogue_targets(state, state.player_id)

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
    assert preview["field_errors"] == []
    assert preview["manifest"]["pack_id"] == LIVING_V4_PACK_ID
    assert preview["manifest"]["version"] == LIVING_V4_PACK_VERSION
    assert {row["opening_id"] for row in preview["story_openings"]} == {chapter.key for chapter in CHAPTERS}


def test_gensokyo_opening_letters_follow_the_chosen_chapter_and_start_place():
    for chapter in CHAPTERS:
        state = WorldState.model_validate(build_living_v4_opening(chapter)["scenario"])
        player = state.entities[state.player_id]
        place = state.entities[player.location_id]
        welcome, = state.async_letters
        projected, = project_player_state(state.model_dump(mode="json"), str(player.id))["own_private_letters"]
        provenance = state.metadata["gensokyo_content_provenance"]

        assert welcome.sender_id == actor_id(chapter.contact)
        assert welcome.recipient_id == player.id
        assert welcome.delivery_method == "local_pickup"
        assert welcome.delivery_place_id == player.location_id
        assert welcome.delivered_tick == state.current_tick
        assert projected["can_read"] and projected["can_reply"]
        assert f"从{place.name}开始行动" in welcome.text
        assert chapter.position.rstrip("。") in welcome.text
        assert "不必" in welcome.text or "无妨" in welcome.text
        assert provenance["opening_id"] == chapter.key
        assert provenance["canon_event_source_id"] == (
            "steam.th20" if chapter.work == 20 else f"official.th{chapter.work:02d}"
        )
        assert provenance["in_world_date"] == "unspecified_by_source"
        assert provenance["clock_basis"] == "relative_to_selected_intervention"
        assert "player_entry_and_welcome_letter" in provenance["authored_layers"]
        assert (_id("v4:artifact:village-old-chronicle") in state.entities) == any(
            (keeper := state.entities.get(actor_id(key))) is not None and keeper.status == "active"
            for key in ("keine", "kosuzu")
        )


def test_pending_cast_is_enriched_without_early_registration_or_extra_echoes():
    first = build_living_v4_opening(CHAPTERS[0])
    again = build_living_v4_opening(CHAPTERS[0])
    assert first["player_profiles"] == again["player_profiles"]
    state = WorldState.model_validate(first["scenario"])
    assert state.story_arrivals
    for arrival in state.story_arrivals:
        assert arrival.actor.id not in state.entities
        assert arrival.living_interval_days
        assert arrival.actor.components["inner_state"]["simulation_tier"] == "core"
        assert not arrival.actor.components["inner_state"].get("pending_echoes")
        assert all(q.payload.get("actor_id") != str(arrival.actor.id)
                   for q in state.scheduled_events if q.handler_id == LIVING_NPC_BEAT_HANDLER)


def test_choosing_profile_applies_only_registered_starting_skills():
    from world_engine.application.world_pack_import import _setup_opening_player
    from world_engine.application.world_packs import OpeningPlayerSetup
    opening = build_living_v4_opening(CHAPTERS[0])
    state = WorldState.model_validate(opening["scenario"])
    levels = []
    for profile in opening["player_profiles"]:
        started = _setup_opening_player(state, OpeningPlayerSetup(profile_id=profile["profile_id"]),
                                       opening["player_profiles"])
        skills = started.entities[started.player_id].components["skills"]["skills"]
        assert all(int(skills[name]["level"]) >= floor for name, floor in profile["skill_floors"].items())
        levels.append(skills)
    assert levels[0] != levels[1]


def test_authored_life_goals_with_no_planner_get_one_clock_only_when_opted_in():
    from uuid import uuid4
    from world_engine.content.living_world_presets import cover_authored_residents
    from world_engine.domain.models import WorldEntity, WorldState

    hall, player, resident, extra = (uuid4() for _ in range(4))
    entities = {
        hall: WorldEntity(id=hall, kind="place", name="Square"),
        extra: WorldEntity(id=extra, kind="character", name="Visitor", location_id=hall),
    }
    for person in [resident, player]:
        entities[person] = WorldEntity(
            id=person, kind="character", name="Artist", location_id=hall,
            components={"inner_state": {"life_pursuit": "Compose a new song"}},
        )
    old = WorldState(player_id=player, entities=entities)
    assert cover_authored_residents(old) is old
    fresh = old.model_copy(update={"metadata": {"resident_opportunity_days": 14}})
    after = cover_authored_residents(fresh)
    clock, = after.scheduled_events
    assert clock.payload["actor_id"] == str(resident)
    assert clock.repeat_ticks == after.calendar.day_seconds * 14
    assert cover_authored_residents(after) is after
