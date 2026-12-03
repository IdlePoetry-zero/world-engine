# 万象世界引擎

设计基线为 1.0。当前版本可在本机启动并试玩。完整验收进度见 [需求与验收证据](docs/development/acceptance-matrix.md)。

时间推进、跨地点剧情与世界包复用的复现步骤见 [改造验收记录](docs/development/engine-improvement-acceptance.md)。

产品面向个人本地使用，以自然语言与 GM 沟通，支持多背景设定、自定义关键 NPC、完整 RPG 玩法和长期社会模拟。账号、多人协调及媒体扩展保留明确接口。所有玩法均在本次交付范围内，实施顺序不等于功能删减。

## 本地启动

macOS 和 Linux 可在项目虚拟环境中安装 `python -m pip install -e '.[desktop-keyring]'`，运行 `npm --prefix frontend ci`、`npm --prefix frontend run build`，再执行 `python -m world_engine.runtime`。请使用项目支持的 Python 3.12/3.13，并用 `python -c "import sqlite3; print(sqlite3.sqlite_version)"` 核对 SQLite 至少为 3.51.3。macOS 使用 Keychain，桌面 Linux 使用当前用户的 Secret Service 会话；无系统密钥服务时可为官方端点配置 `env:WORLD_ENGINE_DEEPSEEK_API_KEY`、`env:WORLD_ENGINE_OPENAI_API_KEY` 或 `env:WORLD_ENGINE_ANTHROPIC_API_KEY`。Windows 保持原生凭据管理器。[系统密钥后端说明](https://keyring.readthedocs.io/en/latest/)

第一次在 Windows 上运行时，请在项目根目录按步骤安装 Python 和前端依赖，再启动服务。[首次安装](docs/development/runtime.md#首次安装)

环境已就绪时，在项目根目录打开 PowerShell，运行下列命令并保持服务窗口打开。只有网页尚未构建或前端源码更新后才需重跑第一条。

```powershell
npm --prefix frontend run build
.\.runtime\venv313\Scripts\python.exe -m world_engine.runtime
```

打开 [本地世界引擎](http://127.0.0.1:8000)。模型连接、密钥和各任务使用的模型可在网页的「模型与运行」设置。默认世界库位于 `.data`，运行独立恢复副本时可通过 `--data-directory` 和 `--port` 指定实例。

想从幻想乡开始，可以在世界库的「推荐初始世界包」打开「幻想乡典藏版」，选择章节、玩家身份，再点击「开始游玩」。各章节有各自的历史、在场人物与来信，你可以介入异变，也可以自行旅行或在人里生活。[世界包说明](docs/development/gensokyo-living-v4-pack-guide.md) · [三条试玩路线与实际记录](docs/development/gensokyo-v4-playtest-report.md)

长期存档默认每累计 200 个事件，在完整命令提交时保存分支检查点。启动前可用环境变量 `WORLD_ENGINE_SNAPSHOT_INTERVAL` 调整间隔，设为 0 可关闭自动检查点。备份仍按原流程导出。[快照与恢复实测](docs/development/long-turn-performance-repair.md)

建档、模型设置、GM 模式、人物编辑、长行动、分支和备份恢复的操作步骤见 [本地用户操作指南](docs/development/user-guide.md)。

当前本机试玩验证覆盖已有存档加载、三背景建档和真实云端及本地模型接入。复杂指令授权和跨玩法后果的代表性实玩、NPC 一致性评分进度、常规读取和超长存档耗时均见[验收矩阵](docs/development/acceptance-matrix.md#交付判断中的关键证据)。

## 阅读顺序

| 文件 | 用途 |
| --- | --- |
| [产品需求](docs/01-PRD.md) | 产品范围、玩法、用户流程、页面和质量要求 |
| [架构设计与架构图](docs/02-architecture.md) | 模块边界、运行链路、部署、账号与插件架构 |
| [数据与接口规范](docs/03-contracts.md) | 数据对象、命令、事件、API、权限与版本规则 |
| [GM 与长期模拟](docs/04-simulation.md) | 输入意图、有限裁定、人物决策、600 年模拟设计 |
| [模型与运行后台](docs/05-model-operations.md) | 多模型、速度与深度、费用、观测、恢复及本机检查 |
| [开发与验收计划](docs/06-delivery-validation.md) | 工作包、依赖、追踪矩阵、测试方法与完成门槛 |
| [开源参考与设计决策](docs/07-research-decisions.md) | 12 个项目的借鉴点、来源及关键架构取舍 |

架构图可直接查看 [PNG 总览](docs/diagrams/architecture-overview.png) 或 [可编辑 SVG](docs/diagrams/architecture-overview.svg)。架构和模拟文档另含 5 张 Mermaid 图，独立源文件位于 docs/diagrams。

文档检查结果见 [设计资料检查记录](docs/08-design-review.md)。

## 已确定的产品边界

- 首版单人本地网页，持久化账号身份、世界成员与角色控制权接口。
- 云端 API 和 Ollama 均支持；云端基准模型为 deepseek-flash。密钥不进入此文档包。
- 人物关系、日常生活、探索调查、经营生存、势力政治、战斗成长均要求完整闭环。
- 自由输入先判断是在问 GM、讨论假设、扮演对话、执行行动还是编辑设定。
- 允许受限临时裁定，不允许模型绕过世界硬规则和资源账本。
- 设计容量为 24 个国家、24 个其他大型组织、32 名关键 NPC、240 名同时存续具名人物，长测方案为 600 年。本轮采用已有长期存档的实际连续审计区间。历史人物总数可随模拟增长。 [容量验收记录](docs/development/acceptance-matrix.md)
- 速度与深度分别设置；测试不设置用户费用或总时间预算上限，但具有取消、检查点和异常循环保护。

## 设计承诺和验证边界

状态一致性、权限和可恢复性是硬要求。自然语言体验、社会涌现和模型对秘密的处理需要实测评估，不以架构名称保证质量。600 年按分层事件模拟执行，不承诺逐秒模拟每个人的一生，也不把一段生成的历史摘要算作模拟通过。

账号登录界面、实时多人房间、语音和图片生成的完整产品实现不属于本次功能交付；其数据、协议及可执行契约测试属于本次交付。个人用户的本地身份、权限和数据隔离必须实现。

## 从场景开始游玩

幻想乡 1.10.0 通过「世界库 → 导入世界包」选择介入点。用 `scripts/build-gensokyo-reference.py --causal-world` 构建新开局的 ZIP。此前版本的存档可继续游玩。在建档时可自定姓名、描述和包内身份。想扮演无需普通食物的妖怪，可选择对应身份再导入。旅人和人里来客也可自由漫游、拜访或修习。铜钱用于交易，公共救济口粮由当地保管。 [更新日志](CHANGELOG.md)

在通用背景的新建世界界面，选择 2.18.0「各自的打算」可体验人物志趣、工坊制作与互助机会。进食和饮水取决于角色已登记的生理需求。已有的 2.17.0 开局仍可选择。观察或问 GM 保持世界时间。区域议题是否出现取决于暗骰和当前条件，角色自行选择响应方式。场景卡的地图和人物关系限于玩家角色可知的范围。世界设定页可验证作者提供的开局 JSON，并将核对过的版本导出为 ZIP 再交给世界库导入。

等候、长休息和世界推进会让有条件的 NPC 与机构行为沿同一世界时钟结算。观察与只读提问保持当前时间。「机构自治」设定版本包含依据人员和储备重新决定发展优先级的组织。 [自主世界验证](docs/development/autonomous-world-followup.md)

幻想乡 1.6.0 增加地区暗骰、组织议题和日常接触。地区发生了玩家当前可见的新情况时，场景卡会显示；NPC 私下交流继续使用各自的知情权限。世界包的生成频次、冷却和同时有效数量可以在建包时配置。 [自主社会模拟说明](docs/development/user-guide.md#自主社会模拟)

幻想乡 1.6.0 已完成真实云端模型参与的 360 世界日推进及创世重放。按月的互动、覆盖、耗时和费用见[周年验收报告](docs/development/autonomous-social-world-annual-acceptance.md)。

游玩页的场景卡显示当前地点、在场人物、可达路线和当前角色已知的机会。路线从卡片带入行程面板，核对路线与授权时间后提交。点击人物可准备要说的话，也可展开公开作息、与自己的约定和已获知的近况。日程描述通常安排，实际地点以世界当前状态为准。

在「行动」模式输入交易或面对面邀约，可以点「先核对交易或邀约」。如 GM 要求补充数量、总价或时段，输入补充内容后点「补充草稿」。核对后用「确认执行」，也可以取消。直接发送会走现有行动流程。向 GM 提问、编辑草稿和取消草稿都不推进世界。调查日志可复核观察和证词，再将结果加入私人案卷。长行动停下来时，可以从故事区的回执打开行动进度。

首次使用时仅连接本地服务。需要云模型时，在「模型与运行」核对目的地和可能发送的内容，再明确启用。世界备份恢复到最后提交的分支状态，本机对话、草稿与未完成作业需要另行保留或重新安排。 [本次优化方案](docs/development/gameplay-and-engine-optimization-2026-11-24.md)

## 当前外部条件

DeepSeek Flash 和本机 Ollama 已完成真实调用验证，具体用例和覆盖范围见 [开发状态](docs/development/status.md)。Ollama 从既有项目复用模型文件，在独立运行目录保存配置与日志，步骤见 [运行时记录](docs/development/runtime.md)。

NPC 人物一致性已用原有 90 条真实试演抽查。发现的事实与动机问题已修复并在对应案例复核。硬件、模型和长历史性能按实际测量记录。[交付验收矩阵](docs/development/acceptance-matrix.md)
