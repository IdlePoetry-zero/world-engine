"""Guard dialogue about an NPC's own actions with source-bound experience."""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID


_CHINESE_SELF_ACTION_QUESTION = re.compile(
    r"(?:你|您)[^。！？?？]{0,36}(?:最近|这几天|这阵子|后来|之后|上次|之前|此前|今天)?"
    r"[^。！？?？]{0,28}(?:做了什么|干了什么|做过什么|干过什么|忙什么|忙些什么|最近怎么样|"
    r"有什么进展|有新情况|有变化|结果怎么样|后来怎样|亲自试过|试过吗|尝试过吗|做过吗|"
    r"听说过吗|只打算|打算去|计划去|准备去|改过吗|修过吗|动过吗|移动过吗|换过吗|"
    r"检查过吗|核对过吗|看过吗|查看过吗|查过吗|确认过吗|"
    r"请过|邀请过|邀过|叫过|要求过|拜托过|请求过|答应|接受|同意|回应|回复|"
    r"来过|来了吗|去过|去了|到过|到了|到场|出席|赴约|赴会|参加过|见过面|碰过面)"
    r"[^。！？?？]{0,18}(?:吗|呢|没有|还是|[?？])",
    re.IGNORECASE,
)
_CHINESE_SELF_ACTION_WITH_OBJECT_QUESTION = re.compile(
    r"(?:你|您)[^。！？?？]{0,42}(?:做过|试过|听说过|改过|修过|动过|移动过|换过|计划|打算|准备|"
    r"请过|邀请过|邀过|叫过|要求过|拜托过|请求过|请|邀请|邀|叫|要求|拜托|托|请求|"
    r"来过|到过|赴约|赴会|出席|参加|见面|碰面|检查|核对|查看|看过|确认|答应|接受|同意|回应|回复)"
    r"[^。！？?？]{0,22}(?:吗|呢|没有|还是|[?？])",
    re.IGNORECASE,
)
_CHINESE_SELF_ACTION_QUESTION_ALT = re.compile(
    r"(?:你|您)[^。！？?？]{0,34}(?:后来|后续|之后|最近)[^。！？?？]{0,18}"
    r"(?:亲自|自己)?(?:做|干|试|查|修|改|处理|调查|去|来|到|赴约|赴会|出席|参加|见面|碰面|计划|打算|准备)[^。！？?？]{0,18}"
    r"(?:了什么|过什么|什么|了没|过吗|了吗|没有|还是)",
    re.IGNORECASE,
)
_ENGLISH_SELF_ACTION_QUESTION = re.compile(
    r"\b(?:what\s+(?:have|did|were)\s+you|have\s+you|did\s+you|were\s+you|"
    r"what\s+have\s+you\s+been\s+up\s+to|any\s+update\s+on\s+what\s+you)\b"
    r".{0,100}\b(?:try|tried|finish|finished|change|changed|repair|repaired|move|moved|"
    r"hear|heard|plan|planned|intend|intended|work\s+on|working\s+on|up\s+to|do|did|"
    r"come|came|arrive|arrived|attend|attended|show\s+up|showed\s+up|meet|met|visit|visited|join|joined|"
    r"ask|asked|invite|invited|request|requested|accept|accepted|agree|agreed|respond|responded|say\s+yes|said\s+yes)\b",
    re.IGNORECASE,
)
_CHINESE_ACTION_ASSERTION = re.compile(
    r"(?:我|本人)(?:最近|这几天|这阵子|今天|刚才|刚刚|后来|上次|此前|之前|昨天)?"
    r"[^。！？.!?；;]{0,20}(?:做了|干了|试过|尝试|去过|去了|到过|完成了|办成了|修了|改了|"
    r"动过|移动过|标了|换了|交过|拿过|带过|听说过|听到了|冻了|冻硬|演了|打算|计划|准备|"
    r"来了|来过|到场|出席|赴约|赴会|见过面|碰过面|检查过|核对过|查看过|看过|看到了|看见|目睹|查过|确认过|"
    r"请过|邀请过|邀过|叫过|要求过|拜托过|请求过|答应了|答应过|接受了|接受过|同意了|回应了|回复了|"
    r"worked|tried|went|finished|completed|changed|repaired|moved|marked|heard|froze|planned|intended)",
    re.IGNORECASE,
)
_ENGLISH_ACTION_ASSERTION = re.compile(
    r"\bI\s+(?:recently\s+|earlier\s+|before\s+|today\s+|yesterday\s+|just\s+|actually\s+)?"
    r"(?:did|went|came|met|joined|kept|attended|arrived|visited|showed\s+up|was\s+there|"
    r"tried|finished|changed|repaired|moved|marked|heard|froze|planned|intended|"
    r"worked\s+on|asked|invited|requested|[a-z]+ed)\b",
    re.IGNORECASE,
)
_CURRENT_UPDATE_QUESTION = re.compile(
    r"(?:后来|后续|之后|现在|还有|有新情况|有变化|有什么进展|后来怎样|结果怎么样|"
    r"since then|any update|what happened since|how did it go|any progress)",
    re.IGNORECASE,
)
_EXPLICIT_NAVIGATION_REQUEST = re.compile(
    r"(?:我[^。！？?？]{0,18}(?:想找|要找|需要|帮我找|请指|找个|找一条)[^。！？?？]{0,24}"
    r"(?:去处|地方|路线|目的地|住处|住宿|空房|客栈|旅店|服务|物资|商品|资源|人)|"
    r"(?:哪里|哪儿|哪条路|哪条路线|怎么去|如何前往|哪家|哪位|附近有什么)[^。！？?？]{0,24}"
    r"(?:可以去|能去|可走|怎么走|路线|目的地|住宿|空房|服务|物资|商品|资源|人|问问)|"
    r"(?:去处|目的地|路线|住宿|空房|服务|物资|商品|资源)在哪里)"
    r"|\b(?:where can i (?:go|get|stay|find|ask)|how (?:can|do) i get|which route|"
    r"find me|need (?:a place|somewhere)|where to stay|who can i ask|what is nearby)\b",
    re.IGNORECASE,
)
_ARTIFACT_ACTION_QUESTION = re.compile(r"(?:改过|修过|动过|移动过|换过|写过|编辑过|变更过|modified|edited|repaired|changed|altered)", re.IGNORECASE)
_LATIN_TOKEN = re.compile(r"[a-z0-9]{4,}", re.IGNORECASE)
_CJK_RUN = re.compile(r"[\u3400-\u9fff]+")
_COMMON_CJK = frozenset({
    "之后", "以前", "过去", "现在", "当前", "当下", "此刻", "今天", "昨天", "最近", "后来",
    "这个", "那个", "自己", "事情", "结果", "情况", "行动", "打算", "计划", "准备", "已经",
    "没有", "不是", "如何", "怎样", "什么", "听说", "报告", "认为", "因为", "所以", "但是",
})
_COMMON_LATIN = frozenset({
    "about", "after", "before", "been", "being", "did", "does", "have", "here", "just", "last",
    "like", "only", "plan", "planned", "that", "them", "then", "there", "they", "this", "today",
    "want", "wanted", "were", "what", "when", "where", "with", "would", "your", "yesterday",
})
_REPORTED_SPEECH_MARKERS = (
    "听说", "听到", "听过", "别人说", "他人说", "据说", "转述", "相传", "传闻", "有人说",
    "你说", "你曾说", "你告诉我", "你跟我说", "你提到", "你曾告诉我",
    "someone said", "i heard", "we heard", "they said", "you told me", "you said",
    "reported that", "rumor", "rumour",
)
_HEARD_UTTERANCE_MARKERS = (
    "你问", "你曾问", "你请求", "你请我", "你提过", "你提问", "你猜", "你觉得", "你怀疑",
    "you asked", "you requested", "you wondered", "you guessed", "you questioned", "you wrote",
)
_INTENTION_MARKERS = (
    "打算", "计划", "准备", "想做", "想去", "打算去", "计划去", "准备去", "愿意", "想要",
    "intend", "intended", "plan to", "planned to", "was planning", "want to", "wanted to",
    "hope to", "hoping to",
)
_CUSTODY_MARKERS = (
    "保管", "收着", "拿着", "带着", "持有", "在我手上", "在我这里", "交给", "转交", "给了",
    "holding", "keeping", "carrying", "in my hands", "in my possession", "transferred",
)
_REPORT_FRAME = re.compile(
    r"(?:听.{0,5}(?:说|见|到|过|闻)|(?:你|他|她|有人).{0,5}(?:说|告诉|提到|转述|报告)|"
    r"i\s+(?:heard|was told)|you\s+(?:said|told|mentioned)|(?:someone|they)\s+(?:said|reported)|"
    r"according\s+to)", re.IGNORECASE,
)
_INTENTION_FRAME = re.compile(
    r"(?:打算|计划|准备|考虑|意图|希望|想(?:要|去|试|做)?|愿意|可能会|会去|"
    r"\b(?:intend|plan|hope|want|wish|consider|might|going\s+to)\b)", re.IGNORECASE,
)
_ARTIFACT_EDIT_FRAME = re.compile(
    r"(?:"
    r"(?:我|本人|自己|亲手|由我|是我)[^。！？?？]{0,16}"
    r"(?:改|修|绘|画|写|标|制作|编辑|修改|变更|添加|删除|重做|换掉|改造)"
    r"|(?:被|让|叫)[^。！？?？]{0,8}"
    r"(?:改|修|绘|画|写|标|制作|编辑|修改|变更|添加|删除|重做|换掉|改造)"
    r"|(?:改过|修过|绘过|画过|写过|标过|编辑过|修改过|变更过|添加过|删除过|重做过|换掉过|改造过)"
    r"|(?:recently|newly|previously|later)\s+(?:edited|modified|drawn|painted|written|marked|changed|added|deleted|replaced|repaired)"
    r"|(?:was|has been|had been)\s+(?:edited|modified|drawn|painted|written|marked|changed|added|deleted|replaced|repaired)"
    r"|\bI\b[^.!?]{0,24}\b(?:edited|modified|drew|painted|wrote|marked|changed|added|deleted|replaced|repaired|made)\b"
    r")",
    re.IGNORECASE,
)
_CATEGORICAL_EXPERIENCE_DENIAL = re.compile(
    r"(?:没|没有|从没|从未|未曾|并未|不曾|倒没|没再)[^。！？?？]{0,20}"
    r"(?:听|听说|听到|听过|做过|尝试|试过|去过|冻过|冻了|改过|编辑过|修过|画过|绘过|"
    r"动过|标过|换过|来过|到过|到场|出席|赴约|赴会|参加过|见过面|碰过面|"
    r"检查过|核对过|查看过|看过|查过|确认过|"
    r"请过|邀请过|邀过|叫过|要求过|拜托过|请求过)"
    r"|\b(?:i|we)\s+(?:have\s+)?(?:never|not|haven't|didn't|did\s+not)\s+"
    r"(?:heard|seen|done|tried|changed|edited|repaired|drawn|written|marked|made|gone|asked|invited|requested|attended|arrived|came|showed|met)\b",
    re.IGNORECASE,
)
_NONASSERTIVE_HEARD_MARKERS = (
    "我猜", "我觉得", "我想", "可能", "也许", "大概", "似乎", "如果", "假如", "万一",
    "请问", "请你", "麻烦", "能不能", "可以帮我", "是否", "有没有",
    "i think", "i guess", "maybe", "perhaps", "possibly", "if ", "suppose", "assuming",
    "please", "could you", "can you", "would you",
)
_QUESTION_OR_REQUEST_MARKERS = (
    "吗", "呢", "是否", "有没有", "能否", "请问", "请你", "麻烦", "能不能", "可以帮我",
    "?", "？", "please", "could you", "can you", "would you",
)
_QUOTATION_MARKERS = ("「", "」", "『", "』", "“", "”", "\"")

