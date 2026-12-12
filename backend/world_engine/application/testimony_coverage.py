"""Complete compound testimony answers without inventing or discarding evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from .testimony_context import asks_for_recent_example, asks_open_personal_history, retell_selected_action
from .testimony_facets import TESTIMONY_FACETS
from .testimony_readback import render_testimony_readback


_FACETS = frozenset(TESTIMONY_FACETS)
_BASIS_BY_FACET = {
    "artifact_description": {"artifact_description"},
    "artifact_custody": {"artifact_custody"},
    "artifact_editing": set(),  # Edit history is not tracked by current item projections.
    "first_hand_observation": {"witnessed_action", "settled_action"},
    "reported_source": {"reported_claim", "heard_utterance"},
    "personal_action": {"settled_action"},
    "invitation": {"settled_action", "witnessed_action"},
    "recipient_response": {"witnessed_action"},
    "recipient_attendance": {"witnessed_action"},
    "recipient_inspection": {"witnessed_action"},
    "follow_up_intent": {"intention"},
    "event_relation": {"settled_action", "witnessed_action"},
}

_REQUEST_MARKERS = {
    "artifact_description": re.compile(r"(?:什么样|外观|看起来|画了哪些|描(?:述|画)|look like|appearance|depict)", re.I),
    # A mention that the NPC is holding an object is not itself a question
    # about custody. Require a question about who/where or whether they hold it.
    "artifact_custody": re.compile(
        r"(?:谁(?:在|还)?(?:拿着|保管|收着)|在谁手里|谁有|哪(?:里|儿)保管|"
        r"(?:你|您)(?:还)?(?:拿着|保管|收着|持有).{0,10}(?:吗|没有|否)|"
        r"(?:是否|有没有).{0,12}(?:拿着|保管|收着|持有)|"
        r"who (?:has|holds|keeps)|where (?:is|do you keep)|do you still (?:have|hold|keep)|is it with you)", re.I,
    ),
    "artifact_editing": re.compile(r"(?:改过|改动|修改|编辑|标注|添过|动过|changed|edited|modified|marked|altered)", re.I),
    "first_hand_observation": re.compile(r"(?:亲眼|亲耳|目击|看见|看到|观察|见过|听见|witness|firsthand|personally saw|personally heard|observed)", re.I),
    "reported_source": re.compile(r"(?:谁(?:跟你|曾|之前)?(?:说|告诉|提到|透风)|从哪(?:里)?来|消息来源|听谁说|谁给你递|报告.{0,12}(?:写|说)|who (?:told|said)|from whom|who did you hear|where did you hear|source of)", re.I),
    "personal_action": re.compile(r"(?:你(?:自己|本人|亲自)?(?:做过|试过|尝试过|行动过|完成过|去过)|what have you done|what did you do|what did you try)", re.I),
    "invitation": re.compile(r"(?:邀请|邀约|谁提出|谁请.{0,8}(?:来|去)|叫.{0,8}(?:来|去|过来)|提出过什么|who invited|who asked .* to)", re.I),
    "recipient_response": re.compile(r"(?:对方.{0,8}(?:如何|怎么|怎样)?(?:回应|回复|回答)|是否(?:答应|接受|同意)|(?:答应|接受|同意)了?吗|how did .{0,20}(?:respond|reply|answer)|did .{0,20}accept)", re.I),
    "recipient_attendance": re.compile(r"(?:对方.{0,8}(?:到场|赴约|来|去)|(?:到场|赴约|出席|参加|来了吗|去了吗)|whether .{0,20}(?:attend|show up)|did .{0,20}(?:come|go|attend))", re.I),
    "recipient_inspection": re.compile(r"(?:对方.{0,8}(?:检查|查看|验过|核实)|(?:检查|查看|验过|验收|核实).{0,8}(?:了吗|过吗|没有)|did .{0,20}(?:inspect|examine|check|verify))", re.I),
    "follow_up_intent": re.compile(r"(?:接下来.{0,8}(?:打算|计划|准备)|之后.{0,8}(?:打算|计划|准备)|后续安排|下一步|what (?:is|are) your next|what do you plan)", re.I),
    "event_relation": re.compile(r"(?:这(?:与|和).{0,50}(?:有什么|什么)关系|两次.{0,20}(?:关系|联系)|是否(?:同一|有关)|how .{0,40}(?:relate|connect)|same episode)", re.I),
}
_ACQUISITION_OUTCOME_QUESTION = re.compile(
    r"(?:讨到|要到|拿到|收到|得到|取到|取得|获得|领到|收下|接过|带走|捡到).{0,30}"
    r"(?:了吗|没有|没|吗|是否|有无|能否|能不能)|"
    r"(?:是否|有没有|有无|能否|能不能).{0,30}(?:讨到|要到|拿到|收到|得到|取到|取得|获得|领到|收下|接过|带走)|"
    r"\b(?:did|had|has|have|whether)\b.{0,100}\b(?:get|got|receive|received|obtain|obtained|"
    r"acquire|acquired|collect|collected|take possession|took possession|pick up|picked up)\b",
    re.I,
)
_RECIPIENT_RESPONSE_QUESTION = re.compile(
    r".{0,36}(?:当时|那时|后来)?.{0,16}(?:怎么|如何|怎样)(?:回应|答复|回复|回答|说)|"
    r".{0,36}(?:回应|答复|回复|回答).{0,12}(?:了吗|没有|吗|当时|那时)|"
    r"\b(?:how|what)\s+(?:did|does|do|has|had)\b.{0,100}\b(?:respond|reply|answer|say)\b|"
    r"\b(?:did|does|do|has|had)\b.{0,100}\b(?:respond|reply|answer)\b",
    re.I,
)
_OUTCOME_TOPIC_NOISE = re.compile(
    r"(?:是否|有没有|有无|了吗|没有|吗|呢|吧|能否|能不能|当时|那时|后来|最近|之前|之后|"
    r"怎么|如何|怎样|回应|答复|回复|回答|说|我|我们|你|您|他|她|对方|自己|本人|亲自|"
    r"讨到|要到|拿到|收到|得到|取到|取得|获得|领到|收下|接过|带走|捡到)|"
    r"\b(?:did|does|do|had|has|have|whether|how|what|he|she|they|you|got|get|received|receive|"
    r"obtained|obtain|acquired|acquire|collected|collect|respond|responded|reply|replied|answer|answered|say|said)\b",
    re.I,
)
_UNCERTAINTY = re.compile(
    r"(?:说不准|说不好|说不上来|不确定|不知道|不清楚|想不起|记不(?:太)?(?:清|准)|没印象|无法确认|没法确认|"
    r"没法确定|没有依据|"
    r"没收到(?:准信|确切消息|答复|回音)|"
    r"can't tell|cannot tell|not sure|don't know|do not know|can't remember|cannot remember|"
    r"don't recall|do not recall|not certain|can't confirm|cannot confirm)", re.I,
)
_NO_FIRSTHAND = re.compile(
    r"(?:没(?:有)?亲眼(?:看见|看到|见到|见着)|未亲眼(?:看见|看到|见到)|没亲自看见|"
    r"did(?:n['’]?t| not) (?:personally )?(?:see|witness)|haven['’]?t (?:personally )?seen|"
    r"not (?:a )?firsthand account)", re.I,
)
_REFUSAL = re.compile(
    r"(?:不愿(?:意)?(?:说|谈|透露|回答)|不方便(?:说|谈|透露)|不想(?:说|谈|透露)|"
    r"不打算回答|不会告诉你|不予回答|won't (?:say|discuss|share|answer)|"
    r"will not (?:say|discuss|share|answer)|don't want to (?:say|discuss|share|answer)|"
    r"do not want to (?:say|discuss|share|answer)|prefer not to (?:say|discuss|share|answer))", re.I,
)
_FACET_TERMS = {
    "artifact_description": re.compile(r"(?:样子|外观|画|描|看起来|look|depict|describe|appearance)", re.I),
    "artifact_custody": _REQUEST_MARKERS["artifact_custody"],
    "artifact_editing": _REQUEST_MARKERS["artifact_editing"],
    "first_hand_observation": _REQUEST_MARKERS["first_hand_observation"],
    "reported_source": _REQUEST_MARKERS["reported_source"],
    "personal_action": _REQUEST_MARKERS["personal_action"],
    "invitation": _REQUEST_MARKERS["invitation"],
    "recipient_response": _REQUEST_MARKERS["recipient_response"],
    "recipient_attendance": _REQUEST_MARKERS["recipient_attendance"],
    "recipient_inspection": _REQUEST_MARKERS["recipient_inspection"],
    "follow_up_intent": _REQUEST_MARKERS["follow_up_intent"],
    "event_relation": _REQUEST_MARKERS["event_relation"],
}


@dataclass(frozen=True, slots=True)
class _FacetRequest:
    facet: str
    scope: str
    answered_excerpt: str | None = None
    evidence_refs: tuple[str, ...] = ()
    answer_kind: str = "none"


def asks_scoped_actor_outcome(question: str) -> bool:
    """Return true only for explicit past acquisition or response questions."""
    return bool(_actor_outcome_question_scopes(question))


def asks_scoped_actor_outcome_and_response(question: str) -> bool:
    """Identify the narrow paired result-plus-response follow-up."""
    kinds = {kind for kind, _scope in _actor_outcome_question_scopes(question)}
    return {"acquisition", "response"}.issubset(kinds)


def has_scoped_actor_outcome_uncertainty(question: str, answer: str) -> bool:
    """Gate the readback pass on an outcome question with an uncertain reply."""
    return bool(
        asks_scoped_actor_outcome(question)
        and isinstance(answer, str)
        and _UNCERTAINTY.search(answer)
        and not _REFUSAL.search(answer)
    )


def scoped_actor_outcome_receipts(
    question: str, experience: Mapping[str, Any], speaker_name: str, *, limit: int = 4,
) -> list[dict[str, Any]]:
    """Return a small topical candidate set; meaning is left to the selector."""
    scopes = _actor_outcome_question_scopes(question)
    rows = experience.get("settled_actions")
    if (
        not asks_scoped_actor_outcome_and_response(question)
        or not isinstance(rows, list)
        or type(limit) is not int or not 1 <= limit <= 8
    ):
        return []
    terms_by_scope = [
        terms for _kind, scope in scopes
        if (terms := _outcome_topic_terms(scope, speaker_name))
    ]
    if not terms_by_scope:
        return []

    ranked: list[tuple[int, int, str, Mapping[str, Any]]] = []
    for row in rows:
        if not isinstance(row, Mapping) or not _valid_actor_action_receipt(row):
            continue
        text = str(row["text"])
        hits_by_scope = [_distinct_topic_hits(terms, text) for terms in terms_by_scope]
        if any(not hits for hits in hits_by_scope):
            continue
        score = sum(len(hits) for hits in hits_by_scope)
        ranked.append((score, row["at_tick"], str(row["evidence_ref"]), row))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [
        {"index": index, "evidence_ref": item[3]["evidence_ref"], "text": item[3]["text"],
         "outcome": item[3].get("outcome"), "at_tick": item[3]["at_tick"]}
        for index, item in enumerate(ranked[:limit])
    ]


def has_scoped_actor_outcome_receipt(
    question: str, selection: Mapping[str, Any], experience: Mapping[str, Any], speaker_name: str,
) -> bool:
    return _selected_scoped_actor_outcome_receipt(question, selection, experience, speaker_name) is not None


def bind_selected_outcome_uncertainty(question: str, selection: Mapping[str, Any], answer: str) -> Mapping[str, Any]:
    """Bind one standalone uncertain answer sentence to the selector's exact outcome facet."""
    if (
        not isinstance(answer, str) or not answer.strip()
        or selection.get("declines") or selection.get("refused_facets")
        or _REFUSAL.search(answer)
    ):
        return selection
    scopes = [scope for _kind, scope in _actor_outcome_question_scopes(question)]
    rows = selection.get("requested_facets")
    if not scopes or not isinstance(rows, list):
        return selection
    eligible = [
        (index, row) for index, row in enumerate(rows)
        if isinstance(row, Mapping)
        and row.get("facet") in {"personal_action", "recipient_response"}
        and row.get("answer_kind") == "uncertain"
        and isinstance(row.get("question_excerpt"), str)
        and any(row["question_excerpt"] in scope or scope in row["question_excerpt"] for scope in scopes)
    ]
    if len(eligible) != 1:
        return selection
    index, selected = eligible[0]
    excerpt = selected.get("answered_excerpt")
    if isinstance(excerpt, str) and excerpt and excerpt in answer:
        return selection
    uncertain_sentences = [
        sentence.strip() for _start, sentence in _sentence_spans(answer)
        if _UNCERTAINTY.search(sentence) and not _REFUSAL.search(sentence)
        and _is_unquoted_exact_answer_sentence(sentence.strip(), answer)
    ]
    if len(uncertain_sentences) != 1:
        return selection
    updated_rows = list(rows)
    updated_rows[index] = {**selected, "answered_excerpt": uncertain_sentences[0]}
    return {**selection, "requested_facets": updated_rows}


