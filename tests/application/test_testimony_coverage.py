from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from world_engine.application.testimony_coverage import complete_testimony_coverage


def _facet(facet, excerpt, *, answer_kind="none", answered_excerpt=None, evidence_refs=None):
    return {
        "facet": facet,
        "question_excerpt": excerpt,
        "answered_excerpt": answered_excerpt,
        "evidence_refs": evidence_refs or [],
        "answer_kind": answer_kind,
    }


def _review(index, text, basis, refs, ending="。", action="keep"):
    return SimpleNamespace(
        index=index, text=text, ending=ending, basis=basis, evidence_refs=tuple(refs), action=action,
    )


def _artifact_rows(speaker_id, artifact_id, description):
    return [
        {
            "evidence_ref": f"artifact:{artifact_id}", "semantic_type": "artifact_custody",
            "basis": "tracked_artifact_current_state", "artifact_id": str(artifact_id),
            "holder_id": str(speaker_id), "holder_name": "红美铃", "at_tick": 10,
            "observed_at_tick": 11, "content_version": None, "content_edit_status": "not_tracked",
        },
        {
            "evidence_ref": f"artifact-description:{artifact_id}", "semantic_type": "artifact_description",
            "basis": "visible_artifact_public_description", "artifact_id": str(artifact_id),
            "at_tick": 11, "observed_at_tick": 11, "content_version": None,
            "content_edit_status": "not_tracked", "text": description,
        },
    ]


def _actor_action(event_id, text, *, at_tick, days_before_current_date):
    return {
        "evidence_ref": f"event:{event_id}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "event_id": str(event_id), "at_tick": at_tick,
        "days_before_current_date": days_before_current_date, "outcome": "succeeded", "text": text,
    }


def _complete(question, selection, answer="", review=(), experience=None, *, speaker_id=None, listener_id=None):
    speaker_id = speaker_id or uuid4()
    listener_id = listener_id or uuid4()
    return complete_testimony_coverage(
        question=question,
        selection=selection,
        answer=answer,
        review=review,
        experience=experience or {},
        speaker_id=speaker_id,
        listener_id=listener_id,
        speaker_name="红美铃",
    )


def test_paraphrased_map_description_uses_facet_reference_even_if_global_id_is_wrong():
    speaker_id, listener_id = uuid4(), uuid4()
    correct_id, unrelated_id = uuid4(), uuid4()
    experience = {
        "artifacts": [
            *_artifact_rows(speaker_id, correct_id, "一张折成四叠的麻纸草图，用淡墨标出了几条小径。"),
            *_artifact_rows(speaker_id, unrelated_id, "一块湖岸上的厚冰。"),
        ],
        "heard_claims": [],
    }
    question = "红美铃，你现在收着的原图画了哪些地方和路线？"
    selection = {
        "artifact_id": str(unrelated_id),
        "requested_facets": [
            _facet(
                "artifact_description", "你现在收着的原图画了哪些地方和路线？",
                evidence_refs=[f"artifact-description:{correct_id}"],
            ),
            # The selector may label the premise as custody. This is not a
            # question about who holds the item.
            _facet("artifact_custody", "你现在收着的原图"),
        ],
    }

    answer = _complete(question, selection, experience=experience, speaker_id=speaker_id, listener_id=listener_id)

    assert "一张折成四叠的麻纸草图" in answer
    assert "厚冰" not in answer
    assert "现在在我手里" not in answer


def test_report_paraphrase_is_answered_without_a_fixed_question_marker():
    speaker_id, listener_id, source_id = uuid4(), uuid4(), uuid4()
    source = "旧桥旁的石阶裂开了。"
    experience = {"heard_claims": [{
        "evidence_ref": "memory:report-paraphrase", "semantic_type": "reported_claim",
        "basis": "shared_public_report", "speaker_id": str(source_id),
        "speaker_name": "阿梨", "at_tick": 8, "text": source,
    }]}
    question = "那份报告写的啥、谁跟你透的风？"
    selection = {
        "requested_facets": [
            _facet("reported_source", "那份报告写的啥"),
            _facet("reported_source", "谁跟你透的风"),
        ],
        "report_ref": "memory:report-paraphrase",
        "report_excerpt": source,
    }

    answer = _complete(question, selection, experience=experience, speaker_id=speaker_id, listener_id=listener_id)

    assert answer == "我记得阿梨这样说过：『旧桥旁的石阶裂开了。』"


