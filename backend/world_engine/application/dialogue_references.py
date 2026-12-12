"""Resolve conversational deixis without turning a quote into an action receipt."""
from __future__ import annotations

import re

_MENTION = re.compile(
    r"(?:刚才|刚刚|方才|上句|上一句|上回|前面|之前|先前|早些时候)(?:你|您)?"
    r"(?:提(?:到|起|过)?|说(?:过|到)?|讲(?:过|到)?|聊(?:到|起|过)?|提及)"
    r"|(?:你|您)(?:刚才|刚刚|方才|之前|先前|前面|上回|早些时候)?"
    r"(?:说|提(?:到|起)?|讲|聊)(?:过|到|起)?的(?:那|这)?(?:件事|件|一回|事|句话|段话|内容)?"
    r"|(?:回到|说回|再说)(?:刚才|方才|刚刚|前面|上回|之前|先前)?(?:那|这)?(?:件事|件|话题|段话)"
    r"|(?:刚才|方才|刚刚|上回|前面)(?:那|这)(?:件事|一回|段话|句话)"
    r"|\b(?:as|about|back to) (?:you )?(?:just )?(?:mentioned|said|were saying|brought up)\b"
    r"|\byou (?:just )?(?:mentioned|said|spoke of|brought up)\b", re.I,
)
_REFUSAL = re.compile(
    r"(?:不想|不愿|不便|不能|不方便|不打算)(?:意|再|多|细)?(?:说|提|谈|告诉|聊)|别问|"
    r"rather not|won't discuss|don't want to (?:talk|discuss|say|tell)|prefer not to|let's not get into it", re.I,
)
_NO_INFO = re.compile(r"(?:我|这|那|具体|这个|那件事|别的|其他|还|也|真|可|就|实在|都|呢|啊|啦|了|呀|唔|嗯|[，,。！!\s]|记不清|没什么|没啥|不知道|说不准|不确定|说不好|想不起来|没有|没说过|不记得|没提过)+")
_PHANTOM = re.compile(r"(?:这|那)?两(?:件事|回|次).{0,15}(?:联系|关系).{0,12}(?:不准|不好|不清|不知道|不确定|不愿谈)|how (?:those|these|the) two .{0,20}(?:relate|connect)", re.I)


def asks_about_previous_turn(text):
    if not isinstance(text, str):
        return False
    # An acknowledgement of a previously stated identity can precede an
    # independent new question. Only bind the clause actually being asked.
    clauses = re.split(r"[；;。]\s*(?:另外|另一个问题|换个话题|说到别的)[，,：:]?", text, maxsplit=1)
    if len(clauses) == 2:
        prefix, tail = clauses
        if not re.search(r"[?？]|怎么|什么|谁|是否|吗", prefix) and re.search(r"自己是|你是|身份是", prefix):
            return bool(_MENTION.search(tail))
    return bool(_MENTION.search(text))


def asks_for_concrete_evidence(question: str) -> bool:
    """Recognize a request to inspect a particular source, not a quoted source label."""
    if not isinstance(question, str):
        return False
    has_question_form = bool(re.search(r"[?？]|什么|哪些|哪(?:个|位|里|处)|谁|如何|怎样|what|who|where", question, re.I))
    if not has_question_form:
        return False
    clauses = [part for part in re.split(r"[?？。！!;；,，\n]+", question) if part.strip()]
    return bool(
        (_MATERIAL_NOUN.search(question)
         and (_MATERIAL_CONTENT_QUERY.search(question) or _MATERIAL_ACCESS_QUERY.search(question)))
        or any(_DIRECT_SOURCE_QUERY.search(clause) for clause in clauses)
    )