def _actor_outcome_question_scopes(question: str) -> list[tuple[str, str]]:
    if not isinstance(question, str) or not question.strip():
        return []
    scopes: list[tuple[str, str]] = []
    for clause in re.split(r"[,，、;；。.!?！？]+", question[:2_000]):
        scope = clause.strip()
        if not scope:
            continue
        if _ACQUISITION_OUTCOME_QUESTION.search(scope):
            scopes.append(("acquisition", scope))
        if _RECIPIENT_RESPONSE_QUESTION.search(scope):
            scopes.append(("response", scope))
    return scopes


def complete_testimony_coverage(
    *,
    question: str,
    selection: Mapping[str, Any],
    answer: str,
    review: Sequence[Any] | None,
    experience: Mapping[str, Any],
    speaker_id: UUID,
    listener_id: UUID,
    speaker_name: str,
    previously_cleared_action_refs: tuple[str, ...] = (),
) -> str:
    """Preserve the reviewed reply and complete each explicitly requested facet.

    The existing semantic selector identifies each clause and can point to an
    exact answered span and its evidence refs. Those hints are validated here
    against the verbatim question, the final answer, the autobiography review,
    and the source typed projection. New factual text comes only from the
    existing strict testimony renderer. Missing answers use short, scoped
    uncertainty or refusal clauses. No provider call is made here.
    """
    if not isinstance(question, str) or not question.strip() or not isinstance(selection, Mapping):
        return answer
    original = answer.strip() if isinstance(answer, str) else ""
    checklist = selection.get("requested_facets")
    if (original and is_unscoped_testimony_doubt(original)
            and not selection.get("declines") and not selection.get("refused_facets")
            and isinstance(checklist, list)):
        # Reusing the whole nonanswer as the answer to several different
        # questions provides no scope or factual grounding for any of them.
        linked = [row for row in checklist if isinstance(row, Mapping)
                  and row.get("answered_excerpt") == original and row.get("answer_kind") != "refused"]
        if len({row.get("facet") for row in linked if isinstance(row.get("facet"), str)}) > 1:
            selection = {**selection, "retell_event_ref": None, "requested_facets": [
                {**row, "answered_excerpt": None, "answer_kind": "none", "evidence_refs": []}
                if row in linked else row for row in checklist
            ]}
    requests = _requested_facets(question, selection, original)
    if (
        original and asks_scoped_actor_outcome(question)
        and not selection.get("declines")
        and not selection.get("refused_facets")
        and not _REFUSAL.search(original)
    ):
        recovered_outcome = _recover_scoped_actor_outcome(
            question, selection, original, experience, speaker_name,
        )
        if recovered_outcome:
            if is_unscoped_testimony_doubt(original):
                return recovered_outcome
            for request in requests:
                if (
                    request.facet in {"personal_action", "recipient_response"}
                    and request.answer_kind == "uncertain"
                    and request.answered_excerpt
                    and _request_matches_outcome_scope(request, question)
                ):
                    corrected = _replace_scoped_uncertainty(
                        request, original, recovered_outcome, requests,
                    )
                    if corrected is not None:
                        return corrected
    if not requests:
        return original
    refusals = _scoped_refusals(selection.get("refused_facets"), question)

    # A temporal review may replace an entire clause with "I'm not sure
    # about that." A colloquial answer may also point vaguely to "another
    # occasion." When the question contains one explicit episode relation,
    # bind that uncertainty to its exact later topic without changing a
    # refusal or a quoted line.
    for item in requests:
        if (item.facet != "event_relation" or item.answer_kind == "refused"
                or (item.facet, item.scope) in refusals
                or _request_has_explicit_refusal(item, original)):
            continue
        excerpt = item.answered_excerpt
        if not _is_generic_relation_doubt(excerpt or ""):
            # If the selector omitted this answer span (or the relation slot
            # altogether), only infer the scope when there is one clear,
            # unquoted generic doubt and no other unanswered facet competing
            # for it.
            if any(other is not item and other.answer_kind not in {"supported", "refused"}
                   for other in requests):
                continue
            excerpt = _find_generic_relation_doubt(original)
        if (excerpt and excerpt in original and _is_generic_relation_doubt(excerpt)
                and _is_unquoted_exact_answer_sentence(excerpt, original)
                and all(other is item or other.answered_excerpt != excerpt for other in requests)):
            explicit = _relation_doubt(
                item.scope, question,
                source_excerpt=excerpt if _OTHER_OCCASION.search(excerpt) else None,
            )
            original = original.replace(excerpt, explicit, 1)
            requests = [
                replace(other, answered_excerpt=explicit, answer_kind="uncertain") if other is item else other
                for other in requests
            ]
            break

    resolved_action_by_scope: dict[tuple[str, str], Mapping[str, Any]] = {}
    if not isinstance(selection.get("retell_event_ref"), str) or not selection.get("retell_event_ref"):
        for request in requests:
            if (
                request.facet == "personal_action"
                and not selection.get("declines") and request.answer_kind != "refused"
                and (request.facet, request.scope) not in refusals
                and not _request_has_explicit_refusal(request, original)
                and not _answer_covers_facet(
                    request, original, review, selection, experience, speaker_id, listener_id, question,
                )
            ):
                row = _best_scoped_actor_action(
                    request, question, experience, preferred_refs=previously_cleared_action_refs,
                    speaker_name=speaker_name,
                )
                if row is not None:
                    resolved_action_by_scope[(request.facet, request.scope)] = row
    recovered_actor_actions = list(resolved_action_by_scope.values())
    missing: list[tuple[_FacetRequest, bool]] = []
    factual_additions: list[tuple[str, str]] = []
    nonanswer_additions: list[tuple[str, str]] = []
    supplied_personal_action = False
    rendered_actor_actions: dict[str, str] = {}
    for request in requests:
        if request.facet == "first_hand_observation":
            already_rendered_action = next((
                (reference, rendered)
                for reference, rendered in rendered_actor_actions.items()
                if rendered in original or any(text == rendered for text, _anchor in factual_additions)
            ), None)
            if already_rendered_action is not None:
                source = _source_for_ref(already_rendered_action[0], experience)
                if source is not None and _speaker_action_receipt_covers(request, source):
                    continue
        # A receipt can cover two acts (e.g. a discussion and an inspection).
        # Verifying the former must not turn the latter into generic amnesia.
        if (
            request.facet == "first_hand_observation"
            and not recovered_actor_actions
            and request.answer_kind in {"none", "uncertain", "supported"}
            and (request.facet, request.scope) not in refusals
            and not _request_has_explicit_refusal(request, original)
        ):
            source = _best_scoped_actor_action(
                request, question, experience, preferred_refs=previously_cleared_action_refs,
                speaker_name=speaker_name,
            )
            if source and _speaker_action_receipt_covers(request, source):
                supported = [row for row in review or () if row.action == "keep"
                             and row.basis == "settled_action" and row.text in original
                             and tuple(row.evidence_refs) == (source["evidence_ref"],)]
                if any(_speaker_action_receipt_covers(request, {"text": row.text}) for row in supported):
                    # The existing spoken clause already describes this concrete
                    # act. A missed selector slot must not add a denial after it.
                    continue
                if supported:
                    text = _retell_first_person(source["evidence_ref"], experience, speaker_name, question)
                    if text:
                        dated = _date_actor_action(text, source, question)
                        # Both the earlier partial recollection and the missing
                        # detail came from this single checked, realized act.
                        first = supported[0]
                        prior = first.text + first.ending
                        if prior in original:
                            original = original.replace(prior, dated, 1)
                        else:
                            factual_additions.append((dated, first.text))
                        recovered_actor_actions.append(source)
                        excerpt = request.answered_excerpt
                        if excerpt and _is_exact_answer_sentence(excerpt, original):
                            linked = [r for r in requests if r is not request and r.answered_excerpt == excerpt]
                            if linked and all(r.facet == "event_relation" and r.answer_kind == "uncertain"
                                              for r in linked):
                                original = original.replace(excerpt, _group_nonanswers(
                                    [(linked[0], False)], _is_chinese(question)), 1)
        covered_action = next((
            row for row in recovered_actor_actions
            if (request.facet, request.scope) not in refusals
            and not _request_has_explicit_refusal(request, original)
            and _speaker_action_receipt_covers(request, row)
        ), None)
        if covered_action is not None:
            # A dated self-action receipt can answer an explicit question
            # about the same action by the speaker. It is not a witness
            # account about somebody else, and does not establish episode links.
            corrected = _remove_scoped_uncertainty(request, original, requests)
            if corrected is not None:
                original = corrected
            continue
        if _answer_covers_facet(request, original, review, selection, experience, speaker_id, listener_id, question):
            continue
        if request.facet == "invitation" and any(
            row.action == "keep" and row.basis == "settled_action"
            and row.text in original and _issued_request(row.text)
            for row in review or ()
        ):
            continue
        refused = (request.facet, request.scope) in refusals
        if _has_scoped_nonanswer(request, original):
            # A bounded actor-owned receipt can correct an uncertain answer
            # about what the speaker did. It cannot override a refusal, and
            # it says nothing about a separate invitation or its relation.
            if request.facet == "personal_action" and not refused:
                rendered = _render_facet(
                    request, question, selection, experience, speaker_id, listener_id, speaker_name,
                    resolved_actor_action=resolved_action_by_scope.get((request.facet, request.scope)),
                    action_retrieval_resolved=(request.facet == "personal_action" and not selection.get("retell_event_ref")),
                )
                corrected = _replace_scoped_uncertainty(request, original, rendered, requests)
                if corrected is not None:
                    original = corrected
                    supplied_personal_action = True
                    reference = selection.get("retell_event_ref")
                    if isinstance(reference, str):
                        rendered_actor_actions[reference] = rendered
            continue
        rendered = "" if refused else _render_facet(
            request, question, selection, experience, speaker_id, listener_id, speaker_name,
            resolved_actor_action=resolved_action_by_scope.get((request.facet, request.scope)),
            action_retrieval_resolved=(request.facet == "personal_action" and not selection.get("retell_event_ref")),
        )
        if rendered:
            if request.facet in {"personal_action", "invitation"} and _issued_request(rendered):
                supplied_personal_action = True
            factual_additions.append((rendered, _group_nonanswers([(request, False)], _is_chinese(question))))
            if request.facet == "personal_action":
                reference = selection.get("retell_event_ref")
                source = _source_for_ref(reference, experience) if isinstance(reference, str) else None
                if source is not None:
                    rendered_actor_actions[reference] = rendered
                supplied_personal_action = True
        else:
            missing.append((request, refused))

    # Keep one non-answer for a group of adjacent missing parts instead of
    # emitting one generic disclaimer after every sentence.
    if supplied_personal_action:
        missing = [(item, refused) for item, refused in missing if refused or item.facet != "personal_action"]
    nonanswer_additions.extend(
        (_group_nonanswers(group, _is_chinese(question)), _group_nonanswers(group, _is_chinese(question)))
        for group in _group_missing_facets(missing)
    )
    return _compose_testimony_reply(original, factual_additions, nonanswer_additions, question)


