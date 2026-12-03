"""Flagship Living World V4 pack for Touhou Gensokyo (东方幻想乡·活世界典藏版).

Builds on the canonical lore, map, cast, economy, and chapter chronology of
`gensokyo_world.py` without altering any legacy pack version or archive hash,
and layers the complete V3/V4 living-world experience on top:
- Tiered NPC cadence (`core` 3-day / `supporting` 10-day / `background` auto-promotable)
- Character-specific life pursuits, moods, whims, and life anchors (`home_location_id`)
- Spell-card & Hakurei Barrier world constraints (soft rules + deterministic `no_death` guard)
- Iconic regional atmospheres: `WorldPulseNote`, `RumorNote`, `MacroProgressClock`,
  and meso-level `OrgStanceNote` with staggered monthly `world.macro_evolution_beat` schedules
- Tracked unique physical narrative artifacts (`held_item_location.v1`)
- Natural opening delayed echoes (`PendingEchoRecord`)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid5

from world_engine.application.world_packs import WorldPackManifest, write_world_pack
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION
from world_engine.domain.components import NpcInnerStateComponent, PendingEchoRecord
from world_engine.domain.macro_evolution import (
    MACRO_INDICATORS,
    MacroClockCategory,
    MacroProgressClock,
    MacroStateComponent,
    OrgStanceNote,
    RumorNote,
    WorldPulseNote,
    build_macro_evolution_schedule,
)
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.open_actions import build_living_npc_beat_schedule
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
    TIER_BEAT_INTERVAL_DAYS,
    WORLD_CONSTRAINTS_METADATA_KEY,
    WorldConstraint,
)

from .gensokyo_cast_habitats import HABITATS
from .gensokyo_chronology import CHAPTERS, Chapter
from .gensokyo_reference import _id
from .gensokyo_world import actor_id, build_opening as build_base_opening
from .living_world_profiles import GENSOKYO_LIVING_WORLD_PROFILE

LIVING_V4_PACK_ID = "author.gensokyo-living-v4"
LIVING_V4_PACK_VERSION = "2.0.0"
LIVING_V4_PACK_TITLE = "东方幻想乡·活世界典藏版"


@dataclass(frozen=True)
class _CastSoul:
    tier: str
    pursuit: str
    mood: str
    whim: str
    home_place: str | None = None


_CORE_CAST_SOULS: dict[str, _CastSoul] = {
    "reimu": _CastSoul(
        tier="core",
        pursuit="在不把神社弄得太麻烦的前提下守住博丽大结界与日常清静，顺便看看能不能多来几位出手大方的参拜客",
        mood="慵懒警觉",
        whim="扫完参道落叶后泡一壶粗茶，顺便留意山下有没有新异变风声",
        home_place="shrine",
    ),
    "marisa": _CastSoul(
        tier="core",
        pursuit="在魔法之森里打磨更有威力的星光魔法，顺便到处串门、淘换稀奇古怪的魔导具和异变八卦",
        mood="兴致勃勃",
        whim="把刚翻出来的旧抄本带去香霖堂或红魔馆周边转转",
        home_place="forest",
    ),
    "sakuya": _CastSoul(
        tier="core",
        pursuit="把红魔馆的起居、宾客与茶点打理得滴水不漏，同时替大小姐留心雾之湖周边与人里的新动向",
        mood="从容干练",
        whim="核对今日采购单与馆门访客记录，顺便留意大图书馆少掉的那册抄本",
        home_place="mansion",
    ),
    "remilia": _CastSoul(
        tier="core",
        pursuit="在红魔馆筹划足够优雅又不至于无聊的夜宴与趣事，顺便从高处观察幻想乡各处的风吹草动",
        mood="饶有兴致",
        whim="挑一款适合今晚湖畔雾色的红茶，看看近期有哪些有意思的客人上门",
        home_place="mansion",
    ),
    "alice": _CastSoul(
        tier="core",
        pursuit="精进自律人偶的工艺与操纵术，在安静独处与和魔理沙等熟人切磋之间守住自己的节奏",
        mood="专注克制",
        whim="替新做好的人偶校准指节丝线，顺便记着催魔理沙还那本旧图谱",
        home_place="forest",
    ),
    "aya": _CastSoul(
        tier="core",
        pursuit="抢在所有人之前嗅到幻想乡的新鲜异变与市井奇闻，写出既轰动又站得住脚的《文文。新闻》",
        mood="跃跃欲试",
        whim="去人里茶屋和山麓转一圈，凑齐两位独立目击者再动笔写号外",
        home_place="youkai-mountain",
    ),
    "sanae": _CastSoul(
        tier="core",
        pursuit="带着现世的常识与诚意在人间之里和妖怪之山之间为守矢神社攒下踏实的信仰",
        mood="干劲十足",
        whim="想想怎么用大家听得懂的办法向人里街坊介绍守矢神社的新祈愿",
        home_place="moriya-shrine",
    ),
    "yukari": _CastSoul(
        tier="core",
        pursuit="在若即若离的倦意背后维持博丽大结界与幻想乡人妖平衡，偶尔在关键节点轻轻推一把",
        mood="莫测悠然",
        whim="看看这阵子边界与神社附近有没有值得留心的微小偏移",
        home_place="shrine",
    ),
}

_SUPPORTING_CAST_SOULS: dict[str, _CastSoul] = {
    "keine": _CastSoul(
        tier="supporting",
        pursuit="守护人间之里的安宁与寺子屋的学童，将口耳相传的乡土旧闻核实记入史册",
        mood="温和认真",
        whim="备好明天寺子屋的课业，顺便提醒街坊天黑前关好门窗",
        home_place="human-village",
    ),
    "patchouli": _CastSoul(
        tier="supporting",
        pursuit="在红魔馆大图书馆里静心整理七曜魔导书，推演新的复合术式而不被外人打扰",
        mood="沉静微倦",
        whim="清点书架上失踪的旧抄本编号，顺手泡一杯润喉草药茶",
        home_place="mansion-library",
    ),
    "meiling": _CastSoul(
        tier="supporting",
        pursuit="在红魔馆正门稳稳守好岗哨、勤练气功，同时尽量别被咲夜抓到打盹",
        mood="爽朗松弛",
        whim="趁雾气还没散完在门前打一套舒筋活血的拳架",
        home_place="mansion-lakeshore",
    ),
    "cirno": _CastSoul(
        tier="supporting",
        pursuit="在雾之湖周边向所有看起来很厉害的家伙发起堂堂正正的冰之挑战，证明自己是最强的",
        mood="得意洋洋",
        whim="找块结得最厚的冰面准备下一场弹幕较量",
        home_place="mansion-lakeshore",
    ),
    "youmu": _CastSoul(
        tier="supporting",
        pursuit="兼顾白玉楼的庭院修剪、剑术修行与照料幽幽子大人的起居",
        mood="认真专注",
        whim="磨好楼观剑并检查今日下山采买的点心清单",
        home_place="saigyouji-residence",
    ),
    "yuyuko": _CastSoul(
        tier="supporting",
        pursuit="在赏花、品茶与闲逛之间体味冥界与现世流转的四季风物",
        mood="轻快悠闲",
        whim="琢磨今天下午茶配哪一家的团子最合心意",
        home_place="saigyouji-residence",
    ),
    "eirin": _CastSoul(
        tier="supporting",
        pursuit="在永远亭研制更温和可靠的药方，同时妥善照看辉夜与竹林来客",
        mood="冷静沉稳",
        whim="分拣今晨刚采回的竹林草药并核对药柜余量",
        home_place="eientei",
    ),
    "reisen": _CastSoul(
        tier="supporting",
        pursuit="巡查迷途竹林的来路、帮师父送药去人里，并尽量在同僚与访客之间保持体面",
        mood="略显忙碌",
        whim="清点准备带去人里兜售的常备药包",
        home_place="eientei",
    ),
    "mokou": _CastSoul(
        tier="supporting",
        pursuit="在迷途竹林里照看迷路的凡人与普通人里居民，过着不被旧怨完全吞没的日子",
        mood="淡然戒备",
        whim="沿着竹林外缘巡一圈，看看有没有误入深处的旅人",
        home_place="bamboo",
    ),
    "nitori": _CastSoul(
        tier="supporting",
        pursuit="在妖怪之山捣鼓既实用又能换来好货的河童新发明，同时和人里保持划算的生意往来",
        mood="兴致盎然",
        whim="调试水车齿轮的新防水涂蜡，看看能不能去人里换点外界零件",
        home_place="youkai-mountain",
    ),
    "kanako": _CastSoul(
        tier="supporting",
        pursuit="以务实手腕经营守矢神社的信仰与山中协作，让神明与幻想乡的产业共同繁荣",
        mood="沉着自信",
        whim="盘算下一回山麓祭典与河童合作项目的日程",
        home_place="moriya-shrine",
    ),
    "suwako": _CastSoul(
        tier="supporting",
        pursuit="在幕后照看守矢神社的土脉与旧日信仰，偶尔悠闲下山逛逛人间之里",
        mood="悠闲俏皮",
        whim="去山溪边看看水脉走势，顺道留意有没有有趣的新面孔",
        home_place="moriya-shrine",
    ),
    "kosuzu": _CastSoul(
        tier="supporting",
        pursuit="守着铃奈庵的借书铺，小心辨读那些来历不明的古书与妖魔书，满足旺盛的好奇心",
        mood="好奇雀跃",
        whim="整理昨晚刚还回来的几册旧志，看看夹页里有没有奇怪墨迹",
        home_place="human-village",
    ),
    "suika": _CastSoul(
        tier="supporting",
        pursuit="在博丽神社与人里之间寻觅够味的好酒、够热闹的宴会和敢痛快对饮的酒友",
        mood="豪爽微醺",
        whim="提着伊吹瓢去神社廊下坐坐，看今天能不能凑齐一桌酒局",
        home_place="shrine",
    ),
    "byakuren": _CastSoul(
        tier="supporting",
        pursuit="在命莲寺践行温柔平等的修行，促成人里居民与妖怪之间更少猜忌的日常往来",
        mood="慈和沉静",
        whim="准备今日寺内讲经与招待山下施主的清茶",
        home_place="human-village",
    ),
}


@dataclass(frozen=True)
class _PlaceMacroSeed:
    place_key: str
    prosperity: int
    order: int
    tension: int
    cultural_shift: int
    clock_title: str
    clock_category: MacroClockCategory
    clock_progress: int
    clock_segments: int
    clock_consequence: str
    pulse_text: str
    pulse_mood_hint: str
    rumor_text: str
    org_key: str | None
    org_name: str
    org_summary: str


_PLACE_MACRO_SEEDS: tuple[_PlaceMacroSeed, ...] = (
    _PlaceMacroSeed(
        place_key="shrine",
        prosperity=42,
        order=64,
        tension=28,
        cultural_shift=15,
        clock_title="博丽神社香火与异变风向",
        clock_category="culture_and_ideology",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="神社香火与异变传闻的变化将重塑参拜客流与各路妖怪在神社廊下的聚集方式。",
        pulse_text="参道两旁的杉风轻轻晃动，赛钱箱前落着几片干叶，远处隐约能望见雾之湖上空浮动的微光。",
        pulse_mood_hint="清静悠远",
        rumor_text="听说昨晚有人看见黑白身影提着灯笼从魔法之森抄近路往红魔馆方向飞去。",
        org_key=None,
        org_name="博丽神社",
        org_summary="参道口新挂出一块手写木牌：近期雾色古怪，天黑后莫往湖边乱跑，顺路参拜请把香火钱投进箱里。",
    ),
    _PlaceMacroSeed(
        place_key="human-village",
        prosperity=68,
        order=70,
        tension=26,
        cultural_shift=20,
        clock_title="人里坊间安宁与人妖默契",
        clock_category="order_and_security",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="坊间对雾气与外来传闻的应对方式，将决定夜间市集是否继续开放及人妖往来松紧。",
        pulse_text="人里早市刚过午时，茶屋飘出焙茶与团子的香气，寺子屋放学的孩童顺着石板巷追逐打闹。",
        pulse_mood_hint="人间烟火",
        rumor_text="茶屋老板娘嘀咕说，最近从雾之湖方向吹来的风带着股说不清的甜腥气，连挑夫都绕着北路走。",
        org_key=None,
        org_name="人里寺子屋与街坊互助",
        org_summary="慧音提醒街坊入夜后早些闩门，若在村口见到不寻常雾色或陌生的妖物踪迹，先记下时辰再报与神社。",
    ),
    _PlaceMacroSeed(
        place_key="forest",
        prosperity=45,
        order=42,
        tension=34,
        cultural_shift=22,
        clock_title="魔法之森魔力潮汐与古书流转",
        clock_category="ecology_and_anomaly",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="林间魔力与古书器物的流动会改变林径的通行安全，也可能引来更多寻找稀奇物什的访客。",
        pulse_text="林间孢子在斜照的日光里缓缓漂浮，湿润的苔藓气味混着淡淡的药草与火药余烟。",
        pulse_mood_hint="神秘静谧",
        rumor_text="据说森林深处的木屋前堆了一批刚淘来的外界旧零件，引得几只好奇的小妖精在窗外探头。",
        org_key=None,
        org_name="魔法之森邻里默契",
        org_summary="林中几位住户口头约好，试爆新术式前先摇铃示警，免得把晾晒的药草和人偶丝线熏坏。",
    ),
    _PlaceMacroSeed(
        place_key="mansion",
        prosperity=76,
        order=74,
        tension=32,
        cultural_shift=18,
        clock_title="红魔馆夜宴与湖畔异象",
        clock_category="faction_power",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="红魔馆对待访客与湖畔雾气的态度，将左右雾之湖周边的通行规矩与夜间聚会风尚。",
        pulse_text="红砖高墙后的玫瑰园笼在薄雾里，钟楼整点敲响时，湖面惊起几只水鸟。",
        pulse_mood_hint="华丽幽深",
        rumor_text="听说大图书馆最近丢了一本夹着红丝带的残页抄本，馆里的女仆长正不动声色地清点来客。",
        org_key="scarlet-household",
        org_name="红魔馆女仆队",
        org_summary="正门岗哨已收到交代：近期未经邀请的访客一律先在门外登记来意，不可放任闲人靠近图书馆。",
    ),
    _PlaceMacroSeed(
        place_key="youkai-mountain",
        prosperity=62,
        order=60,
        tension=30,
        cultural_shift=25,
        clock_title="妖怪之山新闻风潮与山麓协约",
        clock_category="economy",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="天狗、河童与守矢神社之间的配合节奏，将影响山路贸易、新奇器物流通和舆论热点。",
        pulse_text="山涧水车吱呀作响，穿林而过的阵风里偶有天狗巡哨掠过树梢的呼啸声。",
        pulse_mood_hint="爽利高远",
        rumor_text="河童工坊新做了一批防潮望远镜，天狗报社正盘算着拿它们去拍雾之湖的头版画面。",
        org_key="mountain-tengu",
        org_name="妖怪之山天狗巡哨与报社",
        org_summary="山麓关卡重申进山访客须走明路，同时报社公开向山下来客征集近期雾气的可靠目击线索。",
    ),
)

_GENSOKYO_CONSTRAINTS: tuple[WorldConstraint, ...] = (
    WorldConstraint(
        constraint_id=_id("v4:constraint:spell-card-nonlethal"),
        text="幻想乡遵循符卡规则：一档核心人物在日常弹幕胜负与异变冲突中只会力竭退让或认输，不会轻易殒命。",
        scope="tier",
        target_tier="core",
        hard_guards=("no_death",),
    ),
    WorldConstraint(
        constraint_id=_id("v4:constraint:hakurei-tone"),
        text="保持东方幻想乡的东方奇幻与市井烟火基调：妖怪、神明、魔法与人间之里共存于博丽大结界内，避免生硬的现代互联网或智能手机桥段。",
        scope="global",
    ),
    WorldConstraint(
        constraint_id=_id("v4:constraint:character-autonomy"),
        text="每位角色都有独立的脾气、忙碌时段与立场边界，不必刻意迎合或讨好外来者；可以拒绝、敷衍、吐槽或各自忙碌。",
        scope="global",
    ),
)


def attach_gensokyo_living_v4(
    state: WorldState,
    *,
    core_limit: int = 8,
    supporting_limit: int = 10,
) -> WorldState:
    """Upgrade a Gensokyo opening state into the flagship Living World V4 experience."""
    entities = dict(state.entities)
    scheduled = list(state.scheduled_events)
    existing_schedule_ids = {row.id for row in scheduled}
    day_seconds = state.calendar.day_seconds
    now = state.current_tick

    metadata = dict(state.metadata)
    metadata["pack_id"] = LIVING_V4_PACK_ID
    metadata["pack_version"] = LIVING_V4_PACK_VERSION
    metadata["public_title"] = LIVING_V4_PACK_TITLE
    metadata["living_world_profile"] = GENSOKYO_LIVING_WORLD_PROFILE.model_dump(mode="json")
    metadata[LIVING_WORLD_TIER_PROMOTION_METADATA_KEY] = LIVING_WORLD_TIER_PROMOTION_POLICY
    metadata[WORLD_CONSTRAINTS_METADATA_KEY] = [
        constraint.model_dump(mode="json") for constraint in _GENSOKYO_CONSTRAINTS
    ]

    def _resolve_home(key: str, soul: _CastSoul, entity: WorldEntity) -> UUID | None:
        place_key = soul.home_place or (HABITATS[key][0] if key in HABITATS else None)
        if place_key is not None:
            candidate = _id(f"place:{place_key}")
            if candidate in entities and entities[candidate].status == "active":
                return candidate
        return entity.location_id

    # 1. Configure Tier-1 core cast & Tier-2 supporting cast with bespoke souls, anchors, and beats.
    core_scheduled = 0
    for key, soul in _CORE_CAST_SOULS.items():
        if core_scheduled >= core_limit:
            break
        aid = actor_id(key)
        npc = entities.get(aid)
        if npc is None or npc.status != "active" or aid == state.player_id:
            continue
        home_id = _resolve_home(key, soul, npc)
        pending_echoes: list[PendingEchoRecord] = []
        if key == "marisa":
            pending_echoes.append(
                PendingEchoRecord(
                    echo_id=_id("v4:echo:marisa-alice-grimoire"),
                    initiator_id=aid,
                    target_id=aid,
                    trigger_after_tick=now + 4 * day_seconds,
                    expires_tick=now + 24 * day_seconds,
                    seed_note="前几天答应爱丽丝把借走的旧人偶图谱还回去，顺便看看她新做好的自律人偶。",
                )
            )
        elif key == "reimu":
            pending_echoes.append(
                PendingEchoRecord(
                    echo_id=_id("v4:echo:reimu-village-tea"),
                    initiator_id=aid,
                    target_id=aid,
                    trigger_after_tick=now + 5 * day_seconds,
                    expires_tick=now + 25 * day_seconds,
                    seed_note="人间之里的茶屋掌柜托人带话，说这几天想请博丽巫女下山喝杯新茶，顺便问问湖边怪雾的事。",
                )
            )
        components = dict(npc.components)
        components["inner_state"] = NpcInnerStateComponent(
            mood=soul.mood,
            active_whim=soul.whim,
            life_pursuit=soul.pursuit,
            recent_action_tags=[],
            pending_echoes=pending_echoes,
            simulation_tier="core",
            home_location_id=home_id,
            revision=1,
        ).model_dump(mode="json")
        entities[aid] = npc.model_copy(update={"components": components})
        beat = build_living_npc_beat_schedule(
            state,
            aid,
            first_tick=now + day_seconds + (core_scheduled * 3600),
            check_every_days=TIER_BEAT_INTERVAL_DAYS["core"],
            allow_group_scene=True,
        )
        if beat.id not in existing_schedule_ids:
            scheduled.append(beat)
            existing_schedule_ids.add(beat.id)
        core_scheduled += 1

    supporting_scheduled = 0
    for key, soul in _SUPPORTING_CAST_SOULS.items():
        if supporting_scheduled >= supporting_limit:
            break
        aid = actor_id(key)
        npc = entities.get(aid)
        if npc is None or npc.status != "active" or aid == state.player_id:
            continue
        home_id = _resolve_home(key, soul, npc)
        components = dict(npc.components)
        components["inner_state"] = NpcInnerStateComponent(
            mood=soul.mood,
            active_whim=soul.whim,
            life_pursuit=soul.pursuit,
            recent_action_tags=[],
            simulation_tier="supporting",
            home_location_id=home_id,
            revision=1,
        ).model_dump(mode="json")
        entities[aid] = npc.model_copy(update={"components": components})
        beat = build_living_npc_beat_schedule(
            state,
            aid,
            first_tick=now + 3 * day_seconds + (supporting_scheduled * 3600),
            check_every_days=TIER_BEAT_INTERVAL_DAYS["supporting"],
            allow_group_scene=True,
        )
        if beat.id not in existing_schedule_ids:
            scheduled.append(beat)
            existing_schedule_ids.add(beat.id)
        supporting_scheduled += 1

    # 2. Seed rich regional atmospheres (pulses, rumors, clocks, org stances) & staggered monthly beats.
    macro_idx = 0
    for seed in _PLACE_MACRO_SEEDS:
        place_id = _id(f"place:{seed.place_key}")
        place = entities.get(place_id)
        if place is None or place.status != "active" or place.kind not in {"place", "location"}:
            continue
        clock_id = uuid5(place_id, f"v4:clock:{seed.clock_title}")
        pulse_id = uuid5(place_id, f"v4:pulse:{seed.place_key}")
        rumor_id = uuid5(place_id, f"v4:rumor:{seed.place_key}")
        stance_id = uuid5(place_id, f"v4:stance:{seed.place_key}")
        org_id = _id(f"organization:{seed.org_key}") if seed.org_key else None
        if org_id is not None and org_id not in entities:
            org_id = None
        clock = MacroProgressClock(
            clock_id=clock_id,
            title=seed.clock_title,
            category=seed.clock_category,
            progress=seed.clock_progress,
            segments=seed.clock_segments,
            consequence_summary=seed.clock_consequence,
        )
        pulse = WorldPulseNote(
            pulse_id=pulse_id,
            text=seed.pulse_text,
            mood_hint=seed.pulse_mood_hint,
            expires_tick=now + 21 * day_seconds,
        )
        rumor = RumorNote(
            rumor_id=rumor_id,
            text=seed.rumor_text,
            updated_tick=now,
        )
        stance = OrgStanceNote(
            stance_id=stance_id,
            organization_id=org_id,
            org_name=seed.org_name,
            summary=seed.org_summary,
            related_clock_id=clock_id,
            updated_tick=now,
        )
        place_components = dict(place.components)
        place_components["macro_state"] = MacroStateComponent(
            prosperity=seed.prosperity,
            order=seed.order,
            tension=seed.tension,
            cultural_shift=seed.cultural_shift,
            clocks=(clock,),
            active_pulses=(pulse,),
            local_rumors=(rumor,),
            org_stances=(stance,),
            public_indicators=MACRO_INDICATORS,
            public_clock_ids=(clock_id,),
            public_pulse_ids=(pulse_id,),
            public_rumor_ids=(rumor_id,),
            public_org_stance_ids=(stance_id,),
            revision=1,
        ).model_dump(mode="json")
        entities[place_id] = place.model_copy(update={"components": place_components})
        macro_beat = build_macro_evolution_schedule(
            state,
            place_id,
            first_tick=now + (18 + macro_idx * 4) * day_seconds,
            check_every_days=30,
        )
        if macro_beat.id not in existing_schedule_ids:
            scheduled.append(macro_beat)
            existing_schedule_ids.add(macro_beat.id)
        macro_idx += 1

    # 3. Seed 3 unique tracked physical narrative artifacts (`held_item_location.v1`).
    player = entities.get(state.player_id)
    if player is not None and player.location_id is not None:
        map_id = _id("v4:artifact:village-lakeshore-sketch")
        entities[map_id] = WorldEntity(
            id=map_id,
            kind="item",
            name="手绘人里—雾之湖近道草图",
            location_id=player.location_id,
            components={
                "public_description": "一张折成四叠的麻纸草图，用淡墨标出了从人间之里通往博丽神社与雾之湖的几处避雾小径与旧石碑。",
                "narrative_artifact": {
                    "holder_id": str(player.id),
                    "tracking_version": ARTIFACT_TRACKING_VERSION,
                    "created_tick": now,
                },
            },
        )

    forest_id = _id("place:forest")
    marisa_id = actor_id("marisa")
    if forest_id in entities and entities[forest_id].status == "active":
        holder = marisa_id if marisa_id in entities and entities[marisa_id].status == "active" else forest_id
        grimoire_loc = entities[holder].location_id if holder == marisa_id else forest_id
        if grimoire_loc is not None:
            grimoire_id = _id("v4:artifact:scarlet-ribbon-grimoire")
            entities[grimoire_id] = WorldEntity(
                id=grimoire_id,
                kind="item",
                name="夹着红丝带的残页魔导抄本",
                location_id=grimoire_loc,
                components={
                    "public_description": "边角带着轻微焦痕的薄册魔导抄本，书页间夹着一条暗红丝带，扉页隐约能辨出大图书馆的旧藏书印。",
                    "narrative_artifact": {
                        "holder_id": str(holder),
                        "tracking_version": ARTIFACT_TRACKING_VERSION,
                        "created_tick": now,
                    },
                },
            )

    shrine_id = _id("place:shrine")
    aya_id = actor_id("aya")
    reimu_id = actor_id("reimu")
    notes_holder = (
        aya_id if aya_id in entities and entities[aya_id].status == "active"
        else reimu_id if reimu_id in entities and entities[reimu_id].status == "active"
        else shrine_id if shrine_id in entities and entities[shrine_id].status == "active"
        else None
    )
    if notes_holder is not None:
        notes_loc = entities[notes_holder].location_id if notes_holder in {aya_id, reimu_id} else shrine_id
        if notes_loc is not None:
            notes_id = _id("v4:artifact:bunbunmaru-field-notes")
            entities[notes_id] = WorldEntity(
                id=notes_id,
                kind="item",
                name="墨迹未干的号外采访笔记",
                location_id=notes_loc,
                components={
                    "public_description": "一册折角翻毛的采访小本，记着两段关于雾之湖异常微光与夜间人影的目击口供，末尾留着待核实的问号。",
                    "narrative_artifact": {
                        "holder_id": str(notes_holder),
                        "tracking_version": ARTIFACT_TRACKING_VERSION,
                        "created_tick": now,
                    },
                },
            )

    return state.model_copy(
        update={"entities": entities, "scheduled_events": scheduled, "metadata": metadata},
    )


def build_living_v4_opening(chapter: Chapter) -> dict[str, Any]:
    """Build one Gensokyo story opening enriched with the full Living World V4 layer."""
    opening = build_base_opening(chapter, causal_world=True)
    base_state = WorldState.model_validate(opening["scenario"])
    upgraded = attach_gensokyo_living_v4(base_state)
    return {
        **opening,
        "scenario": upgraded.model_dump(mode="json"),
    }


def build_living_v4_archive() -> bytes:
    """Build a portable World Pack ZIP containing all Gensokyo chapters in Living World V4."""
    return write_world_pack(
        manifest=WorldPackManifest(
            pack_id=LIVING_V4_PACK_ID,
            version=LIVING_V4_PACK_VERSION,
            title=LIVING_V4_PACK_TITLE,
        ),
        template={
            "living_world_profile": GENSOKYO_LIVING_WORLD_PROFILE.model_dump(mode="json"),
            "story_openings": [build_living_v4_opening(chapter) for chapter in CHAPTERS],
        },
    )