_NO_EPISODE = re.compile(
    r"(?:(?:我|这阵子|最近|近来|嘛|倒是|其实|也|确实|眼下|实在|暂时|还|真|并|可|[,， ])){0,10}"
    r"(?:没(?:有)?(?:什么|啥)(?:亲历的)?(?:新鲜|特别|具体|别的|更多)?(?:的)?(?:事儿?|事情|经历|消息|话)?"
    r"(?:(?:想|能|好|可|要|值得)(?:多|再)?(?:特意)?(?:拿出来)?(?:说|聊|讲|谈|提)(?:的)?(?:事儿?|事情|经历)?)?"
    r"|(?:我)?(?:亲眼见到|自己(?:实际)?做过)什么[,，]?(?:我)?(?:现在)?(?:还)?说不准)"
    r"[啦呢呀啊吧哦了。！!… ]*"
)
_STATUS_PREFIXES = (
    "最近", "近来", "这阵子", "这段时间", "眼下", "这边", "我", "嘛", "倒是", "其实", "也",
    "确实", "真", "都", "一如既往",
)
_STATUS_PHRASES = frozenset({
    "还行", "还好", "还不错", "还挺好", "还挺不错", "还过得去", "挺好", "挺好的", "挺不错", "不错", "一般", "就那样",
    "平平淡淡", "平平常常", "平静", "清静", "清闲", "太平", "照旧", "照常", "老样子",
    "一切正常", "一切照常", "一切如常", "日子照常过", "日子照常", "没什么变化", "没有什么变化",
    "平安无事", "难得清静", "难得清闲", "正适合偷个懒", "正适合歇会儿", "适合偷个懒", "适合歇会儿",
    "还算平静", "还算安稳", "还算正常", "过得不错", "过得还不错", "过得还好", "过得还行", "过得去",
})


def _generic_status_reply(words: str) -> bool:
    """Accept short mood/routine summaries without treating them as incidents."""
    parts = [part.strip() for part in re.split(r"[,，、;；]+", words.strip(" \t\r\n。！？!?…")) if part.strip()]
    if not parts:
        return False
    meaningful = False
    for part in parts:
        part = part.strip(" \t\r\n。！？!?…")
        changed = True
        while changed and part:
            changed = False
            for prefix in _STATUS_PREFIXES:
                if part.startswith(prefix) and len(part) > len(prefix):
                    part = part[len(prefix):].lstrip(" ，,、;；")
                    changed = True
                    break
        if not part:
            continue
        if part not in _STATUS_PHRASES and not re.fullmatch(
            r"(?:一切(?:还算)?(?:正常|如常|照常)|日子(?:一直)?照常(?:过)?|过得(?:还)?(?:不错|还好|还行|去)|"
            r"(?:最近)?(?:也)?就那样|难得(?:清静|清闲))", part,
        ):
            return False
        meaningful = True
    return meaningful


def _no_episode_clause(words: str) -> bool:
    normalized = re.sub(r"(?:…|\.{2,})+", "", words)
    return bool(_NO_EPISODE.fullmatch(normalized) or _NO_INFO.fullmatch(normalized)
                or _generic_status_reply(normalized))