def _requested_facets(question: str, selection: Mapping[str, Any], answer: str) -> list[_FacetRequest]:
    raw = selection.get("requested_facets")
    requests: list[_FacetRequest] = []
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, Mapping):
                continue
            facet = row.get("facet")
            if not isinstance(facet, str) or facet not in _FACETS:
                continue
            scope_value = row.get("question_excerpt")
            # A model's paraphrase of the question is not a binding scope.
            # Require an exact player-text span so one facet cannot absorb a
            # neighboring clause or a premise the player did not ask about.
            if not isinstance(scope_value, str) or not scope_value or scope_value not in question:
                continue
            scope = scope_value
            if not _scope_asks_facet(facet, scope):
                continue
            excerpt_value = row.get("answered_excerpt")
            excerpt = excerpt_value if isinstance(excerpt_value, str) and excerpt_value and excerpt_value in answer else None
            raw_refs = row.get("evidence_refs")
            refs = tuple(raw_refs) if isinstance(raw_refs, list) and len(raw_refs) <= 8 and all(
                isinstance(ref, str) and ref for ref in raw_refs
            ) else ()
            answer_kind = row.get("answer_kind")
            if not isinstance(answer_kind, str) or answer_kind not in {"supported", "uncertain", "refused", "none"}:
                answer_kind = "none"
            requests.append(_FacetRequest(facet, scope, excerpt, refs, answer_kind))

    # The picker sometimes labels every clause as a question about an object
    # mentioned in earlier dialogue. An explicit request for personal history
    # still has to reach the receipt resolver, even with a nonempty checklist.
    if asks_open_personal_history(question):
        requests = [
            item for item in requests
            if (not item.facet.startswith("artifact_") or _REQUEST_MARKERS[item.facet].search(question))
            and (item.facet != "event_relation" or not _REQUEST_MARKERS["event_relation"].search(question)
                 or _REQUEST_MARKERS["event_relation"].search(item.scope))
        ]
        for clause in re.findall(r"[^，,；;。.!?！？]+", question):
            if (asks_open_personal_history(clause) and not _REFUSAL.search(answer)
                    and not selection.get("declines") and not any(r.facet == "personal_action" for r in requests)):
                requests.append(_FacetRequest("personal_action", clause))
            if (_asks_speaker_to_perform_action(clause) and _action_verb_terms(clause)
                    and not asks_open_personal_history(clause) and not _REQUEST_MARKERS["event_relation"].search(clause)
                    and not _REFUSAL.search(answer) and not selection.get("declines")
                    and not any(r.facet == "first_hand_observation" and (r.scope in clause or clause in r.scope)
                                for r in requests)):
                requests.append(_FacetRequest("first_hand_observation", clause))
            if _REQUEST_MARKERS["event_relation"].search(clause) and not any(r.facet == "event_relation" for r in requests):
                requests.append(_FacetRequest("event_relation", clause))

    # A valid facet checklist can still omit an explicit relationship question.
    # Recover only exact player text that matches the local relation markers.
    for clause in re.findall(r"[^。.!?！？]+(?:[。.!?！？]|$)", question):
        if not _REQUEST_MARKERS["event_relation"].search(clause):
            continue
        if any(
            item.facet == "event_relation" and (item.scope in clause or clause in item.scope)
            for item in requests
        ):
            continue
        requests.append(_FacetRequest("event_relation", clause))

    if not requests and not isinstance(raw, list):
        # Older providers may omit the facet list. Recognize only directly
        # expressed requests; evidence availability alone never creates scope.
        for facet, marker in _REQUEST_MARKERS.items():
            if marker.search(question):
                requests.append(_FacetRequest(facet, question))

    # Asking how someone replied and whether they arrived can occupy a
    # single sentence. Even a partially filled semantic result must account
    # for these explicit questions about the other person's conduct.
    if requests or raw == []:
        kinds = {request.facet for request in requests}
        for clause in re.findall(r"[^，,、;；。.!?！？]+", question):
            if not re.search(r"谁|如何|怎么|怎样|有没有|是否|(?:来|去)没(?:来|去)|了吗|"
                             r"\b(?:did|whether|how|has|was)\b", clause, re.I):
                continue
            for facet in ("invitation", "recipient_response", "recipient_attendance"):
                if facet not in kinds and _REQUEST_MARKERS[facet].search(clause):
                    requests.append(_FacetRequest(facet, clause))
                    kinds.add(facet)

    seen: set[tuple[str, str]] = set()
    return [
        request for request in requests
        if (request.facet, request.scope) not in seen
        and not seen.add((request.facet, request.scope))
    ]


def _scope_asks_facet(facet: str, scope: str) -> bool:
    # The semantic selector owns scope classification. Keep one narrow local
    # guard for a known over-selection failure: a custody facet must contain
    # an actual question about who/where holds an item, not merely call it
    # "the map you're holding" while asking about its contents.
    if (facet == "first_hand_observation"
            and re.search(r"(?:自己|亲自|亲手|本人).{0,5}做过什么|(?:谈|聊|说|讨论)(?:过|了)?(?:些)?什么|what (?:did|have) you (?:personally |yourself )?(?:do\b|talk about|discuss|say)", scope, re.I)
            and not re.search(r"亲眼|亲耳|目击|看到|看见|听见|witness|\b(?:see|saw|hear|heard)\b", scope, re.I)):
        # Asking what the speaker did is answered by their own action;
        # it does not separately ask what they witnessed someone else do.
        return False
    if facet == "event_relation":
        # A who/what/aftermath checklist can describe one and the same event.
        # Only a comparison in the actual player span warrants a link answer.
        return bool(_REQUEST_MARKERS["event_relation"].search(scope) or re.search(
            r"(?:两(?:件|次|回)|之间|两者|跟|与|和).{0,32}(?:关联|关系|联系|相干|同一)|"
            r"relationship between|connection between|connected to|related to", scope, re.I,
        ))
    if facet == "invitation" and not (
        _REQUEST_MARKERS["invitation"].search(scope)
        or re.search(r"约(?:我|你|她|他|谁)|向谁提出|邀(?:我|你|请|了|谁)|invit(?:e|ed|ation)", scope, re.I)
    ):
        return False
    if facet == "invitation" and _REQUEST_MARKERS["event_relation"].search(scope):
        return bool(re.search(r"谁(?:提出|邀|发起)|who (?:initiated|invited|asked)", scope, re.I))
    if facet == "reported_source":
        matcher = _REQUEST_MARKERS.get(facet)
        if not matcher or not matcher.search(scope):
            return False
        if re.search(r"谁提出|谁发起|对方如何回应|who proposed|who initiated", scope, re.I):
            # Who made the proposal is a participant question. Add a hearsay
            # answer only if the same span actually asks how the NPC heard of it.
            return bool(re.search(r"听|告诉|转述|消息|来源|heard|told|source|reported", scope, re.I))
        return True
    if facet != "artifact_custody":
        return True
    matcher = _REQUEST_MARKERS.get(facet)
    return bool(matcher and matcher.search(scope))


