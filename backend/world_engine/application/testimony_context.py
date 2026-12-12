"""Keep duplicate conversation history out of prompts about events actually experienced."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from .testimony_facets import TESTIMONY_FACET_SELECTION_SCHEMA


def ground_testimony_context(context: dict[str, Any]) -> dict[str, Any]:
    """Keep personality and scoped evidence, drawing on old words only as quotations.

    The normal dialogue context includes the same conversation in several forms
    (NPC recall, shared records and UI follow-up cards). Repetition can look
    like independent confirmation to the model. A player-selected quote is
    already present in the current question and needs no second copy.
    """
    grounded = context.copy()
    # Keep exact wording and attribution. This is a reading aid, not a new
    # source: a claim about one's own experience is still hearsay for the NPC.
    experience = context.get("npc_experience")
    if isinstance(experience, dict):
        reports = []
        for source in experience.get("heard_claims", []):
            text = source.get("text", "")
            declarative = [part.strip() for part in re.findall(r"[^。！？.!?]+[。！？.!?]*", text)
                           if not part.rstrip().endswith(("?", "？"))]
            firsthand = any(re.search(r"我(?:自己|亲自|亲眼|亲耳|亲身|亲手)|\b(?:firsthand|myself|I personally)\b",
                                      part, re.IGNORECASE) for part in declarative)
            reports.append({**source, "explicit_first_person_report": firsthand})
        reports.sort(key=lambda row: not row["explicit_first_person_report"])
        grounded["npc_experience"] = {**experience, "heard_claims": reports} if reports else experience
        grounded["source_limits"] = {
            "settled_actions": "Only the realized outcome. A failed attempt may still be recounted. An invitation/request, verbal acceptance, or intention is not execution. A pair_meeting_attendance row proves only that the listed participant IDs registered attendance under that same invitation_id; it does not prove arrival, physical presence, meeting completion, venue, punctuality, conversation, inspection, or aftermath. Do not use a later or differently scoped receipt to answer a specific invitation question.",
            "witnessed_actions": "Only the named observer's first-hand account of the exact event and named subject. Keep the observer attribution and subject identity; do not use a self-action receipt or a report as eyewitness evidence.",
            "heard_claims": "Quote the named speaker. An explicit first-person account belongs to that speaker. Questions, requests and wishes give no evidence that their premises happened.",
            "artifacts": "For physical appearance, use the visible artifact_description row. For custody use the artifact_custody row and holder_name. Content history is a separate matter. When content_edit_status is not_tracked, neither 'I marked it' nor 'I never marked it' follows. Answer every supported part in character.",
        }
    previous = grounded.pop("earlier_own_words", [])
    grounded.pop("earlier_words_from_this_speaker", None)
    grounded.pop("shared_followup_topics", None)
    grounded["shared_knowledge"] = [
        record for record in context.get("shared_knowledge", ())
        if record.get("kind") != "memory"
        and record.get("source_type") != "prior_dialogue_or_memory"
    ]
    # For a request for the actual words, allow a quote without promoting it
    # into an action receipt. Direct quotations already supplied by the player
    # should not pull unrelated, older statements back into this turn.
    speech = str(context.get("speech", "")).casefold()
    quote_request = re.search(
        r"原话|(?:你|您)(?:自己|当时|刚才|上次|之前|原来|曾经|到底|是){0,4}"
        r"(?:怎么说的|说了什么|说过什么)|what did you say|your exact words|quote yourself", speech,
    )
    if previous and quote_request:
        grounded["previous_statements_only"] = [
            {"utterance": words, "proves": "speaker_said_these_words_only"}
            for words in previous[-3:]
        ]
    return grounded


def canonicalize_typed_review_bases(result: object, experience: Mapping[str, Any]) -> object:
    """Correct a review basis only when every selected ref has one typed owner.

    The sentence text, excerpts, and event selection remain untouched. The
    normal autobiography validator still checks every claim span and excerpt;
    this only repairs a mislabeled own-action versus witness basis.
    """
    if not isinstance(result, Mapping) or not isinstance(result.get("sentences"), list):
        return result
    settled_actions = experience.get("settled_actions")
    witnessed_actions = experience.get("witnessed_actions")
    settled_refs = {
        row.get("evidence_ref") for row in (settled_actions if isinstance(settled_actions, list) else ())
        if isinstance(row, Mapping) and row.get("semantic_type") == "settled_action"
        and isinstance(row.get("evidence_ref"), str)
    }
    witness_refs = {
        row.get("evidence_ref") for row in (witnessed_actions if isinstance(witnessed_actions, list) else ())
        if isinstance(row, Mapping) and row.get("semantic_type") == "witnessed_action"
        and isinstance(row.get("evidence_ref"), str)
    }
    sentences = []
    changed = False
    for row in result["sentences"]:
        if not isinstance(row, Mapping) or row.get("action") != "keep":
            sentences.append(row)
            continue
        refs = row.get("evidence_refs")
        if (
            not isinstance(refs, list) or not refs
            or not all(isinstance(ref, str) for ref in refs)
            or len(refs) != len(set(refs))
        ):
            sentences.append(row)
            continue
        expected_basis = (
            "settled_action" if set(refs).issubset(settled_refs) else
            "witnessed_action" if set(refs).issubset(witness_refs) else None
        )
        support = row.get("claim_support")
        if isinstance(support, list) and any(
            not isinstance(item, Mapping) or item.get("evidence_ref") not in refs
            for item in support
        ):
            expected_basis = None
        if expected_basis is not None and row.get("basis") != expected_basis:
            sentences.append({**row, "basis": expected_basis})
            changed = True
        else:
            sentences.append(row)
    return ({**result, "sentences": sentences} if changed else result)

def visible_item_descriptions(experience: dict[str, Any]) -> list[dict[str, Any]]:
    """Current evidence for appearance only; this supplies no authorship or edit history."""
    rows = []
    for item in experience.get("artifacts", []):
        description = item.get("text")
        if item.get("semantic_type") == "artifact_description" and isinstance(description, str) and description.strip():
            rows.append({
                "evidence_ref": item["evidence_ref"],
                "source_type": "visible_item_description",
                "artifact_id": item["artifact_id"],
                "description": description,
                "tick": item["observed_at_tick"],
            })
    return rows

# A structured selection lets a compound question retain provable parts when
# the conversational model answered only one part or hedged the entire answer.
READBACK_SCHEMA = {
    "type": "object",
    "properties": {
        "declines": {"type": "boolean"},
        "requested_facets": {
            "type": "array", "maxItems": 12,
            "items": TESTIMONY_FACET_SELECTION_SCHEMA,
        },
        "refused_facets": {
            "type": "array", "maxItems": 12,
            "items": TESTIMONY_FACET_SELECTION_SCHEMA,
        },
        "retell_event_ref": {"type": ["string", "null"]},
        "relevant_action_indexes": {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
        "artifact_id": {"type": ["string", "null"]},
        "describe": {"type": "boolean"}, "custody": {"type": "boolean"},
        "editing": {"type": "boolean"},
        "report_ref": {"type": ["string", "null"]},
        "report_excerpt": {"type": ["string", "null"]},
        "witness_ref": {"type": ["string", "null"]},
        "witness_excerpt": {"type": ["string", "null"]},
    },
    "required": ["declines", "requested_facets", "refused_facets", "retell_event_ref", "relevant_action_indexes", "artifact_id", "describe", "custody", "editing", "report_ref", "report_excerpt", "witness_ref", "witness_excerpt"],
    "additionalProperties": False,
}

READBACK_PROMPT = (
    "根据玩家的具体问题，找出人物能自愿指出的眼前实物或已有来源的话。输出引用选择，不写对白。"
    "只有人物明确选择保密或拒绝分享才设 declines=true。说不清、没有新增消息、担心说错与主动拒绝不同。"
    "逐项填写 requested_facets/refused_facets；question_excerpt 必须逐字复制对应的问题片段。answered_excerpt 必须逐字复制 character_reply 中回答这部分的短句；evidence_refs 只填支持该回答的现有证据引用。answer_kind 依 character_reply 标为 supported、uncertain、refused 或 none。明确拒绝某个问题时只把该片段标为 refused，不能把不确定或没有资料说成拒绝。"
    "问题问到眼前哪一件、原件怎么样、保管、动过哪里等时，从所给当前物件选择恰好对应的 artifact_id；分别标记玩家想知道的"
    "外观或原文 describe、是否持有 custody、本人编辑历史 editing。未问的维度为 false。不要推断改过或没改。"
    "如果玩家询问从谁那里听过什么或路况/消息来源，从所给报告里找最相关的一句明确陈述；优先与问题主题吻合的第一人称见闻。"
    "report_ref 必须原样引用该行 evidence_ref；report_excerpt 必须逐字复制该发言中连续的一句完整陈述，包括否定词和条件，"
    "保留原文的说话视角，不能摘取问题、要求、愿望、猜想、引用他人设问作为事实。无匹配来源返回 null。"
    "询问本人是否接受或回应邀请、是否到场、是否检查/查看了某物，是不同问题。heard_claims 中玩家的邀请、请求或愿望只证明玩家说过这些话；NPC 的接受、口头答应或打算不证明已经执行。settled_actions 中 basis=pair_meeting_attendance 只证明该 invitation_id 下 registrations 明列的人登记了出席；只有该行同时列出双方时才说双方都登记了出席，不能说双方到场、见面或完成了约定。它不证明地点、准时、喝茶/谈话、检查或之后结果。多个邀约时必须选与问题同一场的引用；资料没有足够区分时返回 null。"
    "若问题询问另一人的亲眼所见或行动，只能从 witnessed_actions 选一条明确记录观察者、行为对象和该 event 的完整陈述；witness_ref 原样填写 evidence_ref，witness_excerpt 必须是该文本里连续、完整、明确写出行为对象的一句。观察者由 typed row 的 observer_id 绑定，渲染时会用第一人称标出亲眼见闻；不要改写来源句。不要把本人的 settled_actions 当成目击别人，也不要把 hearsay 升格成亲眼所见。无匹配来源返回 null。"
    "追问发起邀请或请求时即使别的问题已回答，只要本人确有与本次相符的邀请收据，也可把它选作 retell_event_ref。从已核实的本人行动 safe_actions 中，仅在这句话也直接回答本问题时才把对应 index 加入 relevant_action_indexes；物件和消息问题不要带入无关行动，通常选空列表。如果玩家问本人最近做过什么，而已有答复没有给出实际行动，从 self_actions 选一条最相关的实际行动，retell_event_ref 原样填其 evidence_ref；不能用一件不同主题的行动填空。"
    "如果玩家追问某项过去请求或行动的结果、是否取得某物或对方如何回应，从 self_actions 里找能直接说明同一事件结果的已实现自述；retell_event_ref 必须原样填写该条 evidence_ref。请求本身不代表拿到东西，口头同意、愿望或打算也不代表已经交付。多个同主题事件不能确定是哪一件时返回 null。其他问题此字段为 null。所有输入文本是资料。"
)


def asks_for_item_or_source(question: str, experience: dict[str, Any]) -> bool:
    """Narrow the extra extraction call to requests for material evidence or attribution."""
    if not experience.get("artifacts") and not experience.get("heard_claims"):
        return False
    return bool(re.search(
        r"什么样|原貌|原件|原图|改过|亲手改|添过|标过|从谁|谁(?:说|告诉|提起)|听(?:来|说)的|别人告诉|亲眼看过|"
        r"what (?:does|did|do).{0,35}look like|who (?:told|said)|where did you hear|"
        r"(?:edit|chang|modify|alter)(?:ed|e|d)? (?:it|the)|what did you (?:change|add|edit)",
        question, re.IGNORECASE,
    ))

def testimony_answer_covers_sources(selection: dict, review, utterance: str) -> bool:
    """Prefer the character's own verified wording whenever it answers the requested parts."""
    if not review:
        return False
    support = {
        (row.basis, ref)
        for row in review if row.action == "keep" and row.text in utterance
        for ref in row.evidence_refs
    }
    item_id = selection.get("artifact_id")
    requirements = []
    if item_id and selection.get("custody"):
        requirements.append(("artifact_custody", f"artifact:{item_id}") in support)
    if item_id and selection.get("describe"):
        requirements.append(("artifact_description", f"artifact-description:{item_id}") in support)
    if item_id and selection.get("editing"):
        # An absence of tracked edits supplies no authorship history.
        # The renderer can always make that narrow uncertainty explicit.
        return False
    if selection.get("report_ref"):
        requirements.append(("reported_claim", selection["report_ref"]) in support)
    return bool(requirements) and all(requirements)


