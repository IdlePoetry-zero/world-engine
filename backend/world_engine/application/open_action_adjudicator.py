"""LLM-mediated decision & adjudication bridge for open world actions.

This module implements the "Thin Physics x Free LLM Brain" pattern:
1. Build a compact, strictly visibility-filtered context containing:
   - World background, calendar, and regional macro atmosphere (prosperity/order/tension/clocks/world scars)
   - Actor's stable personality, non-survival life pursuit, long/short-term goals, current mood & whim,
     recent action trail (anti-repetition), skills, attributes, needs, and real inventory
   - Explicit `survival_pressure_active` flag so money/food/water stay background constraints when safe
   - Co-located visible characters with BOTH social relationship labels (friend/colleague/family/partner/
     disliked/enemy) AND multi-dimensional scores
   - Local visible items & open narrative state tags
2. Let the LLM freely decide:
   - Player freeform actions (`adjudicate_player_action`: repair appliance, cook, host party, persuade...)
   - Spotlight key NPC autonomous actions (`propose_key_npc_action`)
   - Multi-NPC shared social scenes (`propose_group_scene_action`: 1 LLM call directing 2-6 people!)
3. Validate the returned proposal into a bounded `OpenActionIntent` ready for `RuleEngine.evaluate(...)`.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from world_engine.adapters.models import (
    ChatMessage,
    GenerationProfile,
    ModelRequest,
    RoleTask,
    SpeedProfile,
    TimeoutPolicy,
    TraceContext,
)
from world_engine.domain.components import (
    AttributesComponent,
    InventoryComponent,
    NarrativeArtifactComponent,
    NeedsComponent,
    NpcInnerStateComponent,
    OpenStateTagsComponent,
    PersonalityComponent,
    ProgressionComponent,
    SkillsComponent,
)
from world_engine.domain.artifacts import effective_artifact_location_id
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.async_letters import (
    known_letter_recipient_ids,
    letter_delivery_settings,
)
from world_engine.application.mail_context import (
    mail_check_opportunities,
    npc_private_letter_context,
    pending_mail_hints,
)
from world_engine.agents.knowledge import memory_perspective
from world_engine.application.npc_continuation_context import build_npc_continuation_context
from world_engine.domain.remote_contact import remote_contacts
from world_engine.domain.macro_evolution import MacroStateComponent, project_public_macro_state
from world_engine.domain.models import AccessScope, WorldEntity, WorldState
from world_engine.domain.open_actions import RELATION_LABEL_DISPLAY
from world_engine.domain.travel_journeys import active_travel_journey
from world_engine.domain.world_constraints import (
    applicable_constraints_for_actor,
    collect_upcoming_commitments,
)
from world_engine.rules.contracts import OpenActionIntent
from world_engine.domain.open_actions import OpenActionCategory


class OpenActionModels(Protocol):
    async def generate(self, scope: AccessScope, request: ModelRequest) -> Any: ...


class OpenActionAdjudicationEnvelope(BaseModel):
    """Structured LLM response: bounded open action, anchored travel outing, proactive interrupt, or refusal/deferral."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    decision: Literal["execute", "travel", "interrupt", "impossible", "defer"]
    reason: str = Field(min_length=1, max_length=600)
    intent: OpenActionIntent | None = None
    travel_destination_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    carried_rumor: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    carried_rumor_source_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    interrupt_at_tick: int | None = Field(default=None, exclude_if=lambda value: value is None)
    conflict_resolution: Literal["interrupt_before_completion", "proceed_and_settle_consequences"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


OPEN_ACTION_ADJUDICATION_SCHEMA = OpenActionAdjudicationEnvelope.model_json_schema()


class GroupSceneIntent(OpenActionIntent):
    """Full domain intent with a social-scene appropriate default category."""

    category: OpenActionCategory = "social_gathering"


class GroupSceneAdjudicationEnvelope(BaseModel):
    """Group-specific decision envelope retaining the full open-action intent."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    decision: Literal["execute", "travel", "interrupt", "impossible", "defer"]
    reason: str = Field(min_length=1, max_length=600)
    intent: GroupSceneIntent | None = None
    travel_destination_id: UUID | None = None
    carried_rumor: str | None = Field(default=None, min_length=1, max_length=240)
    carried_rumor_source_id: UUID | None = None
    interrupt_at_tick: int | None = None
    conflict_resolution: Literal["interrupt_before_completion", "proceed_and_settle_consequences"] | None = None

    @model_validator(mode="after")
    def require_intent_for_execution(self) -> GroupSceneAdjudicationEnvelope:
        if (self.decision == "execute") != (self.intent is not None):
            raise ValueError("execute requires an intent; other decisions omit it")
        return self


GROUP_SCENE_ADJUDICATION_SCHEMA = GroupSceneAdjudicationEnvelope.model_json_schema()

_OPEN_ACTION_NPC_TIMEOUT = TimeoutPolicy(
    connect_seconds=10.0,
    read_seconds=45.0,
    write_seconds=20.0,
    pool_seconds=10.0,
    deadline_seconds=60.0,
)
_OPEN_ACTION_GROUP_TIMEOUT = TimeoutPolicy(
    connect_seconds=10.0,
    read_seconds=55.0,
    write_seconds=20.0,
    pool_seconds=10.0,
    deadline_seconds=70.0,
)

_EFFECT_GUIDANCE = (
    "仅输出当前分支必需的 schema 字段。不要输出可选空字段、占位字段或带 placeholder 后缀的键。"
    "对每个结果分支，仅列实际产生的效果，独处或旁观不应凭空改变关系。"
    "relation_shifts 与 relation_labels 的 target_id 必须已列在 participant_ids；后者只能列在场且主动参与的人。"
    "引擎标签用简短 ASCII 标识（例如 observed），中文叙事写在 action_summary 或 witness_memory。"
    "若结果确实回应了 actor.inner_state.due_echoes 中的未了事项，在该结果分支原样复制 settled_echo_id，并用 echo_settlement 交代结果；尚未解决就继续保留。"
    "回响属于 execute 的 intent.on_success、on_partial 或 on_failure。travel 只代表出发，抵达办妥后才可在新的行动中结案。"
    "echo_seed 的正文键是 seed_note，所有语言使用同一键。"
    "没有实际材料、见证或交接记录时，不凭叙述创造物品或事后结果。"
    "private_letters 只含自己的往来信件；投给你的未读来信在私人上下文中只显示信封信息，只有明确阅读后才会在后续回合出现正文。"
    "can_pickup=true 只表示当前地点有一封封好的信可领取；领取、阅读、回信是不同选择，均可搁置。"
    "mail_check_opportunities 只来自自己以前写出的本地信；它表示可选的地址核对机会，reply_status=unknown_until_checked，不能推断或声称已有回信。"
    "pending_mail_hint 是给你个人的可选提醒。own_older_local_letter 只说明你曾在此寄信，不能推断已有回信。"
    "addressed_pickup_notice 是收信点给你的待取通知，不代表已领取。recipient_private_delivery_notice 指你曾收下未读的信封。"
    "不能由提示猜测寄件人、正文或回信关系。不要向旁人透露提示，也不要强迫改行程。"
    "选择是否查看时结合本人动机、当下任务、已有日常行程和当前可走路线；可以等候、忙别的事或不去，不能为了信件强行离开眼前事务。"
    "制成可辨认实物时，在实际制成的结果分支用 create_artifact；当面交接既有实物用 transfer_artifact。"
    "inventory 是账面持有量；若另列 consumable_inventory，resource_costs 只能使用其中实际可消耗的数量。"
    "先看 recent_memories 中哪些结论已经办结，也看其他人在你面前完成了什么。"
    "若一条已有经历实际影响这次选择，在 intent.basis_memory_ids 中原样引用其 memory_id，至多四条；无关就省略。"
    "旧记录 summary_role=proposal_only 时 summary 只用于辨认曾经的意图，不能当作做成的证据。结果以 claim、action_outcome 及凭据为准。"
    "material_receipts 只证明那时的物件去向，当前以眼前已核对的持有者为准。"
    "未使用实物原语时不能叙述已交接唯一物件；行动摘要只写打算，witness_memory 只写所选结果实际见到的事。"
    "可基于这些结论办下一件事、离开现场或转向别的兴趣。把同一件材料重新摆开、换措辞或换人追问，不能算新证据。"
    "单次问答、确认分工、递交前的准备，只写 witness_memory 或留下待办。"
    "阶段回忆录 inscribe_chapter_memory 用来压缩已经结束的一段经历：先查旧章和有日期的不同经历，"
    "只有能说清这段经历从什么处境走到什么不同的处境，才写一句；不要把上一章换词重写。"
)


_PLAYER_ADJUDICATOR_SYSTEM_PROMPT = (
    "你是世界引擎的通用动作裁定官（Thin Physics × Free LLM Brain）。\n"
    "玩家希望执行一个超出固定模板函数的自由动作（例如修理家电、做饭、举办聚会、读书会、即兴交涉或手艺制作）。\n"
    "请你严格基于给定的世界背景、世界铁律（world_constraints，若存在则最高优先级不得违背）、区域氛围、当前地点、角色真实属性/技能/库存、在场人物（含多维关系与身份标签）与可见物品状态：\n"
    "1. 若该动作违背世界观硬设定（如无魔世界施法）、违背 world_constraints 或客观不可能，返回 decision='impossible' 并用世界内语气说明原因；\n"
    "2. 若合理可行，返回 decision='execute'，并将动作映射到有界的 OpenActionIntent 原语组合：\n"
    "   - 仅使用上下文中真实存在的实体 UUID、资源 ID 与技能 ID，绝不虚构不存在的物品或远方人物；\n"
    "   - 为 on_success / on_partial / on_failure 分别设计合乎情理的有限后果（状态标签、需求变化、关系维度与标签跃迁、技能经验、同场目击记忆与情绪更新）。\n"
    "3. 主动打断与日程冲突裁决：若玩家计划跨越一段时间（如“七天后去找 XX”），而 upcoming_commitments 中存在更早的会面约定、承诺截止或到期回响（如三天后与 YY 的会面），"
    "请你结合情理与紧迫性自主判断：\n"
    "   - 若应当中途打断（提醒/突发登门/会面节点把玩家拉停），返回 decision='interrupt'，填写对应的 interrupt_at_tick 与 conflict_resolution='interrupt_before_completion'；\n"
    "   - 若允许玩家按原计划推进并在途中/事后结算违约后果（只在将来到期时按实际状态判断，当前结果分支不得提前扣好感或写失约记忆），返回 decision='execute' 并填写 conflict_resolution='proceed_and_settle_consequences'。"
    + _EFFECT_GUIDANCE
)

_KEY_NPC_DECISION_SYSTEM_PROMPT = (
    "你是世界引擎的关键人物自主决策导演。\n"
    "请像写一个有血有肉的真实人那样思考与行动，避免客服腔、播音腔或公文汇报体；允许犹豫、偏见、好奇、八卦、惦记或一时兴起。\n"
    "【最高优先级】若上下文中存在 world_constraints（世界铁律），必须严格遵守，严禁提出违背铁律的行动或关系变化。\n"
    "请综合以下维度，完全以该角色真实的人格与处境出发，自由决定他/她接下来最想做的一件具体而有生活感的事：\n"
    "1. 稳定底色（性格/价值观）+ 长期愿景（life_pursuit）+ 人生刻痕（core_memories）+ 现有目标（goals）+ 当下情绪、念头与到期回响（due_echoes）；\n"
    "2. 外部环境（地区繁荣/治安/张力、正在发酵的进程钟、世界伤痕、当下世界脉动 active_pulses、本地流言 local_rumors、在场人物及其声望与关系标签、社会张力 social_tensions）；\n"
    "3. 锚点与出行意识：若角色存在生活锚点（home_location）且当前处于外出状态（currently_at_home=false），"
    "办完眼前的探望/查看/琐事后应自然记挂着返回锚点或去往下一站，而不是无故永久滞留外地；"
    "当确有充分理由前往相连地点（探望亲友、查看流言、办事或返回锚点）时，可返回 decision='travel' 并从 location.connected_places 中选择真实存在的 travel_destination_id，"
    "同时只有在 location.macro_atmosphere.carried_rumor_sources 中找到可核实的公开来源时，才可填写 carried_rumor 和对应 carried_rumor_source_id；"
    "必须原样照录该来源，不得补充私下记忆、猜测或新细节。没有这样的来源就省略两项；\n"
    "4. 推演档位与自然寿限：一档关键人物（core）不因偶然杂事轻易退场，但仍尊重本世界观的自然寿限（例如现代社会高龄百岁仍可自然老去，除非 world_constraints 显式禁止）；\n"
    "5. 重要原则：金钱、食物、饮水只是维持生活的媒介和手段。当 survival_pressure_active 为 false 时，"
    "不要让角色围绕柴米油盐或钱打转，请优先围绕他/她的自由、情感、友情、好奇心、技艺追求、爱好、八卦或社交聚会展开行动；\n"
    "6. 先读 recent_memories：这里只包含当前角色本人持有或记录的可见记忆；只有有据的 own_action 是本人行动，witnessed_action 是目击别人，heard_words 只证明听过，closure_note 是同源办结摘要。按 source_action_id 合并同一件事，按 action_outcome 区分成败，summary 中的打算不能当成结果，"
    "action_outcome 是成功、部分或失败（旧记忆可能缺失），tick 是发生时刻。对照同一对象和问题；若已得到明确相同答案，"
    "除非有新证据、新来源、关键情况变化或有实际后果的核实目的，否则不要重问，也不要只换询问对象。确需复核时，action_summary 要说清新理由和待核差异；"
    "否则转做其他有意义的事、求助或暂缓。若出现 routine_rut_hint，或最近 2–3 次行动已集中围绕同一人/同一物件展开，先查本人回执；若已有结论而缺乏新证据或新的核实目的，可换生活重心——转向其他爱好、换位搭档闲聊、回应当前 active_pulses/local_rumors 带来的新话题或外出换换环境。也要结合 recent_action_tags、成长里程碑与当事人的实际需求，判断习惯是否仍有意义。\n"
    "7. 关系、流言与口碑联动：愉快共处可让熟人升格为好友/挚友/暧昧对象，冒犯或利益冲突也可演变为看不顺眼/竞争对手/仇敌（可通过 relation_labels 表达）。家人标签只表达当事人的看法；伴侣身份需要双方已同意，禁止替玩家决定其对别人的看法。"
    "当本地出现新的 local_rumors（含外地旅人带来的传闻）或同场人物带有 public_reputation 时，陌生人或街坊可自然据此议论、带着自己的性格与猜测通过 rumor_seed 留下一条主观转述的新谈资，或据此在 relation_shifts / relation_labels 中重估对当事人的态度。\n"
    "8. 叙事接力与长期沉淀字段：\n"
    "   - echo_seed（日常鼓励使用）：当这次互动或探索留下未完的约定、待查的线索、待还的人情、约定好的下次碰面或未解的心结时，顺手埋下一枚延时回响，让后续故事自然接力；若这次行动确实了结一项到期回响，可在对应结果分支配对填写 settled_echo_id 与一句 echo_settlement，这是可选项，不必回应其他回响。\n"
    "   - rumor_seed：当同场举动或议论自然会在当地引出一条流言或主观转述谈资时填写；\n"
    "   - reputation_tag：当角色真正完成拿手活、赢得旁人称赞或留下鲜明公众印象时，可顺手记一句简短口碑标签；\n"
    "   - inscribe_chapter_memory（阶段回忆录）：当一段跨数周或跨月的经历/调查告一段落时，用一句话压缩存档，防止长期失忆；\n"
    "   - create_artifact / transfer_artifact（唯一叙事物件）：当角色真实绘出路线图、冲印底片或把随身信物交给同场人物时使用。私信走 leave_note / letter_action，物件描述、旁观记忆、公开流言均不可透露正文或其转述；\n"
    "   - leave_note（异步写信）：只能填 known_letter_recipients 中的人物 UUID。信件依照 letter_delivery_rules 送达；本地取信信件先留在指定地点，收件人实际到场后才进入收件箱，不得把字条直接塞进不在场人物的 inbox；同地出现的未递达信可用 letter_action.operation=pickup 领取，已递达信可用 operation=read 阅读，或用 reply 写一封按同一投递规则递送的回信。\n"
    "   - private_letters 中发给你的未读来信只显示信封与寄信人，不显示正文；can_read=true 表示你可以选择 operation=read，读取后在后续自主回合才会得到正文。can_pickup=true 表示你目前就在待领取信件所在地点，可以选择 operation=pickup；也可以先搁置。不要根据未读信封猜正文或替自己作出回信承诺。\n"
    "   - 你自己写出的本地信会显示原文和原信的已知取信地点。reply_received=false 只表示回信尚未递达到你手中，不代表没有人回信；mail_check_opportunities 给出原信取信地点作为一个可选探询点，以及仅沿本人已知/日常会去地点计算的路线下一段。仅当符合自己的安排或动机时才查看，可忙于其他事情、暂不查看或不追问；不得暗示那里确有回信。\n"
    "   - inscribe_core_memory / evolved_life_pursuit（稀缺克制）：仅在真正留下心理刻痕或人生追求发生真实转向时填写，不必强行戏剧化。\n"
    "若决定行动，返回 decision='execute' 并填写 OpenActionIntent（顺手更新 resulting_mood 与 resulting_whim）；若顺理成章暂缓，返回 decision='defer'。\n"
    "若输入包含 continuation_context，它只记录本人目标当前条件、本人计划中已实际走过的步骤、未执行/受阻步骤，以及本人可知的关系与组织处境。按当前已核验结果区分实质进展和准备步骤；conditions_truncated=true 时未列条件的状态未知。可以接着办、换事情、等待或暂缓。关系承诺与组织成员/职务/本地公开动向只是自愿权衡的处境，不是必须推动的剧情或行动。\n"
    "严格遵守：只引用上下文中真实存在的本地实体 UUID、技能 ID 与资源 ID。"
    + _EFFECT_GUIDANCE
)

_GROUP_SCENE_DIRECTOR_SYSTEM_PROMPT = (
    "你是世界引擎的群体生活场景导演（Shared Social Scene Director）。\n"
    "输出必须包含 decision 与非空简短 reason；decision='execute' 时必须包含 intent，其他决策省略 intent。省略未发生的可选效果，不输出空占位字段。\n"
    "请让互动带着真实的人间烟火与性格棱角，避免机械寒暄或官方播报语气。\n"
    "【最高优先级】若上下文存在 world_constraints（世界铁律），必须严格遵守，严禁违背。\n"
    "当前有多名角色身处同一地点。请基于世界背景、区域氛围（含当下脉动 active_pulses 与本地流言 local_rumors）、"
    "主发起人与在场参与者的性格、声望、关系标签、社会张力、到期回响、情绪与目标，"
    "判断发起人现在想做什么，在场者是否有理由回应；若互动，可以合作、吐槽、拒绝或另有打算。\n"
    "发起人的 recent_memories 只包含发起人本人持有或记录的可见记忆：own_action 是本人行动，witnessed_action 是目击别人，heard_words 只证明听过，closure_note 是同源办结摘要。只按有来源的实际结果回顾，勿从打算或转述推出他人已行动，"
    "action_outcome 是成功、部分或失败（旧记忆可能缺失），tick 是发生时刻；co_located_people 不提供他人的私人记忆，不要替他们虚构已知信息。"
    "若输入包含 continuation_context，它只属于发起人本人；它与其他在场者的私人目标、计划或关系无关。可让发起人结合已核验进度和自身关系/组织处境选择继续、换话题、做别的事或暂缓，不得要求其他参与者按发起人的计划行动。"
    "若同一对象和问题已有明确相同答案，除非有新证据、新来源、关键情况变化或有实际后果的核实目的，不要重问，也不要只换另一个人套问。"
    "确需复核时，action_summary 要说清新理由和待核差异；若出现 routine_rut_hint 或近几次互动已围绕同一话题/搭档打转，先核对已有结论，若这次无新依据或不同目标，可切换新话题、换位搭档、议论当地 active_pulses/local_rumors 或暂缓。\n"
    "同地仅代表有机会：发起人也可以拒绝聚会、休息、做自己的事或暂缓；这时返回 decision='defer' 和简短 reason，不要生成 intent。若自己的追求或处境更适合独自行动，可返回没有参加者的个人行动。"
    "若要亲自前往别处，选择 decision='travel' 并原样复制 connected_places 中的目的地 ID；若行动确实不可能才选择 impossible。"
    "说要出门只是一项邀约，execute 的描述不能把任何人直接移到异地；同行者各自决定。"
    "若上次已经约好去现场且条件仍然具备，可考虑这次实际动身，不必反复提出同一邀约。"
    "确实想发起互动时，返回 decision='execute' 的 OpenActionIntent；群体活动默认 category='social_gathering'，仅在其他类别更贴切时调整，"
    "把真实参与互动的同地人物填入 participant_ids，需要、关系、称呼或心境确有变化时才提出相应后果；只向实际目击者留下记忆。"
    "当场有人谈及本地 local_rumors 或留意到他人的 public_reputation 时，可自然据此重估关系（relation_shifts/relation_labels）或通过 rumor_seed 留下带着个人口吻的转述新传闻。"
    "若互动留下未完的约定、悬念、人情或待办，顺手填写 echo_seed 让故事在日后接力；确有鲜明印象或刻骨转折时可填写 reputation_tag / inscribe_core_memory。\n"
    "严格遵守：仅引用上下文中真实存在的同地实体 UUID 与库存资源，绝不虚构远方人物或不存在的物资。"
    + _EFFECT_GUIDANCE
)


def _detect_recent_rut(recent_action_tags: list[str]) -> str | None:
    """Detect when an NPC's last 2-3 actions cluster tightly on the same category/topic."""
    if len(recent_action_tags) < 2:
        return None
    tail = recent_action_tags[-3:]
    prev_text = tail[-2].split(":", 1)[-1]
    curr_text = tail[-1].split(":", 1)[-1]
    prev_bigrams = {prev_text[i : i + 2] for i in range(max(0, len(prev_text) - 1))}
    curr_bigrams = {curr_text[i : i + 2] for i in range(max(0, len(curr_text) - 1))}
    if prev_bigrams and curr_bigrams:
        overlap = len(prev_bigrams & curr_bigrams) / min(len(prev_bigrams), len(curr_bigrams))
        if overlap >= 0.45:
            return "最近两次行动的话题或对象高度重合，若原事项已有眉目，请自然转向其他爱好、新话题或另一位在场人物。"
    return None


def build_open_action_context(state: WorldState, actor_id: UUID) -> dict[str, Any]:
    """Assemble a compact, strictly visibility-safe context for LLM decision/adjudication."""
    actor = state.entities.get(actor_id)
    if actor is None:
        raise ValueError(f"Unknown actor {actor_id}")
    location = state.entities.get(actor.location_id) if actor.location_id is not None else None

    inventory_balances: dict[str, str] = {}
    consumption_sinks = set()
    for account in state.resources.values():
        if account.owner_id == actor.id and account.account_type == "holder" and account.balance > 0:
            inventory_balances[account.resource_id] = str(account.balance)
        elif account.account_type == "consumption_sink":
            consumption_sinks.add(account.resource_id)
    available_lots = {}
    if inventory_balances:
        inventory = InventoryComponent.model_validate(actor.components.get("inventory", {}))
        for lot in inventory.lots:
            if lot.resource_id in consumption_sinks and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick):
                available_lots[lot.resource_id] = available_lots.get(lot.resource_id, 0) + lot.quantity
    spendable = {key: str(amount) for key, amount in available_lots.items() if key in inventory_balances}

    skills_summary: dict[str, str] = {}
    if actor.components.get("skills") is not None:
        try:
            skills = SkillsComponent.model_validate(actor.components["skills"])
            skills_summary = {k: str(v.level) for k, v in skills.skills.items()}
        except Exception:
            pass

    attributes_summary: dict[str, Any] = {}
    if actor.components.get("attributes") is not None:
        try:
            attributes_summary = AttributesComponent.model_validate(
                actor.components["attributes"],
            ).model_dump(mode="json")["values"]
        except Exception:
            pass

    needs_summary: dict[str, int] = {}
    need_pressures = []
    survival_pressure_active = False
    if actor.components.get("needs") is not None:
        try:
            needs = NeedsComponent.model_validate(actor.components["needs"])
            for key, val in ((name, getattr(needs, name)) for name in type(needs).model_fields if name != "custom"):
                if val is not None:
                    needs_summary[key] = val.value
                    if val.value <= val.critical_below:
                        need_pressures.append(key)
                    if key in {"food", "water"} and val.value <= val.critical_below + 10:
                        survival_pressure_active = True
            for key, val in needs.custom.items():
                needs_summary[f"custom.{key}"] = val.value
                if val.value <= val.critical_below:
                    need_pressures.append(f"custom.{key}")
        except Exception:
            pass

    personality_summary: dict[str, Any] = {}
    progression = None
    if actor.components.get("progression") is not None:
        trained = ProgressionComponent.model_validate(actor.components["progression"])
        progression = {"level": trained.level, "experience": trained.experience,
                       "next_threshold": trained.next_threshold, "milestones": trained.milestones[-8:]}
    if actor.components.get("personality") is not None:
        try:
            personality_summary = PersonalityComponent.model_validate(
                actor.components["personality"],
            ).model_dump(mode="json")
        except Exception:
            pass

    inner_state_summary: dict[str, Any] = {
        "mood": "平静",
        "active_whim": "",
        "life_pursuit": "",
        "recent_action_tags": [],
    }
    if actor.components.get("inner_state") is not None:
        try:
            inner = NpcInnerStateComponent.model_validate(actor.components["inner_state"])
            inner_state_summary = {
                "mood": inner.mood,
                "active_whim": inner.active_whim,
                "life_pursuit": inner.life_pursuit,
                "recent_action_tags": list(inner.recent_action_tags),
            }
            if inner.chapter_memories:
                inner_state_summary["chapter_memories"] = list(inner.chapter_memories)
            if inner.core_memories:
                inner_state_summary["core_memories"] = list(inner.core_memories)
            if inner.public_reputation:
                inner_state_summary["public_reputation"] = list(inner.public_reputation)
            unread_notes = [
                {
                    "note_id": str(note.note_id),
                    "sender_id": str(note.sender_id),
                    "sender_name": note.sender_name,
                    "text": note.text,
                    "sent_tick": note.sent_tick,
                }
                for note in inner.inbox_notes
                if not note.read
            ]
            if unread_notes:
                inner_state_summary["unread_notes"] = unread_notes
            if inner.simulation_tier != "background":
                inner_state_summary["simulation_tier"] = inner.simulation_tier
            if inner.home_location_id is not None:
                home_place = state.entities.get(inner.home_location_id)
                if home_place is not None and home_place.status == "active":
                    inner_state_summary["home_location"] = {
                        "id": str(home_place.id),
                        "name": home_place.name or str(home_place.id),
                        "currently_at_home": actor.location_id == home_place.id,
                    }
            due_echoes = [
                {
                    "echo_id": str(echo.echo_id),
                    "initiator_id": str(echo.initiator_id),
                    "seed_note": echo.seed_note,
                }
                for echo in inner.pending_echoes
                if echo.target_id == actor.id
                and echo.trigger_after_tick <= state.current_tick < echo.expires_tick
            ]
            if due_echoes:
                inner_state_summary["due_echoes"] = due_echoes
            upcoming = [
                {"seed_note": echo.seed_note, "trigger_after_tick": echo.trigger_after_tick}
                for echo in inner.pending_echoes
                if echo.target_id == actor.id and state.current_tick < echo.trigger_after_tick
            ]
            if upcoming:
                inner_state_summary["upcoming_reminders"] = upcoming[:4]
            rut_hint = _detect_recent_rut(list(inner.recent_action_tags))
            if rut_hint is not None:
                inner_state_summary["routine_rut_hint"] = rut_hint
        except Exception:
            pass

    active_goals = [
        {
            "id": str(g.id),
            "title": g.title,
            "priority": g.priority,
            "deadline_tick": g.deadline,
            "progress": g.progress,
        }
        for g in state.goals
        if g.owner_id == actor.id and g.status == "active"
    ][:6]

    def _tags(entity: WorldEntity) -> list[str]:
        raw = entity.components.get("open_state_tags")
        if raw is None:
            return []
        try:
            component = OpenStateTagsComponent.model_validate(raw)
            return component.visible_tags(actor.id)
        except Exception:
            return []

    macro_atmosphere: dict[str, Any] | None = None
    public_macro = None
    if (
        location is not None
        and active_travel_journey(state, actor.id) is None
        and entity_visible_to_actor(state, actor.id, location.id)
    ):
        public_macro = project_public_macro_state(
            location.components.get("macro_state"),
            current_tick=state.current_tick,
        )
    if public_macro is not None:
        macro_atmosphere = {
            **{
                key: public_macro[key]
                for key in ("prosperity", "order", "tension", "cultural_shift")
                if key in public_macro
            },
            "active_clocks": public_macro["clocks"],
            "world_scars": [
                {"title": scar["title"], "summary": scar["summary"]}
                for scar in public_macro["world_scars"]
            ],
        }
        if public_macro.get("active_pulses"):
            macro_atmosphere["active_pulses"] = [
                {
                    "text": pulse["text"],
                    **({"mood_hint": pulse["mood_hint"]} if pulse.get("mood_hint") else {}),
                }
                for pulse in public_macro["active_pulses"]
            ]
        if public_macro.get("local_rumors"):
            macro_atmosphere["local_rumors"] = [
                rumor["text"] for rumor in public_macro["local_rumors"]
            ]
            try:
                macro_state = MacroStateComponent.model_validate(location.components.get("macro_state", {}))
            except (TypeError, ValueError):
                macro_state = None
            if macro_state is not None:
                visible_rumor_ids = {UUID(str(rumor["rumor_id"])) for rumor in public_macro["local_rumors"]}
                macro_atmosphere["carried_rumor_sources"] = [
                    {"source_id": str(rumor.rumor_id), "text": rumor.text}
                    for rumor in macro_state.local_rumors
                    if rumor.rumor_id in visible_rumor_ids
                    and rumor.rumor_id in macro_state.public_rumor_ids
                    and rumor.updated_tick <= state.current_tick
                ]
        if public_macro.get("org_stances"):
            macro_atmosphere["org_stances"] = [
                {key: stance[key] for key in ("org_name", "summary", "organization_id", "related_clock_id") if key in stance}
                for stance in public_macro["org_stances"]
            ]

    local_people: list[dict[str, Any]] = []
    local_items: list[dict[str, Any]] = []
    for entity in state.entities.values():
        if entity.id == actor.id or entity.status != "active":
            continue
        raw_artifact = entity.components.get("narrative_artifact")
        try:
            artifact_state = (
                NarrativeArtifactComponent.model_validate(raw_artifact)
                if raw_artifact is not None else None
            )
        except Exception:
            artifact_state = None
        carried_by_actor = artifact_state is not None and artifact_state.holder_id == actor.id
        effective_location_id = (
            effective_artifact_location_id(state.entities, entity)
            if artifact_state is not None else entity.location_id
        )
        if entity.kind in {"character", "person"}:
            if location is None or entity.location_id != location.id:
                continue
        elif not carried_by_actor and (location is None or effective_location_id != location.id):
            continue
        if not entity_visible_to_actor(state, actor.id, entity.id):
            continue
        entry: dict[str, Any] = {
            "id": str(entity.id),
            "name": entity.name or str(entity.id),
            "kind": entity.kind,
            "public_role": entity.components.get("public_role"),
            "public_description": entity.components.get("public_description"),
            "state_tags": _tags(entity),
        }
        if entity.kind in {"character", "person"}:
            rel = next(
                (r for r in state.relations if r.from_id == actor.id and r.to_id == entity.id
                 and r.visibility.policy != "author_only"
                 and (r.visibility.policy != "subject_ids" or actor.id in r.visibility.subject_ids)),
                None,
            )
            if rel is not None:
                entry["relation_label"] = rel.label or "acquaintance"
                entry["relation_label_zh"] = RELATION_LABEL_DISPLAY.get(rel.label, rel.label or "熟人")
                entry["relation_towards_other"] = {k: str(v) for k, v in rel.dimensions.items()}
            else:
                entry["relation_label"] = "stranger"
                entry["relation_label_zh"] = "陌生人"
            participant_rules = [
                rule.text for rule in applicable_constraints_for_actor(state, entity.id)
                if rule.scope != "global"
            ]
            if participant_rules:
                entry["world_constraints"] = participant_rules
            raw_other_inner = entity.components.get("inner_state")
            if raw_other_inner is not None:
                try:
                    other_inner = NpcInnerStateComponent.model_validate(raw_other_inner)
                    if other_inner.public_reputation:
                        entry["public_reputation"] = list(other_inner.public_reputation)
                except Exception:
                    pass
            local_people.append(entry)
        else:
            if artifact_state is not None:
                holder_id = str(artifact_state.holder_id)
                entry["holder_id"] = holder_id
                holder_entity = state.entities.get(artifact_state.holder_id)
                if holder_entity is not None and entity_visible_to_actor(state, actor.id, holder_entity.id):
                    entry["holder_name"] = holder_entity.name or holder_id
            local_items.append(entry)

    from world_engine.domain.action_evidence import can_recall

    recent_memories: list[dict[str, Any]] = []
    visible_memories = sorted(
        (rec for rec in state.knowledge if can_recall(rec, actor.id, state.current_tick)),
        key=lambda rec: (rec.received_tick, str(rec.id)),
    )[-8:]
    for rec in visible_memories:
        memory: dict[str, Any] = {
            "memory_id": str(rec.id),
            "summary": rec.summary or rec.claim[:120],
            **({"summary_role": "proposal_only"} if rec.action_outcome and rec.summary != rec.claim[:240] else {}),
            "claim": rec.claim,
            "kind": rec.kind,
            "tick": rec.received_tick,
            **memory_perspective(rec, actor.id),
        }
        if rec.action_outcome is not None:
            memory["action_outcome"] = rec.action_outcome
            memory["material_receipts"] = [row.model_dump(mode="json") for row in rec.material_receipts]
        recent_memories.append(memory)

    day_seconds = max(1, state.calendar.day_seconds)
    notable_labels = {"family", "partner", "close_friend", "friend", "rival", "enemy"}
    social_tensions: list[dict[str, Any]] = []
    for rel in state.relations:
        if (
            rel.from_id != actor.id
            or rel.label not in notable_labels
            or rel.visibility.policy == "author_only"
            or (rel.visibility.policy == "subject_ids" and actor.id not in rel.visibility.subject_ids)
        ):
            continue
        other = state.entities.get(rel.to_id)
        if other is None or other.status != "active" or other.components.get("hidden") is True:
            continue
        co_located = (
            location is not None
            and other.location_id == location.id
            and entity_visible_to_actor(state, actor.id, other.id)
        )
        social_tensions.append(
            {
                "name": other.name or str(other.id),
                "relation_label": rel.label,
                "relation_label_zh": RELATION_LABEL_DISPLAY.get(rel.label, rel.label),
                "public_role": other.components.get("public_role"),
                "co_located": co_located,
                "days_since_update": max(0, (state.current_tick - rel.updated_tick) // day_seconds),
            }
        )
    social_tensions = social_tensions[:8]

    connected_places: list[dict[str, Any]] = []
    home_loc_id = None
    if actor.components.get("inner_state") is not None:
        try:
            home_loc_id = NpcInnerStateComponent.model_validate(actor.components["inner_state"]).home_location_id
        except Exception:
            home_loc_id = None
    if location is not None:
        raw_place = location.components.get("place")
        routes = raw_place.get("routes", []) if isinstance(raw_place, dict) else []
        seen_dests: set[UUID] = set()
        for route in routes:
            if not isinstance(route, dict) or route.get("is_open") is False:
                continue
            raw_dest = route.get("to_place_id")
            if raw_dest is None:
                continue
            try:
                dest_id = raw_dest if isinstance(raw_dest, UUID) else UUID(str(raw_dest))
            except Exception:
                continue
            if dest_id in seen_dests or dest_id == location.id:
                continue
            dest = state.entities.get(dest_id)
            if (
                dest is None
                or dest.status != "active"
                or dest.kind not in {"place", "location"}
                or dest.components.get("hidden") is True
            ):
                continue
            seen_dests.add(dest_id)
            connected_places.append(
                {
                    "id": str(dest.id),
                    "name": dest.name or str(dest.id),
                    "is_home": dest.id == home_loc_id,
                }
            )
            if len(connected_places) >= 8:
                break

    location_payload: dict[str, Any] | None = (
        {
            "id": str(location.id),
            "name": location.name or str(location.id),
            "public_description": location.components.get("public_description"),
            "state_tags": _tags(location),
            "macro_atmosphere": macro_atmosphere,
        }
        if location is not None
        else None
    )
    if location_payload is not None and connected_places:
        location_payload["connected_places"] = connected_places

    context: dict[str, Any] = {
        "world_background": {
            "pack_id": state.metadata.get("pack_id"),
            "title": state.metadata.get("title"),
            "current_tick": state.current_tick,
            "calendar": state.calendar.model_dump(mode="json"),
        },
        "actor": {
            "id": str(actor.id),
            "name": actor.name or str(actor.id),
            "public_role": actor.components.get("public_role"),
            "personality": personality_summary,
            "inner_state": inner_state_summary,
            "goals": active_goals,
            "survival_pressure_active": survival_pressure_active,
            "attributes": attributes_summary,
            "skills": skills_summary,
            "needs": needs_summary,
            "critical_needs": need_pressures,
            "progression": progression,
            "inventory": inventory_balances,
            **({"consumable_inventory": spendable} if spendable != inventory_balances else {}),
            "state_tags": _tags(actor),
        },
        "location": location_payload,
        "co_located_people": local_people,
        "local_items": local_items,
        "recent_memories": recent_memories,
    }
    known_letter_ids = known_letter_recipient_ids(state, actor.id)
    context["known_letter_recipients"] = [
        {"id": str(person.id), "name": person.name or str(person.id),
         "remote_contact": person.id in remote_contacts(state, actor.id)}
        for person_id in sorted(known_letter_ids, key=str)
        if (person := state.entities.get(person_id)) is not None
    ]
    context["private_letters"] = npc_private_letter_context(state, actor.id)
    context["mail_check_opportunities"] = mail_check_opportunities(
        state, actor, context["private_letters"],
    )
    pending_mail = pending_mail_hints(state, actor)
    if pending_mail:
        context["pending_mail_hint"] = pending_mail
    delivery_mode, pickup_place_id = letter_delivery_settings(state.metadata)
    pickup_place = state.entities.get(pickup_place_id) if pickup_place_id is not None else None
    context["letter_delivery_rules"] = {
        "mode": delivery_mode,
        "pickup_place_id": str(pickup_place.id) if pickup_place is not None else None,
        "pickup_place_name": pickup_place.name if pickup_place is not None else None,
        "remote_contact_channel": state.metadata.get("remote_contact_channel"),
        "local_delivery_condition": "recipient_arrives_at_pickup_place",
        "reply_delivery_rule": "a local reply stays at the writer's current place unless this world configures a shared pickup place or registered contact",
    }
    if social_tensions:
        context["social_tensions"] = social_tensions
    actor_constraints = [c.text for c in applicable_constraints_for_actor(state, actor.id)]
    if actor_constraints:
        context["world_constraints"] = actor_constraints
    upcoming = collect_upcoming_commitments(state, actor.id)
    if upcoming:
        context["upcoming_commitments"] = upcoming
    return context


def _response_value(response: Any) -> Any:
    normalized = getattr(response, "normalized_output", None)
    if normalized is not None:
        return normalized
    text = str(getattr(response, "text", "") or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    return json.loads(text)


def _parse_adjudication_response(response: Any) -> OpenActionAdjudicationEnvelope:
    return OpenActionAdjudicationEnvelope.model_validate(_response_value(response))


def _parse_group_scene_response(response: Any) -> OpenActionAdjudicationEnvelope:
    value = _response_value(response)
    parsed = value if isinstance(value, GroupSceneAdjudicationEnvelope) else GroupSceneAdjudicationEnvelope.model_validate(value)
    return OpenActionAdjudicationEnvelope.model_validate(parsed.model_dump(mode="python", exclude_none=True))



class OpenActionAdjudicator:
    """Bridge freeform LLM adjudication/decisions into bounded OpenActionIntent proposals."""

    def __init__(self, models: OpenActionModels) -> None:
        self.models = models

    async def adjudicate_player_action(
        self,
        scope: AccessScope,
        state: WorldState,
        actor_id: UUID,
        player_input: str,
        *,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        context = build_open_action_context(state, actor_id)
        request = ModelRequest(
            role_task=RoleTask.INTENT,
            messages=[
                ChatMessage("system", _PLAYER_ADJUDICATOR_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {"scene_context": context, "player_request": player_input},
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            validate_structure=OpenActionAdjudicationEnvelope.model_validate,
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_adjudication_response(response)

    async def propose_key_npc_action(
        self,
        scope: AccessScope,
        state: WorldState,
        npc_id: UUID,
        *,
        situation_prompt: str = "",
        prepared_context: dict[str, Any] | None = None,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        context = dict(prepared_context) if prepared_context is not None else build_open_action_context(state, npc_id)
        # The normal spotlight path and callers that prepare the scene context
        # receive the same actor-scoped continuity facts.
        context["continuation_context"] = build_npc_continuation_context(state, npc_id)
        request = ModelRequest(
            role_task=RoleTask.NPC_DECISION,
            messages=[
                ChatMessage("system", _KEY_NPC_DECISION_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {
                            "scene_context": context,
                            "situation_prompt": situation_prompt or "请结合当前处境、人生追求与角色人设自由决定接下来的行动。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=OPEN_ACTION_ADJUDICATION_SCHEMA,
            validate_structure=OpenActionAdjudicationEnvelope.model_validate,
            timeout_policy=_OPEN_ACTION_NPC_TIMEOUT,
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_adjudication_response(response)

    async def propose_group_scene_action(
        self,
        scope: AccessScope,
        state: WorldState,
        host_npc_id: UUID,
        *,
        scene_theme_hint: str = "",
        prepared_context: dict[str, Any] | None = None,
        trace: TraceContext | None = None,
    ) -> OpenActionAdjudicationEnvelope:
        """Direct a multi-NPC shared social scene (party, book club, meal, collaboration) in 1 LLM call."""
        context = dict(prepared_context) if prepared_context is not None else build_open_action_context(state, host_npc_id)
        context["continuation_context"] = build_npc_continuation_context(state, host_npc_id)
        request = ModelRequest(
            role_task=RoleTask.SOCIAL_ADJUDICATION,
            messages=[
                ChatMessage("system", _GROUP_SCENE_DIRECTOR_SYSTEM_PROMPT),
                ChatMessage(
                    "user",
                    json.dumps(
                        {
                            "scene_context": context,
                            "scene_theme_hint": scene_theme_hint or "先判断发起人想做什么，再判断在场者中谁有理由参与。不得代替玩家参与。",
                        },
                        ensure_ascii=False,
                    ),
                ),
            ],
            output_schema=GROUP_SCENE_ADJUDICATION_SCHEMA,
            validate_structure=GroupSceneAdjudicationEnvelope.model_validate,
            profile=GenerationProfile(speed=SpeedProfile.FAST),
            timeout_policy=_OPEN_ACTION_GROUP_TIMEOUT,
            trace_context=trace or TraceContext(),
        )
        response = await self.models.generate(scope, request)
        return _parse_group_scene_response(response)