def _scoped_refusals(value: object, question: str) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    if not isinstance(value, list):
        return result
    for row in value:
        if not isinstance(row, Mapping):
            continue
        facet, scope_value = row.get("facet"), row.get("question_excerpt")
        if not isinstance(facet, str) or facet not in _FACETS:
            continue
        if not isinstance(scope_value, str) or not scope_value or scope_value not in question:
            continue
        scope = scope_value
        if _scope_asks_facet(facet, scope):
            result.add((facet, scope))
    return result


def _answer_covers_facet(
    request: _FacetRequest,
    answer: str,
    review: Sequence[Any] | None,
    selection: Mapping[str, Any],
    experience: Mapping[str, Any],
    speaker_id: UUID,
    listener_id: UUID,
    question: str,
) -> bool:
    facet = request.facet
    allowed_bases = _BASIS_BY_FACET.get(facet, set())
    if not answer or not allowed_bases:
        return False
    excerpt = request.answered_excerpt
    if request.answer_kind not in {"supported", "uncertain"} or not excerpt:
        return False

    for row in review or ():
        if getattr(row, "action", None) != "keep":
            continue
        basis = getattr(row, "basis", None)
        if basis not in allowed_bases:
            continue
        reviewed_text = getattr(row, "text", "")
        reviewed_sentence = f"{reviewed_text}{getattr(row, 'ending', '')}"
        excerpt_matches_review = bool(
            excerpt == reviewed_sentence
            or (len(excerpt.strip()) >= 2 and excerpt in reviewed_sentence)
            or (len(reviewed_sentence.strip()) >= 2 and reviewed_sentence in excerpt)
        )
        if not reviewed_sentence.strip() or reviewed_sentence not in answer or not excerpt_matches_review:
            continue
        cited = tuple(ref for ref in (getattr(row, "evidence_refs", ()) or ()) if isinstance(ref, str))
        refs = _refs_for_reviewed_excerpt(request, selection, row, cited)
        if not refs:
            continue
        if not set(refs).issubset(cited):
            continue
        asking_own_action = facet == "personal_action" or (
            facet == "first_hand_observation" and re.search(
                r"(?:自己|亲自|本人|亲手).{0,6}(?:做过什么|做了什么)|what (?:have you|did you) personally do"
                r"|^(?!.*(?:亲眼|亲耳|看到|看见|观察|听见|目击)).*你(?:本人|自己)?亲历",
                request.scope, re.I,
            )
        )
        if asking_own_action and basis == "settled_action" and request.answer_kind == "supported":
            # The selector points to the exact spoken, independently cleared
            # action and its receipt. The question may use different words.
            if request.evidence_refs and set(request.evidence_refs) == set(cited):
                return True
        if _facet_sources_are_valid(
            facet, basis, refs, excerpt, request.scope, question, experience, speaker_id, listener_id,
        ):
            return True
    return False


def _refs_for_reviewed_excerpt(
    request: _FacetRequest,
    selection: Mapping[str, Any],
    reviewed_row: Any,
    cited_refs: Sequence[str],
) -> tuple[str, ...]:
    """Resolve selected safe-action indexes to their exact kept source refs."""
    raw_refs = request.evidence_refs or _selected_refs(request.facet, selection)
    if raw_refs:
        resolved: list[str] = []
        for reference in raw_refs:
            safe_action = re.fullmatch(r"safe_action:(\d+)", reference)
            if safe_action is None:
                resolved.append(reference)
                continue
            if getattr(reviewed_row, "index", None) != int(safe_action.group(1)):
                return ()
            resolved.extend(cited_refs)
        return tuple(dict.fromkeys(resolved))

    # Some selector versions return an exact answer excerpt and relevant
    # indexes, but no refs. A kept autobiographical review row is the only
    # permitted bridge back to its typed receipt.
    if not cited_refs:
        return ()
    if request.facet in {"personal_action", "invitation", "first_hand_observation", "event_relation"}:
        indexes = selection.get("relevant_action_indexes")
        if isinstance(indexes, list) and indexes:
            index = getattr(reviewed_row, "index", None)
            if type(index) is not int or index not in indexes:
                return ()
    return tuple(cited_refs)


def _facet_sources_are_valid(
    facet: str,
    basis: str,
    refs: Sequence[str],
    excerpt: str,
    scope: str,
    question: str,
    experience: Mapping[str, Any],
    speaker_id: UUID,
    listener_id: UUID,
) -> bool:
    source_rows = [_source_for_ref(ref, experience) for ref in refs]
    if any(row is None for row in source_rows):
        return False
    rows = [row for row in source_rows if row is not None]
    if facet == "reported_source" and not _has_report_frame(excerpt):
        return False
    if facet == "invitation":
        if basis == "witnessed_action":
            return all(_recipient_witness_matches(row, scope, question, speaker_id, listener_id) for row in rows)
        # Here the model selected an already reviewed autobiographical span,
        # and the cited actor receipt substantiates that exact wording. Do not
        # make invitation coverage depend on a fixed list of verbs such as
        # "invite" or "call"; dialogue can phrase the same act many ways.
        return basis == "settled_action" and all(
            row.get("semantic_type") == "settled_action" and row.get("basis") == "actor_action_receipt"
            for row in rows
        )
    if facet == "first_hand_observation":
        if basis == "witnessed_action":
            return all(
                row.get("semantic_type") == "witnessed_action"
                and row.get("basis") == "witnessed_action_receipt"
                and row.get("observer_id") == str(speaker_id)
                and row.get("listener_id") == str(listener_id)
                for row in rows
            )
        # A settled action can answer a speaker-directed firsthand question
        # when the reviewed wording and receipt concern the same topic. It
        # cannot stand in for a different person's witness account.
        if basis != "settled_action":
            return False
        if not all(row.get("semantic_type") == "settled_action" and row.get("basis") == "actor_action_receipt" for row in rows):
            return False
        return _source_matches_scope(scope, excerpt, rows)
    if facet == "personal_action":
        if basis != "settled_action" or not all(
            _valid_actor_action_receipt(row) or _valid_settled_travel_journey(row)
            for row in rows
        ):
            return False
        return _source_matches_scope(scope, excerpt, rows)
    if facet in {"recipient_response", "recipient_attendance", "recipient_inspection"}:
        return all(_recipient_witness_matches(row, scope, question, speaker_id, listener_id) for row in rows)
    if facet == "recipient_attendance" and any(row.get("basis") == "pair_meeting_attendance" for row in rows):
        return False
    if facet == "event_relation":
        if len(set(refs)) < 2 or not _FACET_TERMS[facet].search(excerpt):
            return False
    return True


def _source_matches_scope(scope: str, excerpt: str, rows: Sequence[Mapping[str, Any]]) -> bool:
    """Reject an unrelated self-action while allowing broad experience asks."""
    terms = _topic_terms(scope)
    if not terms:
        return True
    source = " ".join([excerpt, *(str(row.get("text", "")) for row in rows)]).casefold()
    return any(term in source for term in terms)


def _general_activity_example(question: str, speaker_name: str, row: Mapping[str, Any]) -> bool:
    """A request for an example has no topic to match. Never broaden a specific question."""
    if not _valid_actor_action_receipt(row):
        return False
    days = row.get("days_before_current_date")
    if type(days) is not int or not 0 <= days <= 7:
        return False
    return asks_for_recent_example(question, speaker_name)


def _best_scoped_actor_action(
    request: _FacetRequest,
    question: str,
    experience: Mapping[str, Any],
    *,
    preferred_refs: Sequence[str] = (),
    speaker_name: str = "",
) -> Mapping[str, Any] | None:
    """Find one strongly scoped, actor-owned event receipt for a missing retell.

    A question can mention several episodes. Only explicit actor-action
    receipts are candidates, and a single best topical match is required; a
    tie or near-tie stays unanswered rather than borrowing a neighboring
    invitation, witness account, or unrelated action.
    """
    scope_text = _owned_action_scope_text(request.scope, question, speaker_name)
    terms = _topic_terms(scope_text)
    rows = experience.get("settled_actions")
    if not isinstance(rows, list):
        return None

    if request.facet == "personal_action" and len(rows) == 1 and isinstance(rows[0], Mapping):
        if _general_activity_example(question, speaker_name, rows[0]):
            return rows[0]

    candidates: list[tuple[int, int, Mapping[str, Any]]] = []
    seen_refs: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        reference, text = row.get("evidence_ref"), row.get("text")
        if not isinstance(reference, str) or not isinstance(text, str) or not text.strip():
            continue
        valid_actor_receipt = _valid_actor_action_receipt(row)
        valid_journey = request.facet == "personal_action" and _valid_settled_travel_journey(row)
        if not (valid_actor_receipt or valid_journey):
            continue
        if reference in seen_refs:
            continue
        seen_refs.add(reference)
        if (
            valid_journey and request.facet == "personal_action"
            and asks_open_personal_history(request.scope)
        ):
            # A broad request for one of the speaker's own activities can use
            # a single checked journey without inventing a place-name match.
            # Multiple candidate journeys remain ambiguous.
            eligible_journeys = [candidate for candidate in rows
                                 if isinstance(candidate, Mapping) and _valid_settled_travel_journey(candidate)]
            if len(eligible_journeys) == 1:
                return row
            continue
        hits = _distinct_topic_hits(terms, text) if terms else ()
        action_overlap = _action_topic_overlap(scope_text, text)
        # One short overlap is not enough to choose between episodes. A long
        # English topic term can stand alone because it is already specific.
        # A verb plus its named object also binds common inflected action forms
        # (for example, "敲过冰" to "敲冰测厚").
        lexical_match = len(hits) >= 2 or any(len(hit) >= 4 for hit in hits)
        if not lexical_match and not action_overlap:
            continue
        score = max(len(hits), 2 if action_overlap else 0)
        candidates.append((score, row["at_tick"], row))

    if not candidates:
        return None
    preferred = set(ref for ref in preferred_refs if isinstance(ref, str))
    hinted = [item for item in candidates if item[2]["evidence_ref"] in preferred]
    if len(hinted) == 1:
        return hinted[0][2]
    if len(hinted) > 1:
        hinted.sort(key=lambda item: (-item[0], -item[1], item[2]["evidence_ref"]))
        if hinted[0][0] - hinted[1][0] >= 2:
            return hinted[0][2]
        return None
    candidates.sort(key=lambda item: (-item[0], -item[1], item[2]["evidence_ref"]))
    best_score, _, best = candidates[0]
    if len(candidates) > 1:
        runner_up = candidates[1][0]
        # A small score difference can reflect wording, not a different
        # episode. Require a clear topic match before preferring one receipt.
        if best_score == runner_up or best_score - runner_up < 2:
            return None
    return best