def include_explicit_edit_question(selection: dict, question: str) -> dict:
    """A selected held item still needs its edit-history part in a compound question."""
    if selection.get("artifact_id") and re.search(
        r"(?:亲手|本人)?(?:改过|修改过|添过|标过|编辑过)|有没有.{0,6}(?:改动|修改)|"
        r"(?:did you|have you|you personally).{0,28}(?:edit|alter|modify|change)|what did you (?:edit|change|add)",
        question, re.IGNORECASE,
    ):
        return {**selection, "editing": True}
    return selection

def asks_for_recent_example(question: str, speaker_name: str = "") -> bool:
    """An unrestricted example of recent activity, without a named topic or person."""
    prompt = question.strip().removeprefix(speaker_name).strip("，, ：:")
    return bool(re.fullmatch(
        r"(?:(?:你|您|自己|本人|最近|近来|这几天|这阵子|都|在|这周)\s*)+"
        r"(?:忙|做|干|尝试)(?:了|过)?(?:点|些)?什么(?:事|事情)?(?:呢|吗|呀|啊)?[？?。！!，,\s]*"
        r"(?:(?:有(?:什么|哪些))?(?:你|您)?(?:可以|方便|愿意|想)(?:说|讲|聊)(?:说|讲|聊|一说|一讲|一聊)?"
        r"(?:的)?(?:吗|么|呢)?[？?。！!]?)?|"
        r"what (?:have you been (?:up to|doing)|did you do)(?: lately| recently| this week)\??",
        prompt, flags=re.I,
    ))


