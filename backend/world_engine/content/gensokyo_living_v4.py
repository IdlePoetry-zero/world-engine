"""Flagship Living World V4 pack for Touhou Gensokyo (东方幻想乡·活世界典藏版).

Builds on the canonical lore, map, cast, economy, and chapter chronology of
`gensokyo_world.py` without altering any legacy pack version or archive hash,
and layers the complete V3/V4 living-world experience on top:
- ALL active named canon Touhou characters are Tier-1 (`core`) with rich
  appearance, usual haunts, personality traits/values, life pursuits, moods,
  life anchors (`home_location_id`), and staggered `world.living_npc_beat` schedules
- Spell-card & Hakurei Barrier world constraints; only formal consensual contests are nonlethal
- 12 iconic regional macro ecosystems: `WorldPulseNote`, `RumorNote`, `MacroProgressClock`,
  and meso-level `OrgStanceNote` with staggered monthly `world.macro_evolution_beat` schedules
- Up to 8 tracked unique physical narrative artifacts (`held_item_location.v1`)
- 6 interwoven opening delayed echoes (`PendingEchoRecord`) + a private, replyable opening letter
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid5

from world_engine.application.world_packs import WorldPackManifest, write_world_pack
from world_engine.domain.async_letters import AsyncLetterRecord, metadata_with_async_letters
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION
from world_engine.domain.components import (
    NpcInnerStateComponent,
    PendingEchoRecord,
    PersonalityComponent,
)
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
    WORLD_CONSTRAINTS_METADATA_KEY,
    WorldConstraint,
)

from .gensokyo_cast_habitats import HABITATS
from .gensokyo_chronology import CHAPTERS, Chapter
from .gensokyo_living_v4_cast import CANON_BEAT_INTERVAL_DAYS, CANON_CAST_PROFILES
from .gensokyo_reference import _id
from .gensokyo_world import actor_id, build_opening as build_base_opening
from .living_world_profiles import GENSOKYO_LIVING_WORLD_PROFILE

LIVING_V4_PACK_ID = "author.gensokyo-living-v4"
LIVING_V4_PACK_VERSION = "2.2.1"
LIVING_V4_PACK_TITLE = "东方幻想乡·活世界典藏版"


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
        clock_title="博丽神社参拜与境内日常",
        clock_category="culture_and_ideology",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="参拜往来与神社日常事务的变化，会影响巫女巡查、访客接待以及来客之间的交往。",
        pulse_text="参道两旁的杉树随风轻晃，赛钱箱边落着几片干叶，廊下留着打扫过的扫帚痕。",
        pulse_mood_hint="清静悠远",
        rumor_text="常来参拜的人提起，最近巫女下山的次数多了些，茶屋和商贩都盼她路过歇脚。",
        org_key=None,
        org_name="博丽神社",
        org_summary="参道口的木牌写着：来客请留意台阶，若想找巫女商量事情，可把来意留在廊下。",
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
        clock_consequence="街坊互助与日常买卖的变化，会影响居民往来、夜间市集安排及人妖之间的相处方式。",
        pulse_text="石板巷从早市摊位延伸到茶屋和寺子屋；茶屋常飘着焙茶香，街面随时辰换着不同的忙闲。",
        pulse_mood_hint="人间烟火",
        rumor_text="茶屋里有客人聊起，西巷的石板近来松动，挑夫把货担改走南边那条熟路。",
        org_key=None,
        org_name="人间之里街坊告示",
        org_summary="巷口木牌写着：夜间行路请照看同行者；遇到急事，可先到茶屋或街坊熟识的店家报信。",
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
        place_key="kourindou",
        prosperity=56,
        order=62,
        tension=18,
        cultural_shift=28,
        clock_title="香霖堂外界器物流通与旧货行情",
        clock_category="economy",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="外界流落器物的鉴定与交换热度，将影响魔法师、河童与人里商贩对新奇道具的争夺。",
        pulse_text="店门风铃轻响，木架上摆满叫不出名字的外界旧表、玻璃瓶与铜齿轮，阳光把灰尘照得细碎。",
        pulse_mood_hint="怀旧静雅",
        rumor_text="听说香霖堂新收进一只刻着外文刻度的旧罗盘，连魔法之森与妖怪之山的熟客都在打听。",
        org_key=None,
        org_name="香霖堂古道具店",
        org_summary="店主在柜台边立了小牌：外界器物只换有来历的旧物或实价铜钱，概不赊账，也不包教用法。",
    ),
    _PlaceMacroSeed(
        place_key="mansion-lakeshore",
        prosperity=52,
        order=58,
        tension=36,
        cultural_shift=14,
        clock_title="雾之湖畔巡哨与妖精往来",
        clock_category="order_and_security",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="湖畔巡查和红魔馆门禁的变化，会影响行人借道、妖精嬉闹以及馆内外的日常往来。",
        pulse_text="湖岸苇草随风沙沙作响，水面映着云影；偶尔传来冰晶碎裂声和门卫练拳的喝声。",
        pulse_mood_hint="微凉清冽",
        rumor_text="路过湖岸的采药人说，冰妖精前天把半片浅滩冻成了溜冰场，差点把送茶车滑进湖里。",
        org_key="scarlet-household",
        org_name="红魔馆正门岗哨",
        org_summary="红美铃提醒来往湖畔的访客：绕行湖岸无妨，若要叩门拜访红魔馆请先在门外通报姓名与来意。",
    ),
    _PlaceMacroSeed(
        place_key="mansion",
        prosperity=76,
        order=74,
        tension=32,
        cultural_shift=18,
        clock_title="红魔馆待客规矩与夜间聚会",
        clock_category="faction_power",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="红魔馆对待访客的方式和夜间聚会安排，会影响湖岸通行规矩及邻里往来。",
        pulse_text="红砖高墙后的玫瑰园静静攀着藤蔓，钟楼报时后，湖边几只水鸟掠过树梢。",
        pulse_mood_hint="华丽幽深",
        rumor_text="听说大图书馆最近丢了一本夹着红丝带的残页抄本，馆里的女仆长正不动声色地清点来客。",
        org_key="scarlet-household",
        org_name="红魔馆女仆队",
        org_summary="正门岗哨已收到交代：近期未经邀请的访客一律先在门外登记来意，不可放任闲人靠近图书馆。",
    ),
    _PlaceMacroSeed(
        place_key="mansion-library",
        prosperity=72,
        order=78,
        tension=24,
        cultural_shift=30,
        clock_title="大图书馆失书清查与术式编目",
        clock_category="culture_and_ideology",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="失窃魔导书的追回与借阅规矩的收紧，将直接影响外来魔法师能否获准翻阅孤本。",
        pulse_text="高耸至穹顶的木书架间静得能听见翻页声，空气里飘着羊皮纸、干薰衣草与淡淡魔力臭氧味。",
        pulse_mood_hint="静谧深邃",
        rumor_text="馆内小恶魔私下嘀咕，帕秋莉大人正在比对书架空位，怀疑少掉的那册抄本已经流到了森林里。",
        org_key="scarlet-household",
        org_name="红魔馆大图书馆",
        org_summary="书库门口贴出新笺：无帕秋莉或女仆长手谕者不得携书离馆，已借未还者请尽快归还登记。",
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
        rumor_text="河童工坊试做了一批轻便望远镜，天狗报社正打听哪家店愿意先借去试用。",
        org_key="mountain-tengu",
        org_name="妖怪之山天狗巡哨与报社",
        org_summary="山麓关卡提醒访客沿明路通行；报社公开征集山路、集市与各地往来的见闻。",
    ),
    _PlaceMacroSeed(
        place_key="moriya-shrine",
        prosperity=66,
        order=72,
        tension=22,
        cultural_shift=32,
        clock_title="守矢神社信仰拓展与山顶祭典",
        clock_category="culture_and_ideology",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="守矢神社在人里与山中积累的信仰与合作口碑，将改变幻想乡两座神社的参拜格局。",
        pulse_text="山顶风湖波光粼粼，注连绳在清风里微微摆动，廊下传来整齐的清扫声与铜铃余韵。",
        pulse_mood_hint="清朗昂扬",
        rumor_text="山脚商贩议论着守矢神社正在筹备一场小型祈愿会，听说河童也可能来搭台助兴。",
        org_key="moriya-faith",
        org_name="守矢神社",
        org_summary="早苗在山道公告栏贴出告示：欢迎人里与山中来客上山参拜，若对新祈愿仪式有疑问可当面询问。",
    ),
    _PlaceMacroSeed(
        place_key="bamboo",
        prosperity=38,
        order=48,
        tension=34,
        cultural_shift=16,
        clock_title="迷途竹林暗径变动与采药路线",
        clock_category="ecology_and_anomaly",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="竹林路标和季节环境的变化，会影响旅人往返永远亭与人间之里的安全和所需时间。",
        pulse_text="密密匝匝的青竹在风里互相轻敲，林间光线忽明忽暗，偶尔有白兔从竹影后一闪而过。",
        pulse_mood_hint="幽深迷离",
        rumor_text="人里采药人提醒，竹林岔路多，第一次进林最好沿熟悉的石灯笼和炭痕走。",
        org_key=None,
        org_name="竹林引路人与永远亭药兔",
        org_summary="妹红与药兔分别在竹林外缘留了新炭记：迷路者请原地生火或循炭痕退回人里方向。",
    ),
    _PlaceMacroSeed(
        place_key="eientei",
        prosperity=64,
        order=76,
        tension=20,
        cultural_shift=24,
        clock_title="永远亭新药方试行与人里问诊",
        clock_category="infrastructure",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="永远亭温和新药在人里的口碑，将决定更多村民是否愿意信任竹林深处的医馆。",
        pulse_text="庭院里晾晒着成排草药，木廊下飘着清苦药香与煎茶气味，几只玉兔正抱着捣药杵忙碌。",
        pulse_mood_hint="清苦安宁",
        rumor_text="听说永远亭试制了一款便于旅人收纳的安神香囊，铃仙打算先询问常走竹林的采药人意见。",
        org_key=None,
        org_name="永远亭医馆",
        org_summary="永琳在门廊挂牌：寻医问药者须经竹林引路入内，急症可优先诊治，切勿擅动后院药圃。",
    ),
    _PlaceMacroSeed(
        place_key="saigyouji-residence",
        prosperity=60,
        order=74,
        tension=14,
        cultural_shift=22,
        clock_title="白玉楼庭院照料与访客往来",
        clock_category="culture_and_ideology",
        clock_progress=2,
        clock_segments=6,
        clock_consequence="白玉楼庭院的维护和来访安排，会影响现世宾客获邀拜访冥界的方式。",
        pulse_text="石阶尽头樱瓣缓缓飘落，幽雅庭院静谧无尘，远处偶有木剑破风声与茶水沸腾的轻响。",
        pulse_mood_hint="空灵雅致",
        rumor_text="听说幽幽子大人又在讨论茶会点心，妖梦正核对庭院来客名单和茶具。",
        org_key=None,
        org_name="白玉楼庭院",
        org_summary="妖梦在庭门前留了便笺：来访贵客请沿青石主阶行进，若见幽幽子大人在廊下品茶可直接通报。",
    ),
)

_GENSOKYO_CONSTRAINTS: tuple[WorldConstraint, ...] = (
    WorldConstraint(
        constraint_id=_id("v4:constraint:spell-card-nonlethal"),
        text="只有通过已登记、双方同意的符卡切磋，才按约定招式进行三轮比试；该正式对局只结算技艺胜负，不造成伤害。普通战斗、事故、寿限和其他生存后果按各自规则处理；人物的一档身份不等于免死。",
        scope="global",
    ),
    WorldConstraint(
        constraint_id=_id("v4:constraint:hakurei-tone"),
        text="保持东方幻想乡的东方奇幻与市井烟火基调：妖怪、神明、魔法与人间之里共存于博丽大结界内，避免生硬的现代互联网或智能手机桥段。",
        scope="global",
    ),
    WorldConstraint(
        constraint_id=_id("v4:constraint:character-autonomy"),
        text="每位原作具名角色都有鲜明的外貌辨识度、常见活动地、独立脾气与立场边界，不必刻意迎合或讨好外来者；可以拒绝、敷衍、吐槽或各自忙碌。",
        scope="global",
    ),
)

_OPENING_ECHO_SEEDS: tuple[tuple[str, str, int, int, str], ...] = (
    (
        "marisa",
        "v4:echo:marisa-alice-grimoire",
        4,
        24,
        "前几天答应爱丽丝把借走的旧人偶图谱还回去，顺便看看她新做好的自律人偶。",
    ),
    (
        "reimu",
        "v4:echo:reimu-village-tea",
        5,
        25,
        "人间之里的茶屋掌柜托人问候，盼博丽巫女下山喝杯新茶，再聊聊街坊近况。",
    ),
    (
        "sakuya",
        "v4:echo:sakuya-library-ledger",
        6,
        26,
        "帕秋莉提过大图书馆少了一册夹红丝带的旧抄本，得找空档顺着访客名录和森林方向查一查。",
    ),
    (
        "keine",
        "v4:echo:keine-village-chronicle",
        7,
        28,
        "准备把街坊口述的日常见闻与寺子屋旧志比对，挑出值得记入乡土历史的部分。",
    ),
    (
        "aya",
        "v4:echo:aya-bunbunmaru-deadline",
        5,
        25,
        "下一期《文文。新闻》截稿在即，得向两位独立目击者核实一条山路或市集消息再落笔。",
    ),
    (
        "sanae",
        "v4:echo:sanae-moriya-outreach",
        8,
        30,
        "盘算着挑个晴天去人里和博丽神社串门，听听街坊对守矢神社近期活动的看法。",
    ),
)


def attach_gensokyo_living_v4(
    state: WorldState,
    chapter: Chapter,
) -> WorldState:
    """Upgrade a Gensokyo opening state into the grand Living World V4 flagship pack.

    Every active canon named character in `HABITATS` / `CANON_CAST_PROFILES` remains Tier-1 (`core`)
    with authored persona and a life anchor. Their routine spotlight intervals follow authored
    activity cadence and are staggered; direct interaction and separately registered events remain open.
    """
    entities = dict(state.entities)
    scheduled = list(state.scheduled_events)
    existing_schedule_ids = {row.id for row in scheduled}
    day_seconds = state.calendar.day_seconds
    now = state.current_tick

    metadata = dict(state.metadata)
    metadata["resident_opportunity_days"] = 12
    metadata["ambient_opportunity_v1"] = True
    metadata["ambient_followup_v1"] = True
    metadata["ambient_mission_context_v1"] = True
    metadata["pack_id"] = LIVING_V4_PACK_ID
    metadata["pack_version"] = LIVING_V4_PACK_VERSION
    metadata["public_title"] = LIVING_V4_PACK_TITLE
    metadata["living_world_profile"] = GENSOKYO_LIVING_WORLD_PROFILE.model_dump(mode="json")
    metadata[LIVING_WORLD_TIER_PROMOTION_METADATA_KEY] = LIVING_WORLD_TIER_PROMOTION_POLICY
    metadata[WORLD_CONSTRAINTS_METADATA_KEY] = [
        constraint.model_dump(mode="json") for constraint in _GENSOKYO_CONSTRAINTS
    ]
    chapter_source = "steam.th20" if chapter.work == 20 else f"official.th{chapter.work:02d}"
    metadata["gensokyo_content_provenance"] = {
        "schema_version": "gensokyo.content-provenance.v1",
        "opening_id": chapter.key,
        "canon_event_source_id": chapter_source,
        "in_world_date": "unspecified_by_source",
        "clock_basis": "relative_to_selected_intervention",
        "authored_layers": [
            "player_entry_and_welcome_letter",
            "regional_pulses_rumors_and_progress_clocks",
            "delayed_personal_echoes",
            "tracked_narrative_artifacts",
            "npc_persona_interpretations_and_routine_cadence",
            "registered_contest_terms_and_opening_opportunities",
        ],
        "canon_facts": "Cited world-book entries keep their own source, locator, and viewpoint provenance.",
    }

    # A generic, package-authored shopkeeper gives the opening village a real character to meet.
    # She is not a canon character and does not stand in for Keine or another named resident.
    village_id = _id("place:human-village")
    shopkeeper_id = _id("v4:resident:human-village:teahouse")
    village = entities.get(village_id)
    if village is not None and village.status == "active" and shopkeeper_id not in entities:
        entities[shopkeeper_id] = WorldEntity(
            id=shopkeeper_id,
            kind="character",
            name="茶屋老板娘",
            location_id=village_id,
            components={
                "public_description": "人间之里茶屋的经营者。她做事利落、待客周到，不爱把未核实的传闻说成事实。",
                "personality": PersonalityComponent(
                    traits=["干练谨慎", "待客周到", "不爱夸大传闻"],
                    values=["茶屋生意安稳", "街坊平安", "说话有凭据"],
                ).model_dump(mode="json"),
                "inner_state": NpcInnerStateComponent(
                    mood="忙碌而留心",
                    life_pursuit="照料茶屋生意，让熟客和过路人都有处歇脚",
                    simulation_tier="background",
                    home_location_id=village_id,
                ).model_dump(mode="json"),
            },
        )

    def _place_name(place_key: str | None) -> str:
        if place_key is None:
            return ""
        ent = entities.get(_id(f"place:{place_key}"))
        return (ent.name or place_key) if ent is not None else place_key

    def _fallback_mood(key: str, pursuit: str, traits: tuple[str, ...]) -> str:
        cues = " ".join((key, pursuit, *traits))
        if any(word in cues for word in ("调查", "核对", "查访", "寻找", "打听", "校对")):
            return "留心查访线索"
        if any(word in cues for word in ("守护", "保护", "照看", "巡视", "负责")):
            return "挂心职责与身边人"
        if any(word in cues for word in ("修炼", "练习", "比试", "锤炼", "精进")):
            return "惦记着修习和较量"
        if any(word in cues for word in ("经营", "交易", "生意", "商贩", "买卖")):
            return "盘算手头营生"
        if any(word in cues for word in ("交往", "朋友", "结识", "帮助", "会面")):
            return "想着近来的人情往来"
        focus = pursuit[:18].rstrip("，。；")
        return f"心思落在{focus}上" if focus else f"{key}正想着自己的安排"

    def _resolve_home(key: str, home_key: str | None, entity: WorldEntity) -> UUID | None:
        place_key = home_key or (HABITATS[key][0] if key in HABITATS else None)
        if place_key is not None:
            candidate = _id(f"place:{place_key}")
            if candidate in entities and entities[candidate].status == "active":
                return candidate
        return entity.location_id

    echo_map: dict[str, list[PendingEchoRecord]] = {}
    for key, echo_key, delay_days, window_days, note in _OPENING_ECHO_SEEDS:
        aid = actor_id(key)
        if aid in entities and entities[aid].status == "active":
            echo_map.setdefault(key, []).append(
                PendingEchoRecord(
                    echo_id=_id(echo_key),
                    initiator_id=aid,
                    target_id=aid,
                    trigger_after_tick=now + delay_days * day_seconds,
                    expires_tick=now + (delay_days + window_days) * day_seconds,
                    seed_note=note,
                )
            )

    # 1. Promote ALL active canon named characters to Tier-1 (`core`) with full persona & haunts.
    canon_keys = list(dict.fromkeys([*CANON_CAST_PROFILES.keys(), *HABITATS.keys()]))
    core_scheduled = 0
    staged_by_id = {arrival.actor.id: arrival for arrival in state.story_arrivals}
    for key in canon_keys:
        aid = actor_id(key)
        pending = staged_by_id.get(aid)
        npc = entities.get(aid) or (pending.actor if pending is not None else None)
        if npc is None or npc.status != "active" or aid == state.player_id:
            continue

        profile = CANON_CAST_PROFILES.get(key)
        habitat = HABITATS.get(key)
        components = dict(npc.components)
        raw_personality = components.get("personality")
        try:
            existing_p = PersonalityComponent.model_validate(raw_personality) if raw_personality is not None else PersonalityComponent()
        except Exception:
            existing_p = PersonalityComponent()

        if profile is not None:
            home_id = _resolve_home(key, profile.home_place, npc)
            description = f"{profile.appearance} 常活动于：{profile.usual_haunts}"
            pursuit = profile.pursuit
            mood = profile.mood
            whim = profile.whim
            extra_traits = list(profile.traits)
            extra_values = list(profile.values)
        else:
            home_key = habitat[0] if habitat else None
            alt_key = habitat[1] if habitat else None
            home_id = _resolve_home(key, home_key, npc)
            haunts = _place_name(home_key) + (f"与{_place_name(alt_key)}" if alt_key else "")
            existing_desc = str(components.get("public_description") or "").strip()
            description = (
                f"{existing_desc} 常活动于：{haunts}。" if existing_desc and haunts
                else existing_desc or (f"幻想乡具名住民，常活动于{haunts}。" if haunts else "幻想乡具名住民。")
            )
            pursuit = habitat[2] if habitat else "按自己的节奏在幻想乡生活、精进能力并与熟人保持往来"
            mood = _fallback_mood(key, pursuit, existing_p.traits)
            whim = ""
            extra_traits = []
            # Keep only source-backed existing values; the character's own habitat pursuit
            # already distinguishes their goals, so do not inject one shared invented value.
            extra_values = []

        components["public_description"] = description

        merged_traits = list(dict.fromkeys([*existing_p.traits, *extra_traits]))[:12]
        merged_values = list(dict.fromkeys([*existing_p.values, *extra_values]))[:8]
        components["personality"] = existing_p.model_copy(
            update={"traits": merged_traits, "values": merged_values},
        ).model_dump(mode="json")

        components["inner_state"] = NpcInnerStateComponent(
            mood=mood,
            active_whim=whim,
            life_pursuit=pursuit,
            recent_action_tags=[],
            pending_echoes=echo_map.get(key, []),
            simulation_tier="core",
            home_location_id=home_id,
            revision=1,
        ).model_dump(mode="json")
        enriched = npc.model_copy(update={"components": components})
        if pending is not None and aid not in entities:
            # Only the author's dormant profile is enriched. Do not register
            # the actor, leak future knowledge or start a clock before entry.
            staged_by_id[aid] = pending.model_copy(update={
                "actor": enriched, "living_interval_days": CANON_BEAT_INTERVAL_DAYS.get(key, 18),
            })
            continue
        entities[aid] = enriched

        # Current echoes get the shorter cadence; otherwise each persona uses its authored
        # activity rhythm. Special story, meeting, arrival, and letter events remain independent.
        cadence_days = 7 if echo_map.get(key) else CANON_BEAT_INTERVAL_DAYS.get(key, 18)
        stagger_day = 1 + (core_scheduled % cadence_days)
        stagger_hour = (core_scheduled // cadence_days) % 12
        beat = build_living_npc_beat_schedule(
            state,
            aid,
            first_tick=now + stagger_day * day_seconds + stagger_hour * 1800,
            check_every_days=cadence_days,
            allow_group_scene=True,
        )
        if beat.id not in existing_schedule_ids:
            scheduled.append(beat)
            existing_schedule_ids.add(beat.id)
        core_scheduled += 1

    # 2. Seed rich regional atmospheres across all active major Gensokyo hubs (up to 12 regions).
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
            first_tick=now + (14 + macro_idx * 2) * day_seconds + (macro_idx * 1800),
            check_every_days=30,
        )
        if macro_beat.id not in existing_schedule_ids:
            scheduled.append(macro_beat)
            existing_schedule_ids.add(macro_beat.id)
        macro_idx += 1

    # 3. Seed up to 8 unique tracked physical narrative artifacts (`held_item_location.v1`).
    def _seed_artifact(
        artifact_key: str,
        name: str,
        description: str,
        *,
        preferred_holders: tuple[UUID, ...],
        fallback_place_key: str,
    ) -> None:
        holder_id: UUID | None = None
        loc_id: UUID | None = None
        for candidate in preferred_holders:
            ent = entities.get(candidate)
            if ent is not None and ent.status == "active" and ent.location_id is not None:
                holder_id = candidate
                loc_id = ent.location_id
                break
        if holder_id is None:
            place_id = _id(f"place:{fallback_place_key}")
            place_ent = entities.get(place_id)
            if place_ent is None or place_ent.status != "active":
                return
            holder_id = place_id
            loc_id = place_id
        art_id = _id(artifact_key)
        entities[art_id] = WorldEntity(
            id=art_id,
            kind="item",
            name=name,
            location_id=loc_id,
            components={
                "public_description": description,
                "narrative_artifact": {
                    "holder_id": str(holder_id),
                    "tracking_version": ARTIFACT_TRACKING_VERSION,
                    "created_tick": now,
                },
            },
        )

    player = entities.get(state.player_id)
    if player is not None and player.location_id is not None:
        if chapter.key == "scarlet-mist":
            _seed_artifact(
                "v4:artifact:village-lakeshore-sketch",
                "手绘人里—雾之湖近道草图",
                "一张折成四叠的麻纸草图，用淡墨标出了从人间之里通往博丽神社、香霖堂与雾之湖的几条小径。",
                preferred_holders=(player.id,),
                fallback_place_key="human-village",
            )
        # Give each intervention point its own pair-private welcome letter from the local story contact.
        sender = entities.get(actor_id(chapter.contact))
        if sender is not None and sender.status == "active":
            delivery_place_id = player.location_id
            delivery_place = entities.get(delivery_place_id)
            origin_place_id = sender.location_id or _id(f"place:{chapter.meeting}")
            origin_place = entities.get(origin_place_id)
            if (
                delivery_place is not None and delivery_place.kind in {"place", "location"}
                and origin_place is not None and origin_place.kind in {"place", "location"}
            ):
                letter_id = _id(f"v4:letter:welcome:{chapter.key}")
                current_letters = state.async_letters
                if not any(row.letter_id == letter_id for row in current_letters):
                    location_name = delivery_place.name or "当前落脚处"
                    meeting_place = entities.get(_id(f"place:{chapter.meeting}"))
                    meeting_name = meeting_place.name if meeting_place is not None else "当地联络点"
                    issue = chapter.position.rstrip("。")
                    welcome_letter = AsyncLetterRecord(
                        letter_id=letter_id,
                        sender_id=sender.id,
                        sender_name=sender.name or "来信人",
                        recipient_id=player.id,
                        origin_place_id=origin_place_id,
                        delivery_method="local_pickup",
                        delivery_place_id=delivery_place_id,
                        text=(
                            f"听说你从{location_name}开始行动，我托人把这封信送到你手边。眼下{issue}。"
                            f"若你愿意参与，可去{meeting_name}找我或写信回我；若另有打算，先忙自己的事也无妨，"
                            "这不是一份必须接下的委托。"
                        ),
                        sent_tick=now,
                        delivered_tick=now,
                        # Pack-authored opening mail is part of the genesis snapshot, before runtime events begin.
                        last_event_id=uuid5(letter_id, "pack-genesis"),
                    )
                    metadata = metadata_with_async_letters(metadata, [*current_letters, welcome_letter])

    _seed_artifact(
        "v4:artifact:scarlet-ribbon-grimoire",
        "夹着红丝带的残页魔导抄本",
        "边角带着轻微焦痕的薄册魔导抄本，书页间夹着一条暗红丝带，扉页隐约能辨出红魔馆大图书馆的旧藏书印。",
        preferred_holders=(actor_id("marisa"),),
        fallback_place_key="forest",
    )
    _seed_artifact(
        "v4:artifact:bunbunmaru-field-notes",
        "墨迹未干的号外采访笔记",
        "一册折角翻毛的采访小本，记着两段关于湖岸日常往来与夜间灯火的口述，末尾留着待核实的问号。",
        preferred_holders=(actor_id("aya"), actor_id("reimu")),
        fallback_place_key="shrine",
    )
    _seed_artifact(
        "v4:artifact:kourindou-compass-slip",
        "带旧封蜡的香霖堂外界器物鉴定单",
        "一张写满工整小字的旧纸单，记录着一只刻有外文刻度的旧罗盘在幻想乡内的奇异偏转，落款盖着香霖堂木印。",
        preferred_holders=(actor_id("alice"), actor_id("marisa")),
        fallback_place_key="kourindou",
    )
    _seed_artifact(
        "v4:artifact:eientei-calming-sachet",
        "贴着药签的竹林安神香囊",
        "素布缝制的草药香囊，散着清苦微凉的薄荷与竹叶香，木签上写着“旅途疲倦时安神用·永远亭”。",
        preferred_holders=(actor_id("reisen"), actor_id("eirin")),
        fallback_place_key="eientei",
    )
    _seed_artifact(
        "v4:artifact:hakugyokurou-tea-invite",
        "沾着樱瓣的白玉楼茶会请柬",
        "淡樱色和纸折成的请柬，散发微弱花香，邀请相熟宾客于晴日携新茶与点心共赏白玉楼花景。",
        preferred_holders=(actor_id("youmu"), actor_id("yuyuko")),
        fallback_place_key="saigyouji-residence",
    )
    _seed_artifact(
        "v4:artifact:moriya-wooden-talisman",
        "守矢神社山麓参拜木牌",
        "刻着风纹与蛙蛇徽记的杉木牌，背面写着山顶祈愿会的日期，凭此牌在山麓茶摊可换一碗热麦茶。",
        preferred_holders=(actor_id("sanae"), actor_id("kanako")),
        fallback_place_key="moriya-shrine",
    )
    # Do not put a personal school chronicle in an opening before its keepers arrive.
    if any(
        (keeper := entities.get(actor_id(key))) is not None and keeper.status == "active"
        for key in ("keine", "kosuzu")
    ):
        _seed_artifact(
            "v4:artifact:village-old-chronicle",
            "寺子屋旧志抄录本",
            "线装蓝皮手抄本，摘录了近几十年人间之里的街坊往来、乡土旧闻与寺子屋杂录。",
            preferred_holders=(actor_id("keine"), actor_id("kosuzu")),
            fallback_place_key="human-village",
        )

    from world_engine.content.ambient_openings import gathering_opportunities

    scheduled.extend(gathering_opportunities(state, existing_schedule_ids))
    return state.model_copy(
        update={"entities": entities, "scheduled_events": scheduled, "metadata": metadata,
                "story_arrivals": [staged_by_id[row.actor.id] for row in state.story_arrivals]},
    )


def living_player_profiles(profiles):
    # These optional player starting proficiencies are authored gameplay choices.
    # They describe neither canon characters nor a required route through the story.
    proficiencies = {
        "village-visitor": ("gensokyo.observation", "开局擅长观察"),
        "food-independent": ("gensokyo.youkai", "开局熟悉妖力运用"),
    }
    result = [dict(row) for row in profiles]
    for profile in result:
        if profile["profile_id"] in proficiencies:
            skill, label = proficiencies[profile["profile_id"]]
            profile["skill_floors"] = {skill: 14}
            profile["description"] += f"（玩法设定，{label}，起始等级至少 14。）"
    return result


def build_living_v4_opening(chapter: Chapter) -> dict[str, Any]:
    """Build one Gensokyo story opening enriched with the full Living World V4 layer."""
    opening = build_base_opening(chapter, causal_world=True)
    base_state = WorldState.model_validate(opening["scenario"])
    upgraded = attach_gensokyo_living_v4(base_state, chapter)
    opening["player_profiles"] = living_player_profiles(opening.get("player_profiles", ()))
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