_HYPOTHETICAL = re.compile(
    r"如果|假如|要是|倘若|假使|假设|假定|万一|不妨设|设想|想象|打个比方|比如说|例如|"
    r"\b(?:if|suppose|assuming|would have|could have|might have)\b", re.I,
)
_PERSONAL_EXPERIENCE = re.compile(
    r"亲历|亲身|亲自|亲手|亲眼|亲耳|本人|自己.{0,12}(?:做|干|经历|见|听|看到|听到)|"
    r"(?:first[ -]?hand|personally|what have i done)", re.I,
)
_SOURCE_CLASSIFICATION = re.compile(
    r"(?:哪些|哪件|什么|多少)(?:是|属于|算)?[^。！？!?\n]{0,14}"
    r"(?:听来的|听说的|传闻|转述|别人(?:告诉|说|提到)的|听(?:谁|哪位)说的)", re.I,
)
_MATERIAL_NOUN = re.compile(
    r"(?:纸(?:条|上|片)?|信(?:件|上|里)?|照片|原图|图片|截图|账(?:本|簿|上|里)?|"
    r"票据|收据|凭条|记录|文件|文档|资料|材料|证词|物证|证据|录音|影像|留言|批注|标记|报告|笔记|"
    r"\b(?:letter|photo|image|screenshot|ledger|receipt|record|document|file|report|note|recording|evidence)\b)", re.I,
)
_MATERIAL_CONTENT_QUERY = re.compile(
    r"(?:(?:写|记|画|标|说)(?:了|着|过)?(?:什么|啥|哪些|哪句话|谁)|内容(?:是什么|写了什么)?|"
    r"记载|显示|画(?:了|着)?什么|标(?:了|着)?什么|改(?:了|过)?什么|"
    r"哪(?:个|一|些)?字|谁(?:写|改|添|标|在|出现在|被拍到)|什么(?:样|内容|结论|结果)|(?:原貌|原样)|"
    r"what.{0,24}(?:say|show|read|look like|contain)|(?:who|where).{0,16}(?:wrote|edited|changed|added))", re.I,
)
_DIRECT_SOURCE_QUERY = re.compile(
    r"(?:谁|哪位|什么人).{0,14}(?:告诉|说|提到|提起|讲|传来)|"
    r"(?:告诉|说|提到|提起|讲|听到|听来).{0,12}(?:谁|哪位|什么人)|"
    r"(?:从哪(?:里)?听|从谁(?:那(?:里)?)?听|听谁(?:说|讲)|谁(?:告诉|跟你说)|来源(?:是|在|于)?谁)|"
    r"\b(?:who told|who said|where did you hear|who did you hear)\b", re.I,
)
_MATERIAL_ACCESS_QUERY = re.compile(
    r"(?:是谁|哪来的|哪一(?:份|个)|谁(?:拿|交|写|改|添|标)|看(?:一看|一下|看吗)?|看看|"
    r"给我看|出示|拿出来|有没有|是否|够不够|是什么|在不在|能不能看|可以看|"
    r"show|see|look at|have|is there)", re.I,
)
_PERSONAL_ACTION_REQUEST = re.compile(
    r"亲历|亲身|亲自.{0,12}(?:做|干|办|查|核|整理|问|忙|行动)|亲手.{0,12}(?:做|干|办|查|核|整理|问)|"
    r"(?:自己|本人).{0,16}(?:做|干|办|查|核|整理|问|忙|经历)|"
    r"(?:哪些|什么|哪件).{0,16}(?:是)?(?:你|自己|本人).{0,8}(?:做|干|办|查|核|亲历)|"
    r"(?:你|您).{0,16}(?:做|干|办|查|核|整理|问|忙)(?:了|过|的)?(?:些|点)?(?:什么|哪些|哪件)|"
    r"what (?:did|have) you.{0,24}(?:do|done|work on)|what have you been up to|personally.{0,20}(?:do|work)", re.I,
)
_AFTERMATH_QUESTION = re.compile(
    r"后来|之后|后面|后续|影响|牵涉|涉及|改(?:变)?(?:了)?主意|结果|afterward|afterwards|affect|involve|"
    r"change.{0,12}mind|result", re.I,
)
_PERSONAL_ACTION_UNKNOWN = re.compile(
    r"^(?:(?:我)?(?:自己|本人)?(?:实际|亲自|亲身|亲手)?(?:做过|做了|干过|干了|办过|办了|"
    r"经历过|亲历过|忙过|做|干)(?:什么|哪些|哪件(?:事)?|些事|的事)?"
    r"[，, ]*(?:我)?(?:现在|也|还)?(?:说不准|不清楚|不知道|不能确定|没把握|不确定|不记得|记不清|想不起来)"
    r"|我(?:现在)?(?:不知道|不清楚|不能确定|没把握|不确定|不记得|记不清|想不起来)"
    r"(?:自己|本人)?(?:实际|亲自|亲身|亲手)?(?:做过|做了|干过|干了|办过|办了|经历过|亲历过|忙过)(?:什么|哪些|哪件(?:事)?)?)[。！!… ]*$",
    re.I,
)
_UNKNOWN_WORDING = re.compile(
    r"我(?:现在|也|还)?(?:说不准|不清楚|不知道|不能确定|没把握|不确定|不敢说|没有这方面的依据|没法确认|不记得|记不清|想不起来)|"
    r"(?:don't know|not sure|cannot tell|can't tell)", re.I,
)


def _aftermath_topic(question: str) -> str:
    """Keep the asked consequence in the speaker's follow-up without answering it."""
    clauses = [part.strip(" ，,;；") for part in re.split(r"[?？。！!;；,，\n]+", question)
               if part.strip(" ，,;；")]
    topic = next((part for part in reversed(clauses) if _AFTERMATH_QUESTION.search(part)), "")
    if not topic:
        return ""
    topic = re.sub(r"^(?:(?:你|您)?(?:知道|清楚|明白|想知道|想问|了解)|do you know|are you sure)\s*", "", topic, flags=re.I)
    topic = re.sub(r"[，, ]*(?:你|您)?(?:清楚|知道|明白|确定|记得)(?:吗|不)?[，, ]*$", "", topic)
    topic = re.sub(r"[，, ]*(?:你|您)?(?:有把握|能确定|能说清)(?:吗)?[，, ]*$", "", topic)
    topic = re.sub(r"[，, ]*(?:吗|呢|吧|呀|嘛|了|\?)+$", "", topic, flags=re.I)
    topic = topic.strip(" ，,;；:：")
    if not topic or len(topic) > 80:
        return ""
    return topic


