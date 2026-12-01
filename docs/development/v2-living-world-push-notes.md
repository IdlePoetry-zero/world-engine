# 推送与全量修复说明（Living World v2 Upgrade）

本文档说明推送至 GitHub 的 3 个特性分支各自的职责、解决的问题以及验证命令（`master` 基线 `d8318dd` 未被直接改写，方便按 PR 审阅合并）。

---

## 分支总览与推荐合并方式

> **推荐直接合并 `feat/living-world-v2-full-upgrade`**：它已经包含前两个分支的全部改动，并补齐了主入口接线、NPC 拟人内驱、多维关系身份标签、十年宏观演化引擎与 HTTP 连接池优化。

| 分支名 | 定位 | 核心改动范围 |
| :--- | :--- | :--- |
| `feat/ux-typography-and-combat-fixes` | **批次 1：体验急救 + 战斗 Bug 修复** | 战斗武器加成（`v2` 兼容 `v1`）、290 处 `<12px` 字号修复、解除 `PlayPage` 输入框锁死按钮、`LibraryPage` 首启抽屉化 |
| `feat/open-llm-action-primitives-mvp` | **批次 2：薄物理机制 × LLM 自由裁定底座** | `domain/open_actions.py`、`OpenStateTagsComponent`、`OpenActionIntent`、`OpenActionResolvedEvent`、`OpenActionAdjudicator` |
| `feat/living-world-v2-full-upgrade` | **批次 3（全量汇总）：完整 Living World v2 升级** | 合并批次 1+2 + **玩家自由行动自动回退接线** + **NPC 情绪/念头/非生存人生母题** + **多维关系标签跃迁与陌生人建交** + **群体场景导演** + **宏观进程钟与不可逆世界伤痕** + **LLM HTTP 连接池** |

---

## 逐项对应修复说明

### 1. 跳出“只靠加机制的死板陷阱”，让 LLM 真正参与自由决策
- **改动文件**：`backend/world_engine/application/actions.py`、`backend/world_engine/runtime.py`、`backend/world_engine/application/open_action_adjudicator.py`、`backend/world_engine/domain/open_actions.py`、`backend/world_engine/rules/engine.py`
- **怎么修的**：
  - 在 `RulesActionDispatcher.execute` 中接入可选的 `open_action_adjudicator`（已在 `runtime.py` 默认装配）：当玩家在行动模式输入超出固定特化函数的自由动作（如修理家电、做饭、开茶话会、即兴交涉）时，自动交由 LLM 结合背景/属性/库存/在场人物生成有界 `OpenActionIntent`，再由薄物理规则校验守恒、知情权与确定性掷骰并落账可重放事件。
  - 提供 `propose_key_npc_action`（关键 NPC 自由决策）与 `propose_group_scene_action`（1 次调用编排 2–6 人群体聚会/读书会/协作场景）。

### 2. 打破“万物围着钱、食物、水转”的局限，补全 NPC 拟人驱动体系
- **改动文件**：`backend/world_engine/domain/components.py`（`NpcInnerStateComponent`）、`backend/world_engine/domain/reducers.py`、`backend/world_engine/application/open_action_adjudicator.py`
- **怎么修的**：
  - 为角色新增极轻量 `inner_state` 组件（`mood` 情绪、`active_whim` 即时念头、`life_pursuit` 非生存人生母题如自由/爱情/技艺、`recent_action_tags` 最近 6 次行动防重复轨迹）。
  - `build_open_action_context` 显式计算 `survival_pressure_active`：当温饱无虞时，提示词明确指示模型将钱/食物/水退居后台手段，优先围绕个人追求、好奇心、友情、爱情和生活乐趣展开行动。

### 3. 打破“NPC 关系只有熟悉度”，支持好友/同事/家人/爱人/看不顺眼/仇敌
- **改动文件**：`backend/world_engine/domain/open_actions.py`、`backend/world_engine/rules/engine.py`、`backend/world_engine/domain/reducers.py`
- **怎么修的**：
  - 新增 12 种日常关系标签（`stranger` / `acquaintance` / `colleague` / `neighbor` / `friend` / `close_friend` / `romantic_interest` / `partner` / `family` / `rival` / `disliked` / `enemy`）及 `RelationLabelShiftPrimitive`。
  - 陌生人同地互动产生关系变动时，`RuleEngine._open_action` 自动确定性生成 `RelationEstablishedEvent`，支持从陌生人自然演化为挚友、爱人或仇敌，并将关系标签与多维数值完整喂入 LLM 上下文。

### 4. 解决“世界 10 年如一日、暗骰无效果”的演化停滞
- **改动文件**：`backend/world_engine/domain/macro_evolution.py`、`backend/world_engine/domain/components.py`（`MacroStateComponent`）、`backend/world_engine/domain/models.py`、`backend/world_engine/domain/reducers.py`
- **怎么修的**：
  - 新增地区级宏观四维状态（`prosperity` 繁荣、`order` 治安、`tension` 张力、`cultural_shift` 思潮）、多阶段 **进程钟（`MacroProgressClock`，4–12 格）** 与 **不可逆世界伤痕（`WorldScarRecord`）**，通过 `MacroEvolutionRecordedEvent` 确定性重放。
  - 地区宏观氛围、活跃进程钟与历史伤痕会自动进入 `build_open_action_context`，作为 NPC 决策的真实外部环境催化因素。

### 5. 性能、战斗 Bug 与前端可读性修复
- **HTTP 连接池**：`backend/world_engine/adapters/models/base.py` 新增 `_PooledClientHandle` 复用 `httpx.AsyncClient`（保留测试注入 transport 的隔离行为），消除每次云端调用的重复 TCP/TLS 握手耗时。
- **战斗武器 Bug**：`backend/world_engine/domain/combat.py` 修复携带武器每击销毁却零加成的问题（`combat.attack.v2` 赋予 `+8%` 命中与 `+4` 伤害，100% 兼容历史 `v1` 重放）。
- **前端体验**：修复 `App.css` 290 处 `<12px` 字号、解除 `PlayPage.tsx` 输入框非空锁死按钮、将 `LibraryPage.tsx` 顶部 `.webackup` 收进底部高级抽屉。

---

## Windows 开发机验证命令

```powershell
git fetch origin
git checkout feat/living-world-v2-full-upgrade

# 1. 运行本轮新增的核心回归测试
.runtime\venv313\Scripts\python.exe -m pytest tests\rules\test_combat_encounters.py tests\rules\test_open_actions.py tests\domain\test_macro_evolution.py -v

# 2. 验证前端静态检查与构建
npm --prefix frontend run lint
npm --prefix frontend run build
```
