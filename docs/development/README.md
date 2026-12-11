# 开发与试玩证据

每轮保留可独立理解的结论、复现入口、用量、失败样本与证据边界。完整的本地数据库、凭据、个人对白和未清洗请求留在受控的运行目录。提交前只导出合成测试世界中获准公开的最小记录。

本轮见 [GitHub #1–#10 改造、实测与界面截图](issues-01-10.md) 和 [七天预取基准](living-npc-prefetch-acceptance.md)。

## 离线核对

在仓库根目录运行 `.runtime/venv313/Scripts/python scripts/verify-milestone-evidence.py`。它逐份核对 [基准清单](evidence/milestones.json) 的 SHA-256，再复用原有回放程序检查创世状态、事件次序和终态哈希。普通 Git 检出即可核验九份基准。

- V3 保留都市、修行、空间站三个调优样本。
- V4 保留都市 65 日、叙事物件登记、普通节拍中的信件后续。
- 幻想乡典藏版保留 A、B、C 三条完整回放。
- [长期重访](long-life-and-return-playtest.md) 保留[逐分支对照](long-life-and-return-evidence.json)，它是玩家问答及精选事件摘录，不含完整创世存档，单独阅读。

单份重放仍可运行 `python scripts/replay-v3-evidence.py verify --input docs/development/evidence/living-world-v3/city-tuned.json.gz`。需要检查所有历史样本时先安装 Git LFS，运行 `git lfs pull`，再运行 `python scripts/verify-milestone-evidence.py --all`。其中的观察摘录和用量汇总只供查阅，不计入可重放样本数。

## 新增和归档

1. 开发过程默认写入 `.runtime/<主题>/<日期>/`。可公开的中间记录采用 `evidence/<版本>/<场景>-<路线>-<轮次>.json.gz`。单份压缩后建议控制在 2 MiB 内。超过时按独立可复核的存档窗口拆分。由根目录的 `.gitattributes` 送入 Git LFS，原有复测链接可继续按原路径使用。
2. 每个里程碑选 1–3 份能够独立重放的样本进入普通 Git，单份压缩上限 1 MiB。增加精确路径的 LFS 例外、更新清单和哈希并复跑核验。普通 JSON 汇总以 128 KiB 为目标。大段调试对话移入 LFS。报告链接应同时标注世界背景、时长、模型、限制和已知失败。
3. 发布前运行 `git lfs fsck`、检查 `git lfs status` 和无 LFS 依赖的基准核验。发布者须确保提交引用的 LFS 对象随 Git 推送上传。历史提交继续保留，归档只控制后续增长。