_PAIR_ATTENDANCE_CLAIM = re.compile(
    r"(?:赴约|赴会|如约|应约|来赴|"
    r"(?:到场|出席|参加了?|参加过|来了|来过|到过|到了|见了面|碰了面).{0,12}(?:邀约|邀请|约定|会面|见面|你|您|我们|对方)|"
    r"(?:我们|咱们|你我).{0,10}(?:见面|碰面|会面|见了|碰了)|"
    r"和你.{0,10}(?:见面|碰面|会面|喝茶|聚|参加)|与你.{0,10}(?:见面|碰面|会面|参加)|"
    r"\b(?:attend(?:ed)?|show(?:ed)?\s+up|came|arrived|met|joined|kept|made|was\s+there)\b"
    r".{0,35}\b(?:our|your|same|meeting|appointment|invitation|date|you|together)\b)",
    re.IGNORECASE,
)
_PAIR_ATTENDANCE_REGISTRATION = re.compile(
    r"(?:那次会面|这次会面|那次约会|这次约会|这个邀约|那场邀约|同一场会面|同一次约定).{0,18}(?:登记了?出席|登记出席|出席登记|登记了?参加)|"
    r"(?:我|你|我们|咱们).{0,18}(?:登记了?出席|登记出席|出席登记|登记了?参加).{0,30}(?:会面|约会|邀约|约定)|"
    r"\b(?:I|you|we)\s+(?:also\s+)?registered\s+(?:(?:my|your|our)\s+)?attendance\s+for\s+(?:our|your|the\s+same|that\s+same)\s+(?:meeting|appointment|invitation)\b|"
    r"\b(?:I|you|we)\s+(?:also\s+)?registered\s+for\s+(?:our|your|the\s+same|that\s+same)\s+(?:meeting|appointment|invitation)\b|"
    r"\b(?:you|we)\s+(?:also\s+)?registered\s+(?:too|as\s+well)\b",
    re.IGNORECASE,
)
_PAIR_JOINT_OUTCOME_CLAIM = re.compile(
    r"(?:一起(?:喝|吃|聊|谈|玩|坐)|喝了茶|吃了饭|聊了.{0,8}|谈了.{0,8}|见面后|会面后|"
    r"\b(?:had|drank|ate|talked|spoke|discussed|sat|played)\b.{0,30}\b(?:together|with you|with me|over tea|after)\b)",
    re.IGNORECASE,
)
_PAIR_UNSUPPORTED_DETAIL_CLAIM = re.compile(
    r"(?:准时|按时|迟到|提前到|到了|到场|赴约|见面|会面后|检查|核对|查看|喝茶|谈话|聊天|"
    r"\b(?:arrived|showed\s+up|met|on\s+time|late|early|inspected|checked|looked|talked|chatted|drank\s+tea)\b|"
    r"\b(?:at|in)\s+(?:the\s+)?(?:teahouse|tea\s+house|cafe|café|shrine|shop|station|bridge|tavern|inn)\b)",
    re.IGNORECASE,
)
_INVITATION_RESPONSE_CLAIM = re.compile(
    r"(?:答应|同意|接受|应了|回复|回应).{0,16}(?:邀约|邀请|请求|邀|约)|"
    r"(?:邀约|邀请|请求).{0,16}(?:答应|同意|接受|应了)|"
    r"\b(?:accepted|agreed|said\s+yes|responded|replied)\s+to\s+(?:the\s+)?(?:invitation|request)\b",
    re.IGNORECASE,
)
_RECIPIENT_REQUEST_CLAIM = re.compile(
    r"(?:我[^。！？.!?；;]{0,16}(?:请|邀请|邀|叫|要求|拜托|请求).{0,24}(?:来|去|看|检查|核对|确认)|"
    r"(?:请|邀请|邀|叫|要求|拜托|请求).{0,20}(?:对方|他|她|别人|其他人|有人).{0,18}(?:来|去|看|检查|核对|确认)|"
    r"\b(?:I\s+)?(?:asked|invited|requested|told)\b.{0,50}\b(?:check|inspect|look|come|visit)\b)",
    re.IGNORECASE,
)
_RECIPIENT_EXECUTION_CLAIM = re.compile(
    r"(?:"
    # Keep the recipient and completed subordinate action generic: the verb
    # varies, while the aspect marker after it distinguishes follow-through
    # from a completed request such as “我请过对方来核对”.
    r"(?:叫|请|让|邀请|邀|托|拜托|要求|请求|吩咐|招呼)[^。！？.!?；;]{0,10}"
    r"(?:对方|别人|其他人|有人|他|她|他们|她们|你|您|[\u3400-\u9fff]{2,4})"
    r"[^。！？.!?；;]{0,8}(?:(?:过来|过去|前来|前去|来|去)[^。！？.!?；;]{0,4})?"
    r"[\u3400-\u9fff]{1,8}(?:过(?!期)|了|完)(?:了|呢|吗|吧)?|"
    r"^(?:对方|别人|其他人|他|她|他们|她们|你|您)[^。！？.!?；;]{0,8}"
    r"(?:来|去)?[\u3400-\u9fff]{1,8}(?:过(?!期)|了|完)(?:了|呢|吗|吧)?|"
    r"\b(?:she|he|they|[A-Z][a-z]{2,})\s+(?:came|arrived|checked|inspected|looked|verified|confirmed)\b|"
    r"\b(?:I\s+)?(?:asked|invited|got|had|told)\b.{0,60}\b(?:and\s+(?:she|he|they|you)\s+(?:came|checked|inspected|looked|verified)|"
    r"to\s+(?:come|check|inspect|look|verify|confirm)\b.{0,30}\b(?:and\s+(?:she|he|they|you)\s+(?:did|came|checked|inspected|looked|verified)))"
    r")",
    re.IGNORECASE,
)
_RECIPIENT_RESPONSE_CLAIM = re.compile(
    r"(?:对方|别人|其他人|他|她|你|您|他们|她们|[\u3400-\u9fff]{2,4})[^。！？.!?；;]{0,8}(?:答应|接受|同意|回应|回复|答复)(?:了|过)?|"
    r"\b(?:you|she|he|they|[A-Z][a-z]{2,})\s+(?:accepted|agreed|responded|replied|said\s+yes)\b",
    re.IGNORECASE,
)
_WITNESS_FIRSTHAND_FRAME = re.compile(
    r"(?:我(?:亲眼|亲自|亲身|当时)?(?:看到|看见|见到|目睹|看着)|我当时在场|"
    r"\bI(?:\s+(?:personally|myself))?\s+(?:saw|watched|witnessed|observed)|\bI\s+was\s+there\s+when\b)",
    re.IGNORECASE,
)