# The player can put anything in a question. Only echo a bounded,
# attribution-free topic, never an asserted outcome or an embedded instruction.
_OPEN_EFFECT = re.compile(
    r"(?:至于)?(?:这件事|那件事|这事|那事)?(?:后来|之后|后面|后续)?(?:还|又|到底|究竟)?"
    r"(?:(?:影响|牵涉|涉及|波及)(?:了|到|到了)?(?:谁|哪些人|什么人)"
    r"|(?:谁|哪些人)(?:又|还)?受(?:了|到|到了)?影响"
    r"|(?:是否有|有没有|有没)人(?:后来|之后)?(?:因此|为此)?(?:改|改变)(?:了|过)?(?:主意|决定|想法)"
    r"|(?:又|还)?有(?:什么|哪些)(?:后续|影响|结果|变化)|怎么样|发生了什么)"
    r"(?:[、，,](?:又|还)?有什么(?:影响|后续|结果|变化))?"
)


def _carry_uncertainty_to_aftermath(question: str, answer: str) -> str:
    topic = _aftermath_topic(question)
    uncertainty = _UNKNOWN_WORDING.search(answer)
    if not topic or not uncertainty:
        return ""
    modal = uncertainty.group(0)
    if re.search(r"[\u3400-\u9fff]", question):
        modal = re.sub(r"^(?:我)?(?:自己|本人)?(?:现在|也|还)?", "我", modal)
        if not _OPEN_EFFECT.fullmatch(topic):
            return ""
        return f"{topic}，{modal}。"
    modal = re.sub(r"^(?:I\s+)?", "I ", modal, flags=re.I)
    return f"As for {topic}, {modal.rstrip('.!?')} .".replace(" .", ".")


def no_episode_reply(words: str) -> bool:
    """A topicless non-answer is not the name of an incident or a witness report."""
    parts = [p.strip() for p in re.findall(r"[^。！？!?\n]+[。！？!?]*", words[:1600]) if p.strip()]
    return bool(parts) and all(_no_episode_clause(p)
                               or _REFUSAL.search(p) or p.endswith(("?", "？")) for p in parts)


def unanchored_personal_followup(question, reference):
    """Distinguish a personal-experience follow-up from a concrete new source.

    The model may classify a general question about lived experience as a
    request for a report. Only suppress that inference with no prior referent.
    Physical evidence, listener quotations and separately named sources have
    their own paths and must stay available.
    """
    if not reference or reference["prior_statement_only"] or reference["candidate_count"]:
        return False
    if not (_PERSONAL_EXPERIENCE.search(question) or _SOURCE_CLASSIFICATION.search(question)):
        return False
    return not asks_for_concrete_evidence(question)


def followup_reference_judgment(question, reference):
    """Return structured anchor and source guidance for a follow-up classifier."""
    if reference and reference.get("prior_declined"):
        status = "declined"
    elif asks_for_concrete_evidence(question):
        status = "new_concrete_evidence"
    elif not reference:
        status = "unavailable"
    elif reference.get("prior_declined"):
        status = "declined"
    elif reference.get("candidate_count", 0) > 1:
        status = "ambiguous"
    elif reference.get("candidate_count", 0) == 1:
        status = "single_candidate"
    elif reference.get("prior_statement_only"):
        status = "unmatched_statement"
    else:
        status = "no_narrative_anchor"
    return {
        "anchor_status": status,
        "unanchored_personal_followup": unanchored_personal_followup(question, reference),
        "concrete_evidence_request": asks_for_concrete_evidence(question),
        "candidate_count": reference.get("candidate_count", 0) if reference else 0,
        "prior_declined": bool(reference and reference.get("prior_declined")),
    }


def respect_clarification(answer, reference):
    """Do not fill a genuine question back to the player with assumed testimony."""
    return bool(reference and not reference["prior_statement_only"] and not reference["candidate_count"]
                and no_episode_reply(answer) and answer.rstrip().endswith(("?", "？")))


