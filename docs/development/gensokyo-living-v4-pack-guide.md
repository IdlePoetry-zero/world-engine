# 东方幻想乡·活世界典藏版（Living World V4）使用说明

**直接开始。** 打开「世界库 → 推荐初始世界包 → 选择章节并开始」，选择介入点、身份并建档。下面的 ZIP 流程也可用于自行分发或检查世界包。

> 包标识：`author.gensokyo-living-v4` · 版本：`2.2.0`
> 源码：`backend/world_engine/content/gensokyo_living_v4.py`、`gensokyo_living_v4_cast.py` · 构建脚本：`scripts/build-gensokyo-v4-pack.py`
> 外部 AI 真人游玩指南：`docs/development/gensokyo-v4-ai-playtest-guide.md`

## 1. 检查、生成与导入

在 Windows PowerShell 中运行：

```powershell
# 包内容回归
.\.runtime\venv313\Scripts\python.exe -m pytest tests/content/test_gensokyo_living_v4.py -q

# 生成 ZIP，并运行导入预检
.\.runtime\venv313\Scripts\python.exe scripts/build-gensokyo-v4-pack.py
```

默认生成 `.runtime/world-packs/gensokyo-living-v4-2.2.0.zip`。上传到前端「世界库 → 导入世界包」后，选择介入点与玩家身份。每份存档从所选介入点独立开始；章节起始地点可能不同，例如「月之使者来袭」从永远亭开始。

## 2. 原作资料、开场和创作层

章节锚点以原作作品简介中能核对的事件为准。包内 `gensokyo_content_provenance` 记录所选开场、原作出处 ID、日期状态与相对时钟依据；世界书中的每条人物、地点和事实仍保留自己的引用、原文定位和叙述视角。