def _valid_actor_action_receipt(row: Mapping[str, Any]) -> bool:
    reference, event_id, text = row.get("evidence_ref"), row.get("event_id"), row.get("text")
    if (
        row.get("semantic_type") != "settled_action"
        or row.get("basis") != "actor_action_receipt"
        or not isinstance(reference, str)
        or not isinstance(event_id, str)
        or not isinstance(text, str)
        or not text.strip()
        or type(row.get("at_tick")) is not int
        or row["at_tick"] < 0
    ):
        return False
    try:
        return str(UUID(event_id)) == event_id and reference == f"event:{event_id}"
    except (TypeError, ValueError):
        return False


def _valid_settled_travel_journey(row: Mapping[str, Any]) -> bool:
    """Admit only a canonical, completed or interrupted own-journey receipt."""
    reference, journey_id = row.get("evidence_ref"), row.get("journey_id")
    if (
        row.get("semantic_type") != "settled_action"
        or row.get("basis") != "settled_travel_journey"
        or row.get("event_id") is not None
        or not isinstance(reference, str)
        or not isinstance(journey_id, str)
        or not isinstance(row.get("text"), str)
        or not row["text"].strip()
        or not isinstance(row.get("origin_name"), str)
        or not row["origin_name"].strip()
        or not isinstance(row.get("destination_name"), str)
        or not row["destination_name"].strip()
        or type(row.get("at_tick")) is not int
        or row["at_tick"] < 0
        or row.get("outcome") not in {"succeeded", "partial"}
    ):
        return False
    try:
        return str(UUID(journey_id)) == journey_id and reference == f"journey:{journey_id}"
    except (TypeError, ValueError):
        return False


def _recover_scoped_actor_outcome(
    question: str,
    selection: Mapping[str, Any],
    answer: str,
    experience: Mapping[str, Any],
    speaker_name: str,
) -> str | None:
    """Retell one direct, disclosure-safe self receipt for a scoped outcome query."""
    scopes = _actor_outcome_question_scopes(question)
    if not scopes:
        return None

    requests = selection.get("requested_facets")
    if isinstance(requests, list) and any(
        isinstance(item, Mapping) and item.get("answer_kind") == "refused"
        for item in requests
    ):
        return None

    source = _selected_scoped_actor_outcome_receipt(question, selection, experience, speaker_name)
    if source is None:
        return None
    reference = str(source["evidence_ref"])

    retelling = _retell_first_person(reference, experience, speaker_name, question)
    if not retelling:
        return None
    for name in _speaker_name_forms(speaker_name):
        retelling = retelling.replace(name, "我")
    if _is_chinese(question):
        retelling = re.sub(r"我[ \t]+(?=[\u3400-\u9fff])", "我", retelling)
    return _date_actor_action(retelling, source, question)


def _selected_scoped_actor_outcome_receipt(
    question: str,
    selection: Mapping[str, Any],
    experience: Mapping[str, Any],
    speaker_name: str,
) -> Mapping[str, Any] | None:
    if not _actor_outcome_question_scopes(question):
        return None
    hints = _outcome_hint_refs(selection)
    if len(hints) != 1:
        return None
    source = _source_for_ref(next(iter(hints)), experience)
    if source is None or not _valid_actor_action_receipt(source):
        return None

    text = str(source.get("text", ""))
    scoped_terms = [
        terms for _, scope in _actor_outcome_question_scopes(question)
        if (terms := _outcome_topic_terms(scope, speaker_name))
    ]
    # The selector chooses which source says what happened. The server only
    # checks that it is a safe own-action receipt with the requested topic.
    if not scoped_terms or any(not _distinct_topic_hits(terms, text) for terms in scoped_terms):
        return None
    return source