def statement_excerpt(words: str):
    """Only the immediately preceding speaker turn, never a previous alternative."""
    sentences = []
    refused = False
    for sentence in re.findall(r"[^。！？!?。\n]+[。！？!?]*", words[:1600]):
        sentence = sentence.strip()
        if not sentence or sentence.endswith(("?", "？")):
            continue
        hypothetical = _HYPOTHETICAL.search(sentence)
        if hypothetical:
            prefix = sentence[:hypothetical.start()].strip(" ，,；;：: \"'“”‘’「」『』()（）")
            prefix = re.sub(r"(?:说|讲|提到|想|觉得|认为)(?:过)?$", "", prefix).strip(" ，,；;：: \"'“”‘’「」『』()（）")
            if (not prefix or re.fullmatch(r"(?:我|你|他|她|它)?(?:刚才|刚刚|方才|之前|前面|当时|那时)?", prefix)
                    or not (re.search(r"(?:了|过|曾|已经)", prefix)
                            or re.search(r"\b(?:I|we|he|she)\s+(?:\w+ed|gave|went|saw|heard|made|took|brought|put)\b", prefix, re.I))):
                continue
            sentence = prefix
        if _REFUSAL.search(sentence):
            refused = True
            continue
        if (_no_episode_clause(sentence)
                or re.search(r"^(?:你|您)(?:是|想|到底|究竟)?问", sentence)):
            continue
        sentences.append(sentence)
    return " ".join(sentences)[:480], refused


def reference_view(previous: str, experience: dict):
    """Only intersect the reply with already listener-authorized typed evidence."""
    quote, refused = statement_excerpt(previous)
    terms = _terms(quote)
    candidates = {}
    for group in ("settled_actions", "witnessed_actions", "heard_claims", "intentions"):
        for entry in experience.get(group, []):
            ref = entry.get("evidence_ref")
            overlap = _terms(str(entry.get("text") or "")) & terms
            if ref and (any(len(word) >= 3 for word in overlap) or len(overlap) >= 2):
                candidates[ref] = group
    if len(candidates) > 1:
        counts = {ref: len(_terms(str(entry.get("text") or "")) & terms)
                  for group in ("settled_actions", "witnessed_actions", "heard_claims", "intentions")
                  for entry in experience.get(group, [])
                  if (ref := entry.get("evidence_ref")) in candidates}
        # A recurring name alone cannot compete with a matching phrase.
        if max(counts.values()) >= 8:
            # Prefer a distinctive quoted phrase over a name, one common
            # object and dialogue filler. Never break a tie by recency.
            from difflib import SequenceMatcher

            spans = {
                entry["evidence_ref"]: SequenceMatcher(
                    # A long recurring name is still one search term. It
                    # must not turn a weak match into a second incident.
                    None, _phrases(quote), _phrases(str(entry.get("text") or "")[:480]), autojunk=False,
                ).find_longest_match().size
                for group in set(candidates.values()) for entry in experience.get(group, ())
                if entry.get("evidence_ref") in candidates
            }
            narrow = max(spans.values()) >= 10
            candidates = {ref: kind for ref, kind in candidates.items()
                          if counts[ref] >= 4 and (not narrow or counts[ref] >= 8 or spans[ref] >= 7)}
    if refused:
        anchor_status = "declined"
    elif not quote:
        anchor_status = "no_narrative_anchor"
    elif len(candidates) > 1:
        anchor_status = "ambiguous"
    elif len(candidates) == 1:
        anchor_status = "single_candidate"
    else:
        anchor_status = "unmatched_statement"
    return {
        "prior_statement_only": quote, "prior_declined": refused,
        "candidate_count": len(candidates),
        "matches": [{"ref": ref, "source": group} for ref, group in list(candidates.items())[:8]],
        "anchor_status": anchor_status,
        "guidance": (
            "上一句没有明确叙述可承接。若只问刚才那事，不要另挑一段经历顶上，也不必逐项回答假定的目击和影响。按自己的口气问对方指哪件事或延续拒绝。"
            if not quote else
            "旧话仅定位话题，不证明行动或后果。按来源分别回答，证据有歧义可先确认哪一回。"
        ),
    }


