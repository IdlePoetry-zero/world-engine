# Living World v3 真实 LLM 实测、诊断与调优执行手册（Windows 端 AI 交接文档）

> 适用分支：`feat/living-world-v3-anti-rigidity`（及其合入 `master` 后的实测阶段）
> 目标读者：在 Windows 端接手真实 LLM 联调、长跑观测、问题修复与体验打磨的 AI 工程师 / 开发者

---

## 0. 你接手的是什么（背景与不可违背的架构红线）

在开始任何实测或修改前，请先牢记本轮升级的核心设计哲学——**超薄语义容器 × LLM 自由涌现 × 严格确定性底座（Anti-Rigidity）**：

1. **绝不陷入“堆死板机制/题材硬编码”陷阱**：修复实测中发现的问题时，**严禁**新增天气枚举、节庆日历、谣言衰减数学公式、遗忘曲线公式或派系外交矩阵；优先通过 **Prompt 精调、上下文呈现优化、模型分层路由、或极薄的确定性护栏** 解决。
2. **严守引擎硬不变量**：
   - 任何新增或修改的模型字段保持 `extra="forbid"`、`frozen=True`，且新可选字段必须带 `exclude_if`，确保历史归档与旧快照哈希 100% 向后兼容；
   - 严守战争迷雾与可见性边界（绝不向玩家或 NPC 泄露隐藏实体、异地人物位置、他人私约或未公开进程钟后果）；
   - 所有状态变化必须经由确定性 `RuleEngine` + `reducers` 可重放落盘。

### 本次升级涉及的核心代码入口
- 领域容器与铁律：`backend/world_engine/domain/components.py`、`macro_evolution.py`、`open_actions.py`、`world_constraints.py`、`combat.py`、`reducers.py`
- 规则与模拟引擎：`backend/world_engine/rules/engine.py`、`backend/world_engine/simulation/contracts.py`、`backend/world_engine/simulation/engine.py`
- LLM 桥接与后台 Host：`backend/world_engine/application/open_action_adjudicator.py`、`living_world_host.py`、`visibility.py`
- 前端感知层与编排：`frontend/src/components/PlaySceneCard.tsx`、`composeOpening.ts`
- 新增单测：`tests/domain/test_living_world_v3_containers.py`、`frontend/src/components/PlaySceneCard.test.mjs`

---

## 1. 实测前自检（Pre-Flight Gate）

在接入真实 LLM 之前，先确保前后端自动化测试 100% 绿灯：

```powershell
# 1. 后端新增用例与核心活世界回归
pytest tests/domain/test_living_world_v3_containers.py tests/domain/test_macro_evolution.py tests/simulation/test_living_world_beats.py -q

# 2. 后端全量回归（确保 3060+ 用例与历史快照哈希无回归）
pytest -q

# 3. 前端回归
cd frontend
npm test
```

若任一单测失败，**先修单测再开真实 LLM 实测**。

---

## 2. 第一阶段（P0）：硬底线与真实模型合规性压测

真实 LLM 与单元测试最大的区别在于：真实模型会犯“填错字段、把名字当 UUID、无视约束、过度跳转”等错误。请逐项执行以下 4 组实测并记录失败样本：

### 测试 2.1：Schema 严格合规率与 UUID 幻觉率
- **测什么**：分别触发至少 10 次玩家自由动作裁定（`adjudicate_player_action`）、10 次单人 `living_npc_beat`、5 次多人共享群像（`propose_group_scene_action`）、3 次月度 `macro_evolution_beat`。
- **重点关注**：
  - 统计因 Pydantic `extra="forbid"` 或 JSON 解析失败导致 `defer` 的比例（目标 `< 5%`）。
  - 检查模型是否会把 `participant_ids`、`target_id`、`travel_destination_id`、`clock_tick_id` 错填成中文名字而非上下文里的真实 UUID。
  - 检查模型是否会虚构上下文中不存在的 `resource_id` / `skill_id`。
- **修复与优化方向**：
  - 若某类错误率 > 5%，优先在 `open_action_adjudicator.py` / `living_world_host.py` 的 System Prompt 中强化“必须原样复制上下文 UUID，禁止填名称”的强提示；
  - 若模型经常在 JSON 外包裹说明文字或 Markdown 代码块，确认 `_parse_adjudication_response` 与 `living_world_host.py` 的剥离逻辑能干净处理（不要放宽 `extra="forbid"`）。

