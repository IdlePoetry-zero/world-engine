# 有预算上限的都市续跑

受限启动器只继续已有的 Modern City quiet 云端存档。它通过 `httpx` 的 provider transport 护栏拦截所有模型流量，仅允许官方 `deepseek-flash` 非流式文本请求发往 `https://api.deepseek.com/chat/completions`；其他 provider、模型、路径、流式或非文本请求都会在发送前被拒绝。

每个实际 HTTP 请求（包括每次重试）先在 SQLite 事务中原子预留费用。按官方峰时未命中缓存输入 ¥2/百万 tokens、输出 ¥8/百万 tokens 计价；预留输入按 1,048,576 tokens 计算，输出按请求声明的 `max_tokens` 计算，传输体还限制在 512 KiB 以内。5 元总额无法覆盖“完整上下文 + 384,000 输出 tokens”，该请求会在发出前被拒绝。价格来源和核对日也写在 SQLite 元数据中。官方价目：[DeepSeek API 定价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。

成功回执只在响应包含一致且处于预留范围内的 `prompt_tokens`、`completion_tokens` 和 `total_tokens` 时按全未命中输入价结算，并释放多余预留。网络异常、响应读取失败、缺用量、畸形用量或超出保留范围时，整笔预留永久记为 uncertain；不会自动退款或在重启时清除。SQLite 固定保存在 `.runtime/budgeted-retest/modern_city-deepseek-flash.sqlite3`，没有改额或重置选项。不要删除该账本；累计已结算费用与未决预留都计入 ¥5 上限。

在世界引擎仓库根目录，用项目 Python 运行下方命令。参数必须与已有证据中的开局、模式、时长一致；启动器不会新建世界或读取其他背景。它默认启用从创世重放、存储计时和源码锁定：

```powershell
& .runtime/venv313/Scripts/python.exe scripts/run-budgeted-autonomy-retest.py modern_city quiet <原时长秒数> --resume .runtime/autonomy-evidence/controlled-modern_city-quiet-<现有目录名>
```

若预留无法放进剩余余额，护栏会在发送前拒绝该 HTTP 尝试；启动器随后将当前工作暂停在该窗口的提交边界，不允许 verifier 把本地策略回退冒充云端进展。可用同一命令再次恢复；启动器会复用 SQLite 余额，不会恢复 uncertain 预留。一次未知结果可能因此提前耗尽可用预算，这是为保证不越过上限而设。启动器结束时会汇报结算、未决、拒绝请求数和账本余额。此命令会继续所选世界作业并追加其账本事件；实现和离线测试本身不发网络请求、不运行模拟。

离线验证命令：

```powershell
& .runtime/venv313/Scripts/python.exe -m pytest tests/scripts/test_budgeted_cloud_retest.py
```

这些测试仅使用假 transport 和临时 SQLite 文件，不访问 DeepSeek，也不改 `.runtime/autonomy-evidence`。
