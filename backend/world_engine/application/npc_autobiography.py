"""Guard dialogue about an NPC's own actions with source-bound experience."""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from typing import Any


_CHINESE_SELF_ACTION_QUESTION = re.compile(
    r"(?:你|您)[^。！？?？]{0,36}(?:最近|这几天|这阵子|后来|之后|上次|之前|此前|今天)?"
    r"[^。！？?？]{0,28}(?:做了什么|干了什么|做过什么|干过什么|忙什么|忙些什么|最近怎么样|"
    r"有什么进展|有新情况|有变化|结果怎么样|后来怎样|亲自试过|试过吗|尝试过吗|做过吗|"
    r"听说过吗|只打算|打算去|计划去|准备去|改过吗|修过吗|动过吗|移动过吗|换过吗)"
    r"[^。！？?？]{0,18}(?:吗|呢|没有|还是|[?？])",
    re.IGNORECASE,
)
_CHINESE_SELF_ACTION_WITH_OBJECT_QUESTION = re.compile(
    r"(?:你|您)[^。！？?？]{0,42}(?:做过|试过|听说过|改过|修过|动过|移动过|换过|计划|打算|准备)"
    r"[^。！？?？]{0,22}(?:吗|呢|没有|还是|[?？])",
    re.IGNORECASE,
)
_CHINESE_SELF_ACTION_QUESTION_ALT = re.compile(
    r"(?:你|您)[^。！？?？]{0,34}(?:后来|后续|之后|最近)[^。！？?？]{0,18}"
    r"(?:亲自|自己)?(?:做|干|试|查|修|改|处理|调查|去|计划|打算|准备)[^。！？?？]{0,18}"
    r"(?:了什么|过什么|什么|了没|过吗|了吗|没有|还是)",
    re.IGNORECASE,
)
_ENGLISH_SELF_ACTION_QUESTION = re.compile(
    r"\b(?:what\s+(?:have|did|were)\s+you|have\s+you|did\s+you|were\s+you|"
    r"what\s+have\s+you\s+been\s+up\s+to|any\s+update\s+on\s+what\s+you)\b"
    r".{0,100}\b(?:try|tried|finish|finished|change|changed|repair|repaired|move|moved|"
    r"hear|heard|plan|planned|intend|intended|work\s+on|working\s+on|up\s+to|do|did)\b",
    re.IGNORECASE,
)
_CHINESE_ACTION_ASSERTION = re.compile(
    r"(?:我|本人)(?:最近|这几天|这阵子|今天|刚才|刚刚|后来|上次|此前|之前|昨天)?"
    r"[^。！？.!?；;]{0,20}(?:做了|干了|试过|尝试|去过|去了|到过|完成了|办成了|修了|改了|"
    r"动过|移动过|标了|换了|交过|拿过|带过|听说过|听到了|冻了|冻硬|演了|打算|计划|准备|"
    r"worked|tried|went|finished|completed|changed|repaired|moved|marked|heard|froze|planned|intended)",
    re.IGNORECASE,
)
_ENGLISH_ACTION_ASSERTION = re.compile(
    r"\bI\s+(?:recently\s+|earlier\s+|before\s+|today\s+|yesterday\s+|just\s+|actually\s+)?"
    r"(?:did|went|tried|finished|changed|repaired|moved|marked|heard|froze|planned|intended|"
    r"worked\s+on|[a-z]+ed)\b",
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
    r"动过|标过|换过)"
    r"|\b(?:i|we)\s+(?:have\s+)?(?:never|not|haven't|didn't|did\s+not)\s+"
    r"(?:heard|seen|done|tried|changed|edited|repaired|drawn|written|marked|made|gone)\b",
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
                        "settled_action", "reported_claim", "heard_utterance", "intention", "artifact_custody",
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
    return bool(_CHINESE_ACTION_ASSERTION.search(text) or _ENGLISH_ACTION_ASSERTION.search(text))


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
    if is_npc_autobiographical_question(question) or contains_autobiographical_assertion(candidate):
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
        "settled_action", "reported_claim", "heard_utterance", "intention", "artifact_custody",
        "artifact_description",
        "non_factual", "unsupported",
    }
    expected_types = {
        "settled_action": "settled_actions",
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
            if valid and basis == "reported_claim":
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
) -> str:
    """Keep cleared wording and make uncertainty refer to what remains unknown."""
    is_chinese = _contains_cjk(question)
    preserved = [row.text + row.ending for row in review or () if row.action == "keep"]
    if not preserved:
        return "这事我说不准。" if is_chinese else "I’m not sure about that."
    answer = ("" if is_chinese else " ").join(preserved).strip().rstrip("，,；;：:— ")
    if not answer.endswith(("。", "！", "？", ".", "!", "?")):
        answer += "。" if is_chinese else "."
    if any(row.action == "replace" for row in review or ()):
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
        and row.basis in {"settled_action", "reported_claim", "heard_utterance", "intention"}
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


def _iter_typed_sources(experience: Mapping[str, Any]):
    expected = {
        "settled_actions": "settled_action",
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
