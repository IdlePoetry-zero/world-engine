"""Opt-in presets to activate Living World v2 (spotlight key NPCs + macro clocks) on any world.

Keeping this opt-in preserves 100% hash compatibility for all existing frozen worlds
and historical archives while letting new worlds (or upgraded branches) immediately
enable:
1. Non-survival `life_pursuit` inner states for spotlight key NPCs;
2. Low-frequency `world.living_npc_beat` schedules (every 3 days by default);
3. Starter regional `MacroProgressClock`s + monthly `world.macro_evolution_beat` schedules.
"""

from __future__ import annotations

from uuid import uuid5

from world_engine.domain.components import NpcInnerStateComponent
from world_engine.domain.living_world_profiles import LivingWorldProfile
from world_engine.domain.macro_evolution import (
    MACRO_INDICATORS,
    MacroProgressClock,
    MacroStateComponent,
    build_macro_evolution_schedule,
)
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import build_living_npc_beat_schedule
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
    entity_simulation_tier,
)
from .living_world_profiles import GENERIC_LIVING_WORLD_PROFILE


def attach_living_world_v2(
    state: WorldState,
    *,
    spotlight_limit: int = 8,
    npc_beat_days: int = 3,
    macro_beat_days: int = 30,
) -> WorldState:
    """Return a new WorldState with Living World v2 inner states, spotlight NPC beats, and macro clocks."""
    entities = dict(state.entities)
    scheduled = list(state.scheduled_events)
    existing_schedule_ids = {s.id for s in scheduled}
    day_seconds = state.calendar.day_seconds
    profile = LivingWorldProfile.model_validate(
        state.metadata.get("living_world_profile") or GENERIC_LIVING_WORLD_PROFILE.model_dump(mode="json")
    )
    metadata = dict(state.metadata)
    metadata["living_world_profile"] = profile.model_dump(mode="json")
    metadata[LIVING_WORLD_TIER_PROMOTION_METADATA_KEY] = LIVING_WORLD_TIER_PROMOTION_POLICY
    player = entities.get(state.player_id)
    starting_place = player.location_id if player else None

    # 1. Select up to `spotlight_limit` active non-player characters for spotlight LLM freedom.
    npcs = [
        e for e in entities.values()
        if e.kind in {"character", "person"} and e.status == "active" and e.id != state.player_id
    ]
    # Preserve authored high-attention tiers before filling remaining slots with
    # background residents. Within each tier, prefer one already-local face.
    tier_order = {"core": 0, "supporting": 1, "background": 2}
    npcs.sort(key=lambda entity: (
        tier_order[entity_simulation_tier(entity)],
        not (starting_place is not None and entity.location_id == starting_place and not entity.components.get("hidden")),
        str(entity.id),
    ))
    for idx, npc in enumerate(npcs[:spotlight_limit]):
        components = dict(npc.components)
        if "inner_state" in components:
            inner = NpcInnerStateComponent.model_validate(components["inner_state"])
            if not inner.life_pursuit:
                inner = inner.model_copy(update={
                    "life_pursuit": profile.life_pursuits[idx % len(profile.life_pursuits)],
                })
            if inner.simulation_tier != "core":
                inner = inner.model_copy(update={"simulation_tier": "core"})
            components["inner_state"] = inner.model_dump(mode="json")
        else:
            pursuit = profile.life_pursuits[idx % len(profile.life_pursuits)]
            components["inner_state"] = NpcInnerStateComponent(
                mood="平静",
                active_whim="",
                life_pursuit=pursuit,
                recent_action_tags=[],
                simulation_tier="core",
                revision=1,
            ).model_dump(mode="json")
        entities[npc.id] = npc.model_copy(update={"components": components})
        first_tick = state.current_tick + day_seconds + (idx * 3600)
        beat = build_living_npc_beat_schedule(
            state,
            npc.id,
            first_tick=first_tick,
            check_every_days=npc_beat_days,
            allow_group_scene=True,
        )
        if beat.id not in existing_schedule_ids:
            scheduled.append(beat)
            existing_schedule_ids.add(beat.id)

    # 2. Attach starter macro progress clocks + monthly macro beat to up to 3 active main places.
    places = [
        e for e in entities.values()
        if e.kind in {"place", "location"} and e.status == "active"
    ]
    places.sort(key=lambda e: (e.id != starting_place, str(e.id)))
    pack_id = str(state.metadata.get("pack_id") or "")
    for idx, place in enumerate(places[:3]):
        components = dict(place.components)
        if "macro_state" not in components:
            starter_clock = (
                MacroProgressClock(
                    clock_id=uuid5(place.id, f"starter_clock:{profile.profile_id}:{profile.macro_clock.title}"),
                    title=profile.macro_clock.title,
                    category=profile.macro_clock.category,
                    progress=1,
                    segments=profile.macro_clock.segments,
                    consequence_summary=profile.macro_clock.consequence,
                )
                if profile.macro_clock is not None else None
            )
            components["macro_state"] = MacroStateComponent(
                prosperity=55,
                order=55,
                tension=25,
                cultural_shift=10,
                clocks=(starter_clock,) if starter_clock is not None else (),
                public_indicators=MACRO_INDICATORS,
                public_clock_ids=(starter_clock.clock_id,) if starter_clock is not None else (),
                revision=1,
            ).model_dump(mode="json")
            entities[place.id] = place.model_copy(update={"components": components})
        macro_beat = build_macro_evolution_schedule(
            state,
            place.id,
            first_tick=state.current_tick + day_seconds * macro_beat_days + (idx * 1800),
            check_every_days=macro_beat_days,
        )
        if macro_beat.id not in existing_schedule_ids:
            scheduled.append(macro_beat)
            existing_schedule_ids.add(macro_beat.id)

    return state.model_copy(update={"entities": entities, "scheduled_events": scheduled, "metadata": metadata})


def cover_authored_residents(state: WorldState) -> WorldState:
    """Optional safety net for active residents with a pursuit but no decision clock.

    It is applied only when constructing an opted-in new world. A package may
    intentionally keep extras passive. An existing clock, even one that the
    author has disabled, is never forced back on.
    """
    from world_engine.domain.npc_plan_review import NPC_PLAN_REVIEW_HANDLER_ID
    from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER

    interval = state.metadata.get("resident_opportunity_days")
    if type(interval) is not int or not 1 <= interval <= 360:
        return state
    scheduled = list(state.scheduled_events)
    covered = {str(row.payload.get("actor_id")) for row in scheduled
               if row.handler_id in {NPC_PLAN_REVIEW_HANDLER_ID, LIVING_NPC_BEAT_HANDLER}}
    for actor in sorted(state.entities.values(), key=lambda actor: actor.id):
        if (actor.kind not in {"person", "character"} or actor.status != "active"
                or actor.id == state.player_id or str(actor.id) in covered or not actor.name
                or actor.location_id is None):
            continue
        inner = actor.components.get("inner_state")
        if not isinstance(inner, dict) or not (inner.get("life_pursuit") or "").strip():
            continue
        # Spread the first opportunity out. A review permits doing nothing.
        first_day = 1 + actor.id.int % min(7, interval)
        first_tick = state.current_tick + first_day * state.calendar.day_seconds
        if first_tick <= 2**63 - 1:
            scheduled.append(build_living_npc_beat_schedule(
                state, actor.id, first_tick=first_tick, check_every_days=interval,
            ))
    if len(scheduled) == len(state.scheduled_events):
        return state
    return state.model_copy(update={"scheduled_events": scheduled})
