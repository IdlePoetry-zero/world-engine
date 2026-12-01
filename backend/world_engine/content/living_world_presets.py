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
from world_engine.domain.macro_evolution import (
    MACRO_INDICATORS,
    MacroProgressClock,
    MacroStateComponent,
    build_macro_evolution_schedule,
)
from world_engine.domain.models import WorldState
from world_engine.domain.open_actions import build_living_npc_beat_schedule


_DEFAULT_PURSUITS = (
    "追求自由与远行，记录各地风土人情",
    "精进自己的手艺与学识，做出令人称道的作品",
    "维系并深化挚友与邻里间的羁绊，享受日常生活的乐趣",
    "追寻隐藏在城市与历史背后的真相与奇闻",
    "在群体中赢得尊重与影响力，推动自己认同的改变",
    "寻找志同道合的伙伴或爱人，共同经营理想生活",
)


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
    player = entities.get(state.player_id)
    starting_place = player.location_id if player else None

    # 1. Select up to `spotlight_limit` active non-player characters for spotlight LLM freedom.
    npcs = [
        e for e in entities.values()
        if e.kind in {"character", "person"} and e.status == "active" and e.id != state.player_id
    ]
    npcs.sort(key=lambda e: str(e.id))
    # Include one local face when available, keeping the remaining slots world-wide.
    if starting_place is not None:
        local = next((npc for npc in npcs if npc.location_id == starting_place and not npc.components.get("hidden")), None)
        if local is not None:
            npcs.remove(local)
            npcs.insert(0, local)
    for idx, npc in enumerate(npcs[:spotlight_limit]):
        components = dict(npc.components)
        if "inner_state" not in components:
            pursuit = _DEFAULT_PURSUITS[idx % len(_DEFAULT_PURSUITS)]
            components["inner_state"] = NpcInnerStateComponent(
                mood="平静",
                active_whim="",
                life_pursuit=pursuit,
                recent_action_tags=[],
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
            clock_title = (
                "区域灵脉与信仰格局波动" if "gensokyo" in pack_id
                else "老城公共设施老化与商路变迁"
            )
            clock_consequence = (
                "当地势力格局与信仰重心发生长期偏移，新的盟约或对立格局形成。"
                if "gensokyo" in pack_id
                else "核心商路与公共服务格局发生不可逆重组，部分街区衰落、新节点兴起。"
            )
            starter_clock = MacroProgressClock(
                clock_id=uuid5(place.id, f"starter_clock:{clock_title}"),
                title=clock_title,
                category="culture_and_ideology" if "gensokyo" in pack_id else "infrastructure",
                progress=1,
                segments=6,
                consequence_summary=clock_consequence,
            )
            components["macro_state"] = MacroStateComponent(
                prosperity=55,
                order=55,
                tension=25,
                cultural_shift=10,
                clocks=(starter_clock,),
                public_indicators=MACRO_INDICATORS,
                public_clock_ids=(starter_clock.clock_id,),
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

    return state.model_copy(update={"entities": entities, "scheduled_events": scheduled})
