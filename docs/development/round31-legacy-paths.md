# 第 31 轮旧档路径核对：#14 与 #23

## 数据范围与判定口径

只读检查了关闭的 five-modern-stay 与 five-modern-away 两份 M1 存档，连接使用 SQLite URI mode=ro&immutable=1，运行时为 .runtime/venv313/Scripts/python.exe -B -X utf8。没有重放世界，也没有修改存档。事件序号和时刻均按各自 main 分支记录；T+ 是从世界起点起算的秒数，1 日为 86,400 秒。stay 停在 tick 604,800（T+7d），away 停在 tick 572,400（T+6d 15h）。

私事排程核对按 npc_social_request_review_schedule_id(world_id, recipient) 对每个请求收件人重算排程身份，并与存档中的 scheduled_event_id、排程 actor_id、social_request_id、social_request_revision 对照。两条分支的 26 个问句排程全部匹配；排程记录的请求修订均为 1，且每条分支中收件人不重复。所有实际答复事件的执行者都是该请求的收件人，答复后的请求修订为 2。expected_schedule_revision 是排程自身的修订号，与私事修订号不是同一个版本：存档中可见排程修订 1 与 3。

另用 npc_plan_review_schedule_id(world_id, recipient) 区分常规复审。下列 #14 失败事件的排程身份都匹配专用私事复审 ID，且同一收件人、同一时刻没有匹配常规复审 ID 的事件。#23 的岗位邀约后续复审则匹配常规复审 ID。

## #14 私人问题：真实终态

### M1-stay

13 个问题中 9 个已答，4 个被旧逻辑提前终结。已答项均由指定收件人答复，问题由修订 1 变为 2。

| 问句 → 答复 | 收件人 / 答复者 | 专用复审事件 |
| --- | --- | --- |
| 252 → 264 @ 234,000 | Andres Davis | 256（排程修订 1，ready） |
| 313 → 400 @ 313,200 | Beatriz Flores | 397（1，ready） |
| 346 → 383 @ 309,600 | Nadia Chen | 361、377（1、3，均 ready） |
| 420 → 427 @ 320,400 | Abena Flores | 424（1，ready） |
| 524 → 603 @ 396,000 | Camila Wilson | 576、597（1、3，均 ready） |
| 561 → 586 @ 396,000 | Amina Kaur | 579（1，ready） |
| 688 → 711 @ 482,400 | Andres Valdez | 704（1，ready） |
| 783 → 822 @ 568,800 | Abena Hughes | 809、819（1、3，均 ready） |
| 856 → 874 @ 576,000 | Abena Johnson | 861、868（1、3，均 ready） |

| 问句事件 / 时刻 | 请求者 → 收件人 | 终态与直接原因 | 关联复审 |
| --- | --- | --- | --- |
| 134 @ 140,400（T+1d 14:00） | Abena Parker → Adrian Hughes | unable_to_reply，问题修订 2，no_response_decision；期限 745,200，停点时未到 | 136 @ 140,400：model / invalid_npc_plan_steps，排程修订 1 |
| 173 @ 172,802（T+2d 00:00:02） | Adrian Lin → Dae Quinn | unable_to_reply，修订 2，no_response_decision；期限 777,602，未到 | 176 @ 172,802：model / invalid_npc_plan_steps，排程修订 1 |
| 570 @ 392,400（T+4d 13:00） | Beatriz Ito → Adrian Wilson | unable_to_reply，修订 2，no_response_decision；期限 1,004,400，未到 | 620 @ 399,600（T+4d 15:00）：model / invalid_npc_plan_steps，排程修订 1 |
| 723 @ 482,400（T+5d 14:00） | Amina Young → Adrian Ito | unable_to_reply，修订 2，no_response_decision；期限 1,087,200，未到 | 725 @ 482,400：model / invalid_npc_plan_steps，排程修订 1 |

这四条不是明确拒绝、主动延期或过期；存档的终态把无效计划步骤归成了 no_response_decision。期限均晚于分支停点。

### M1-away

13 个问题中 10 个已答，2 个被同一旧逻辑提前终结，另 1 个在停点仍等待处理。已答项同样都是收件人答复，修订 1 → 2。

| 问句 → 答复 | 收件人 / 答复者 | 专用复审事件 |
| --- | --- | --- |
| 140 → 148 @ 140,400 | Caleb Flores | 145（排程修订 1，ready） |
| 170 → 177 @ 147,600 | Adrian Hughes | 174（1，ready） |
| 209 → 217 @ 172,802 | Dae Quinn | 214（1，ready） |
| 272 → 293 @ 226,800 | Aiko Taylor | 290（1，ready） |
| 371 → 414 @ 309,600 | Beatriz Kaur | 409（1，ready） |
| 399 → 432 @ 309,600 | Nadia Chen | 406、426（1、3，均 ready） |
| 472 → 496 @ 320,400 | Abena Flores | 476、486（1、3，均 ready） |
| 671 → 678 @ 399,600 | Adrian Wilson | 675（1，ready） |
| 768 → 787 @ 482,400 | Adrian Ito | 780（1，ready） |
| 831 → 879 @ 568,800 | Mina Patel | 876（1，ready） |