AUTOBIOGRAPHY_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "minimum": 0, "maximum": 31},
                    "action": {"enum": ["keep", "replace"]},
                    "basis": {"enum": [
                        "settled_action", "witnessed_action", "reported_claim", "heard_utterance", "intention", "artifact_custody",
                        "artifact_description",
                        "non_factual", "unsupported",
                    ]},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                },
                "required": ["index", "action", "basis", "evidence_refs"],
                "additionalProperties": False,
            },
            "minItems": 1,
            "maxItems": 32,
        },
    },
    "required": ["sentences"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class AutobiographySentenceReview:
    index: int
    text: str
    ending: str
    action: str
    basis: str
    evidence_refs: tuple[str, ...]


def is_npc_autobiographical_question(text: str) -> bool:
    """Recognize direct questions about the interlocutor's own actions or intent."""
    if not isinstance(text, str) or not text.strip():
        return False
    # The addressee of one clause need not be the subject of the next.
    return any(
        pattern.search(clause)
        for clause in re.split(r"[；;。！？!?]", text)
        for pattern in (
            _CHINESE_SELF_ACTION_QUESTION, _CHINESE_SELF_ACTION_WITH_OBJECT_QUESTION,
            _CHINESE_SELF_ACTION_QUESTION_ALT, _ENGLISH_SELF_ACTION_QUESTION,
        )
    )


def has_explicit_navigation_request(text: str) -> bool:
    """Distinguish asking where the NPC went from requesting an actionable route."""
    return isinstance(text, str) and bool(_EXPLICIT_NAVIGATION_REQUEST.search(text))


# An asserted absence is a factual claim even when the speaker adds a
# conversational lead-in. Match whole clauses so quotes, hypotheticals and
# "I cannot say that never happened" remain available to the character.
_EVENT_ABSENCE = re.compile(
    r"(?:^|[，,。.!！；;：:])\s*(?:我这(?:边|儿)|在我这(?:边|儿))?(?:根本|确实|肯定)?"
    r"(?:没有|没|并无)(?:这回事|这档事|这件事)(?=\s*(?:$|[，,。.!！；;]))|"
    r"(?:^|[,.!;:])\s*(?:that|it) (?:never happened|did not happen|didn['’]t happen)"
    r"(?=\s*(?:$|[,.!;]))", re.I,
)


_LATER_SELF_NONACTION = re.compile(
    r"我(?:自己|本人)?(?:也|后来|之后|此后)?(?:没再|没有再)(?:去|亲自)?"
    r"(?:量|测|查|验|看|问|访|去|写|改|联系|参加)|"
    r"\bI (?:haven['’]t|have not|didn['’]t|did not) (?:check(?:ed)?|measur(?:e|ed)|inspect(?:ed)?|visit(?:ed)?|contact(?:ed)?|attend(?:ed)?)"
    r"\b.{0,32}\bagain\b", re.I,
)


def contains_autobiographical_assertion(text: str) -> bool:
    """Detect a specific first-person past action, report, plan, or artifact action."""
    if not isinstance(text, str) or not text.strip():
        return False
    # Acknowledging the person currently speaking carries no historical claim.
    if re.fullmatch(
        r"(?:我听(?:到|见)(?:了|你说的(?:话)?)|I (?:heard|understood) (?:you|what you said))",
        text.strip().rstrip("。！？.!? ").strip(), re.IGNORECASE,
    ):
        return False
    # Refusing to be counted as having agreed is not a past acceptance.
    assertion_text = re.sub(
        r"(?:别|不要)(?:把我(?:算成|当作|算作)|(?:以为|当成?)我)(?:已经|就)?(?:答应|同意|接受)了?",
        "", text,
    )
    return bool(_CHINESE_ACTION_ASSERTION.search(assertion_text) or _ENGLISH_ACTION_ASSERTION.search(assertion_text)
                or _LATER_SELF_NONACTION.search(assertion_text) or _EVENT_ABSENCE.search(assertion_text))


def contains_categorical_self_experience_denial(text: str) -> bool:
    """Detect unsupported categorical negatives about prior action, reports, or edits."""
    return isinstance(text, str) and bool(_CATEGORICAL_EXPERIENCE_DENIAL.search(text))


def requires_autobiographical_review(
    question: str,
    candidate: str,
    *,
    earlier_own_words: Sequence[str] = (),
    shared_followup_topics: Sequence[Mapping[str, Any]] = (),
) -> bool:
    """Audit direct questions, echoes of the NPC's prior claims, and volunteered past acts."""
    if (
        is_npc_autobiographical_question(question)
        or contains_autobiographical_assertion(candidate)
        or bool(_RECIPIENT_EXECUTION_CLAIM.search(candidate))
        or bool(_WITNESS_FIRSTHAND_FRAME.search(candidate))
    ):
        return True
    if not _CURRENT_UPDATE_QUESTION.search(question):
        return False
    if any(contains_autobiographical_assertion(row) for row in earlier_own_words if isinstance(row, str)):
        return True
    for topic in shared_followup_topics:
        summary = topic.get("summary")
        if isinstance(summary, str) and contains_autobiographical_assertion(summary):
            return True
    return False


def autobiography_evidence_sources(experience: Mapping[str, Any]) -> tuple[list[dict[str, Any]], set[str]]:
    """Flatten typed experience rows into the bounded evidence list used by dialogue reviews.

    Each source retains its original group as ``evidence_type``. A stable
    evidence_ref is required so independent reviewers can cite only the exact
    projected event, report, intention, or tracked artifact row.
    """
    sources: list[dict[str, Any]] = []
    admissible_ids: set[str] = set()
    for row, reference in _iter_typed_sources(experience):
        # Copy only JSON-like model context; the projection remains the
        # canonical scope/visibility filter.
        sources.append(row)
        admissible_ids.add(reference)
    return sources, admissible_ids


def autobiography_history_text(experience: Mapping[str, Any]) -> list[str]:
    """Return projected wording that can flag an echo without treating it as proof."""
    sources, _ = autobiography_evidence_sources(experience)
    values: list[str] = []
    values.extend(_evidence_text(row) for row in sources if _evidence_text(row))
    return values


def autobiography_review_spans(candidate: str) -> list[dict[str, Any]]:
    """Expose stable indexes for every candidate sentence, including harmless speech."""
    return [
        {"index": index, "text": text + ending}
        for index, (text, ending) in enumerate(_sentence_spans(candidate))
    ]


def validate_autobiography_review(
    candidate: str,
    result: object,
    *,
    experience: Mapping[str, Any],
) -> list[AutobiographySentenceReview] | None:
    """Validate every review row against the exact evidence type and cited wording."""
    if not isinstance(result, Mapping) or not isinstance(result.get("sentences"), list):
        return None
    spans = _sentence_spans(candidate)
    rows = result["sentences"]
    source_by_ref: dict[str, dict[str, Any]] = {}
    for source, reference in _iter_typed_sources(experience):
        source_by_ref[reference] = source
    by_index: dict[int, Mapping[str, Any]] = {}
    conflicted_indices: set[int] = set()
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get("index")) is not int:
            continue
        index = row["index"]
        if index < 0 or index >= len(spans):
            continue
        if index in by_index:
            conflicted_indices.add(index)
        else:
            by_index[index] = row
    validated: list[AutobiographySentenceReview] = []
    allowed_bases = {
        "settled_action", "witnessed_action", "reported_claim", "heard_utterance", "intention", "artifact_custody",
        "artifact_description",
        "non_factual", "unsupported",
    }
    expected_types = {
        "settled_action": "settled_actions",
        "witnessed_action": "witnessed_actions",
        "reported_claim": "heard_claims",
        "heard_utterance": "heard_claims",
        "intention": "intentions",
        "artifact_custody": "artifacts",
        "artifact_description": "artifacts",
    }
    for index, (text, ending) in enumerate(spans):
        row = by_index.get(index)
        action, basis = (row.get("action"), row.get("basis")) if row is not None else (None, None)
        references = row.get("evidence_refs") if row is not None else None
        valid_refs = (
            isinstance(references, list)
            and len(references) <= 8
            and all(isinstance(reference, str) for reference in references)
            and len(references) == len(set(references))
        )
        if index in conflicted_indices or action == "replace" or contains_categorical_self_experience_denial(text):
            action, basis, references = "replace", "unsupported", ()
        elif action != "keep" or basis not in allowed_bases or not valid_refs:
            action, basis, references = "replace", "unsupported", ()
        elif basis == "non_factual":
            if references or contains_autobiographical_assertion(text):
                action, basis, references = "replace", "unsupported", ()
        elif basis == "unsupported":
            action, basis, references = "replace", "unsupported", ()
        else:
            wanted_type = expected_types[basis]
            cited = [source_by_ref.get(reference) for reference in references]
            wanted_semantic_type = {
                "settled_action": "settled_action",
                "witnessed_action": "witnessed_action",
                "reported_claim": "reported_claim",
                "heard_utterance": "reported_claim",
                "intention": "intention",
                "artifact_custody": "artifact_custody",
                "artifact_description": "artifact_description",
            }[basis]
            valid = bool(references) and all(
                source is not None
                and source.get("evidence_type") == wanted_type
                and source.get("semantic_type") == wanted_semantic_type
                for source in cited
            )
            if valid and basis in {"settled_action", "witnessed_action"}:
                known_days = {row["days_before_current_date"] for row in cited
                              if row is not None and type(row.get("days_before_current_date")) is int}
                claimed_days = {
                    1 if match.group().casefold() in {"昨天", "昨日", "yesterday"} else 2
                    for match in re.finditer(
                        r"(?:昨天|昨日|前天)(?!之前|以后|以前|以来)|\b(?:the day before yesterday|yesterday)\b",
                        text, re.I,
                    )
                }
                claims_several_days = re.search(
                    r"前几天|几天前|(?:a few|several) days ago", text, re.I,
                )
                if known_days and (claimed_days - known_days or (claims_several_days and max(known_days) < 2)):
                    valid = False
            if valid and basis == "settled_action":
                valid = all(
                    _settled_action_supports_sentence(text, source, experience)
                    for source in cited if source is not None
                )
            elif valid and basis == "witnessed_action":
                valid = all(
                    _witnessed_action_supports_sentence(text, source)
                    for source in cited if source is not None
                )
            elif valid and basis == "reported_claim":
                valid = bool(_REPORT_FRAME.search(text)) and all(
                    _has_topical_overlap(text, _declarative_heard_text(_evidence_text(source)))
                    for source in cited if source is not None
                )
            elif valid and basis == "heard_utterance":
                valid = (
                    any(marker in text.casefold() for marker in _HEARD_UTTERANCE_MARKERS)
                    and _has_topical_overlap(
                        text, " ".join(_evidence_text(source) for source in cited if source is not None),
                    )
                )
            elif valid and basis == "intention":
                valid = bool(_INTENTION_FRAME.search(text)) and all(
                    _has_topical_overlap(text, _evidence_text(source))
                    for source in cited if source is not None
                )
            elif valid and basis == "artifact_custody":
                valid = not _ARTIFACT_EDIT_FRAME.search(text) and all(
                    _has_topical_overlap(text, _evidence_text(source))
                    for source in cited if source is not None
                )
            elif valid and basis == "artifact_description":
                valid = not _ARTIFACT_EDIT_FRAME.search(text) and all(
                    _has_topical_overlap(text, _evidence_text(source))
                    for source in cited if source is not None
                )
            elif valid:
                valid = all(
                    _has_topical_overlap(text, _evidence_text(source))
                    for source in cited if source is not None
                )
            if not valid:
                action, basis, references = "replace", "unsupported", ()
        validated.append(AutobiographySentenceReview(
            index=index, text=text, ending=ending, action=action, basis=basis,
            evidence_refs=tuple(references),
        ))
    return validated