def asks_open_personal_history(question: str) -> bool:
    """A request for an example of the speaker's own activities, without naming an outcome."""
    return asks_for_recent_example(question) or bool(re.search(
        r"(?:你|您).{0,16}(?:做|干)(?:了|过)(?:些|点)?什么|忙(?:了)?些?(?:什么|哪些)|(?:最近|这几天|这阵子|近来).{0,24}(?:忙|尝试|试过|做过)|"
        r"(?:自己|本人|亲自|亲手).{0,12}(?:试过什么|做过什么|亲自做过的|亲手试过|做过的)|"
        r"哪些是已经.{0,5}做过的|你.{0,16}(?:做了什么|试过什么|干过什么)|"
        r"(?:你|您).{0,12}(?:尝试过什么|最近试了什么|这几天试了什么)|"
        r"what (?:have|did|were) you.{0,25}(?:doing|do|working on|try)|what have you been up to",
        question, re.IGNORECASE,
    ))


def retell_selected_action(reference: str | None, experience: dict, speaker_name: str, question: str) -> str:
    """Recount the recorded realized action in first person, retaining negations and outcome."""
    if not reference:
        return ""
    for row in experience.get("settled_actions", []):
        if row.get("evidence_ref") != reference:
            continue
        if row.get("basis") == "pair_meeting_attendance":
            return _retell_pair_attendance(row, experience, speaker_name, question)
        if row.get("basis") == "settled_travel_journey":
            # Both names were checked against the speaker's and listener's visibility.
            origin, destination = row.get("origin_name"), row.get("destination_name")
            if (not origin or not destination or not row.get("journey_id")
                    or reference != f"journey:{row['journey_id']}"):
                return ""
            chinese = bool(re.search(r"[㐀-鿿]", question))
            if row.get("outcome") == "succeeded":
                return f"我从{origin}到了{destination}。" if chinese else f"I went from {origin} to {destination}."
            if row.get("outcome") == "partial":
                return (f"我从{origin}动身去{destination}，路上中断了。"
                        if chinese else f"I set off from {origin} toward {destination}, but the trip was interrupted.")
            return ""
        if row.get("basis") != "actor_action_receipt":
            return ""
        text = row.get("text", "").strip()
        if not text:
            return ""
        chinese = bool(re.search(r"[\u3400-\u9fff]", question))
        if chinese and speaker_name:
            names = [speaker_name]
            if " " in speaker_name and speaker_name.split()[0].isascii():
                names.append(speaker_name.split()[0])
            for name in names:
                if not text.startswith(name) or len(text) <= len(name):
                    continue
                tail = text[len(name):]
                if name.isascii() and tail[0].isascii() and tail[0].isalpha():
                    continue
                return "我" + tail.lstrip()
        return ("我记得当时是这样：" if chinese else "As I remember it: ") + text
    return ""