def test_exact_pilot_self_action_excerpt_and_safe_action_index_prevent_duplicate_unknown():
    speaker_id, listener_id, event_id = uuid4(), uuid4(), uuid4()
    question = "你是否敲过冰或检查过厚度？"
    text = "我蹲下去敲了敲冰面，想试试厚度"
    reference = f"event:{event_id}"
    experience = {"settled_actions": [{
        "evidence_ref": reference, "semantic_type": "settled_action", "basis": "actor_action_receipt",
        "text": "美铃笑着蹲下敲冰测厚。", "at_tick": 10,
    }]}
    answer = f"{text}。"
    selection = {
        "requested_facets": [
            _facet(
                "first_hand_observation", question, answer_kind="supported",
                answered_excerpt="蹲下去敲了敲冰面，想试试厚度", evidence_refs=[],
            ),
        ],
        "relevant_action_indexes": [2, 3],
    }
    review = [_review(2, text, "settled_action", [reference])]

    result = _complete(
        question, selection, answer, review, experience, speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result == answer
    assert "我亲眼见到什么，我现在说不准" not in result


def test_kept_ice_action_cannot_answer_a_different_road_witness_question():
    speaker_id, listener_id, event_id = uuid4(), uuid4(), uuid4()
    question = "关于路况，你亲眼见过什么？"
    text = "我蹲下去敲了敲冰面，想试试厚度"
    reference = f"event:{event_id}"
    experience = {"settled_actions": [{
        "evidence_ref": reference, "semantic_type": "settled_action", "basis": "actor_action_receipt",
        "text": "我在浅滩敲冰测厚。", "at_tick": 10,
    }]}
    selection = {
        "requested_facets": [
            _facet("first_hand_observation", question, answer_kind="supported", answered_excerpt=text,
                   evidence_refs=[reference]),
        ],
    }
    review = [_review(1, text, "settled_action", [reference])]

    result = _complete(
        question, selection, f"{text}。", review, experience,
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result.endswith("我亲眼见到什么，我现在说不准。")


def test_exact_no_firsthand_uncertainty_does_not_get_repeated_as_generic_fallback():
    question = "后来有没有人实际到场或做了什么？"
    answer = "至于美铃有没有真来验，我可没亲眼见着，别硬往我头上安。"
    selection = {"requested_facets": [
        _facet(
            "recipient_attendance", question, answer_kind="uncertain", answered_excerpt=answer,
        ),
    ]}

    result = _complete(question, selection, answer)

    assert result == answer


def test_invitation_span_with_reviewed_actor_receipt_counts_without_invite_verb_whitelist():
    speaker_id, listener_id, event_id = uuid4(), uuid4(), uuid4()
    question = "你记得谁提出过什么、对方如何回应？"
    text = "我还冲美铃扬下巴喊她来验冰呢"
    reference = f"event:{event_id}"
    experience = {"settled_actions": [{
        "evidence_ref": reference, "semantic_type": "settled_action", "basis": "actor_action_receipt",
        "text": "琪露诺冲美铃扬下巴，叫她过来验这回的冰够不够硬。", "at_tick": 10,
    }]}
    selection = {"requested_facets": [
        _facet("invitation", "你记得谁提出过什么", answer_kind="supported", answered_excerpt=text),
    ], "relevant_action_indexes": [2]}
    review = [_review(2, text, "settled_action", [reference])]

    result = _complete(
        question, selection, f"{text}。", review, experience,
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result.startswith(f"{text}。")
    assert "那次邀请由谁发起" not in result
    assert "对方怎么回应" in result
    assert "我没法确认" in result


def test_incoming_invitation_unknown_is_worded_without_claiming_speaker_initiated_it():
    question = "这与琪露诺最近叫你来看冰或提出的邀请有什么关系？"
    selection = {"requested_facets": [
        _facet("invitation", "琪露诺最近叫你来看冰或提出的邀请", answer_kind="none"),
    ]}

    result = _complete(question, selection)

    assert "那次邀请由谁发起" in result
    assert "我有没有发出邀请" not in result


def test_null_retell_reference_recovers_one_scoped_actor_receipt_and_keeps_relation_uncertain():
    speaker_id, listener_id, action_event, unrelated_event, invitation_event = (uuid4() for _ in range(5))
    own_scope = "关于浅滩冰面和比试，你亲自做过什么？"
    inspection_scope = "你是否敲过冰或检查过厚度？"
    relation_scope = "这与琪露诺最近叫你来看冰或提出的邀请有什么关系？"
    question = f"{own_scope}{inspection_scope}{relation_scope}"
    action = _actor_action(
        action_event,
        "美铃朝琪露诺扬声招呼，提起冰上弹幕较量，走到浅滩边用指节敲敲冰面。",
        at_tick=100, days_before_current_date=7,
    )
    unrelated = _actor_action(
        unrelated_event, "美铃去村里检查仓库的门闩。", at_tick=110, days_before_current_date=2,
    )
    selection = {
        "retell_event_ref": None,
        "requested_facets": [
            _facet("personal_action", own_scope, answer_kind="uncertain", answered_excerpt="这部分我现在说不准。"),
            _facet("first_hand_observation", inspection_scope, answer_kind="uncertain",
                   answered_excerpt="我敲过冰或检查过厚度的事，我现在说不准。"),
            _facet("event_relation", relation_scope, answer_kind="uncertain",
                   answered_excerpt="这两次行动之间的关系我现在说不准。"),
        ],
    }
    answer = "这部分我现在说不准。我敲过冰或检查过厚度的事，我现在说不准。这两次行动之间的关系我现在说不准。"
    experience = {
        "settled_actions": [action, unrelated],
        # The later invitation belongs to another actor and episode. It is
        # deliberately present as a witness row, not a self-action receipt.
        "witnessed_actions": [{
            "evidence_ref": f"witness:{invitation_event}", "semantic_type": "witnessed_action",
            "basis": "witnessed_action_receipt", "event_id": str(invitation_event),
            "text": "琪露诺最近叫美铃来看冰。",
        }],
    }

    result = _complete(
        question, selection, answer, experience=experience,
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result.startswith("7天前，我记得当时是这样：我朝琪露诺扬声招呼")
    assert "这部分我现在说不准" not in result
    assert "敲过冰或检查过厚度的事，我现在说不准" not in result
    assert "这两次行动之间的关系我现在说不准。" in result
    assert "仓库的门闩" not in result
    assert "叫美铃来看冰" not in result


def test_scoped_actor_action_retrieval_leaves_ambiguous_episodes_uncertain():
    speaker_id, listener_id, first_event, second_event = (uuid4() for _ in range(4))
    own_scope = "关于浅滩冰面和比试，你亲自做过什么？"
    question = f"{own_scope}"
    first = _actor_action(
        first_event, "美铃在浅滩敲冰，提起与琪露诺的冰上比试。",
        at_tick=90, days_before_current_date=14,
    )
    second = _actor_action(
        second_event, "美铃在浅滩敲冰，提起与琪露诺的冰上比试。",
        at_tick=100, days_before_current_date=7,
    )
    answer = "这部分我现在说不准。"
    selection = {
        "retell_event_ref": None,
        "requested_facets": [_facet(
            "personal_action", own_scope, answer_kind="uncertain", answered_excerpt=answer,
        )],
    }

    result = _complete(
        question, selection, answer, experience={"settled_actions": [first, second]},
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result == answer


def test_scoped_actor_action_retrieval_never_overrides_an_explicit_refusal():
    speaker_id, listener_id, action_event = (uuid4() for _ in range(3))
    scope = "关于浅滩冰面，你亲自做过什么？"
    answer = "我不想谈自己做过什么。"
    selection = {
        "retell_event_ref": None,
        "requested_facets": [_facet(
            "personal_action", scope, answer_kind="refused", answered_excerpt=answer,
        )],
        "refused_facets": [_facet("personal_action", scope, answer_kind="refused")],
    }
    action = _actor_action(
        action_event, "美铃在浅滩敲了敲冰面。", at_tick=100, days_before_current_date=7,
    )

    result = _complete(
        scope, selection, answer, experience={"settled_actions": [action]},
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result == answer


def test_reported_source_overselection_does_not_turn_conversation_into_hearsay():
    question = "你和琪露诺谈过什么？"
    selection = {"requested_facets": [_facet("reported_source", question)]}

    result = _complete(question, selection, "我记得跟她谈过一次。")

    assert result == "我记得跟她谈过一次。"


def test_named_third_party_witness_requires_the_current_observer_listener_pair():
    speaker_id, listener_id, other_listener_id, subject_id, event_id = (uuid4() for _ in range(5))
    row = {
        "evidence_ref": f"witness:{event_id}", "semantic_type": "witnessed_action",
        "basis": "witnessed_action_receipt", "observer_id": str(speaker_id),
        "listener_id": str(listener_id), "subject_id": str(subject_id),
        "subject_name": "美铃", "event_id": str(event_id), "at_tick": 10,
        "text": "我亲眼看到美铃后来到了浅滩。",
    }
    question = "美铃后来有没有到场？"
    experience = {"witnessed_actions": [row]}
    selection = {"requested_facets": [
        _facet(
            "recipient_attendance", question, answer_kind="supported",
            answered_excerpt="我亲眼看到美铃后来到了浅滩", evidence_refs=[row["evidence_ref"]],
        ),
    ]}
    review = [_review(1, "我亲眼看到美铃后来到了浅滩", "witnessed_action", [row["evidence_ref"]])]

    answer = _complete(
        question, selection, "我亲眼看到美铃后来到了浅滩。", review, experience,
        speaker_id=speaker_id, listener_id=listener_id,
    )
    wrong_pair = _complete(
        question, selection, "我亲眼看到美铃后来到了浅滩。", review, experience,
        speaker_id=speaker_id, listener_id=other_listener_id,
    )

    assert answer == "我亲眼看到美铃后来到了浅滩。"
    assert "我没法确认" in wrong_pair


def test_invalid_question_excerpt_and_malformed_facet_are_ignored_safely():
    question = "这份草图到底写了什么信息？"
    selection = {"requested_facets": [
        _facet([], question),
        _facet("recipient_attendance", "I rewrote the question", answer_kind=["uncertain"]),
    ]}

    assert _complete(question, selection, "我看见过一些事。") == "我看见过一些事。"


def test_long_final_keeps_complete_quoted_clause_below_persisted_limit():
    quoted = "我记得阿梨这样说过：『" + "路" * 3980 + "。』"
    answer = "好。" + quoted + "另外还有一段超长内容。" + "尾" * 200
    question = "你接下来打算怎么做？"
    selection = {"requested_facets": [
        _facet("follow_up_intent", question, answer_kind="none"),
    ]}

    result = _complete(question, selection, answer)

    assert len(result) <= 4000
    assert result.endswith("』")
    assert "另外还有一段超长内容" not in result


def test_empty_model_checklist_still_handles_explicit_counterpart_questions():
    question = "仓库最近那次复核是谁提出的，对方如何回应，后来有没有人实际到场？"
    experience = {"settled_actions": [{
        "basis": "actor_action_receipt", "semantic_type": "settled_action", "at_tick": 3,
        "evidence_ref": "event:inspection", "text": "我请林工来仓库复核新货。",
    }]}
    result = _complete(question, {"requested_facets": []}, "仓库的事我记得。", experience=experience)
    assert "来仓库复核新货" in result
    assert "对方怎么回应" in result and "有没有到场" in result
    assert "我现在说不准" not in result

def test_incorrect_material_checklist_preserves_explicit_personal_action_and_episode_question():
    from world_engine.application.testimony_coverage import _requested_facets

    question = "关于修理机组，你自己做过什么？这与后来的验收有什么关系？"
    selection = {"requested_facets": [{
        "facet": "artifact_description", "question_excerpt": "关于修理机组",
        "answer_kind": "none", "evidence_refs": [],
    }]}
    facets = {row.facet for row in _requested_facets(question, selection, "")}
    assert facets == {"personal_action", "event_relation"}
    refused = {row.facet for row in _requested_facets(question, selection | {"declines": True}, "我不想谈。")}
    assert "personal_action" not in refused