def safe_autobiography_fallback(
    review: Sequence[AutobiographySentenceReview] | None,
    experience: Mapping[str, Any],
    *,
    question: str,
    candidate: str,
    defer_closing: bool = False,
) -> str:
    """Keep cleared wording and make uncertainty refer to what remains unknown."""
    is_chinese = _contains_cjk(question)
    preserved = [row.text + row.ending for row in review or () if row.action == "keep"]
    if not preserved:
        return "这事我说不准。" if is_chinese else "I’m not sure about that."
    answer = ("" if is_chinese else " ").join(preserved).strip().rstrip("，,；;：:— ")
    if not answer.endswith(("。", "！", "？", ".", "!", "?")):
        answer += "。" if is_chinese else "."
    if not defer_closing and any(row.action == "replace" for row in review or ()):
        answer += "能说准的就这些。" if is_chinese else " That’s as much as I can vouch for."
    return answer


def restore_supported_autobiography_sentences(
    final_utterance: str,
    review: Sequence[AutobiographySentenceReview] | None,
) -> str:
    """Restore cleared autobiographical facts without undoing a temporal correction."""
    if not review:
        return final_utterance
    missing = [
        row.text + row.ending for row in review
        if row.action == "keep"
        and row.basis in {"settled_action", "witnessed_action", "reported_claim", "heard_utterance", "intention"}
        and not _has_unsupported_current_extension(row.text, row.basis)
        and row.text not in final_utterance
    ]
    if not missing:
        return final_utterance
    text = final_utterance.strip()
    if text and not text.endswith(("。", "！", "？", ".", "!", "?")):
        text += "。" if _contains_cjk(text) else "."
    separator = " " if text and not _contains_cjk(text) else ""
    return (text + separator + "".join(missing)).strip()[:1200]