def remove_spurious_comparison(answer: str, question: str, reference: dict) -> str:
    """Discard a boilerplate comparison the player did not request, keeping any refusal."""
    if not reference or re.search(r"联系|关系|同一|两(?:件|回|次)|relat|connect|both", question, re.I):
        return answer
    if not _PHANTOM.search(answer) or _REFUSAL.search(answer):
        return answer
    kept = [part for part in re.findall(r"[^。！？.!?]+[。！？.!?]*", answer)
            if not _PHANTOM.search(part) or len(part) > 52]
    result = "".join(kept).strip()
    if result:
        return result
    return "你指的是哪件事？" if re.search(r"[\u3400-\u9fff]", question) else "Which part do you mean?"


def _phrases(text):
    return re.sub(r"[A-Za-z][A-Za-z'_-]*", "#", text)


def _terms(text):
    # A short-term cap applied once to an entire paragraph can discard the
    # only verb or object after an introductory qualification.
    from .npc_experience import _question_topic_tokens
    return set().union(*(_question_topic_tokens(text[i:i+19]) for i in range(0, min(len(text), 480), 16)))


def restore_mentioned_activity(question, answer, reference, experience, speaker, review):
    """Restore a single, independently supported action lost in a compound retry.

    Prior speech never supplies the answer. Use the exact typed receipt only
    when the surviving reply addresses uncertainty about subsequent effects.
    No choice is made between competing events, recipients or dates.
    """
    if (not reference or reference["prior_declined"] or reference["candidate_count"] != 1
            or _REFUSAL.search(answer)
            or not _PERSONAL_ACTION_REQUEST.search(question)
            or not _AFTERMATH_QUESTION.search(question)
            or not _UNKNOWN_WORDING.search(answer)
            or any(row.action == "keep" and row.basis == "settled_action" and row.text in answer
                   for row in review or ())):
        return answer
    match = reference["matches"][0]
    if match["source"] != "settled_actions":
        return answer
    receipt = next((x for x in experience.get("settled_actions", ())
                    if x.get("basis") == "actor_action_receipt" and x.get("evidence_ref") == match["ref"]), None)
    if (not receipt or receipt.get("outcome") not in {"partial", "succeeded", "failed"}
            or not receipt.get("event_id") or receipt["evidence_ref"] != "event:" + str(receipt["event_id"])):
        return answer
    original_answer = answer
    # Discard only the separate stock observation disclaimer when
    # participation was requested, not seeing another person or outcome.
    if (re.search(r"你(?:本人|自己)?亲历", question)
            and not re.search(r"亲眼|亲耳|看到|看见|目击|观察|听见", question)):
        answer = re.sub(r"(?:^|(?<=[。！]))我亲眼见到什么，我现在说不准。[ ]*$", "", answer) or answer
    text = receipt.get("text") or ""
    if (len(text) > 320 or len(_terms(text) & _terms(reference["prior_statement_only"])) < 4
            or len(_terms(text) & _terms(answer)) >= 3):
        return original_answer
    # Remove a leading speaker name only at an explicit word boundary or
    # where a Latin name ends and the next Chinese phrase begins.
    names = [speaker]
    if " " in speaker:
        names.append(speaker.split()[0])
    for name in names:
        if not name or not text.startswith(name):
            continue
        rest = text[len(name):].strip()
        if not rest or (rest[0].isascii() and rest[0].isalpha() and not text[len(name)].isspace()):
            return original_answer
        text = ("我" if re.search(r"[\u3400-\u9fff]", question) else "I ") + rest
        break
    if not text.startswith(("我", "I ")):
        return original_answer
    observation_requested = bool(re.search(r"亲眼|亲耳|看到|看见|目击|观察|听见|witness|saw|heard", question, re.I))
    if _PERSONAL_ACTION_UNKNOWN.fullmatch(answer.strip()):
        if observation_requested:
            return answer
        answer = _carry_uncertainty_to_aftermath(question, answer)
        if not answer:
            return original_answer
    # A generic denial of what was just established contradicts the receipt.
    # Retain uncertainty about effects separately, never manufacture an effect.
    if re.fullmatch(r"(?:这|那)?我(?:现在|也|还|确实)?(?:说不准|记不清|不确定|不知道)(?:自己|我)?(?:亲眼|亲身|亲手)?(?:见到|看到|经历|做)(?:了|过)?什么[。！!…]*", answer.strip()):
        if observation_requested:
            return answer
        answer = _carry_uncertainty_to_aftermath(question, answer)
        if not answer:
            return original_answer
    return text + ("" if text.endswith(("。", "!", "！", "?")) else " ") + answer


