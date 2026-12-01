# Living World v2 交接与排错指南（面向 Windows 端 AI 开发者）

> **致 Windows 端接手验收与修复的 AI 助手**：  
> 本分支 `feat/living-world-v2-full-upgrade` 是在无 Python 3.12+ / `pytest` 的 macOS 环境下完成的架构升级与静态语法检查。你在 Windows 开发机上拥有完整的 `.runtime\venv313`（Python 3.13 + pytest）与 `npm`，请**严格按照本文档的设计意图、不变量边界与排错指引**进行验证、修复和完善。

---

## 一、用户的核心产品目标与设计哲学（最高优先级，修 Bug 时不可违背！）

1. **跳出“只靠加机制的死板陷阱”**：
   - **不要**再为了某个具体生活行为（修家电、做饭、开 Party、送水回信）去写几千行特化 Python 状态机！
   - 坚持 **「极薄的确定性物理机制 × 充分放权的 LLM 自由决策」**：代码只管物理守恒（不负库存、不虚构物品）、严格知情权、确定性掷骰与事件日志重放；**具体做什么、怎么互动、怎么演化，放权给 LLM**。
2. **金钱、食物、水只是媒介/手段，不是全部生活**：
   - 当角色温饱无虞（`survival_pressure_active == False`）时，NPC 行动应优先围绕各自的**非生存人生追求（`life_pursuit`：自由、爱情、技艺、友情、好奇心、声望）**与真实日常聚会展开，而不是全员围着水电钱打转。
3. **关系是立体多样的，绝不止“熟悉度”**：
   - 支持 12 种日常关系标签（`stranger`/`acquaintance`/`colleague`/`neighbor`/`friend`/`close_friend`/`romantic_interest`/`partner`/`family`/`rival`/`disliked`/`enemy`）与多维有向数值，允许陌生人经由互动自然建交并跃迁为挚友、爱人、看不顺眼或仇敌。
4. **世界 10 年要有真实演化，但不是死脚本**：
   - **进程钟（`MacroProgressClock`）是双向动态的**（`clock_tick_delta ∈ [-3, +3]`）：定期维护可让进度回退、永远压住隐患不爆发；无人维护或矛盾激化才会走满格数，留下不可逆的**世界伤痕（`WorldScarRecord`）**。
5. **不可破坏的 5 条工程铁律**：
   - 既有 2,958 项后端回归测试必须全绿；
   - 历史 `combat.attack.v1` 与旧世界包存档哈希必须 100% 字节级兼容；
   - 严禁负库存、严禁跨地/越权泄露未知信息、严禁任意 JSON Patch 绕过 reducer 校验；
   - `OpenStateTagsComponent`、`NpcInnerStateComponent`、`MacroStateComponent` 均为 `replaceable=False`（仅由对应领域事件在 reducer 中修改）。

---

## 二、本分支完整文件地图与接线链路

### A. 玩家侧自由行动闭环（已接通主入口）
- `backend/world_engine/runtime.py:173` → 向 `RulesActionDispatcher` 注入 `open_action_adjudicator=OpenActionAdjudicator(operations)`。
- `backend/world_engine/application/actions.py:499` → 当固定模板编译返回 `proposal["action"] is None` 且 `request.mode == "action"` 时，自动回退调用 `OpenActionAdjudicator.adjudicate_player_action(...)` → 产出 `OpenActionIntent` → 走 `RuleEngine._open_action(...)` → 落账 `OpenActionResolvedEvent` + 标准事件（`ResourceConsumedEvent` / `ComponentReplacedEvent` / `RelationEstablishedEvent` / `RelationDimensionChangedEvent` / `KnowledgeAcquiredEvent` / `TimeAdvancedEvent`）。

### B. 后台聚光灯 NPC 自由行动 & 群体聚会 & 月度宏观进程钟（已接通 Worker 与 SimulationEngine）
- **调度定义**：
  - `domain/open_actions.py`：`LIVING_NPC_BEAT_HANDLER = "world.living_npc_beat"`、`build_living_npc_beat_schedule(...)`
  - `domain/macro_evolution.py`：`MACRO_EVOLUTION_BEAT_HANDLER = "world.macro_evolution_beat"`、`build_macro_evolution_schedule(...)`
- **异步 Worker Host**：`application/living_world_host.py`（`invoke_living_npc_beat`、`invoke_macro_evolution_beat`），已在 `runtime.py:121-128` 挂载。
- **模拟引擎闸门**：`simulation/engine.py`（`_scheduled_decision_request`、`_decision_gate`、`_living_npc_beat_gate`、`_macro_evolution_beat_gate`）+ `simulation/contracts.py`（`DecisionResponse` 新增字段）。
- **开局一键激活预设（Opt-in）**：`content/living_world_presets.py`（`attach_living_world_v2(state)`），不改变旧世界包哈希。