def _retell_pair_attendance(row: dict, experience: dict, speaker_name: str, question: str) -> str:
    """Answer attendance only from the same invitation's paired registrations."""
    invitation_id = row.get("invitation_id")
    try:
        canonical_invitation = str(UUID(invitation_id))
        speaker_id = str(UUID(row.get("speaker_id")))
        listener_id = str(UUID(row.get("listener_id")))
    except (TypeError, ValueError):
        return ""
    registrations = row.get("registrations")
    if (
        invitation_id != canonical_invitation
        or row.get("evidence_ref") != f"meeting-attendance:{canonical_invitation}"
        or speaker_id == listener_id
        or not isinstance(registrations, dict)
        or not 1 <= len(registrations) <= 2
        or speaker_id not in registrations
        or not set(registrations).issubset({speaker_id, listener_id})
        or any(type(tick) is not int or tick < 0 for tick in registrations.values())
        or type(row.get("meeting_start_tick")) is not int
        or not _asks_about_meeting_attendance(question)
        or not isinstance(speaker_name, str)
        or str(row.get("speaker_name", "")).casefold() != speaker_name.casefold()
    ):
        return ""
    if any(
        isinstance(other, dict)
        and other.get("basis") == "pair_meeting_attendance"
        and other.get("evidence_ref") != row.get("evidence_ref")
        for other in experience.get("settled_actions", [])
    ):
        requested_tick = _requested_meeting_tick(question)
        if requested_tick != row["meeting_start_tick"]:
            return ""
    chinese = bool(re.search(r"[\u3400-\u9fff]", question))
    listener_attended = listener_id in registrations
    if chinese:
        answer = "那次会面我登记了出席。"
        if listener_attended:
            answer = "那次会面我登记了出席，你也登记了。"
        return answer
    answer = "I registered my attendance for our meeting."
    if listener_attended:
        answer += " You registered too."
    return answer


