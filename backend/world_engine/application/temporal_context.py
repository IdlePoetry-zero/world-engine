"""Build a small temporal context from a character's authorized public view."""

from __future__ import annotations

import re
from typing import Any, Mapping


TEMPORAL_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "minimum": 0, "maximum": 31},
                    "action": {"enum": ["keep", "replace", "non_current_evidence"]},
                    "safe_intent": {"enum": ["neutral", "interested", "investigate", "defer"]},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                },
                "required": ["index", "action", "safe_intent", "evidence_refs"],
                "additionalProperties": False,
            },
            "minItems": 1,
            "maxItems": 32,
        },
    },
    "required": ["sentences"],
    "additionalProperties": False,
}

_CJK_RUN = re.compile(r"[\u3400-\u9fff]+")
_LATIN_TOKEN = re.compile(r"[a-z]{4,}")
_CURRENT_MODIFIERS = (
    "眼下", "现在", "目前", "当下", "当前", "此刻", "今天", "如今", "仍", "还在", "还没",
    "仍在", "仍未", "尚未", "依旧", "持续", "继续", "没消停", "没停", "没有结束",
    "right now", "currently", "at present", "today", "still", "ongoing", "continues", "persists",
    "hasn't stopped", "has not stopped", "hasn't ended", "has not ended",
)
_COMMON_CJK_NGRAMS = frozenset({
    "之后", "以前", "过去", "现在", "当前", "当下", "此刻", "今天", "如今", "仍然", "依旧",
    "如果", "因为", "但是", "而且", "所以", "可以", "需要", "事情", "这件", "这个", "那个",
    "是否", "可能", "应该", "觉得", "知道", "看到", "没有", "不是", "已经", "出现", "发生",
    "调查", "核对", "计划", "行动", "人物", "记录", "当前", "之后", "附近", "方面",
})
_COMMON_LATIN_TOKENS = frozenset({
    "after", "before", "that", "this", "with", "from", "have", "your", "about", "there", "their",
    "then", "when", "where", "what", "which", "would", "could", "should", "still", "today", "now",
    "currently", "ongoing", "continues", "persists",
})