### C. 其他一并交付的修复
- **战斗武器 Bug**：`domain/combat.py`、`domain/gameplay_events.py`、`rules/engine.py`、`domain/reducers.py`（`combat.attack.v2` 武器 `+8%` 命中 / `+4` 伤害，徒手保持 `v1`）。
- **HTTP 连接池**：`adapters/models/base.py`（`_PooledClientHandle` 复用 `httpx.AsyncClient`，注入 `transport` 的测试保持原样）。
- **前端体验急救**：`frontend/src/App.css`（290 处 `<12px` 字号升级）、`frontend/src/pages/PlayPage.tsx`（解除 `input.length === 0` 禁用锁）、`frontend/src/pages/LibraryPage.tsx`（`.webackup` 移至底部折叠抽屉）。

---

## 三、Windows 端验收步骤（按顺序执行）

```powershell
git fetch origin
git checkout feat/living-world-v2-full-upgrade

# Step 1: 先跑本轮新增的 4 组定向测试
.runtime\venv313\Scripts\python.exe -m pytest tests\rules\test_combat_encounters.py tests\rules\test_open_actions.py tests\domain\test_macro_evolution.py tests\simulation\test_living_world_beats.py -v

# Step 2: 跑全量后端回归，确认零破坏
.runtime\venv313\Scripts\python.exe -m pytest -q

# Step 3: 验证前端静态检查、单测与构建
npm --prefix frontend run lint
npm --prefix frontend run build
```

---

## 四、Windows 端 AI 常见潜在问题与精确修复方向（排错手册）

如果上述命令出现任何报错，请按以下精确方向定位修复，**切勿删减功能或回退到死板状态机**：

1. **问题 1：`storage/repository.py` 在 `commit_command` 或 `_state_at_seq` 拒绝新事件批次**
   - **原因**：`WorldRepository.commit_command` 对某些 `command_type` 或 `DomainEvent` 组合有显式批量校验；或 `WorldState` 校验器对 `OpenActionResolvedEvent` / `MacroEvolutionRecordedEvent` 的可见性或 `event_id` 绑定有额外要求。
   - **修复方向**：检查报错信息对应的 `storage/repository.py` 校验分支；确保 `OpenActionResolvedEvent` 与 `MacroEvolutionRecordedEvent` 走标准事件持久化路径，且 `apply_event` 在 `_trusted_reducer_batch` 模式下正确更新 `entities` 和 `relations`。
2. **问题 2：`test_living_world_beats.py` 中 `SimulationEngine._living_npc_beat_gate` 报 `AttributeError` 或 `InvalidEvent`**
   - **原因**：检查 `SimulationEngine` 内部规则引擎属性名是 `self.rules` 还是 `self.rule_engine`（若为 `self.rule_engine` 请统一替换）；同时确认 `RuleEngine._open_action` 在 `elapsed_ticks=0` 剥离 `TimeAdvancedEvent` 后，`OpenActionResolvedEvent.started_tick == state.current_tick` 且后续 `ComponentReplacedEvent` / `KnowledgeAcquiredEvent` 的 `received_tick` 不触发时钟倒退校验。
   - **修复方向**：若 `KnowledgeAcquiredEvent` 的 `received_tick` 严格要求 `<= state.current_tick`，在 `_living_npc_beat_gate` 场景下允许 `duration_seconds` 仅作逻辑时长，或把 `end_tick` 在无 `TimeAdvancedEvent` 场景下绑定到 `state.current_tick`。
3. **问题 3：`OpenActionAdjudicator` 实际调用真实 DeepSeek/Ollama 时返回 Markdown 代码块导致 `model_validate_json` 失败**
   - **原因**：`response.text` 可能包含 ````json ... ```` 围栏，或 `response.normalized_output` 已由网关解析。
   - **修复方向**：在 `open_action_adjudicator.py` 与 `living_world_host.py` 中优先读取 `response.normalized_output`（若存在则 `model_validate`），否则先剥离 Markdown 代码块围栏再 `model_validate_json`。
4. **问题 4：现有前端测试（`frontend/src/components/*.test.mjs`）若有断言检查旧的 `input.length === 0` 禁用文案或 `LibraryPage` 结构**
   - **修复方向**：同步更新对应测试预期，保留“不静默锁死按钮、保留手打草稿”的新交互行为。
5. **问题 5：如何让新建的幻想乡 / 现代都市世界默认开启 Living World v2？**
   - **方向**：在 `CreateWorldDialog.tsx` 与建档接口（`WorldApplication.create_world`）新增一个可选开关（如 `enable_living_world_v2: bool = True`），建档初始化 `WorldState` 后调用 `attach_living_world_v2(state)`；旧档与回归测试不传该参数时保持 100% 原哈希。
6. **问题 6：下一步前端可视化接入（让玩家肉眼看到“活世界”）**
   - 在 `application/visibility.py`（`project_player_state`）中将玩家可见人物的 `relation_label`（12 种中文标签）、玩家/在场可见人物的 `mood`、以及当前地点的 `macro_state`（活跃进程钟与历史世界伤痕）透出给前端；
   - 在 `frontend/src/components/PlaySceneCard.tsx` 优雅展示，并接入 `ModelGateway.stream()` 实现 POST-SSE 流式叙述与 Markdown 渲染。
