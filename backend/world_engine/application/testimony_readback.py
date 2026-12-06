"""Render dialogue facts from selected, already-scoped experience evidence."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID


_CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_QUOTE_MARKERS = ("「", "」", "『", "』", "“", "”", "‘", "’", '"', "`")
_UUID_LITERAL = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b")
_INTERNAL_META = re.compile(
    r"\b(?:evidence_ref|semantic_type|source_event_id|artifact_id|speaker_id|worldstate|"
    r"tracking_version|content_version|content_edit_status|json)\b|\bbasis\s*=|\bsource\s*=",
    re.IGNORECASE,
)
_ZH_HYPOTHESIS_OR_WISH = (
    "也许", "可能", "大概", "或许", "似乎", "如果", "假如", "要是", "万一",
    "我希望", "我想", "想要", "打算", "计划", "准备", "愿意", "但愿",
)
_ZH_REQUEST_OR_QUESTION = (
    "请", "麻烦", "请问", "能不能", "可以帮我", "你能", "你可以", "好吗", "吗", "呢",
    "务必", "不要", "别去", "别忘", "帮我",
)
_ZH_IMPERATIVE_START = re.compile(r"^(?:试试|试着|记得|务必|不要|别|帮我|请|麻烦)")
_EN_HYPOTHESIS_OR_WISH = re.compile(
    r"\b(?:maybe|perhaps|possibly|probably|if|suppose|assuming|i\s+(?:wish|hope|want|plan|intend)|"
    r"i['’]d\s+like|i\s+would\s+like|might|could|would)\b",
    re.IGNORECASE,
)
_EN_REQUEST_OR_QUESTION = re.compile(
    r"^(?:please\b|could you\b|can you\b|would you\b|will you\b|do you\b|did you\b|are you\b|"
    r"is it\b|what\b|why\b|where\b|when\b|who\b|how\b|does\b|is\b|are\b|have you\b|"
    r"has\b|was\b|were\b|should\b)",
    re.IGNORECASE,
)
_EN_IMPERATIVE_START = re.compile(
    r"^(?:please\s+)?(?:try|go|come|tell|ask|make|bring|take|find|look|check|do|don['’]?t|"
    r"remember|help|show|give|keep|wait|stay|follow|stop|move|leave|call|write|read|send|turn|walk|"
    r"investigate|verify|confirm|visit|meet|open|close|hold|carry|return|leave)\b",
    re.IGNORECASE,
)
_EN_DANGLING_END = re.compile(
    r"\b(?:and|or|but|to|for|because|if|when|which|who|that|of|in|on|at|with|by|as|the|a|an)\s*$",
    re.IGNORECASE,
)
_ZH_DANGLING_END = ("的", "在", "和", "与", "或", "但是", "因为", "如果", "虽然", "而且", "所以", "以及")
_BOUNDARY = set(":：,，;；。！？!?")
_CLAUSE_END = set(".。！？!?")
_DECLARATIVE_END = set(".。")
_QUESTION_END = set("？?")
_WITNESS_FIRSTHAND_FRAME = re.compile(
    r"(?:我(?:亲眼|亲自|亲身|当时)?(?:看到|看见|见到|目睹|看着)|我当时在场|"
    r"\bI\s+(?:saw|watched|witnessed|observed)|\bI\s+was\s+there\s+when\b)",
    re.IGNORECASE,
)


def render_testimony_readback(
    selection: dict[str, Any],
    experience: dict[str, Any],
    speaker_id: UUID,
    listener_id: UUID,
    question: str,
) -> str:
    """Render selected facts only when the selected evidence proves them.

    Selection values are treated as untrusted hints. Artifact flags require a
    current custody row for ``speaker_id`` plus its paired public-description
    row. A report excerpt must match an exact, complete source clause and is
    always framed as something a named person said.
    """
    if not isinstance(selection, dict) or not isinstance(experience, dict):
        return ""
    if not isinstance(question, str) or not question.strip():
        return ""
    chinese = _question_is_chinese(question)
    parts: list[str] = []

    artifact = _selected_artifact(selection, experience, speaker_id)
    if artifact is not None:
        custody, description = artifact
        if selection.get("describe") is True:
            parts.append(_describe_artifact(description["text"], chinese))
        if selection.get("custody") is True and not _description_names_current_holder(
            description["text"], custody,
        ):
            parts.append(_render_custody(chinese))
        if selection.get("editing") is True and custody.get("content_edit_status") == "not_tracked":
            parts.append(_render_edit_uncertainty(chinese))

    report = _selected_report(selection, experience, speaker_id, listener_id)
    if report is not None:
        report_row, excerpt = report
        parts.append(_render_report(report_row, excerpt, listener_id, chinese))

    witness = _selected_witness(selection, experience, speaker_id, listener_id, question)
    if witness is not None:
        _, excerpt = witness
        parts.append(_render_witness(excerpt, chinese))

    return _join_parts(parts, chinese)


def _selected_artifact(
    selection: dict[str, Any], experience: dict[str, Any], speaker_id: UUID,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    raw_id = selection.get("artifact_id")
    if not isinstance(raw_id, str):
        return None
    try:
        artifact_id = str(UUID(raw_id))
        speaker = str(speaker_id)
    except (TypeError, ValueError):
        return None
    if raw_id != artifact_id:
        return None
    rows = experience.get("artifacts")
    if not isinstance(rows, list):
        return None
    custody = next((
        row for row in rows
        if isinstance(row, dict)
        and row.get("semantic_type") == "artifact_custody"
        and row.get("basis") == "tracked_artifact_current_state"
        and row.get("evidence_ref") == f"artifact:{artifact_id}"
        and row.get("artifact_id") == artifact_id
        and row.get("holder_id") == speaker
        and _valid_tick_pair(row)
    ), None)
    description = next((
        row for row in rows
        if isinstance(row, dict)
        and row.get("semantic_type") == "artifact_description"
        and row.get("basis") == "visible_artifact_public_description"
        and row.get("evidence_ref") == f"artifact-description:{artifact_id}"
        and row.get("artifact_id") == artifact_id
        and row.get("content_edit_status") == "not_tracked"
        and isinstance(row.get("text"), str)
        and _sentence_text(row["text"])
        and not _has_nested_quotes(row["text"])
        and not _UUID_LITERAL.search(row["text"])
        and not _INTERNAL_META.search(row["text"])
        and _valid_tick_pair(row)
    ), None)
    if custody is None or description is None:
        return None
    if custody.get("content_edit_status") != "not_tracked":
        return None
    return custody, description


def _valid_tick_pair(row: dict[str, Any]) -> bool:
    at_tick = row.get("at_tick")
    observed_at_tick = row.get("observed_at_tick")
    return (
        type(at_tick) is int and type(observed_at_tick) is int
        and 0 <= at_tick <= observed_at_tick
    )


def _selected_report(
    selection: dict[str, Any], experience: dict[str, Any], speaker_id: UUID, listener_id: UUID,
) -> tuple[dict[str, Any], str] | None:
    reference = selection.get("report_ref")
    excerpt = selection.get("report_excerpt")
    if not isinstance(reference, str) or not reference or not isinstance(excerpt, str):
        return None
    rows = experience.get("heard_claims")
    if not isinstance(rows, list):
        return None
    row = next((
        item for item in rows
        if isinstance(item, dict)
        and item.get("evidence_ref") == reference
        and item.get("semantic_type") == "reported_claim"
        and item.get("basis") in {"heard_from_listener", "shared_public_report", "shared_typed_report"}
    ), None)
    if row is None:
        return None
    source_speaker = row.get("speaker_id")
    source_name = row.get("speaker_name")
    if not isinstance(source_speaker, str) or not isinstance(source_name, str):
        return None
    try:
        UUID(source_speaker)
    except ValueError:
        return None
    if not source_name.strip() or source_name.casefold().strip() in {"unknown source", "unknown"}:
        return None
    if _UUID_LITERAL.search(source_name):
        return None
    if _INTERNAL_META.search(source_name):
        return None
    # A pair-private report must be the listener's own prior words. Shared
    # reports may name another speaker, but the projector must have supplied a
    # stable, non-null attribution.
    basis = row.get("basis")
    if basis == "heard_from_listener" and source_speaker != str(listener_id):
        return None
    if basis != "heard_from_listener" and source_speaker == str(speaker_id):
        # A self-owned claim is not hearsay merely because it is shared.
        return None
    source_text = row.get("text")
    if not isinstance(source_text, str):
        return None
    clause = _validated_excerpt(source_text, excerpt)
    if clause is None:
        return None
    return row, clause


def _selected_witness(
    selection: dict[str, Any], experience: dict[str, Any], speaker_id: UUID, listener_id: UUID, question: str,
) -> tuple[dict[str, Any], str] | None:
    reference = selection.get("witness_ref")
    excerpt = selection.get("witness_excerpt")
    if not isinstance(reference, str) or not reference or not isinstance(excerpt, str):
        return None
    rows = experience.get("witnessed_actions")
    if not isinstance(rows, list):
        return None
    row = next((
        item for item in rows
        if isinstance(item, dict)
        and item.get("evidence_ref") == reference
        and item.get("semantic_type") == "witnessed_action"
        and item.get("basis") == "witnessed_action_receipt"
    ), None)
    if row is None:
        return None
    event_id = row.get("event_id")
    observer_id, row_listener_id = row.get("observer_id"), row.get("listener_id")
    subject_id, subject_name = row.get("subject_id"), row.get("subject_name")
    if (
        not isinstance(event_id, str)
        or reference != f"witness:{event_id}"
        or row.get("observer_id") != str(speaker_id)
        or row_listener_id != str(listener_id)
        or not isinstance(subject_id, str)
        or not isinstance(subject_name, str)
        or not subject_name.strip()
        or subject_id == observer_id
        or not isinstance(row.get("text"), str)
        or type(row.get("at_tick")) is not int or row["at_tick"] < 0
    ):
        return None
    try:
        if str(UUID(event_id)) != event_id or str(UUID(observer_id)) != observer_id:
            return None
        if str(UUID(row_listener_id)) != row_listener_id or str(UUID(subject_id)) != subject_id:
            return None
    except (TypeError, ValueError):
        return None
    source = row["text"]
    subject_is_listener = subject_id == str(listener_id)
    subject_in_question = (
        subject_name.casefold() in question.casefold()
        or (subject_is_listener and bool(re.search(r"(?:你|您|我|\byou\b|\bme\b|\bmy\b)", question, re.IGNORECASE)))
    )
    if not subject_in_question:
        return None
    if subject_is_listener:
        if not re.search(r"(?:你|您|\byou\b)", source, re.IGNORECASE) and subject_name.casefold() not in source.casefold():
            return None
        if not re.search(r"(?:你|您|\byou\b)", excerpt, re.IGNORECASE) and subject_name.casefold() not in excerpt.casefold():
            return None
    else:
        if subject_name.casefold() not in source.casefold() or subject_name.casefold() not in excerpt.casefold():
            return None
    clause = _validated_excerpt(source, excerpt)
    if clause is None:
        return None
    if not _witness_question_matches(question, clause):
        return None
    return row, clause


def _witness_question_matches(question: str, excerpt: str) -> bool:
    stop = {
        "about", "been", "being", "could", "did", "does", "have", "here", "just", "last",
        "that", "them", "then", "there", "they", "this", "were", "what", "when", "where",
        "with", "would", "your", "yesterday", "今天", "昨天", "最近", "你", "我", "他", "她",
    }
    question_tokens = {token.casefold() for token in re.findall(r"[A-Za-z0-9]{4,}", question)} - stop
    source_tokens = {token.casefold() for token in re.findall(r"[A-Za-z0-9]{4,}", excerpt)} - stop
    for value, tokens in ((question, question_tokens), (excerpt, source_tokens)):
        for run in re.findall(r"[\u3400-\u9fff]+", value):
            for size in (2, 3, 4):
                tokens.update(run[index:index + size] for index in range(len(run) - size + 1))
    return bool(question_tokens & source_tokens)


def _validated_excerpt(source: str, excerpt: str) -> str | None:
    if not excerpt or excerpt != excerpt.strip() or len(excerpt) > 700:
        return None
    if _has_nested_quotes(excerpt):
        return None
    if _UUID_LITERAL.search(excerpt) or _INTERNAL_META.search(excerpt):
        return None
    source_text = source.strip()
    if len(source_text) > 1200 or any(marker in excerpt for marker in _QUESTION_END):
        return None
    # The chosen text must be a complete contiguous clause. It may omit the
    # source's final full stop (common for model selectors), but it cannot cut
    # through a token or begin/end mid-clause.
    occurrences: list[tuple[int, int]] = []
    cursor = 0
    while True:
        start = source_text.find(excerpt, cursor)
        if start < 0:
            break
        end = start + len(excerpt)
        left_ok = start == 0 or source_text[start - 1] in _BOUNDARY
        right_ok = (
            end == len(source_text)
            or source_text[end] in _BOUNDARY
            or excerpt[-1] in _DECLARATIVE_END
        )
        has_sentence_end = excerpt[-1] in _DECLARATIVE_END or (
            end < len(source_text) and source_text[end] in _DECLARATIVE_END
        )
        if left_ok and right_ok and has_sentence_end:
            occurrences.append((start, end))
        cursor = start + 1
    for start, end in occurrences:
        if not _is_complete_declarative_clause(excerpt):
            continue
        # If an immediate next sentence states an explicit qualification, keep
        # that contiguous source too so a positive fragment is not overread.
        remainder = source_text[end:]
        context = _adjacent_explicit_uncertainty(remainder)
        if context:
            return excerpt + context
        if excerpt[-1] not in _CLAUSE_END and end < len(source_text) and source_text[end] in _CLAUSE_END:
            return excerpt + source_text[end]
        return excerpt
    return None


def _is_complete_declarative_clause(text: str) -> bool:
    value = text.strip()
    if not value or value[-1] in _QUESTION_END or _has_nested_quotes(value):
        return False
    if value.endswith(("，", ",", "：", ":", "；", ";", "、")):
        return False
    if any(marker in value for marker in ("吗", "呢")):
        return False
    if any(marker in value for marker in _ZH_HYPOTHESIS_OR_WISH + _ZH_REQUEST_OR_QUESTION):
        return False
    if _ZH_IMPERATIVE_START.search(value):
        return False
    if _EN_HYPOTHESIS_OR_WISH.search(value) or _EN_REQUEST_OR_QUESTION.search(value) or _EN_IMPERATIVE_START.search(value):
        return False
    if value.endswith(_ZH_DANGLING_END) or _EN_DANGLING_END.search(value):
        return False
    # Exclamation/question sentences often encode a command, wish or reaction
    # rather than a settled declarative report.
    if value[-1] in "！!":
        return False
    return True


def _adjacent_explicit_uncertainty(remainder: str) -> str:
    if not remainder:
        return ""
    # Include exactly one next complete sentence only when its wording plainly
    # limits the report. This preserves, for example, "I have not verified it."
    match = re.match(r"([。！？!?\s]*)([^。！？!?]+[。！？!?])", remainder)
    if match is None:
        return ""
    sentence = match.group(2).strip()
    folded = sentence.casefold()
    markers = (
        "没有核实", "尚未核实", "未核实", "没有确认", "尚未确认", "不确定", "不知道", "无法确定",
        "not verified", "haven't verified", "have not verified", "not sure", "don't know", "do not know",
        "uncertain", "unverified", "not confirmed", "haven't confirmed", "have not confirmed",
    )
    if not any(marker in folded for marker in markers):
        return ""
    if not _is_complete_declarative_clause(sentence):
        return ""
    return match.group(1) + sentence


def _question_is_chinese(question: str) -> bool:
    cjk = len(_CJK_CHAR.findall(question))
    latin = sum(char.isascii() and char.isalpha() for char in question)
    return cjk >= latin


def _describe_artifact(description: str, chinese: bool) -> str:
    value = _sentence_text(description)
    return f"我看到的是：{value}。" if chinese else f"What I see is: {value}."


def _render_custody(chinese: bool) -> str:
    return "这件东西现在在我手里。" if chinese else "I have it with me now."


def _render_edit_uncertainty(chinese: bool) -> str:
    return "我不清楚它后来有没有被改动过。" if chinese else "I don’t know whether it has been edited since then."


def _render_report(row: dict[str, Any], excerpt: str, listener_id: UUID, chinese: bool) -> str:
    if row.get("speaker_id") == str(listener_id):
        prefix = "我记得你说过：" if chinese else "I remember you saying: "
    else:
        source_name = str(row["speaker_name"]).strip()[:100]
        prefix = f"我记得{source_name}这样说过：" if chinese else f"I remember {source_name} saying: "
    if chinese:
        return f"{prefix}『{excerpt}』"
    return f"{prefix}“{excerpt}”"


def _render_witness(excerpt: str, chinese: bool) -> str:
    if chinese:
        return f"我亲眼看到：『{excerpt}』"
    return f'I saw it happen: “{excerpt}”'


def _sentence_text(value: str) -> str:
    return value.strip().rstrip("。.!！?？")


def _description_names_current_holder(description: str, custody: dict[str, Any]) -> bool:
    folded = description.casefold()
    if any(marker in folded for marker in (
        "我拿着", "我拿在", "我握着", "我持有", "我保管", "在我手里", "在我手中", "由我保管", "我带着",
        "i hold it", "i am holding it", "i'm holding it", "i have it", "held by me", "in my hands",
    )):
        return True
    holder_name = custody.get("holder_name")
    return (
        isinstance(holder_name, str) and bool(holder_name.strip())
        and holder_name.casefold() in folded
        and any(marker in folded for marker in ("保管", "持有", "拿着", "手里", "手中", "held by", "holds"))
    )


def _has_nested_quotes(value: str) -> bool:
    return (
        any(marker in value for marker in _QUOTE_MARKERS)
        or re.search(r"(?<![A-Za-z0-9])'[^'\r\n]{1,120}'(?![A-Za-z0-9])", value) is not None
    )


def _join_parts(parts: list[str], chinese: bool) -> str:
    values = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
    if not values:
        return ""
    separator = "" if chinese else " "
    rendered = separator.join(values)
    if not rendered.endswith(("。", "！", "？", ".", "!", "?", "」", "』", "”")):
        rendered += "。" if chinese else "."
    return rendered[:1200]