def shared_public_temporal_projection(
    first_projection: Mapping[str, Any], second_projection: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep only public temporal entries visible in both participants' scenes.

    Scene opportunities are intentionally omitted because eligibility can vary
    by character. The shared dialogue context receives no player's private
    scene options or an NPC's private plan.
    """
    first_metadata = first_projection.get("metadata")
    second_metadata = second_projection.get("metadata")
    if not isinstance(first_metadata, Mapping):
        first_metadata = {}
    if not isinstance(second_metadata, Mapping):
        second_metadata = {}

    shared: dict[str, Any] = {}
    first_description = first_metadata.get("public_description")
    if isinstance(first_description, str) and first_description == second_metadata.get("public_description"):
        shared["metadata"] = {"public_description": first_description}

    for field, key in (("local_ambient_observations", "id"), ("story_milestones", "record_id")):
        left, right = first_projection.get(field), second_projection.get(field)
        if not isinstance(left, list) or not isinstance(right, list):
            continue
        right_ids = {row.get(key) for row in right if isinstance(row, Mapping) and row.get(key) is not None}
        common = [row for row in left if isinstance(row, Mapping) and row.get(key) in right_ids]
        if common:
            shared[field] = common
    return shared


def pair_dialogue_temporal_evidence(
    letters: list[object],
    *,
    speaker_id: object,
    listener_id: object,
    current_tick: int,
    recent_window_ticks: int,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return pair-visible letter history and IDs of recent dated reports.

    Only letters authored by this NPC, or letters from this listener that the
    NPC has read, enter the pair view. Old letters stay visible as history but
    cannot be cited as current evidence.
    """
    rows: list[tuple[int, str, dict[str, Any]]] = []
    current_ids: set[str] = set()
    speaker_key, listener_key = str(speaker_id), str(listener_id)
    for letter in letters:
        sender_id = str(getattr(letter, "sender_id", ""))
        recipient_id = str(getattr(letter, "recipient_id", ""))
        sent_tick = getattr(letter, "sent_tick", None)
        letter_id = getattr(letter, "letter_id", None)
        text = getattr(letter, "text", None)
        if (not isinstance(sent_tick, int) or not isinstance(text, str) or letter_id is None
                or sent_tick > current_tick):
            continue
        if (sender_id, recipient_id) == (speaker_key, listener_key):
            direction = "sent_by_speaker"
        elif (sender_id, recipient_id) == (listener_key, speaker_key) and getattr(letter, "read_tick", None) is not None:
            direction = "read_from_listener"
        else:
            continue
        ref = f"letter:{letter_id}"
        is_recent = current_tick - sent_tick <= max(0, recent_window_ticks)
        if is_recent:
            current_ids.add(ref)
        rows.append((sent_tick, str(letter_id), {
            "evidence_ref": ref,
            "time_status": "recent_pair_report" if is_recent else "historical_pair_report",
            "direction": direction,
            "sent_tick": sent_tick,
            "text": text,
        }))
    rows.sort(key=lambda item: (item[0], item[1]))
    return [row for _, _, row in rows[-8:]], current_ids


def current_temporal_evidence(
    temporal_context: Mapping[str, Any],
    pair_letters: list[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Build the allowlisted evidence set used by the temporal reply audit."""
    inner = temporal_context.get("temporal_context")
    inner = inner if isinstance(inner, Mapping) else {}
    sources: list[dict[str, Any]] = []
    admissible_ids: set[str] = set()
    for row in inner.get("active_local_observations", []):
        if not isinstance(row, Mapping) or row.get("id") is None:
            continue
        evidence_ref = f"observation:{row['id']}"
        sources.append({"evidence_ref": evidence_ref, **dict(row)})
        admissible_ids.add(evidence_ref)
    for row in pair_letters:
        if not isinstance(row, Mapping) or row.get("time_status") != "recent_pair_report":
            continue
        evidence_ref = row.get("evidence_ref")
        if isinstance(evidence_ref, str):
            sources.append(dict(row))
            admissible_ids.add(evidence_ref)
    return sources, admissible_ids


def knowledge_temporal_source_type(record: object) -> str:
    """Label whether a knowledge record is history, a report, or a source observation."""
    if getattr(record, "kind", None) == "memory" or getattr(record, "speech_reply_to", None) is not None:
        return "prior_dialogue_or_memory"
    provenance = getattr(record, "provenance", ())
    if any(getattr(item, "kind", None) == "pack" for item in provenance):
        return "pack_background"
    if getattr(record, "kind", None) == "observation" and getattr(record, "source_event_id", None) is not None:
        return "event_observation"
    if getattr(record, "kind", None) in {"belief", "rumor", "claim"}:
        return "fallible_report"
    return "knowledge_record"


def temporal_review_required(candidate: str, historical_sources: list[str]) -> bool:
    """Flag a reply that reuses a historical topic in present-time language."""
    if not candidate.strip():
        return False
    candidate_topics = _topic_tokens(candidate)
    current_language = _has_current_language(candidate)
    if not candidate_topics or not current_language:
        return False
    for source in historical_sources:
        if candidate_topics.intersection(_topic_tokens(source)):
            return True
    return False


def validated_temporal_review(
    candidate: str,
    result: object,
    *,
    historical_sources: list[str],
    admissible_evidence_ids: set[str],
) -> str | None:
    """Keep independently cleared spans, cite risky kept spans, template all corrections."""
    if not isinstance(result, Mapping):
        return None
    rows = result.get("sentences")
    spans = _sentence_spans(candidate)
    risky_spans = [
        (index, original, ending)
        for index, (original, ending) in enumerate(spans)
        if temporal_review_required(original, historical_sources)
    ]
    if not isinstance(rows, list) or len(rows) != len(risky_spans):
        return None
    reviewed: dict[int, str] = {}
    replacement_indices: set[int] = set()
    for row, (index, original, ending) in zip(rows, risky_spans, strict=True):
        if not isinstance(row, Mapping) or row.get("index") != index:
            return None
        action = row.get("action")
        safe_intent = row.get("safe_intent")
        references = row.get("evidence_refs")
        if (action not in {"keep", "replace", "non_current_evidence"} or safe_intent not in {
            "neutral", "interested", "investigate", "defer",
        } or not isinstance(references, list)
                or any(not isinstance(item, str) for item in references)
                or len(references) != len(set(references))
                or not set(references).issubset(admissible_evidence_ids)):
            return None
        if action == "non_current_evidence":
            if references or not _is_non_current_evidence_statement(original):
                return None
            reviewed[index] = original + ending
            continue
        if action == "keep" and references:
            reviewed[index] = original + ending
            continue
        if references:
            return None
        if safe_intent == "investigate" and not _contains_investigation_intent(original):
            safe_intent = "neutral"
        if safe_intent == "interested" and not _contains_interest_intent(original):
            safe_intent = "neutral"
        if safe_intent == "defer" and not _contains_deferral_intent(original):
            safe_intent = "neutral"
        reviewed[index] = _safe_temporal_replacement(safe_intent, original) + _replacement_ending(ending, original)
        replacement_indices.add(index)
    rendered = [reviewed.get(index, original + ending) for index, (original, ending) in enumerate(spans)]
    return _collapse_repeated_fallbacks(rendered, replacement_indices).strip() or None


def _safe_temporal_replacement(safe_intent: str, reference_text: str) -> str:
    if any("\u3400" <= char <= "\u9fff" for char in reference_text):
        return {
            "neutral": "关于这件事，我目前还不能确认它现在的情况",
            "interested": "关于这件事，我目前还不能确认它现在的情况，不过愿意听听你掌握的线索",
            "investigate": "关于这件事，我目前还不能确认它现在的情况；我想先弄清楚再说",
            "defer": "这件事我现在还不能确认；至于接下来的安排，我暂时不作承诺",
        }[safe_intent]
    return {
        "neutral": "I can't confirm the current situation",
        "interested": "I can't confirm the current situation, but I'd like to hear what you know",
        "investigate": "I can't confirm the current situation; I'd like to verify it first",
        "defer": "I can't confirm this now, and I haven't decided whether to agree",
    }[safe_intent]


def _replacement_ending(original_ending: str, reference_text: str) -> str:
    is_cjk = any("\u3400" <= char <= "\u9fff" for char in reference_text)
    if is_cjk and original_ending in {"." , "!", "?"}:
        return {".": "。", "!": "！", "?": "？"}[original_ending]
    if original_ending:
        return original_ending
    return "。" if is_cjk else "."


def conservative_temporal_reply() -> str:
    """Fallback used when the independent temporal review is invalid or unavailable."""
    return "关于这件事，我目前还不能确认它现在的情况。"


def conservative_temporal_rewrite(candidate: str, historical_sources: list[str]) -> str:
    """Replace only stale-risk sentence spans when the audit call fails."""
    spans = _sentence_spans(candidate)
    rendered: list[str] = []
    replacement_indices: set[int] = set()
    for index, (span, ending) in enumerate(spans):
        if temporal_review_required(span, historical_sources):
            rendered.append(_safe_temporal_replacement("neutral", span) + _replacement_ending(ending, span))
            replacement_indices.add(index)
        else:
            rendered.append(span + ending)
    return _collapse_repeated_fallbacks(rendered, replacement_indices).strip() or conservative_temporal_reply()


def _collapse_repeated_fallbacks(rendered: list[str], generated_indices: set[int]) -> str:
    """Collapse only adjacent identical server-generated fallback sentences."""
    output: list[str] = []
    previous_generated_key: str | None = None
    for index, text in enumerate(rendered):
        if index in generated_indices:
            key = re.sub(r"[。！？.!?\s]+$", "", text)
            if key == previous_generated_key:
                continue
            previous_generated_key = key
        else:
            previous_generated_key = None
        output.append(text)
    return "".join(output)


def temporal_sentence_spans(candidate: str) -> list[dict[str, Any]]:
    """Expose stable sentence indexes to the independent dialogue auditor."""
    return [
        {"index": index, "text": text + ending}
        for index, (text, ending) in enumerate(_sentence_spans(candidate))
    ]


def temporal_risk_sentence_spans(candidate: str, historical_sources: list[str]) -> list[dict[str, Any]]:
    """Expose only stale-risk spans with their original sentence indexes."""
    return [
        {"index": index, "text": text + ending}
        for index, (text, ending) in enumerate(_sentence_spans(candidate))
        if temporal_review_required(text, historical_sources)
    ]


def _normalized_text(value: str) -> str:
    return "".join(char for char in value.casefold() if char.isalnum() or "\u3400" <= char <= "\u9fff")


def _topic_tokens(value: str) -> set[str]:
    tokens = {token for token in _LATIN_TOKEN.findall(value.casefold()) if token not in _COMMON_LATIN_TOKENS}
    for run in _CJK_RUN.findall(value):
        for size in (2, 3, 4):
            tokens.update(
                gram for index in range(len(run) - size + 1)
                if (gram := run[index:index + size]) not in _COMMON_CJK_NGRAMS
            )
    return tokens


def _has_temporal_language(value: str) -> bool:
    normalized = _normalized_text(value)
    return any(_normalized_text(marker) in normalized for marker in _CURRENT_MODIFIERS)


def _has_current_language(value: str) -> bool:
    normalized = _normalized_text(value)
    return any(_normalized_text(marker) in normalized for marker in _CURRENT_MODIFIERS)


def _is_non_current_evidence_statement(value: str) -> bool:
    """Recognize narrow statements about testimony/evidence, not event status."""
    normalized = _normalized_text(value)
    if any(marker in normalized for marker in (
        "但是", "不过", "然而", "可是", "but", "however", "yet",
    )):
        return False
    historical_correction = bool(re.search(
        r"(?:没说|没有说|未曾说|从没说|没提过|没有提过|没声称|没有声称|没报告|没有报告)"
        r"[^。！？.!?；;]{0,36}(?:现在|今天|目前|当下|仍|正在|发生|出现|见到|看见|见过|持续)",
        value,
    )) or bool(re.search(
        r"\b(?:i|we|you)\s+(?:never said|didn't say|did not say|have not said|haven't said|"
        r"never claimed|didn't claim|did not claim|never reported|didn't report|did not report)\b"
        r".{0,60}\b(?:now|today|currently|still|happening|ongoing|saw|seen)\b",
        value,
        flags=re.IGNORECASE,
    ))
    lacks_evidence = any(marker in normalized for marker in (
        "没有证据", "没证据", "缺乏证据", "没有依据", "缺乏依据", "无法确认", "不能确认", "尚未核实",
        "没法确认", "没什么可报", "没有什么可报", "无可报告",
        "noevidence", "withoutevidence", "cannotconfirm", "cantconfirm", "notenoughinformation",
        "nothingtoreport", "nothingmoretoreport", "unverified", "unconfirmed",
    ))
    return historical_correction or lacks_evidence


def _contains_investigation_intent(value: str) -> bool:
    normalized = _normalized_text(value)
    return any(token in normalized for token in (
        "想调查", "想核实", "想确认", "想查清", "想看看", "想去看看", "想去", "想先去", "愿意去",
        "愿意调查", "愿意核实",
        "去调查", "去核实", "去看看", "check", "investigate", "lookinto", "findout",
        "wantto", "wouldliketo",
    ))


def _contains_interest_intent(value: str) -> bool:
    normalized = _normalized_text(value)
    return any(token in normalized for token in (
        "愿意听", "想听", "乐意听", "愿意聊", "想聊", "愿意说", "happytohear", "interestedin",
    ))


def _contains_deferral_intent(value: str) -> bool:
    normalized = _normalized_text(value)
    return any(token in normalized for token in (
        "先不", "暂时不", "还不答应", "别算我答应", "不能答应", "不作承诺", "之后再说",
        "没心思", "没有心思", "不想切磋", "不想答应",
        "notyet", "notnow", "cannotcommit", "cantcommit", "decidelater",
    ))


def _sentence_spans(value: str) -> list[tuple[str, str]]:
    """Split dialogue while retaining punctuation for deterministic reconstruction."""
    spans = [
        (match.group(1), match.group(2) or "")
        for match in re.finditer(r"([^。！？.!?；;]+)([。！？.!?；;]*)", value)
        if match.group(1).strip()
    ]
    return spans or [(value.strip(), "")]

def build_temporal_context(
    *,
    current_tick: int,
    day_seconds: int,
    public_projection: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the current clock and player-visible public temporal evidence.

    The projection is already filtered for the actor. In particular, this does
    not read author-only story reactions, future followups, or other actors'
    plans. Public milestones are deliberately labeled as settled history.
    """
    if day_seconds <= 0:
        raise ValueError("day_seconds must be positive")

    metadata = public_projection.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    description = metadata.get("public_description")

    local_observations = public_projection.get("local_ambient_observations")
    public_opportunities = public_projection.get("scene_opportunities")
    public_milestones = public_projection.get("story_milestones")

    return {
        "world_clock": {
            "tick": int(current_tick),
            "day_length_ticks": int(day_seconds),
            "elapsed_days_since_world_start": round(current_tick / day_seconds, 3),
        },
        "temporal_context": {
            "world_start_description": description[:4000] if isinstance(description, str) else None,
            "active_local_observations": list(local_observations[:8])
            if isinstance(local_observations, list) else [],
            "public_opportunities": list(public_opportunities[:8])
            if isinstance(public_opportunities, list) else [],
            "settled_public_story_milestones": list(public_milestones[-24:])
            if isinstance(public_milestones, list) else [],
        },
    }
