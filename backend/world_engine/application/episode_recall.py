"""Keep an explicitly requested act separate from a possible later episode."""

import re

from .testimony_coverage import (
    _FacetRequest, _REFUSAL, _UNCERTAINTY, _asks_speaker_to_perform_action,
    _best_scoped_actor_action, _date_actor_action, _issued_request, _relation_doubt,
    _retell_first_person, _REQUEST_MARKERS, _speaker_action_receipt_covers, is_unscoped_testimony_doubt,
)


def restore_episode_anchor(question, answer, experience, name, selection, cleared=()):
    """Recover a unique, actor-owned act when a generic nonanswer covers multiple questions.

    Never infer an outcome or the link between the episodes. A refusal or an
    actual answer about the second episode has priority over automatic recall.
    """
    if (not answer or _REFUSAL.search(answer) or selection.get("declines")
            or selection.get("refused_facets") or re.search('[「」『』“”"]', answer)
            or any(isinstance(item, dict) and item.get("answer_kind") == "refused"
                   for item in selection.get("requested_facets") or ())):
        return answer
    clauses = re.split(r"[。！？?!；;\n]", question)
    links = [s for s in clauses if re.search(r"(?:有什么关系|是否有关|是否同一|有没有联系|有什么联系)", s)]
    if len(links) != 1:
        return answer
    checks = [s for s in clauses if s != links[0] and _asks_speaker_to_perform_action(s)
              and re.search(r"(?:你|您)(?:本人|自己|亲自|当时)?(?:是否|有没有|有无|亲手)", s)
              and not re.search(r"如果|假设|要是|打算|将来|愿不愿|能不能|[“「]", s)]
    if len(checks) != 1:
        return answer
    check = _FacetRequest("first_hand_observation", checks[0])
    source = _best_scoped_actor_action(check, checks[0], experience, preferred_refs=cleared, speaker_name=name)
    if source is None or not _speaker_action_receipt_covers(check, source):
        return answer
    act = _retell_first_person(source["evidence_ref"], experience, name, question)
    if not act or "我" not in act:
        return answer
    # Only collapse a response composed entirely of unresolved clauses.
    # A source report, decision, or answer on another topic is never erased.
    parts = [p.strip() for p in re.split(r"[。！？；;\n]+", answer) if p.strip()]
    # The selector may point to a clarifying question as an "answer".
    # Only let it count as uncertainty if the exact words are still present.
    clarifications = {
        str(item["answered_excerpt"]).strip("。！？；;? ")
        for item in selection.get("requested_facets") or ()
        if isinstance(item, dict) and item.get("answer_kind") == "uncertain"
        and isinstance(item.get("answered_excerpt"), str)
        and item["answered_excerpt"].endswith(("?", "？"))
    }
    if not parts or any(
        not (p in clarifications or is_unscoped_testimony_doubt(p + "。") or _UNCERTAINTY.search(p)
             or re.search(r"没(?:有)?(?:准信|新的?见闻|新消息|.{0,10}亲口.{0,6}说法)|拿不准|不乱猜", p))
        or re.search(r"告诉我|我听说|我已经|我确实|我记得|我答应|我打算|我准备", p)
        for p in parts
    ):
        return answer
    # Require either a non-answer to the whole exchange, or explicit doubt
    # about the speaker's own acts. Keep unrelated uncertainty intact.
    if not is_unscoped_testimony_doubt(answer) and not re.search(
        r"我(?:自己|本人)?(?:实际|到底|当时|亲自)?(?:做过什么|干过什么|做了什么|亲眼见到什么)", answer,
    ):
        return answer
    if any(_REQUEST_MARKERS[facet].search(question) for facet in (
        "reported_source", "artifact_custody", "artifact_editing", "follow_up_intent",
        "recipient_response", "recipient_attendance",
    )):
        return answer
    if any(item.get("answer_kind") == "supported"
           for item in selection.get("requested_facets") or () if isinstance(item, dict)):
        return answer
    link = _relation_doubt(links[0], question)
    if _issued_request(links[0]):
        link = "至于你说的那次邀约，跟那回是不是一回事，我可说不准。"
    return _date_actor_action(act, source, question) + link