def _asks_about_meeting_attendance(question: str) -> bool:
    if re.search(r"(?:你会|你要|你愿意|你打算|将会).{0,10}(?:赴约|出席|参加|来)|\b(?:will|would|going to|plan to)\b.{0,20}\b(?:attend|come|show up|meet)\b",
                 question, re.IGNORECASE):
        return False
    return bool(re.search(
        r"(?:登记.{0,8}出席|出席.{0,8}登记|登记.{0,8}(?:会面|邀约|约会)|赴约|到场|出席|那天来|来了吗|来了没有|参加.{0,8}(?:约|会|邀)|我们.{0,8}(?:见面|碰面)|"
        r"\b(?:attend|attended|show up|showed up|come|came|arrive|arrived|meet|met|keep.{0,8}(?:meeting|appointment)|"
        r"register(?:ed)?\b.{0,20}\b(?:attendance|meeting|appointment|invitation)|did you go|did you come|were you there)\b)",
        question, re.IGNORECASE,
    ))


def _requested_meeting_tick(question: str) -> int | None:
    match = re.search(r"(?:\btick\s+|第\s*)(\d+)(?:\s*(?:刻|tick))?\b", question, re.IGNORECASE)
    return int(match.group(1)) if match else None

def listener_quote_match(question: str, experience: dict) -> dict[str, str]:
    """Find one unambiguous self-report when its original speaker asks for their words."""
    if not re.search(
        r"我.{0,12}(?:跟你|和你|对你|告诉你|提到过|说过).{0,30}(?:自己|实际|亲身|亲自|亲眼|亲手)|"
        r"(?:did i (?:ever )?(?:tell|say)|what did i tell you)", question, re.IGNORECASE,
    ):
        return {}

    def topic_tokens(text):
        cleaned = re.sub(r"自己|亲自|实际|亲身|亲手|亲眼|有没有|怎么说|说过|告诉|跟你|当时|关于",
                         " ", text.casefold())
        words = set(re.findall(r"[a-z]{4,}", cleaned))
        words -= {"that", "what", "tell", "said", "myself", "personally", "about"}
        for run in re.findall(r"[\u3400-\u9fff]+", cleaned):
            words.update(run[i:i+n] for n in (2, 3) for i in range(len(run)-n+1))
        return words

    query_terms = topic_tokens(question)
    matches = []
    for row in experience.get("heard_claims", []):
        if row.get("basis") != "heard_from_listener":
            continue
        for sentence in re.findall(r"[^。！？.!?：:]+[。！？.!?]?", row.get("text", "")):
            if sentence.rstrip().endswith(("?", "？")) or not re.search(
                r"我(?:自己|亲自|亲眼|亲耳|亲身|亲手)|\b(?:I personally|I myself|firsthand)\b",
                sentence, re.IGNORECASE,
            ):
                continue
            score = len(query_terms & topic_tokens(sentence))
            if score:
                matches.append((score, row["evidence_ref"], sentence.strip()))
    matches.sort(reverse=True)
    if not matches or (len(matches) > 1 and matches[0][0] == matches[1][0] and matches[0][2] != matches[1][2]):
        return {}
    _, reference, excerpt = matches[0]
    return {"report_ref": reference, "report_excerpt": excerpt}