def order_qualification(answer):
    """Put a detached closing qualification back behind a restored receipt."""
    match = re.fullmatch(r"((?:不过|至于|但这|别的近况|其他的事)[^。！？]{1,90}[。！？])((?:我记得当时是这样：|那天我|我当时|我).+)", answer)
    if match and re.search(r"不敢|不准|不清|不知道|不确定|没把握|没什么想多说", match[1]) and not _REFUSAL.search(answer):
        return match[2] + match[1]
    return answer


_AFTER_UNKNOWN = re.compile(
    r"(?:至于)?(?:这件事|那件事|这事|那事)?(?:后来|之后|后面)?(?:到底|究竟)?影响(?:了|到|到了)?谁"
    r"(?:[，,]|——)?(?:这(?:个)?)?我(?:也|就|还|可|现在|实在|真的|确实|真)?(?:不知道|不清楚|说不准|不能确定|不敢说|不确定|没把握)[。！!]?"
)


def _one_supported_action(question, answer, reference, experience, review):
    """Do not append an inability to recall an action just verified and kept.

    A generic alternative (what did you see OR do?) permits a personal
    action. An additional, separate witness question still needs its own
    answer. Only a unique receipt shared by the old and new turns qualifies.
    """
    if (not reference or reference.get("candidate_count") != 1 or reference.get("prior_declined")
            or _REFUSAL.search(answer) or not _PERSONAL_ACTION_REQUEST.search(question)
            or not _OPEN_EFFECT.fullmatch(_aftermath_topic(question))):
        return False
    match = reference["matches"][0]
    if match["source"] != "settled_actions":
        return False
    ref = match["ref"]
    if not any(row.get("basis") == "actor_action_receipt" and row.get("event_id")
               and row.get("evidence_ref") == ref == "event:" + str(row["event_id"])
               and row.get("outcome") in {"partial", "failed", "succeeded"}
               for row in experience.get("settled_actions", ())):
        return False
    return any(
        row.action == "keep" and row.basis == "settled_action" and row.text in answer
        and tuple(row.evidence_refs) == (ref,) for row in review or ()
    )


def verified_followup_answer(question, answer, reference, experience, review):
    """Avoid a second facet pass when both parts have an exact answer.

    Keep a verified self-action and an explicitly unclaimed aftermath. A
    question that asks separately for a witness or a source needs full review.
    No rejected claim can become evidence through this path.
    """
    if not _one_supported_action(question, answer, reference, experience, review):
        return None
    parts = [part.strip() for part in re.split(r"[？?。！!；;]", question) if part.strip()]
    if len(parts) != 2 or not _OPEN_EFFECT.fullmatch(_aftermath_topic(parts[1])):
        return None
    topic = re.split(r"[,，]", parts[0])[-1].strip()
    if not re.fullmatch(
        r"(?:哪些是)?(?:你|您)?(?:本人|自己|亲身|亲自)?"
        r"(?:亲眼(?:看到|见到|看见)(?:了)?(?:或|或者))?"
        r"(?:亲手|亲自|自己)?(?:做|办|干|亲历|经历)(?:过|了)?(?:什么|哪些|的)", topic,
    ):
        return None
    if (asks_for_concrete_evidence(question) or not asks_about_previous_turn(question)
            or re.search(r"谁|听|证人|别人|其他|另外|还有|也想|以及|[、和与及]", parts[0])):
        return None
    if _UNKNOWN_WORDING.search(answer) or _AFTERMATH_QUESTION.search(answer):
        return None
    for row in review or ():
        words = row.text.strip().rstrip("。！？!")
        doubt = _UNKNOWN_WORDING.search(words)
        if not doubt or doubt.end() != len(words):
            continue
        if _OPEN_EFFECT.fullmatch(words[:doubt.start()].rstrip("，, ")):
            # Only carry the modal. The subject comes from the exact
            # non-asserting question, never from a rejected factual span.
            qualification = _carry_uncertainty_to_aftermath(question, doubt.group())
            if qualification:
                return answer + ("" if answer.endswith(("。", "！", "？")) else "。") + qualification
    return None