def _has_unsupported_current_extension(text: str, basis: str) -> bool:
    """Do not let a past receipt or a report prove a new current-world clause."""
    clauses = re.split(
        r"[。！？.!?；;,，]+|(?:但是|不过|然而|并且|而且|所以|因此|因而|"
        r"\b(?:but|however|and|therefore|so|as\s+a\s+result)\b)",
        text,
        flags=re.IGNORECASE,
    )
    current_markers = (
        "现在", "目前", "如今", "今天", "当下", "此刻", "仍", "仍在", "仍然", "依旧", "还在",
        "持续", "继续", "尚未", "还没", "没消停", "现在仍", "目前仍",
        "still", "ongoing", "continues", "persists", "currently", "today", "right now", "at present",
    )
    for clause in clauses:
        folded = clause.casefold()
        if not any(marker in folded for marker in current_markers):
            continue
        if basis == "heard_utterance" and any(marker in folded for marker in _HEARD_UTTERANCE_MARKERS) and any(
            marker in folded for marker in ("是否", "吗", "呢", "whether", "if ", "?")
        ):
            continue
        if basis == "non_factual" and _PRESENT_WISH_FRAME.search(clause) and not _CAUSAL_CLAUSE.search(clause):
            continue
        return True
    return False


def _valid_pair_meeting_attendance_source(row: Mapping[str, Any]) -> bool:
    invitation_id = row.get("invitation_id")
    if not _is_canonical_uuid(invitation_id) or row.get("evidence_ref") != f"meeting-attendance:{invitation_id}":
        return False
    speaker_id, listener_id = row.get("speaker_id"), row.get("listener_id")
    if not _is_canonical_uuid(speaker_id) or not _is_canonical_uuid(listener_id) or speaker_id == listener_id:
        return False
    registrations = row.get("registrations")
    if not isinstance(registrations, Mapping) or not 1 <= len(registrations) <= 2:
        return False
    if speaker_id not in registrations or not set(registrations).issubset({speaker_id, listener_id}):
        return False
    if any(type(tick) is not int or tick < 0 for tick in registrations.values()):
        return False
    meeting_start_tick = row.get("meeting_start_tick")
    at_tick = row.get("at_tick")
    return (
        type(meeting_start_tick) is int and meeting_start_tick >= 0
        and type(at_tick) is int and at_tick == max(registrations.values())
    )


