"""Authored Living World profiles shipped with content packs."""

from world_engine.domain.living_world_profiles import LivingMacroClockProfile, LivingWorldProfile


GENERIC_LIVING_WORLD_PROFILE = LivingWorldProfile(
    profile_id="living_world.generic",
    version="1.0.0",
    life_pursuits=(
        "寻找一份值得投入的工作，同时留出时间照料重要的人",
        "学习一门能帮助自己或邻里的实用本领",
        "在熟悉的地方建立可靠的友谊，也保留独自探索的空间",
        "弄清一件影响身边人的事情，再决定是否介入",
        "积攒足够的资源，让自己能选择下一步生活",
        "参与一项自己认同的公共事务，但不替别人作决定",
    ),
    regional_questions=(
        "当地居民正在维持哪些共同服务？",
        "最近的变化让谁更容易或更难获得资源？",
        "哪些道路、场所或约定对附近人的日常生活重要？",
    ),
    growth_tracks=("学习与熟练", "关系与互助", "公共参与", "个人选择"),
)

LOW_MAGIC_LIVING_WORLD_PROFILE = LivingWorldProfile(
    profile_id="low_magic_feudal",
    version="1.0.0",
    life_pursuits=(
        "学会一门能在冬季救人的本领，并把可靠的方法传给徒弟",
        "守住家庭的生计，同时争取不受不公契约束缚的选择",
        "走访邻近渡口，弄清道路与季节如何改变贸易和亲缘往来",
        "凭证据修复一段破裂的信任，或接受对方暂时不愿和解",
        "在行会、村社或领地事务里争取一项可核验的改进",
        "收集旧记录，判断它们能否帮助解决当下的土地或水权争议",
    ),
    regional_questions=(
        "今季粮食、药材和渡路储备能否支撑当地居民？",
        "谁能使用这条桥、渡口或公路，规则由什么记录证明？",
        "旧契约、亲缘义务和新生计在哪些地方发生冲突？",
    ),
    growth_tracks=("手艺学徒与师承", "契约识读与公共记录", "季节生计与照料", "议事与调停"),
    macro_clock=LivingMacroClockProfile(
        title="渡路、征粮与冬储的取舍",
        category="economy",
        consequence="渡路、征粮或储备安排可能改变村镇的生计与通行关系；变化须由真实收支、制度决定或行动证据推动。",
    ),
)

MODERN_CITY_LIVING_WORLD_PROFILE = LivingWorldProfile(
    profile_id="modern_city",
    version="1.0.0",
    life_pursuits=(
        "在工作与休息之间找到可持续的节奏，并照顾重要的人",
        "学会解决一类常见故障，让社区不必为小问题反复付出代价",
        "保护一条就医、上学或通勤路线，让受影响的居民参与讨论",
        "查清公共记录中的误差，再决定是否公开或申诉",
        "经营一项有尊严的工作，不承担超出收入和时间的债务",
        "在不侵犯隐私的前提下，帮助邻里恢复一项必要服务",
    ),
    regional_questions=(
        "交通、住房、医疗或能源服务最近在哪里出现实际缺口？",
        "居民能否找到公开记录、申诉渠道和可负担的替代方案？",
        "班次、照护安排和通勤时间怎样限制人们参加公共事务？",
    ),
    growth_tracks=("职业技能与安全实践", "资格与公共服务路径", "社区协商与隐私", "稳定生计与休息"),
    macro_clock=LivingMacroClockProfile(
        title="公共交通与街区服务的变化",
        category="infrastructure",
        consequence="交通与服务调整可能改变街区的可达性和生计；结果由实际工程、资助、许可和使用记录决定。",
    ),
)

CULTIVATION_LIVING_WORLD_PROFILE = LivingWorldProfile(
    profile_id="long_life_cultivation",
    version="1.0.0",
    life_pursuits=(
        "在不透支身体的前提下练习本门功法，并理解每次进境的代价",
        "学好辨药或疗伤，再决定要不要承担照护他人的责任",
        "查明灵河水量与季节记录，避免把修行需求误当作水权",
        "偿还一笔跨世代的旧债，或说明为何当下无法履行",
        "在宗门规约内争取更公平的修习机会，而不替同门答应",
        "记录一次失败的炼制或修行，找到与自己根基相合的办法",
    ),
    regional_questions=(
        "灵河水量、农田灌溉与修行用水如何按季分配？",
        "药材采集量是否影响恢复周期、当地生计或生态？",
        "宗门传承、家族承诺和个人身体极限在哪些事情上冲突？",
    ),
    growth_tracks=("功法理解与安全修习", "医药与采集", "宗门规约与传承", "灵材辨识与炼制"),
    special_ability_policy_ids=("cultivation.qi_gathering.v1", "cultivation.foundation.v1"),
    macro_clock=LivingMacroClockProfile(
        title="灵河水权与山门修行秩序",
        category="ecology_and_anomaly",
        consequence="水量与用水权可能改变农事、修行和宗门关系；进展须依据观察、有效约定或行动，不能由钟表自动定案。",
    ),
)

GENSOKYO_LIVING_WORLD_PROFILE = LivingWorldProfile(
    profile_id="author.gensokyo-world",
    version="1.0.0",
    life_pursuits=(
        "维持自己负责的神社、店铺或居所，同时留心来访者真正需要什么",
        "以本人认可的方式练习能力或技艺，并弄清使用它的代价",
        "了解人类与妖怪如何共享道路、消息和日常生计",
        "核对一条关于异变、器物或历史的传闻，再决定是否行动",
        "与熟识的人保持往来，也尊重对方选择不参与的边界",
        "在自己的势力与其他住民之间寻找能验证的合作办法",
    ),
    regional_questions=(
        "不同聚落之间有哪些真实可用的道路、通行条件和传话渠道？",
        "这次异变或传闻影响了哪些人的日常，哪些人尚不知情？",
        "信仰、日常供给和人妖关系在当地如何相互影响？",
    ),
    growth_tracks=("异变观察与证据", "能力练习与代价", "神社或住处职责", "人妖往来与协商"),
    macro_clock=LivingMacroClockProfile(
        title="信仰、日常供给与人妖往来",
        category="culture_and_ideology",
        consequence="当地信仰和往来方式可能随真实事件改变；未经行动或证据支持时，可以维持原状。",
    ),
)