def qualify_verified_reply(question, answer, reference, experience, review):
    """Retarget a redundant stock fallback after a generic evidence pass."""
    if not _one_supported_action(question, answer, reference, experience, review):
        return answer
    stock = re.search(
        r"(?<=[。！？])(?:至于)?我(自己实际做过|亲眼见到)(?:了)?什么，我现在说不准。[ ]*$", answer,
    )
    if not stock:
        return answer
    if stock[1] == "亲眼见到" and not re.search(
        r"亲眼(?:看到|见到|看见)(?:了)?(?:或|或者)(?:亲手|亲自|自己)?(?:做|办|干)(?:过|了)?(?:什么|哪些)", question,
    ):
        return answer
    prefix = answer[:stock.start()]
    if re.search(r"后来|之后|后续|影响|牵涉|改了主意", prefix):
        return prefix
    # Preserve just the model's choice of uncertainty wording, never a
    # rejected name, event or inference from the rest of a rejected span.
    for row in review or ():
        words = row.text.strip().rstrip("。！？!")
        doubt = _UNKNOWN_WORDING.search(words)
        if (doubt and doubt.end() == len(words)
                and _OPEN_EFFECT.fullmatch(words[:doubt.start()].rstrip("，, "))):
            return prefix + _carry_uncertainty_to_aftermath(question, doubt.group())
    return prefix + _carry_uncertainty_to_aftermath(question, stock.group())


def retain_qualified_uncertainty(question, answer, reference, review):
    """An explicit non-claim has no event to cite. Keep the speaker's own
    wording only when the entire clause is free of extra people and facts.
    """
    if (not reference or not reference.get("prior_statement_only") or not answer
            or reference.get("prior_declined") or _REFUSAL.search(answer)
            or not re.search(r"影响(?:了|到|到了)?谁", question)
            or re.search(r"影响|后来|之后|我(?:也|还)?(?:不知道|说不准|不清楚|不确定)", answer)):
        return answer
    for row in review or ():
        text = row.text.strip()
        if _AFTER_UNKNOWN.fullmatch(text):
            ending = "" if text.endswith(("。", "！", "？")) else getattr(row, "ending", "")
            return answer + ("" if answer.endswith(("。", "！", "？")) else "。") + text + ending
    return answer


def remove_duplicate_witness_fallback(question, answer, reference, experience):
    """A separate stock witness fallback can be added during coverage *after*
    a receipt was restored. Never erase a question about an actual observation.
    """
    if (not reference or reference["candidate_count"] != 1 or reference["prior_declined"]
            or not re.search(r"你(?:本人|自己)?亲历", question) or _REFUSAL.search(answer)
            or re.search(r"亲眼|亲耳|看到|看见|目击|观察|听见|谁见|见证", question)):
        return answer
    match = reference["matches"][0]
    if match["source"] != "settled_actions":
        return answer
    for row in experience.get("settled_actions", ()):
        if (row.get("evidence_ref") == match["ref"] and row.get("basis") == "actor_action_receipt"
                and len(_terms(row.get("text") or "") & _terms(answer)) >= 4):
            return re.sub(r"(?<=[。！？])我亲眼见到什么，我现在说不准。$", "", answer)
    return answer


def volunteered_action_for_review(question, speaker, draft, experience):
    """Offer a typed source for a rewrite, never any words from a rejected sentence.

    Ambiguity, an explicit refusal or a narrow time window prevents broadening.
    The resulting *draft* still goes through the normal independent fact checks.
    """
    from .testimony_context import asks_for_recent_example, retell_selected_action
    from .testimony_coverage import _date_actor_action, _valid_actor_action_receipt

    if (not draft or _REFUSAL.search(draft) or no_episode_reply(draft)
            or not asks_for_recent_example(question, speaker)):
        return None
    match = reference_view(draft, experience)
    if match["candidate_count"] != 1 or match["matches"][0]["source"] != "settled_actions":
        return None
    ref = match["matches"][0]["ref"]
    row = next((item for item in experience["settled_actions"] if item.get("evidence_ref")==ref), None)
    if not row or not _valid_actor_action_receipt(row) or row.get("outcome") != "succeeded":
        return None
    age = row.get("days_before_current_date")
    narrow = re.search(r"这几天|这周|this week", question, re.I)
    if type(age) is not int or not 0 <= age <= (6 if narrow else 30):
        return None
    if len(row["text"]) > 300 or len(_terms(row["text"]) & _terms(draft)) < 4:
        return None
    wording = retell_selected_action(ref, experience, speaker, question)
    if not wording:
        return None
    return {"source_ref": ref, "recorded_activity": _date_actor_action(wording, row, question)}