| 问句事件 / 时刻 | 请求者 → 收件人 | 终态与直接原因 | 关联复审 |
| --- | --- | --- | --- |
| 356 @ 295,200（T+3d 10:00） | Amina Miller → Beatriz Flores | unable_to_reply，修订 2，no_response_decision；期限 918,000，未到 | 446、451 @ 313,200（T+3d 15:00）：同一专用排程的修订 1 为 ready，修订 3 为 model / invalid_npc_plan_steps |
| 631 @ 388,800（T+4d 12:00） | Amina Shah → Amina Kaur | unable_to_reply，修订 2，no_response_decision；期限 1,000,800，未到 | 644、649 @ 396,000（T+4d 14:00）：同一专用排程的修订 1 为 ready，修订 3 为 model / invalid_npc_plan_steps |
| 869 @ 565,200（T+6d 13:00） | Caleb Young → Adrian Evans | 停点时仍为 pending、修订 1；没有答复或失败终态 | 专用复审排程在 572,400（恰为停点）仍是 queued；没有复审事件。问题期限为 1,177,200 |

两条 unable_to_reply 都来自专用复审排程的后续无效计划，不能归为角色拒绝。最后一条的机会排程恰在 away 停点，存档不足以判断人物会如何选择。

## #23 机构邀约：逐笔链路

按 work_application_offer.offered_goal.id 连到最终个人目标，并检查所有 npc_plan_created / npc_plan_revised 事件与最终计划的目标引用。stay 的五个邀约目标均仍为 active、修订 1，且没有历史或最终计划引用它们。offer 后 2 秒发生的前四次个人复审，scheduled_event_id 都是常规 npc_plan_review_schedule_id，不是岗位专用唤醒；目标未被选中不能据此说成拒绝。

stay 档这五笔求职目标都是“仓储调度助理”，每班登记工资为 3 modern.credit、时段 3,600 秒：

| 邀约事件 / 时刻 | 机构 → 收件人 | 后续个人复审与结果 | 邀约目标终态 |
| --- | --- | --- | --- |
| 161 @ 172,800 | Port Union Freight Cooperative → Adrian Lin | 169 @ 172,802，常规排程修订 2，ready；计划 168 选 speak，没有该邀约目标 | active / 修订 1 |
| 444 @ 345,600 | Upper Valley Repair Bank → Milo Washington | 456 @ 345,602，常规排程修订 3，invalid / invalid_npc_plan_steps；无计划回执 | active / 修订 1 |
| 650 @ 432,000 | Harbor Mutual Aid Network → Beatriz Davis | 654 @ 432,002，常规排程修订 2，ready；计划 653 选 train，没有该邀约目标 | active / 修订 1 |
| 743 @ 518,400 | Highland Access Coalition → Beatriz Ito | 748 @ 518,402，常规排程修订 3，ready；计划 747 选 train，没有该邀约目标 | active / 修订 1 |
| 896 @ 604,800 | Old Town Tenants' Assembly → Andres Ortiz | 停点前没有个人复审；下一次常规复审 604,802 仍 queued，位于停点后 2 秒 | active / 修订 1 |

away 档在停点之前只有前四笔邀约（没有第五笔）。同四机构邀约目标也都仍 active / 修订 1，且没有计划引用：

| 邀约事件 / 时刻 | 机构 → 收件人 | 后续个人复审与结果 | 目标 |
| --- | --- | --- | --- |
| 197 @ 172,800 | Port Union Freight Cooperative → Adrian Lin | 205 @ 172,802，常规排程修订 2，ready；计划 204 选 speak | active |
| 509 @ 345,600 | Upper Valley Repair Bank → Milo Washington | 522 @ 345,602，常规排程修订 3，defer / npc_planning_defer；不是该岗位的明确拒绝或延期回执 | active |
| 712 @ 432,000 | Harbor Mutual Aid Network → Beatriz Davis | 716 @ 432,002，常规排程修订 2，ready；计划 715 选 train | active |
| 810 @ 518,400 | Highland Access Coalition → Beatriz Ito | 814 @ 518,402，常规排程修订 3，invalid / invalid_npc_plan_steps；无计划回执 | active |

stay 最终状态另有一个于事件 694、tick 478,800 建立的独立个人求职目标（Amina Nakamura）。它不是上述五条机构 work_application_offer 记录之一，因此没有并入机构邀约计数；若按“所有 active 求职目标”计数，stay 档会比五笔多一条。

## 局限

本核对只确认两个旧档已持久化的事件、排程、目标与计划引用关系，未重放世界。没有复制私信正文或模型决策原文，因此不能进一步解释人物的内心理由，也没有定位每个无效计划中的具体错误步骤。事件可证明的是：六条私事终态由技术性计划失败触发，五笔机构邀约没有被计划采纳；不能把这些技术故障或未触发的后续复审转述为角色拒绝。M1-away 的最后一个私人问题和 stay 的第五笔邀约都在停点留下未完成排程，停点之后的结果未知。