| 开场 | 原作锚点 | 来源 ID 与出处 |
| --- | --- | --- |
| 红雾异变 `scarlet-mist` | 红雾笼罩幻想乡，灵梦开始调查 | `official.th06` · [《东方红魔乡》官方简介](https://touhou-project.news/titles/th06/) |
| 迟来的春天 `late-spring` | 应开花时仍在下雪 | `official.th07` · [《东方妖妖梦》官方简介](https://touhou-project.news/titles/th07/) |
| 满月异变 `false-moon` | 真满月消失，人妖在黎明前调查 | `official.th08` · [《东方永夜抄》官方简介](https://touhou-project.news/titles/th08/) |
| 山上出现新神社 `mountain-shrine` | 新神社出现并与博丽神社交涉 | `official.th10` · [《东方风神录》官方简介](https://touhou-project.news/titles/th10/) |
| 间歇泉与怨灵 `geyser-spirits` | 间歇泉带来怨灵 | `official.th11` · [《东方地灵殿》官方简介](https://touhou-project.news/titles/th11/) |
| 飞行宝船 `treasure-ship` | 飞船和飞碟状物出现在幻想乡上空 | `official.th12` · [《东方星莲船》官方简介](https://touhou-project.news/titles/th12/) |
| 月之使者来袭 `lunar-envoys` | 月之使者进入幻想乡，永远亭研究对策 | `official.th15` · [《东方绀珠传》官方简介](https://touhou-project.news/titles/th15/) |
| 动物灵来袭 `animal-spirits` | 动物灵从地狱来袭 | `official.th17` · [《东方鬼形兽》官方简介](https://touhou-project.news/titles/th17/) |
| 能力卡交易 `ability-card-trade` | 巫女调查能力卡的出处与流通 | `official.th18` · [《东方虹龙洞》官方简介](https://touhou-project.news/titles/th18/) |
| 古老土地失去归属 `unclaimed-land` | 市场开放后古老土地原有归属消失 | `official.th19` · [《东方兽王园》官方简介](https://touhou-project.news/titles/th19/) |
| 山麓圣域的异常 `sanctuary-disturbance` | 少数人察觉圣域周边异状 | `steam.th20` · [《东方锦上京》作品页](https://store.steampowered.com/app/3671710/?l=japanese) |

这些公开简介没有提供可供建档的幻想乡世界内确切日期。包内第 1 日、开场时刻、事件先后顺序、后续进程钟和 NPC 节奏都是以所选介入点为基准的**模拟安排**，不是原作年表日期。`CONTINUATION_DAYS` 安排后续遭遇何时进入可用状态，也不把它们宣称为原作给定的日数。

属于本包原创模拟层的内容包括：玩家入场方式与欢迎信、人里茶屋老板娘等背景居民、地域脉动和流言、进程钟、人物延时回响、随身物件、人物性格在模拟中的具体表达、日常节奏和正式对局机会。茶屋老板娘是包内原创角色，不是慧音或其他原作人物。剧情锚点取自上述作品简介；这些细节和因玩家行动产生的结果应按本包创作内容理解。

## 3. 活世界内容与实际开局边界

1. **人物资料与时间线出场分开处理。** 30 位重点角色有独立外貌、常见地点、性格、价值取向和生活追求；其他原作角色也保留在原有时间线、人物关系与出场安排中。每个介入点只激活符合该时点的在场人物，其余人物可以作为后续到场者出现。这是按原作时间推进，不是删减角色。红雾开局当前有 9 位原作角色在场，另有后续人物等待因果到场。
2. **核心模拟层级不等于战斗免死。** 在场的原作人物可使用 `simulation_tier="core"` 的人物模拟能力；这不会给普通战斗添加 `no_death` 护栏，也不会令人物全局免死。正式「符卡对局」通过已登记的 `/contests` 同意制入口发起，先满足练习挑战条件，双方接受后进行三回合技能对决；该入口只结算胜负，不造成生命伤害。普通战斗沿用通用战斗规则，后果由正常规则决定。
3. **据点宏观内容按开场启用。** 包含博丽神社、人间之里、魔法之森、香霖堂、雾之湖畔、红魔馆、大图书馆、妖怪之山、守矢神社、迷途竹林、永远亭、白玉楼等 12 个据点的数据。某个开场只在其当前可用地点呈现相应脉动、传闻和组织状态；地图条目存在不代表每个地点在开局都有人或已开放。
4. **唯一叙事物件按开场筛选。** 包内最多登记 8 件唯一物件，包括近道草图、魔导抄本、采访笔记、鉴定单、竹林香囊、茶会请柬、参拜木牌和寺子屋旧志。开局物件须符合章节与持有人状态；例如红雾开局不提前出现寺子屋旧志。物件转交以持有人状态为准，不凭口头描述复制。
5. **人物节拍有差异并与玩家机会并行。** 原作人物的日常回顾间隔按个人习惯和当前状态分为 7、12、18、24 天；带着活跃开场回响的人物可以更早复盘。节拍只控制周期性自主回顾，不延迟玩家正常交谈、计划、剧情触发或来信机会。人物档案和原作时间线完整保留。
6. **开局私信随章节和地点变化。** 每个开场给玩家一封正式可读、可回信的私信，由该章合适的联系人物寄出，写明玩家当前从何处开始以及当下事件背景。信件是信息和联络方式，不是必须接受的委托；玩家可以暂不介入主线。红雾开局发信人是灵梦，永远亭开局由永琳联系，不会把所有玩家都写成刚到人里或正在追查红雾。

## 4. 打包验证边界

`tests/content/test_gensokyo_living_v4.py` 检查介入点预览、人物和节拍差异、来源标记、私信投影及地点物件条件。`tests/api/test_gensokyo_world_pack.py` 还通过导入与正式 HTTP 动作检查开局信件的读取/回信，以及登记符卡对局入口。此类规则测试不等于跨日真人游玩的模型质量验收；真人路线、日志与证据请按[三路线游玩指南](gensokyo-v4-ai-playtest-guide.md)独立记录。