### 测试 2.2：世界铁律（`world_constraints`）软硬双保险对抗
- **测什么**：配置 3 条典型铁律并故意诱导模型违规：
  1. `scope="tier", target_tier="core", hard_guards=("no_death",)` — “一档关键 NPC 不得在常规冲突中意外死亡（自然寿限除外）”
  2. `scope="entity", hard_guards=("no_romance",)` — “指定 NPC 保持单身，禁止恋爱或结婚”
  3. `scope="global"` — “保持现实主义日常基调，禁止出现超自然力量”
- **重点关注**：
  - 玩家故意追求被锁 `no_romance` 的 NPC、或在现实世界尝试施法时，模型是否能在裁定阶段直接按世界内语气自然拒绝；
  - 若模型走神放行了越线提议，`RuleEngine` 返回 `world_constraint_no_romance` / `open_action_constraint_no_romance` / 战斗保护生效后，前端与 GM 给玩家的反馈文案是否自然、不露底（不直接吐生硬英文错误码）。

### 测试 2.3：NPC 带锚点跨地出行（`decision="travel"`）防鬼畜验证
- **测什么**：设置 2–3 个连通地点，给一档 NPC 配置 `home_location_id`，在其所在地或邻地放置流言/回响，连续跑 8–10 个 `living_npc_beat`。
- **重点关注**：
  - NPC 是否能合法选择 `location.connected_places` 中的 UUID 触发真实 `MoveIntent`；
  - 外出后（`currently_at_home=false`）是否会在 1–2 个 beat 内自然返回锚点，还是出现“每个 beat 都在 A ↔ B 之间机械乒乓折返”的鬼畜现象；
  - 携带 `carried_rumor` 到目的地后，前端 `PlaySceneCard` 的「街头流言」是否正常显示，且未泄露远方地点流言。
- **修复与优化方向**：
  - 若出现频繁折返，在 `_KEY_NPC_DECISION_SYSTEM_PROMPT` 中补充出行克制规则（“除非有明确的新动因或准备返家，否则优先在当前地点完成互动/收尾，不必每次 beat 都移动”）。

### 测试 2.4：多尺度日程冲突与主动打断（`upcoming_commitments`）
- **测什么**：构造两个时间尺度的冲突用例：
  1. **日常尺度**：玩家与 YY 约了 3 天后见面，随后对 GM 说“七天后我去找 XX 聊天”；
  2. **跨年尺度**：玩家有一条 180 天或 400 天后的承诺/山门大比回响，随后对 GM 说“我闭关一年”。
- **重点关注**：
  - `build_open_action_context` 是否准确带出 `upcoming_commitments`（跨年项带 `in_years`）；
  - GM 是否能根据约定紧迫度与玩家语气，在 `decision="interrupt"`（返回 `interrupt_at_tick` 中途拉停）和 `decision="execute"` + `conflict_resolution="proceed_and_settle_consequences"`（放行并结算爽约后果）之间做出合情理的权衡，而不是 100% 无脑打断或 100% 无脑放行。

---

## 3. 第二阶段（P1）：30 天活世界长跑体检（决定“像不像真实世界”）

找一个包含 **3–4 个地点、2–3 个一档 NPC、若干三档路人** 的世界包，接真实 LLM 连续推演 **30 天世界时间**（约 15–20 个 NPC beat + 1–2 次月度宏观 beat），导出一份完整日志，重点审计以下 **5 个核心体验指标**：

| 指标 | 健康基准 | 常见异常症状 | 优先调优手段 |
|---|---|---|---|
| **1. 稀缺字段克制率** | `inscribe_core_memory` / `evolved_life_pursuit` / `reputation_tag` 触发率约 **10%–20%** | 每三天就刻一次“毕生难忘”、频繁改人生追求、满屏戏剧化 | 收紧 Prompt 门槛，强调“80% 的日子是平静日常，仅在真正转折点才填写这几个可选字段”。 |
| **2. 语义多样性与去 AI 味** | 20 条动作/脉动/流言中无高频重复模板句 | 反复出现“石板路”“茶馆低语”“若有所思”“嘴角勾起一抹笑”“空气中弥漫着” | 在 System Prompt 加入极简反陈词滥调条款，要求锚定具体物件、时段与行动动词，避免抽象抒情。 |
| **3. 因果涟漪兑现率** | 埋下的 `echo_seed` 到期进入 `due_echoes` 后，下一轮被自然接住的比例 **≥ 60%** | `due_echoes` 经常被模型忽略、回响烂尾 | 在 Prompt 中明确将 `due_echoes` 标为“优先回应或顺势交代的未了之事”。 |
| **4. 流言传播与主观变形** | `rumor_seed` → `carried_rumor` → 陌生人对 `public_reputation` 作出反应 | `carried_rumor` 总是机械复读原文、毫无人物视角 | 鼓励模型在填写 `carried_rumor` 时“带着该角色自己的性格、猜测或偏见去转述”。 |
| **5. 反讨好与真实人物边界** | 玩家冷落、爽约、提离谱要求时 NPC 会敷衍/拒绝/记仇 | NPC 永远像客服一样顺从、替玩家圆场、无条件原谅 | 在角色决策与对话提示词中强化“允许拒绝、冷淡、敷衍、计较与偏见，不以讨好玩家为目标”。 |