def _outcome_hint_refs(selection: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()
    direct_ref = selection.get("retell_event_ref")
    if isinstance(direct_ref, str) and direct_ref.startswith("event:"):
        return {direct_ref}
    rows = selection.get("requested_facets")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            refs.update(ref for ref in row.get("evidence_refs", ())
                        if isinstance(ref, str) and ref.startswith("event:"))
    return refs


def _request_matches_outcome_scope(request: _FacetRequest, question: str) -> bool:
    return any(
        request.scope in scope or scope in request.scope
        for _kind, scope in _actor_outcome_question_scopes(question)
    )


def _outcome_topic_terms(text: str, speaker_name: str) -> set[str]:
    cleaned = text
    for name in _speaker_name_forms(speaker_name):
        cleaned = re.sub(re.escape(name), " ", cleaned, flags=re.I)
    cleaned = _OUTCOME_TOPIC_NOISE.sub(" ", cleaned)
    return _topic_terms(cleaned)


def _speaker_name_forms(speaker_name: str) -> tuple[str, ...]:
    if not isinstance(speaker_name, str) or not speaker_name.strip():
        return ()
    forms = [speaker_name.strip(), *speaker_name.split()]
    if len(speaker_name) >= 2:
        forms.append(speaker_name[-2:])
    return tuple(sorted(set(form for form in forms if form), key=len, reverse=True))




def _owned_action_scope_text(scope: str, question: str, speaker_name: str = "") -> str:
    """Keep the own-action lead-in and direct action checks, excluding later facets."""
    marker = re.compile(
        r"(?:自己|本人|亲自|亲手).{0,16}(?:做过|做了|试过|尝试过|行动过|完成过|去过)|"
        r"(?:你|您).{0,16}(?:做过|做了|试过|尝试过|行动过|完成过|去过|敲过|检查过|查看过|测过|测试过|检验过)|"
        r"\bwhat (?:have|did) you (?:personally )?(?:do|try|work on)\b",
        re.I,
    )
    match = marker.search(question)
    if match:
        primary = question[:match.end()]
    else:
        match = marker.search(scope)
        primary = scope[:match.end()] if match else scope
    direct_checks = [
        clause for clause in re.split(r"[，,;；。.!?！？]+", question)
        if _asks_speaker_to_perform_action(clause)
    ]
    result = " ".join([primary, *direct_checks])
    if speaker_name:
        names = [speaker_name]
        if len(speaker_name) >= 2:
            names.append(speaker_name[-2:])
        for name in names:
            result = result.replace(name, " ")
    return result


def _distinct_topic_hits(terms: set[str], text: str) -> tuple[str, ...]:
    source = text.casefold()
    matched = sorted((term for term in terms if term and term in source), key=lambda term: (-len(term), term))
    independent: list[str] = []
    for term in matched:
        if any(term in kept or kept in term for kept in independent):
            continue
        independent.append(term)
    return tuple(independent)


def _action_topic_overlap(scope: str, text: str) -> bool:
    """Bind an explicit action to its object using normalized action forms."""
    if not _action_verb_terms(scope).intersection(_action_verb_terms(text)):
        return False
    topic_terms = {term for term in _topic_terms(scope) if not _action_verb_terms(term)}
    if _distinct_topic_hits(topic_terms, text):
        return True
    return bool(_action_object_chars(scope).intersection(text))


def _action_object_chars(scope: str) -> set[str]:
    grammar_and_verbs = set(
        "你我他她是否有没有曾亲自亲手自己做过什么的和与或吗呢吧在对这那哪后前最近关于已经之后以前"
        "检查检验查看核实验测量测试探估敲走去到抵达拿取带放搁读看写问询修理搭建交送买卖开关处触摸登记注册"
    )
    return {
        char for char in scope
        if "\u3400" <= char <= "\u9fff" and char not in grammar_and_verbs
    }


def _date_actor_action(text: str, row: Mapping[str, Any], question: str) -> str:
    """Attach the projection's relative date without deriving episode links."""
    days = row.get("days_before_current_date")
    if type(days) is not int or days < 0:
        return text
    if _is_chinese(question):
        when = "今天" if days == 0 else "昨天" if days == 1 else f"{days}天前"
        # The date already frames this as a remembered episode. Keep the
        # first-person action, but avoid stacking a second memory preface.
        text = re.sub(r"^我记得当时是这样[：:]\s*", "", text)
        return f"{when}，{text}"
    when = "today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago"
    text = re.sub(r"^As I remember it:\s*", "", text, flags=re.I)
    return f"{when}, {text}"


def _speaker_action_receipt_covers(request: _FacetRequest, row: Mapping[str, Any]) -> bool:
    """Check only explicit speaker-performed actions, with verb and object overlap."""
    scope = request.scope
    if request.facet != "first_hand_observation" or not _asks_speaker_to_perform_action(scope):
        return False
    requested_verbs = _action_verb_terms(scope)
    receipt_verbs = _action_verb_terms(str(row.get("text", "")))
    if not requested_verbs.intersection(receipt_verbs):
        return False
    terms = _topic_terms(scope)
    if _distinct_topic_hits(terms, str(row.get("text", ""))):
        return True
    # Short Chinese objects such as a one-character noun may not survive
    # tokenization. With the same explicit action verb, a shared object
    # character can bind the receipt without broadening to adjacent episodes.
    grammar = set("你我他她是否有没有曾亲自亲手自己做试过什么的和与或吗呢吧在对这那哪后前最近关于已经之后以前")
    verb_characters = {char for verb in requested_verbs for char in verb if "\u3400" <= char <= "\u9fff"}
    return bool(_action_object_chars(scope).intersection(str(row.get("text", ""))))


def _asks_speaker_to_perform_action(scope: str) -> bool:
    if re.search(r"亲眼|亲耳|目击|看到|看见|听见|听说|witness|\bsee\b|\bsaw\b|\bheard\b", scope, re.I):
        return False
    has_speaker = bool(re.search(r"你|您|\byou\b", scope, re.I))
    has_performed_frame = bool(re.search(
        r"是否|有没有|有无|亲自|亲手|自己|做过|试过|尝试过|\b(?:did|have|has|do) you\b|"
        r"\byou (?:personally|yourself)\b",
        scope, re.I,
    ))
    return has_speaker and has_performed_frame and bool(_action_verb_terms(scope))


def _action_verb_terms(text: str) -> set[str]:
    lowered = text.casefold()
    groups = {
        "inspect_measure": (
            "检查", "检验", "查看", "核实", "验", "测量", "测试", "测", "量", "探", "估", "厚度", "厚薄",
            "check", "inspect", "examine", "measure", "test",
        ),
        "knock": ("敲", "knock"),
        "travel": ("走", "去", "到", "抵达", "walk", "travel", "arrive"),
        "take": ("拿", "取", "带", "take", "pick"),
        "place": ("放", "搁", "put", "place"),
        "read": ("读", "看", "read", "look"),
        "write": ("写", "记", "write", "record"),
        "ask": ("问", "询问", "ask"),
        "repair": ("修", "修理", "repair", "fix"),
        "build": ("搭", "建", "build", "make"),
        "deliver": ("交", "送", "deliver", "give"),
        "purchase": ("买", "purchase", "buy"),
        "sale": ("卖", "sell"),
        "open": ("打开", "开", "open"),
        "close": ("关闭", "关", "close"),
        "handle": ("处理", "handle", "do", "try", "complete"),
        "touch": ("触碰", "摸", "touch"),
        "register": ("登记", "注册", "register"),
    }
    return {
        concept for concept, variants in groups.items()
        if any(
            variant in lowered if re.fullmatch(r"[A-Za-z]+", variant) is None
            else re.search(rf"\b{variant}\w*\b", lowered)
            for variant in variants
        )
    }


def _replace_scoped_uncertainty(
    request: _FacetRequest,
    answer: str,
    rendered: str,
    requests: Sequence[_FacetRequest],
) -> str | None:
    """Replace only the selected uncertainty clause when a receipt resolves it."""
    excerpt = request.answered_excerpt
    if (
        request.answer_kind != "uncertain"
        or not isinstance(excerpt, str)
        or not excerpt
        or not rendered
        or excerpt not in answer
        or not (_UNCERTAINTY.search(excerpt) or _NO_FIRSTHAND.search(excerpt))
        or _REFUSAL.search(excerpt)
    ):
        return None
    # The selected excerpt must be a complete answer clause. This avoids
    # deleting a supported neighboring fact or part of a quoted refusal. Any
    # other facets that reused this uncertainty are handled in their own turn
    # below after this exact span has been replaced.
    if not _is_exact_answer_sentence(excerpt, answer):
        return None
    return answer.replace(excerpt, rendered, 1)


def _remove_scoped_uncertainty(
    request: _FacetRequest, answer: str, requests: Sequence[_FacetRequest],
) -> str | None:
    """Remove only an exact, superseded uncertainty about the same own action."""
    excerpt = request.answered_excerpt
    if (
        request.answer_kind != "uncertain"
        or not isinstance(excerpt, str)
        or not excerpt
        or excerpt not in answer
        or not (_UNCERTAINTY.search(excerpt) or _NO_FIRSTHAND.search(excerpt))
        or _REFUSAL.search(excerpt)
    ):
        return None
    if any(
        other is not request
        and other.facet not in {"personal_action", "first_hand_observation"}
        and other.answered_excerpt
        and (other.answered_excerpt in excerpt or excerpt in other.answered_excerpt)
        for other in requests
    ):
        return None
    if not _is_exact_answer_sentence(excerpt, answer):
        return None
    result = answer.replace(excerpt, "", 1)
    result = re.sub(r"[ \t]+([。！？.!?])", r"\1", result)
    result = re.sub(r"[。！？.!?](?:[ \t]*[。！？.!?])+", "。", result)
    return result.strip()


def _is_exact_answer_sentence(excerpt: str, answer: str) -> bool:
    normalized = excerpt.strip(" \t\r\n。！？.!?;；")
    return bool(normalized) and any(
        sentence.strip(" \t\r\n。！？.!?;；") == normalized
        for sentence in re.findall(r"[^。！？.!?]+(?:[。！？.!?]+[」』”\"']*|$)", answer)
    )


def _topic_terms(text: str) -> set[str]:
    common = {
        "what", "who", "when", "where", "which", "your", "you", "did", "have", "been",
        "about", "personally", "firsthand", "witness", "saw", "see", "seen", "the", "and",
        "what", "later", "recently", "after", "before", "there", "then", "someone", "anyone",
        "你", "我", "他", "她", "对方", "自己", "本人", "亲自", "亲眼", "见过", "看见",
        "看到", "什么", "怎么", "是否", "有没有", "后来", "最近", "之前", "之后", "关于",
        "做过", "做了", "实际", "发生", "关系", "方面", "哪件", "事情", "情况", "哪个",
    }
    terms = {token for token in re.findall(r"[A-Za-z0-9]{3,}", text.casefold()) if token not in common}
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        for size in (2, 3, 4):
            terms.update(
                token for index in range(len(run) - size + 1)
                if (token := run[index:index + size]) not in common
            )
    return terms


def _source_for_ref(reference: str, experience: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for key in ("settled_actions", "heard_claims", "intentions", "artifacts", "witnessed_actions"):
        rows = experience.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, Mapping) and row.get("evidence_ref") == reference:
                return row
    return None


def _recipient_witness_matches(
    row: Mapping[str, Any],
    scope: str,
    question: str,
    speaker_id: UUID,
    listener_id: UUID,
) -> bool:
    if (
        row.get("semantic_type") != "witnessed_action"
        or row.get("basis") != "witnessed_action_receipt"
        or row.get("observer_id") != str(speaker_id)
        or row.get("listener_id") != str(listener_id)
    ):
        return False
    subject_id, subject_name = row.get("subject_id"), row.get("subject_name")
    if not isinstance(subject_id, str) or not isinstance(subject_name, str):
        return False
    # The listener can be referred to as "you"/"the other person". A third
    # party must be named in the exact question or its containing question;
    # possession of an event row by itself does not identify the recipient.
    is_listener = subject_id == str(listener_id)
    scope_mentions_subject = subject_name.casefold() in scope.casefold()
    full_question_mentions_subject = subject_name.casefold() in question.casefold()
    pronoun_scoped_listener = is_listener and bool(re.search(r"(?:你|您|对方|you|they|them)", scope, re.I))
    return scope_mentions_subject or full_question_mentions_subject or pronoun_scoped_listener


def _selected_refs(facet: str, selection: Mapping[str, Any]) -> tuple[str, ...]:
    if facet == "artifact_description" and isinstance(selection.get("artifact_id"), str):
        return (f"artifact-description:{selection['artifact_id']}",)
    if facet in {"artifact_custody", "artifact_editing"} and isinstance(selection.get("artifact_id"), str):
        return (f"artifact:{selection['artifact_id']}",)
    field = {
        "reported_source": "report_ref",
        "first_hand_observation": "witness_ref",
        "invitation": "witness_ref",
        "recipient_response": "witness_ref",
        "recipient_attendance": "witness_ref",
        "recipient_inspection": "witness_ref",
        "personal_action": "retell_event_ref",
        "invitation": "retell_event_ref",
    }.get(facet)
    value = selection.get(field) if field else None
    if facet == "invitation" and not isinstance(value, str):
        value = selection.get("retell_event_ref")
    return (value,) if isinstance(value, str) and value else ()


def _has_scoped_nonanswer(request: _FacetRequest, answer: str) -> bool:
    if request.facet == "event_relation" and _issued_request(request.scope):
        # When even the later invitation is unconfirmed, a speaker can say
        # that directly. Do not tack on a second generic relationship caveat.
        for _, sentence in _sentence_spans(answer):
            if (not any(mark in sentence for mark in ('「', '『', '“', '"'))
                    and _issued_request(sentence)
                    and re.search(r"有没有|是否|是不是|\bwhether\b|\bif (?:they|she|he|you)\b", sentence, re.I)
                    and (_UNCERTAINTY.search(sentence) or re.search(
                        r"(?:没|没有).{0,9}(?:消息|印象|见闻)|不好凭空|no (?:new )?(?:word|news)", sentence, re.I
                    ))):
                return True
    if request.answer_kind in {"uncertain", "refused"} and request.answered_excerpt:
        excerpt = request.answered_excerpt
        if excerpt not in answer:
            excerpt = None
    else:
        excerpt = None
    if request.answer_kind in {"uncertain", "refused"} and excerpt:
        marker = _REFUSAL if request.answer_kind == "refused" else _UNCERTAINTY
        # The selector binds this exact, verbatim answer excerpt to this
        # exact, verbatim question span. Don't require matching vocabulary:
        # natural uncertainty and refusal wording is often indirect.
        if request.answer_kind == "refused":
            return bool(marker.search(excerpt))
        return bool(marker.search(excerpt) or _NO_FIRSTHAND.search(excerpt))
    matcher = _FACET_TERMS.get(request.facet)
    if matcher is None:
        return False
    for clause in _clauses(answer):
        if (_UNCERTAINTY.search(clause) or _REFUSAL.search(clause)) and matcher.search(clause):
            return True
    return False


def _request_has_explicit_refusal(request: _FacetRequest, answer: str) -> bool:
    """Keep a scoped refusal from being overwritten by available evidence."""
    if request.answer_kind == "refused" and request.answered_excerpt and _REFUSAL.search(request.answered_excerpt):
        return True
    if request.answered_excerpt and _REFUSAL.search(request.answered_excerpt):
        return True
    matcher = _FACET_TERMS.get(request.facet)
    return bool(matcher and any(
        _REFUSAL.search(clause) and matcher.search(clause)
        for clause in _clauses(answer)
    ))


def _render_facet(
    request: _FacetRequest,
    question: str,
    selection: Mapping[str, Any],
    experience: Mapping[str, Any],
    speaker_id: UUID,
    listener_id: UUID,
    speaker_name: str,
    *,
    resolved_actor_action: Mapping[str, Any] | None = None,
    action_retrieval_resolved: bool = False,
) -> str:
    facet = request.facet
    if facet in {"artifact_description", "artifact_custody", "artifact_editing"}:
        artifact_id = _artifact_id_for_request(request, selection, experience)
        if not isinstance(artifact_id, str):
            return ""
        item_selection = {
            "artifact_id": artifact_id,
            "describe": facet == "artifact_description",
            "custody": facet == "artifact_custody",
            "editing": facet == "artifact_editing",
            "report_ref": None,
            "report_excerpt": None,
        }
        return render_testimony_readback(item_selection, experience, speaker_id, listener_id, question)

    if facet == "reported_source":
        reference, excerpt = selection.get("report_ref"), selection.get("report_excerpt")
        if not isinstance(reference, str) or not isinstance(excerpt, str):
            return ""
        return render_testimony_readback({
            "artifact_id": None, "describe": False, "custody": False, "editing": False,
            "report_ref": reference, "report_excerpt": excerpt,
        }, experience, speaker_id, listener_id, question)

    if facet in {"first_hand_observation", "invitation", "recipient_response", "recipient_attendance", "recipient_inspection"}:
        reference, excerpt = selection.get("witness_ref"), selection.get("witness_excerpt")
        if isinstance(reference, str) and isinstance(excerpt, str):
            witnessed = render_testimony_readback({
                "witness_ref": reference, "witness_excerpt": excerpt,
            }, experience, speaker_id, listener_id, question)
            if witnessed:
                return witnessed

    if facet in {"personal_action", "invitation"}:
        reference = selection.get("retell_event_ref")
        if facet == "personal_action" and (not isinstance(reference, str) or not reference):
            source = resolved_actor_action
            if source is None and not action_retrieval_resolved:
                source = _best_scoped_actor_action(request, question, experience, speaker_name=speaker_name)
            if source is None:
                return ""
            reference = source["evidence_ref"]
            retelling = _retell_first_person(reference, experience, speaker_name, question)
            if not retelling:
                return ""
            return _date_actor_action(retelling, source, question)
        source = _source_for_ref(reference, experience) if isinstance(reference, str) else None
        if facet == "personal_action" and (
            source is None
            or not (_valid_actor_action_receipt(source) or _valid_settled_travel_journey(source))
            or not (_source_matches_scope(request.scope, "", [source])
                    or _general_activity_example(question, speaker_name, source))
        ):
            # Pair attendance and third-party witness receipts have their own
            # facets; they are not a substitute for the speaker's activity.
            return ""
        if facet == "invitation" and (not source or not _issued_request(str(source.get("text", "")))):
            # Use a dated self receipt when a recent, topically matching
            # summons was missed. An inquiry about a particular older episode
            # must not be silently answered from a different one.
            if not re.search(r"最近|近期|latest|recent", question, re.I):
                return ""
            matches = [row for row in experience.get("settled_actions", ())
                       if row.get("basis") == "actor_action_receipt"
                       and _issued_request(str(row.get("text", "")))
                       and _source_matches_scope(question, "", [row])]
            if not matches:
                return ""
            newest_tick = max(row["at_tick"] for row in matches)
            newest = [row for row in matches if row["at_tick"] == newest_tick]
            if len(newest) != 1:
                return ""
            reference = newest[0]["evidence_ref"]
        elif source is None:
            return ""
        return _retell_first_person(reference, experience, speaker_name, question)
    return ""


def _issued_request(text: str) -> bool:
    return bool(re.search(
        r"邀请|邀约|下.{0,3}战书|(?:喊|叫|请|招呼|招手).{0,10}(?:来|去|叫)|"
        r"\b(?:invited|asked .{1,40} to|issued .{0,15}challenge|called .{1,30} over)\b",
        text, re.I,
    ))


def _artifact_id_for_request(
    request: _FacetRequest, selection: Mapping[str, Any], experience: Mapping[str, Any],
) -> str | None:
    """Resolve the material from this facet's refs before a global selection.

    The selector may identify the correct object separately on each facet row
    (or leave its top-level artifact_id empty). A stale global selection must
    not override those scoped refs.
    """
    prefix = {
        "artifact_description": "artifact-description:",
        "artifact_custody": "artifact:",
        "artifact_editing": "artifact:",
    }.get(request.facet)
    if prefix is None:
        return None
    expected_type = "artifact_description" if request.facet == "artifact_description" else "artifact_custody"
    for reference in request.evidence_refs:
        if not reference.startswith(prefix):
            continue
        candidate_id = reference[len(prefix):]
        try:
            if str(UUID(candidate_id)) != candidate_id:
                continue
        except (TypeError, ValueError):
            continue
        source = _source_for_ref(reference, experience)
        if source is not None and source.get("semantic_type") == expected_type:
            return candidate_id

    candidate_id = selection.get("artifact_id")
    if not isinstance(candidate_id, str):
        return None
    try:
        if str(UUID(candidate_id)) != candidate_id:
            return None
    except (TypeError, ValueError):
        return None
    return candidate_id


def _retell_first_person(reference: str, experience: Mapping[str, Any], speaker_name: str, question: str) -> str:
    action = retell_selected_action(reference, dict(experience), speaker_name, question)
    if not action or not speaker_name:
        return action
    # Old action receipts sometimes use a shortened form of the actor's name.
    # They are already actor-owned receipts, so a leading self-name is safe to
    # render in first person instead of exposing narration-like attribution.
    names = [speaker_name]
    if len(speaker_name) >= 2:
        names.append(speaker_name[-2:])
    for name in dict.fromkeys(names):
        if len(name) >= 2 and action.startswith(name):
            return "我" + action[len(name):]
        prefix = "我记得当时是这样：" if _is_chinese(question) else "As I remember it: "
        if action.startswith(prefix + name):
            return prefix + "我" + action[len(prefix + name):]
    return action


def _has_report_frame(text: str) -> bool:
    return bool(re.search(
        r"(?:你(?:曾|之前|当时)?(?:告诉|说|提到)|我(?:听说|听你说|记得你说)|"
        r"据.{0,12}说|听.{0,16}说|said by|you told me|i heard|i remember .* saying|according to)",
        text, re.I,
    ))


def _clauses(value: str) -> list[str]:
    return [part.strip() for part in re.split(
        r"(?<=[。！？.!?;；])|[,，、]|(?:但是|不过|而且|并且|(?:and|but|however))", value, flags=re.I,
    ) if part.strip()]


def _group_missing_facets(missing: list[tuple[_FacetRequest, bool]]) -> list[list[tuple[_FacetRequest, bool]]]:
    groups: dict[tuple[str, bool], list[tuple[_FacetRequest, bool]]] = {}
    for entry in missing:
        facet = entry[0].facet
        group = (
            "artifact" if facet.startswith("artifact_") else
            "observation" if facet in {"first_hand_observation", "reported_source"} else
            "participants" if facet in {"invitation", "recipient_response", "recipient_attendance", "recipient_inspection"} else
            facet
        )
        # An explicit refusal to share one fact should not make neighboring
        # unanswered facts sound like they were also refused.
        groups.setdefault((group, entry[1]), []).append(entry)
    return list(groups.values())


_GENERIC_DOUBTS = {
    "这件事我现在说不准。", "这事我说不准。",
    "关于这件事，我目前还不能确认它现在的情况。",
    "这我可说不准，手上没新消息。",
    "I’m not sure about that.", "I'm not sure about that.",
}
_GENERIC_DOUBT_FALLBACK = re.compile(
    r"^(?:关于)?这(?:件)?事.{0,12}(?:我(?:目前|现在|这会儿)?)(?:还)?(?:不能|无法|没法)确认(?:它)?(?:现在)?(?:的情况)?$",
    re.I,
)
_OTHER_OCCASION = re.compile(
    r"(?:别的|其他|另外|另一(?:个|次|回)?)(?:场合|时候|事件|事情|事|次|回)|"
    r"\b(?:some|another|other|different) (?:occasion|event|case|time|situation)s?\b",
    re.I,
)


def _is_generic_relation_doubt(excerpt: str) -> bool:
    if not excerpt or _REFUSAL.search(excerpt) or any(mark in excerpt for mark in ("「", "」", "『", "』", "“", "”", '"')):
        return False
    normalized = excerpt.strip(" \t\r\n。！？.!?；;")
    generic = {value.strip(" \t\r\n。！？.!?；;") for value in _GENERIC_DOUBTS}
    return normalized in generic or bool(_OTHER_OCCASION.search(excerpt) and _UNCERTAINTY.search(excerpt))


def _find_generic_relation_doubt(answer: str) -> str | None:
    candidates = [
        sentence.strip()
        for start, sentence in _sentence_spans(answer)
        if _quote_safe_insertion_offset(answer, start) == start
        and _is_generic_relation_doubt(sentence.strip())
        and _is_exact_answer_sentence(sentence.strip(), answer)
    ]
    return candidates[0] if len(candidates) == 1 else None


def _is_unquoted_exact_answer_sentence(excerpt: str, answer: str) -> bool:
    if not _is_exact_answer_sentence(excerpt, answer):
        return False
    normalized = excerpt.strip(" \t\r\n。！？.!?;；")
    return any(
        sentence.strip(" \t\r\n。！？.!?;；") == normalized
        and _quote_safe_insertion_offset(answer, start) == start
        for start, sentence in _sentence_spans(answer)
    )


def is_unscoped_testimony_doubt(answer: str) -> bool:
    return not answer.strip() or _is_generic_doubt(answer)


def _relation_doubt(scope: str, question: str, *, source_excerpt: str | None = None) -> str:
    if source_excerpt and _OTHER_OCCASION.search(source_excerpt):
        subject = _scoped_relation_subject(scope, question)
        if _is_chinese(question):
            # Keep the speaker's firm, colloquial stance without repeating the
            # same uncertainty twice.
            return f"至于{subject}跟那回有没有关系，我就是记不清。"
        return f"As for whether {subject} had anything to do with that, I just can't recall."
    if _is_chinese(question):
        return ("你问的邀约跟那回有没有关系，我说不好。" if _issued_request(scope)
                else "这两件事有什么联系，我说不好。")
    return ("I couldn't say whether the invitation had anything to do with that."
            if _issued_request(scope) else "I couldn't say how the two were connected.")


def _scoped_relation_subject(scope: str, question: str) -> str:
    if _is_chinese(question):
        if _issued_request(scope):
            return "你问的那次邀约"
        match = re.search(r"(?:这|此|它)\s*(?:与|和|跟)\s*(.+?)(?:有什么|什么)关系", scope)
        if match:
            topic = match.group(1).strip()
            if re.search(r"复检|复核", topic):
                return "后来的复检"
            if "验收" in topic:
                return "后来的验收"
            if re.search(r"回访|来访|拜访", topic):
                return "后来的回访"
            if re.search(r"维修|修理", topic):
                return "后来的维修"
            if "检查" in topic:
                return "后来的检查"
        if re.search(r"两(?:次|件|个).{0,16}(?:之间|关系|联系)", scope):
            return "这两次事情"
        return "你问的这件事"

    if re.search(r"\binvitation\b", scope, re.I) or _issued_request(scope):
        return "the later invitation"
    match = re.search(r"\b(?:relate|connect)\s+to\s+(.+?)(?:[?.!]|$)", scope, re.I)
    if match:
        return match.group(1).strip(" \t,.;:?")
    return "the two events"


def _group_nonanswers(group: list[tuple[_FacetRequest, bool]], chinese: bool) -> str:
    facets = {request.facet for request, _ in group}
    refused = all(is_refused for _, is_refused in group)
    if chinese:
        if facets & {"artifact_description", "artifact_custody", "artifact_editing"}:
            parts = []
            if "artifact_description" in facets:
                parts.append("它具体是什么样子")
            if "artifact_custody" in facets:
                parts.append("现在由谁保管")
            if "artifact_editing" in facets:
                parts.append("后来有没有改动")
            return "、".join(parts) + ("我不愿谈。" if refused else "，我现在说不准。")
        if facets & {"first_hand_observation", "reported_source"}:
            parts = []
            if "first_hand_observation" in facets:
                parts.append("我亲眼见到什么")
            if "reported_source" in facets:
                parts.append("又从谁那里听到什么")
            return "、".join(parts) + ("我不愿说。" if refused else "，我现在说不准。")
        if facets & {"invitation", "recipient_response", "recipient_attendance", "recipient_inspection"}:
            parts = []
            if "invitation" in facets:
                parts.append("那次邀请由谁发起、邀请了谁")
            if "recipient_response" in facets:
                parts.append("对方怎么回应")
            if "recipient_attendance" in facets:
                parts.append("后来有没有到场")
            if "recipient_inspection" in facets:
                parts.append("对方有没有检查")
            return "、".join(parts) + ("我不愿透露。" if refused else "，我没法确认。")
        if "personal_action" in facets:
            return "我自己实际做过什么" + ("我不想谈。" if refused else "，我现在说不准。")
        if "follow_up_intent" in facets:
            return "接下来具体怎么做" + ("我不想谈。" if refused else "，我现在说不准。")
        if "event_relation" in facets:
            scope = next(request.scope for request, _ in group if request.facet == "event_relation")
            return "这两件事有什么联系，我不愿谈。" if refused else _relation_doubt(scope, "中文")
        return "这部分" + ("我不愿谈。" if refused else "我现在说不准。")

    if facets & {"artifact_description", "artifact_custody", "artifact_editing"}:
        parts = []
        if "artifact_description" in facets:
            parts.append("what it looks like")
        if "artifact_custody" in facets:
            parts.append("who holds it now")
        if "artifact_editing" in facets:
            parts.append("whether it was changed later")
        return ", ".join(parts) + (" are not things I want to discuss." if refused else " are things I can’t say for certain.")
    if facets & {"first_hand_observation", "reported_source"}:
        return "What I saw firsthand and who told me" + (" are things I’d rather not discuss." if refused else " are both unclear to me.")
    if facets & {"invitation", "recipient_response", "recipient_attendance", "recipient_inspection"}:
        parts = []
        if "invitation" in facets:
            parts.append("who initiated that invitation, and whom it was for")
        if "recipient_response" in facets:
            parts.append("how they responded")
        if "recipient_attendance" in facets:
            parts.append("whether they later came")
        if "recipient_inspection" in facets:
            parts.append("whether they inspected it")
        return ", ".join(parts) + (" are things I’d rather not discuss." if refused else " are things I can’t confirm.")
    if "personal_action" in facets:
        return "What I personally did" + (" is not something I want to discuss." if refused else " is still unclear to me.")
    if "follow_up_intent" in facets:
        return "My next step" + (" is not something I want to discuss." if refused else " is not settled yet.")
    if "event_relation" in facets:
        return "How those episodes relate" + (" is not something I want to discuss." if refused else " is not clear to me.")
    return "That part" + (" is not something I want to discuss." if refused else " is not clear to me.")


def _compose_testimony_reply(
    answer: str,
    factual_additions: list[tuple[str, str]],
    nonanswer_additions: list[tuple[str, str]],
    question: str,
) -> str:
    """Place recovered facts before unresolved scopes and conversational closers.

    The original wording stays intact. We only choose insertion points for
    evidence-backed additions and generated nonanswers, so an uncertainty or
    refusal keeps its original meaning and voice.
    """
    existing = _fit_whole_clauses(answer.strip(), 4000)
    if factual_additions:
        existing = _insert_parts(
            existing, factual_additions, _first_nonanswer_or_closer(existing), question,
        )
    if nonanswer_additions:
        existing = _insert_parts(
            existing, nonanswer_additions, _first_closer(existing), question,
        )
    return drop_redundant_doubt(existing)


def drop_redundant_doubt(existing: str) -> str:
    # A generic temporal-review placeholder adds no further information when
    # the speaker already states the specific remaining uncertainty. Collapse
    # repeated generic placeholders too, including older formal variants.
    spans = [(match.start(), match.group()) for match in
             re.finditer(r"[^。！？.!?；;]+(?:[。！？.!?；;]+|$)", existing)]
    generic_indices = [
        index for index, (start, line) in enumerate(spans)
        if _is_generic_doubt(line) and _quote_safe_insertion_offset(existing, start) == start
    ]
    has_specific_uncertainty = any(
        not _is_generic_doubt(line) and _UNCERTAINTY.search(line)
        and _quote_safe_insertion_offset(existing, start) == start
        for start, line in spans
    )
    remove_indices = set(generic_indices if has_specific_uncertainty else generic_indices[1:])
    for index in sorted(remove_indices, reverse=True):
        start, line = spans[index]
        prefix = existing[:start]
        if prefix.endswith(("；", ";")):
            prefix = prefix[:-1] + ("。" if prefix.endswith("；") else ".")
        existing = prefix + existing[start + len(line):]
    return existing


def _is_generic_doubt(line: str) -> bool:
    normalized = line.strip().strip("。！？.!?；;")
    generic = {value.strip(" \t\r\n。！？.!?；;") for value in _GENERIC_DOUBTS}
    return normalized in generic or bool(_GENERIC_DOUBT_FALLBACK.fullmatch(normalized))


def _insert_parts(
    answer: str,
    additions: list[tuple[str, str]],
    offset: int,
    question: str,
) -> str:
    """Insert complete, deduplicated parts at an answer boundary within the cap."""
    chinese = _is_chinese(question)
    separator = "" if chinese else " "
    existing = _fit_whole_clauses(answer.strip(), 4000)
    offset = min(max(offset, 0), len(existing))
    before, after = existing[:offset].rstrip(), existing[offset:].lstrip()
    terminal_punctuation = ("。", "！", "？", ".", "!", "?", "」", "』", "”", '"')
    if before and not before.endswith(terminal_punctuation):
        before += "。" if chinese else "."

    def punctuate(value: str) -> str:
        if value and not value.endswith(terminal_punctuation):
            return value + ("。" if chinese else ".")
        return value

    rendered: list[str] = []

    def join(values: Sequence[str]) -> str:
        parts = [part for part in (before, separator.join(values), after) if part]
        return separator.join(parts)

    for text, compact in additions:
        value = text.strip()
        if not value or value in existing or any(value == old for old in rendered):
            continue
        value = punctuate(value)
        if len(join([*rendered, value])) > 4000:
            value = punctuate(compact.strip())
            if not value or value in existing or any(value == old for old in rendered):
                continue
            if len(join([*rendered, value])) > 4000:
                continue
        rendered.append(value)
    return join(rendered) if rendered else existing


def _sentence_spans(value: str) -> list[tuple[int, str]]:
    return [
        (match.start(), match.group())
        for match in re.finditer(r".+?(?:[。！？.!?]+[」』”\"']*|$)", value, flags=re.S)
        if match.group().strip()
    ]


_REPLY_CLOSER = re.compile(
    r"(?:能说准的就这些|能说的就这些|能确认的就这些|我能告诉你的就这些|"
    r"that's all (?:i (?:can (?:say|tell you|confirm)|know|remember)|there is)|"
    r"that is all (?:i (?:can (?:say|tell you|confirm)|know|remember)|there is))",
    re.I,
)


def _first_nonanswer_or_closer(answer: str) -> int:
    for start, sentence in _sentence_spans(answer):
        if (
            _REPLY_CLOSER.search(sentence)
            or _UNCERTAINTY.search(sentence)
            or _NO_FIRSTHAND.search(sentence)
            or _REFUSAL.search(sentence)
        ):
            return _quote_safe_insertion_offset(answer, start)
    return len(answer)


def _first_closer(answer: str) -> int:
    for start, sentence in _sentence_spans(answer):
        if _REPLY_CLOSER.search(sentence):
            return _quote_safe_insertion_offset(answer, start)
    return len(answer)


def _quote_safe_insertion_offset(answer: str, offset: int) -> int:
    """Keep insertions outside a quoted passage, even after its first sentence."""
    opening = _open_quote_start(answer, offset)
    if opening is None:
        return offset
    for start, sentence in _sentence_spans(answer):
        if start <= opening < start + len(sentence):
            return start
    return opening


def _open_quote_start(value: str, offset: int) -> int | None:
    pairs = {"「": "」", "『": "』", "“": "”", "‘": "’", '"': '"'}
    stack: list[tuple[str, int]] = []
    for index, char in enumerate(value[:offset]):
        if stack and char == stack[-1][0]:
            stack.pop()
        elif char in pairs:
            stack.append((pairs[char], index))
    return stack[-1][1] if stack else None


def _fit_whole_clauses(value: str, limit: int) -> str:
    """Keep only complete clauses when the persisted dialogue cap is reached."""
    if len(value) <= limit:
        return value
    clauses = re.findall(r".+?(?:[。！？.!?](?:[」』”\"']*)|$)", value, flags=re.S)
    kept: list[str] = []
    total = 0
    for clause in clauses:
        if not clause.strip():
            continue
        if total + len(clause) > limit:
            break
        kept.append(clause)
        total += len(clause)
    return "".join(kept).rstrip()


def _is_chinese(value: str) -> bool:
    cjk = sum("\u3400" <= char <= "\u9fff" for char in value)
    latin = sum(char.isascii() and char.isalpha() for char in value)
    return cjk >= latin
