# 如何核对和更新模型价格

适用于 #28，也适用于 #11、#12 和 #29 的费用核查。模型页和长行动面板都会按当前账号的已保存主路由、备用路由读取 `GET /api/v1/operations/prices`。修改模型后请先保存，再点“刷新价目”。读取只查本地。预览列出的是每百万文本词元的单价和账号可用预算，跨日行动实际请求数量取决于世界状态。

## 使用内置价格

2026 年 12 月 12 日核对的版本在 **2026 年 12 月 31 日 00:00 UTC** 失效。有效期左闭右开。价格到期、连接或模型不匹配、币种不符以及无法估算上界都会阻止严格预算下相关的外发。不限额模式没有这个承诺。已有流水保留原始价格和计价时间。其他域名即使兼容同一协议，也需要独立定价。

| 官方端点和计费说明 | 币种 | 输入 | 缓存输入 | 输出 |
|---|---|---:|---:|---:|
| [DeepSeek Flash](https://api-docs.deepseek.com/quick_start/pricing/) 平峰 | USD | 0.15 | 0.003 | 0.60 |
| 同一端点高峰 | USD | 0.30 | 0.006 | 1.20 |
| [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) 输入不超过 272,000 | USD | 0.10 | 0.01 | 0.50 |
| 同一模型输入超过 272,000 | USD | 0.20 | 0.02 | 0.75 |
| [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini) | USD | 0.40 | 0.10 | 1.60 |
| [GPT-4.1 nano](https://developers.openai.com/api/docs/models/gpt-4.1-nano) | USD | 0.10 | 0.025 | 0.40 |

GPT-6 Luna [默认缓存写入](https://developers.openai.com/api/docs/guides/prompt-caching) 每百万词元 0.125 美元，长输入为 0.25 美元。命中、写入、普通输入互斥。若回执不单列写入，未命中部分按较高费率预估。内置连接未请求延长缓存、区域处理或加速档。自定义卡可在同一单位下声明 `cache_write_rate`。

DeepSeek 仅绑定官方地址 `https://api.deepseek.com`，除 `deepseek-flash` 外还识别官方列出的两个历史入口和返回的版本名。这个有效期内周一至周五 UTC 01:00–04:00 和 06:00–10:00 按高峰费率，其余时间平峰。新版本要重新核对[法定假日](https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html)。OpenAI 兼容协议的内置卡只绑定 `https://api.openai.com/v1`。预留采用适用上限，结算根据实际回执输入长度和缓存量计算。

## 人民币账户或其他官方连接

确认自己服务商、实际扣款币种、模型名和官方定价后，在应用数据目录创建 UTF-8 文件 `model-prices.json`，本地默认位置为 `.data/model-prices.json`。按连接的 `provider_id`、协议、基址和模型名精确绑定。例中 `deepseek` 需替换为实际连接 ID。不要把 API 密钥写进价格文件。以下按 [DeepSeek 人民币价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/) 举例，采用峰值作为保守统一上限。需要精确平峰计价时应拆成相邻的价格时段。

```json
[
  {
    "provider_id": "deepseek",
    "kind": "deepseek",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-flash",
    "aliases": ["deepseek-v4.1-flash-1017", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"],
    "currency": "CNY",
    "effective_from": "2026-12-12T00:00:00Z",
    "expires_at": "2026-12-31T00:00:00Z",
    "input_rate": "2",
    "cached_rate": "0.04",
    "output_rate": "8",
    "source_url": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
  }
]
```

文件最大 1 MiB。字段必须完整，时间必须有时区，同一绑定的区间不得重叠。建议先在旁边写好新文件，再一次替换。启用自定义绑定会覆盖该绑定的整个内置时间轴，包含未生效区间和失效后的时间。每次请求重新读取。错误文件可能让所有动态价格失效，应先检查预览再发送。不要用相同名字为未确认的后端兜底。仅在确认新费率后添加后续区间。

## 如何看预留与核销

1. 严格预算按单个请求预留。模型、上下文、最大输出量、重试或改用备用模型都会影响下一次所需额度。剩余额度为正也可能不够下一笔。模型页列示的待核销请求需逐笔对照供应商回执。
2. 网络中断、模型返回名与价卡不匹配、无用量或超预留需查账，不能依据 NPC 沉默判断未收费。仍在实际发送窗口内的请求不能人工结清。对已过期的请求要保留核销依据。
3. 本轮双币种实测另有独立的发送前硬上限。它保留此前所有预留和历史估算，逐笔补足写入上界。新回执仅对明确命中量采用读取价，未命中部分一律按写入上界，DeepSeek 统一按非缓存峰值，拒绝把未知费用当作零。它不改玩家的账号预算。

## 浏览器检查环境

[第二次 Windows 检查](https://github.com/IdlePoetry-zero/world-engine/actions/runs/49023617740)已通过追问恢复场景，随后发现价目检查依赖开发机临时目录。现在从运行脚本的 Python 环境导入 Playwright，在仓库内自动建立临时工作目录并使用 Edge，结束后清理本次浏览器配置。价目、额度和核销检查使用隔离响应。本机 Edge 复测通过。