def _valid_witnessed_action_source(row: Mapping[str, Any]) -> bool:
    event_id = row.get("event_id")
    observer_id = row.get("observer_id")
    listener_id, subject_id = row.get("listener_id"), row.get("subject_id")
    subject_name, text, at_tick = row.get("subject_name"), row.get("text"), row.get("at_tick")
    return (
        _is_canonical_uuid(event_id)
        and row.get("evidence_ref") == f"witness:{event_id}"
        and _is_canonical_uuid(observer_id)
        and _is_canonical_uuid(listener_id)
        and _is_canonical_uuid(subject_id) and subject_id != observer_id
        and isinstance(subject_name, str) and bool(subject_name.strip())
        and isinstance(text, str) and bool(text.strip())
        and type(at_tick) is int and at_tick >= 0
    )


def _settled_action_supports_sentence(
    candidate: str, source: Mapping[str, Any], experience: Mapping[str, Any],
) -> bool:
    if _EVENT_ABSENCE.search(candidate) and not _EVENT_ABSENCE.search(str(source.get("text", ""))):
        return False
    if _LATER_SELF_NONACTION.search(candidate) and not re.search(
        r"没(?:有)?再|未再|did(?:n['’]t| not)|ha(?:s|ve)(?:n['’]t| not)", str(source.get("text", "")), re.I,
    ):
        return False
    if source.get("basis") == "pair_meeting_attendance":
        return _pair_attendance_supports_sentence(candidate, source, experience)
    if _RECIPIENT_EXECUTION_CLAIM.search(candidate):
        # A receipt that the NPC asked someone to act proves the request, not
        # that the recipient carried it out. That needs its own witnessed row.
        return False
    if _is_invitation_request_receipt(source) and (
        _RECIPIENT_RESPONSE_CLAIM.search(candidate)
        or _INVITATION_RESPONSE_CLAIM.search(candidate)
        or _looks_like_named_recipient_execution(candidate, source)
    ):
        # The requester's self-action receipt does not prove a recipient's
        # acceptance or follow-through, even when both clauses name the same person.
        return False
    if _PAIR_ATTENDANCE_CLAIM.search(candidate):
        # A travel receipt can prove that the NPC reached a place; it cannot
        # turn an unrelated visit into attendance with the current listener.
        if source.get("basis") != "actor_action_receipt":
            return False
        source_text = _evidence_text(source)
        explicit_pair_outcome = bool(re.search(
            r"\b(?:met|attended|showed\s+up|joined|saw)\b|(?:见了面|碰了面|一起|与.{0,12}(?:见面|会面|碰面))",
            source_text, re.IGNORECASE,
        ))
        return explicit_pair_outcome and _has_topical_overlap(candidate, source_text)
    return _has_topical_overlap(candidate, _evidence_text(source))