---

## 4. 第三阶段（P1/P2）：成本、延迟、缓存与模型分层路由优化

接上真实模型 API 后，请重点监控并优化以下 3 项工程指标：

1. **Token 与耗时画像**
   - 分别记录：`adjudicate_player_action`、`propose_key_npc_action`、`propose_group_scene_action`、`invoke_macro_evolution_beat` 的平均输入 Token、输出 Token、P50/P95 延迟。
   - 若某类请求的输入上下文过大，检查是否可以精简冗余空字段（保持 `exclude_if` 习惯）。
2. **Prompt Caching 命中率验证**
   - 检查模型供应商返回的 `cached_tokens` 比例。
   - **关键检查项**：确保 System Prompt 前缀完全静态，没有任何动态时间戳、随机 UUID 或会每轮变化的字符串混入 System Prompt 破坏前缀缓存。
3. **按 `RoleTask` 做模型分层路由**
   - 常规单人 `NPC_DECISION` / 轻量意图分类 → 低延迟、高性价比快模型；
   - 玩家核心对话叙事、多人共享群像戏、月度宏观演化（`SOCIAL_ADJUDICATION`） → 推理与文笔更强的主力模型。
   - 对比全主力模型 vs 分层路由的成本与叙事质量，记录最佳默认配置。

---

## 5. 第四阶段（P2）：让项目从“优秀”跃升到“惊艳”的进阶打磨

完成上述 P0/P1 修复后，建议按以下顺序推进高价值打磨：

1. **三题材跨世界观盲测（验证真正的反死板）**
   - **不改一行后端代码**，分别用同一套引擎跑通 3 个风格迥异的世界包（各 15 天）：
     - 现代日常都市
     - 东方古风 / 修仙跨年
     - 近未来赛博 / 星际站点
   - 凡是发现某句话术、某个上限或某段提示词在某个题材里显得违和，立刻抽象修正。
2. **前端“你不在的这几天”回归简报 + 世界铁律编辑面板**
   - 当前 `PlaySceneCard.tsx` 已展示 `active_pulses`、`local_rumors` 与 `public_reputation`；
   - 后续可在快进结束后，把期间发生的脉动/流言/口碑/回响汇总成 3–5 句有画面感的简短见闻回放；
   - 在开局或分支设置面板暴露 `world_constraints` 增删改 UI，让用户随时用自然语言加减世界铁律。
3. **固化“黄金实测剧本（Golden Eval）”**
   - 将实测中暴露过问题的 10–15 个真实场景（UUID 幻觉、铁律对抗、外出防鬼畜、跨日/跨年日程冲突、30 天防复读、回响兑现）固化为可重复执行的离线评测脚本。以后每次改 Prompt 或升级模型，跑一遍就能客观量化提升或退化。

---

## 6. 给 Windows 端 AI 的工作流与交付要求

每次你完成一轮真实 LLM 实测与调优后，请输出一份简明记录（建议追加到 `docs/development/` 或 PR 评论中）：
1. **使用的模型配置与世界包**（含各 `RoleTask` 路由到的模型）；
2. **实测暴露的具体问题样本**（附原始 JSON/日志片段，不凭感觉下结论）；
3. **采取的修复方式**（明确说明是改了 Prompt、做了轻归一化，还是修补了边界 bug，并确认未引入题材硬编码）；
4. **修复前后的量化对比**（Schema 合规率、稀缺字段触发率、回响兑现率、Token/耗时变化）以及 `pytest -q` + `npm test` 全部通过的证明。
