# 幻想乡普通战斗与正式符卡对局：规则验证

## 范围

本记录比较普通 `combat` 攻击和正式 `/contests` 符卡对局的规则入口。验证使用隔离的 pytest 临时目录和规则引擎内存状态；没有写入三份正式试玩存档、重建或修改内容包，也没有调用云模型。

本规则对照截取时，路线 C 进展到第 18 回合。随后真实试玩在第 21 回合发现未达标时灵梦错误否认有正式练习，第 22 回合训练后通过符卡声明，第 25 回合双方同意并正式结算了三轮切磋。真实存档的赛果与本页临时档的 HP 对照分别可查。[路线 C 逐回合原话](evidence/gensokyo-pack-playtest/turns-c.md)

## 可复现方法与结果

在仓库根目录运行：

```powershell
.\.runtime\venv313\Scripts\python.exe -m pytest `
  tests/api/test_gensokyo_world_pack.py::test_living_v4_registered_spell_card_contest_keeps_health_unchanged `
  tests/rules/test_combat_encounters.py::test_lethal_attack_ends_encounter_with_opt_in_protection_for_npcs_only `
  tests/content/test_gensokyo_living_v4.py::test_gensokyo_living_v4_promotes_all_active_canon_cast_to_core_with_full_personas -q
```

验证结果：`6 passed, 1 warning in 22.30s`。警告是 Starlette 对 `httpx` 测试客户端的弃用提示，不影响断言。

### 正式符卡对局

`test_living_v4_registered_spell_card_contest_keeps_health_unchanged` 会从 V4 包构建测试副本，并由 `tmp_path` 创建隔离应用数据库。测试把玩家和灵梦放到博丽神社，双方生命值都设为 1；玩家先通过已登记的符卡声明练习，再走正式对局 API：邀请、NPC 接受、三回合结算。

对局前后双方完整 `health` 组件相同：玩家 `1/1 → 1/1`，灵梦 `1/1 → 1/1`；没有生成 `combat_encounter`。测试同时确认灵梦的 `combat_death_protection_enabled` 为 `False`。这表明无伤来自正式对局的结算路径，而非灵梦的全局免死标记。

### 普通战斗

`test_lethal_attack_ends_encounter_with_opt_in_protection_for_npcs_only` 通过 `RuleEngine.evaluate` 直接执行普通攻击。四个参数组合都造成 6 点伤害，目标初始生命值为 6：

| 目标与保护设置 | HP 变化 | 结果 |
| --- | --- | --- |
| NPC，未设置保护 | `6 → 0` | 死亡，攻击命中 |
| NPC，显式关闭保护 | `6 → 0` | 死亡，攻击命中 |
| 玩家，保护开启 | `6 → 0` | 死亡；保护只适用于 NPC |
| NPC，显式开启保护 | `6 → 1` | 记录伤势并失去行动能力，不死亡 |

这是合成规则状态的普通战斗回归，不是把攻击提交到 C 档或 V4 场景 API。它验证普通攻击会按伤害和目标状态处理；显式 NPC 保护会把致命结果变为失能，不会把普通战斗变成无伤对局。

### V4 角色保护与对局定义

`test_gensokyo_living_v4_promotes_all_active_canon_cast_to_core_with_full_personas` 检查 V4 开局内所有已激活原作角色：其 simulation tier 是 `core`，但 `combat_death_protection_enabled` 均为 `False`，世界硬约束中也没有 `no_death`。同一断言检查博丽神社正式对局条款写明双方不造成伤害。核心人物层级不会给普通战斗附加全局免死；正式对局的无伤规则属于另一入口。

## 适用范围与局限

- API 对局测试基于 `scarlet-mist` 开局的测试包副本，并将双方移到神社、把 HP 设为 1、把声明技能调到可通过；它没有读取或修改正式 C 存档。
- 普通战斗测试是 `RuleEngine` 层的确定性合成用例，没有从 C 档发起普通攻击，也没有覆盖 V4 场景动作包装、生成式裁定或长期伤势恢复。
- 所以这里能确认两个规则入口的差异以及相应 HP 后果，不能替代 C 档真实模型试玩，也不能据此推断当前 C 存档中的玩家等级、伤势或遭遇状态。
- 测试通过仅证明列出的代码路径和断言成立；Starlette 弃用警告另行记录，不是战斗规则失败。