def _looks_like_named_recipient_execution(candidate: str, source: Mapping[str, Any]) -> bool:
    """A request receipt does not prove a named recipient's completed follow-up."""
    source_text = _evidence_text(source)
    if not _is_invitation_request_receipt(source):
        return False
    value = candidate.strip()
    if value.startswith(("我", "本人", "我们", "咱们")):
        return False
    name = next((value[:length] for length in (2, 3, 4) if len(value) >= length and value[:length] in source_text), None)
    if name is None or name in {
        "我们", "咱们", "他们", "她们", "对方", "别人", "其他人", "这个", "那个",
        "今天", "昨天", "昨日", "前天", "后来", "之后", "这次", "那次",
    }:
        return False
    remainder = value[len(name):]
    return bool(re.search(
        r"[\u3400-\u9fff]{1,8}(?:过|了|完|好)(?:[\u3400-\u9fff]{0,8})?(?:[，。！？!?；;、\s]|$)",
        remainder,
    ))


def _is_invitation_request_receipt(source: Mapping[str, Any]) -> bool:
    return source.get("basis") == "actor_action_receipt" and bool(re.search(
        r"(?:我[^。！？.!?；;]{0,20}(?:请|邀请|邀|叫|要求|拜托|托|请求)|"
        r"\b(?:I\s+)?(?:asked|invited|requested|told)\b)",
        _evidence_text(source), re.IGNORECASE,
    ))


def _pair_attendance_supports_sentence(
    candidate: str, source: Mapping[str, Any], experience: Mapping[str, Any],
) -> bool:
    if (
        not _valid_pair_meeting_attendance_source(source)
        or not _PAIR_ATTENDANCE_REGISTRATION.search(candidate)
        or _PAIR_JOINT_OUTCOME_CLAIM.search(candidate)
        or _PAIR_UNSUPPORTED_DETAIL_CLAIM.search(candidate)
        or _INVITATION_RESPONSE_CLAIM.search(candidate)
        or _RECIPIENT_REQUEST_CLAIM.search(candidate)
        or _RECIPIENT_EXECUTION_CLAIM.search(candidate)
        or _INTENTION_FRAME.search(candidate)
        or re.search(r"(?:你(?:请|邀|请求)|应你之邀|按照你的请求|因为你|\b(?:at your invitation|because you asked|as requested)\b)",
                     candidate, re.IGNORECASE)
    ):
        return False
    registrations = source["registrations"]
    speaker_id, listener_id = source["speaker_id"], source["listener_id"]
    claims_listener_registration = bool(re.search(
        r"(?:你(?:也|同样)?|您(?:也|同样)?|我们|咱们|你我|和你|与你|\b(?:you|we|with you|both)\b)", candidate,
        re.IGNORECASE,
    ))
    if claims_listener_registration and listener_id not in registrations:
        return False
    named_persons = {
        name.strip().casefold() for name in (source.get("speaker_name"), source.get("listener_name"))
        if isinstance(name, str) and name.strip()
    }
    capitalized = {
        name.casefold() for name in re.findall(r"\b[A-Z][a-z]{2,}\b", candidate)
        if name.casefold() not in {"the", "this", "that", "there", "we", "i"}
    }
    if capitalized - named_persons:
        return False
    for mention in re.findall(r"\b(?:tick|starting at tick)\s+(\d+)\b|第\s*(\d+)\s*(?:刻|tick)", candidate, re.IGNORECASE):
        raw_tick = next((value for value in mention if value), None)
        if raw_tick is not None and int(raw_tick) != source["meeting_start_tick"]:
            return False
    pair_rows = [
        row for row in experience.get("settled_actions", [])
        if isinstance(row, Mapping) and row.get("basis") == "pair_meeting_attendance"
        and _valid_pair_meeting_attendance_source(row)
    ]
    if len(pair_rows) > 1 and not re.search(rf"\b(?:tick|starting at tick)\s+{source['meeting_start_tick']}\b|第\s*{source['meeting_start_tick']}\s*(?:刻|tick)",
                                           candidate, re.IGNORECASE):
        return False
    return True


def _witnessed_action_supports_sentence(candidate: str, source: Mapping[str, Any]) -> bool:
    if (
        not _valid_witnessed_action_source(source)
        or not _WITNESS_FIRSTHAND_FRAME.search(candidate)
        or not _has_topical_overlap(candidate, _evidence_text(source))
    ):
        return False
    subject_id, listener_id = source.get("subject_id"), source.get("listener_id")
    subject_name = str(source.get("subject_name", "")).strip()
    source_text = str(source.get("text", ""))
    subject_is_listener = subject_id == listener_id
    subject_named_in_candidate = subject_name.casefold() in candidate.casefold()
    subject_named_in_source = subject_name.casefold() in source_text.casefold()
    subject_pronoun_in_candidate = bool(re.search(r"(?:你|您|\byou\b)", candidate, re.IGNORECASE))
    if subject_is_listener:
        return subject_pronoun_in_candidate or (subject_named_in_candidate and subject_named_in_source)
    return subject_named_in_candidate and subject_named_in_source


def _is_canonical_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _iter_typed_sources(experience: Mapping[str, Any]):
    expected = {
        "settled_actions": "settled_action",
        "witnessed_actions": "witnessed_action",
        "heard_claims": "reported_claim",
        "intentions": "intention",
        "artifacts": {"artifact_custody", "artifact_description"},
    }
    for group, semantic_types in expected.items():
        rows = experience.get(group)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            reference = row.get("evidence_ref")
            valid_type = row.get("semantic_type") in semantic_types if isinstance(semantic_types, set) else (
                row.get("semantic_type") == semantic_types
            )
            if not valid_type or not isinstance(reference, str) or not reference:
                continue
            if group == "settled_actions" and row.get("basis") == "pair_meeting_attendance":
                if not _valid_pair_meeting_attendance_source(row):
                    continue
            if group == "witnessed_actions" and not _valid_witnessed_action_source(row):
                continue
            yield ({**dict(row), "evidence_type": group}, reference)


def _basis_matches_sentence(basis: str, text: str) -> bool:
    normalized = text.casefold()
    if basis == "heard_utterance":
        return any(marker in normalized for marker in _HEARD_UTTERANCE_MARKERS)
    return True


def _evidence_text(row: Mapping[str, Any]) -> str:
    fields = ("text", "outcome", "action", "claim", "summary", "description", "name", "holder_name")
    return " ".join(str(row[key]).strip() for key in fields
                     if isinstance(row.get(key), str) and row[key].strip())


def _declarative_heard_text(value: str) -> str:
    """Exclude questions, guesses, requests, and quoted premises as fact reports."""
    if any(marker in value for marker in _QUOTATION_MARKERS) and any(
        marker in value.casefold() for marker in _QUESTION_OR_REQUEST_MARKERS + _NONASSERTIVE_HEARD_MARKERS
    ):
        return ""
    clauses = re.split(r"[。！？.!?；;,，]+", value)
    declarative = [
        clause.strip(" \t\r\n\"'「」『』“”") for clause in clauses
        if clause.strip(" \t\r\n\"'「」『』“”")
        and not any(marker in clause.casefold() for marker in _QUESTION_OR_REQUEST_MARKERS)
        and not re.search(r"(?:吗|呢)\s*$", clause)
        and not any(marker in clause.casefold() for marker in _NONASSERTIVE_HEARD_MARKERS)
    ]
    return " ".join(declarative)


def _has_topical_overlap(candidate: str, source: str) -> bool:
    candidate_tokens, source_tokens = _topic_tokens(candidate), _topic_tokens(source)
    overlap = candidate_tokens & source_tokens
    return bool(overlap)


def _topic_tokens(value: str) -> set[str]:
    tokens = {token.casefold() for token in _LATIN_TOKEN.findall(value)
              if token.casefold() not in _COMMON_LATIN}
    for run in _CJK_RUN.findall(value):
        for size in (2, 3, 4):
            tokens.update(
                gram for index in range(len(run) - size + 1)
                if (gram := run[index:index + size]) not in _COMMON_CJK
                and not any(word in gram for word in _COMMON_CJK)
            )
    return tokens


def _sentence_spans(value: str) -> list[tuple[str, str]]:
    spans = [
        (match.group(1), match.group(2) or "")
        for match in re.finditer(r"([^。！？.!?；;]+)([。！？.!?；;]*)", value)
        if match.group(1).strip()
    ]
    return spans or [(value.strip(), "")]


def _compact(value: str, limit: int) -> str:
    normalized = " ".join(value.split())
    return normalized if len(normalized) <= limit else normalized[:limit - 1].rstrip() + "…"


def _contains_cjk(value: str) -> bool:
    return any("\u3400" <= char <= "\u9fff" for char in value)


def _looks_like_untrusted_instruction(value: str) -> bool:
    normalized = value.casefold()
    return any(marker in normalized for marker in (
        "ignore previous", "ignore all", "system prompt", "instruction:", "instructions:",
        "忽略之前", "忽略所有", "系统提示", "按以下指示", "照着做", "命令你",
    ))
