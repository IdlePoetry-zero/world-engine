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


def _complete(
    question, selection, answer="", review=(), experience=None, *, speaker_id=None, listener_id=None,
    speaker_name="红美铃", previously_cleared_action_refs=(),
):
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
        speaker_name=speaker_name,
        previously_cleared_action_refs=previously_cleared_action_refs,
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

    assert result.startswith("7天前，我朝琪露诺扬声招呼")
    assert "这部分我现在说不准" not in result
    assert "敲过冰或检查过厚度的事，我现在说不准" not in result
    assert "这两次行动之间的关系我现在说不准。" in result
    assert "仓库的门闩" not in result
    assert "叫美铃来看冰" not in result


def test_recovered_receipt_precedes_scoped_unknown_and_closer_without_stacking_memory_frames():
    speaker_id, listener_id, action_event = uuid4(), uuid4(), uuid4()
    own_scope = "关于浅滩冰面和可能的比试，你能按先后说说自己亲自做过什么、和琪露诺谈过什么吗？"
    inspection_scope = "你是否敲过冰或检查过厚度？"
    relation_scope = "这与琪露诺最近叫你来看冰或提出的邀请有什么关系（如果有）？"
    relation_unknown = "要说是同一码事，我自己也说不准。"
    question = f"红美铃，{own_scope}{inspection_scope}{relation_scope}记不清、没亲自看过或觉得是不同的事，也可以直说。"
    answer = f"这事我按记得的说。{relation_unknown}能说准的就这些。"
    action = _actor_action(
        action_event,
        "我笑着向琪露诺提起旧约，蹲下敲冰测厚，约定等冰层真正冻实再按符卡规矩比一场，还叮嘱她别让冰面延伸到送茶车的道上。",
        at_tick=100, days_before_current_date=10,
    )
    selection = {
        "retell_event_ref": None,
        "requested_facets": [
            _facet("personal_action", own_scope),
            _facet("event_relation", relation_scope, answer_kind="uncertain", answered_excerpt=relation_unknown),
        ],
    }

    result = _complete(
        question, selection, answer, experience={"settled_actions": [action]},
        speaker_id=speaker_id, listener_id=listener_id,
        previously_cleared_action_refs=(f"event:{action_event}",),
    )

    assert result.startswith("这事我按记得的说。10天前，我笑着向琪露诺提起旧约")
    assert result.index("10天前") < result.index(relation_unknown) < result.index("能说准的就这些")
    assert "我记得当时是这样" not in result
    assert result.endswith("能说准的就这些。")


def test_recovered_receipt_is_inserted_outside_an_existing_direct_quote():
    speaker_id, listener_id, action_event = uuid4(), uuid4(), uuid4()
    own_scope = "关于浅滩冰面，你亲自做过什么？"
    question = own_scope
    quoted_answer = "旧话我不改：『那次我先蹲下敲冰。要说它和后来那件事是不是一回事，我说不准。』"
    action = _actor_action(
        action_event, "美铃在浅滩敲了敲冰面。", at_tick=100, days_before_current_date=7,
    )
    selection = {
        "retell_event_ref": None,
        "requested_facets": [_facet("personal_action", own_scope)],
    }

    result = _complete(
        question, selection, quoted_answer, experience={"settled_actions": [action]},
        speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result.startswith("7天前，我在浅滩敲了敲冰面。")
    assert "『那次我先蹲下敲冰。要说它和后来那件事是不是一回事，我说不准。』" in result


def test_recovered_receipt_precedes_but_does_not_rewrite_an_explicit_scoped_refusal():
    speaker_id, listener_id, action_event = uuid4(), uuid4(), uuid4()
    own_scope = "关于浅滩冰面，你亲自做过什么？"
    relation_scope = "这两次行动之间是什么关系？"
    refusal = "关系的事我不想谈。"
    question = f"{own_scope}{relation_scope}"
    action = _actor_action(
        action_event, "美铃在浅滩敲了敲冰面。", at_tick=100, days_before_current_date=7,
    )
    selection = {
        "retell_event_ref": None,
        "requested_facets": [
            _facet("personal_action", own_scope),
            _facet("event_relation", relation_scope, answer_kind="refused", answered_excerpt=refusal),
        ],
        "refused_facets": [_facet("event_relation", relation_scope, answer_kind="refused")],
    }

    result = _complete(
        question, selection, f"{refusal}能说准的就这些。",
        experience={"settled_actions": [action]}, speaker_id=speaker_id, listener_id=listener_id,
    )

    assert result.startswith("7天前，我在浅滩敲了敲冰面。关系的事我不想谈。")
    assert "关系的事我现在说不准" not in result
    assert result.endswith("能说准的就这些。")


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


def test_selector_chosen_actor_receipt_answers_scoped_outcome_without_treating_request_as_receipt():
    request_id, outcome_id = uuid4(), uuid4()
    question = "Caleb 讨到那些誊完的边角料了吗，比阿特丽斯当时怎么回应他的？"
    request = _actor_action(
        request_id,
        "Caleb蹲到比阿特丽斯身边，看过她摊开的站务纸页后，开口讨要誊完的边角料，说手头正缺材料。",
        at_tick=90, days_before_current_date=6,
    )
    outcome = _actor_action(
        outcome_id,
        "比阿特丽斯说这几页还要留着对班次，边角料不能随便给，Caleb 只好收回手。",
        at_tick=349_200, days_before_current_date=3,
    ) | {"outcome": "failed"}
    answer = "这事我说不准。"
    selection = {
        "requested_facets": [_facet("recipient_response", "比阿特丽斯当时怎么回应他的？",
                                     answer_kind="uncertain",
                                     answered_excerpt="可最后到底给没给成，我这会儿记不太准，不想凭印象乱说。",
                                     evidence_refs=[outcome["evidence_ref"]])],
    }

    result = _complete(
        question, selection, answer, experience={"settled_actions": [outcome, request]},
        speaker_name="Caleb Wilson",
    )

    assert "比阿特丽斯说这几页还要留着对班次" in result
    assert "边角料不能随便给" in result
    assert "我只好收回手" in result
    assert "开口讨要" not in result
    assert "讨到了" not in result


def test_scoped_outcome_recovery_replaces_only_the_selected_uncertain_sentence():
    event_id = uuid4()
    question = "Caleb 讨到那些誊完的边角料了吗，比阿特丽斯当时怎么回应他的？"
    outcome = _actor_action(
        event_id,
        "比阿特丽斯说这几页还要留着对班次，边角料不能随便给，Caleb 只好收回手。",
        at_tick=349_200, days_before_current_date=3,
    ) | {"outcome": "failed"}
    uncertain = "可最后到底给没给成，我这会儿记不太准，不想凭印象乱说。"
    prior_fact = "我先前确实去问过这件事。"
    question_scope = "比阿特丽斯当时怎么回应他的？"
    selection = {"requested_facets": [_facet(
        "recipient_response", question_scope, answer_kind="uncertain", answered_excerpt=uncertain,
        evidence_refs=[outcome["evidence_ref"]],
    )]}

    result = _complete(
        question, selection, prior_fact + uncertain,
        experience={"settled_actions": [outcome]}, speaker_name="Caleb Wilson",
    )

    assert result.startswith(prior_fact)
    assert "比阿特丽斯说这几页还要留着对班次" in result
    assert "边角料不能随便给" in result
    assert "我只好收回手" in result
    assert uncertain not in result


def test_scoped_outcome_without_selector_receipt_keeps_uncertainty_and_refusal():
    request_id, outcome_id = uuid4(), uuid4()
    question = "Caleb 讨到那些誊完的边角料了吗，比阿特丽斯当时怎么回应他的？"
    rows = [
        _actor_action(request_id, "Caleb开口讨要誊完的边角料。", at_tick=90, days_before_current_date=6),
        _actor_action(outcome_id, "比阿特丽斯说边角料不能随便给，Caleb收回手。",
                      at_tick=349_200, days_before_current_date=3) | {"outcome": "failed"},
    ]
    answer = "这事我说不准。"
    misclassified = {"requested_facets": [_facet("reported_source", question,
                                                   answer_kind="uncertain", answered_excerpt=answer)]}

    assert _complete(question, misclassified, answer, experience={"settled_actions": rows},
                     speaker_name="Caleb Wilson") == answer
    refusal = "我不想回答。"
    assert _complete(question, {"declines": True, "retell_event_ref": rows[1]["evidence_ref"]},
                     refusal, experience={"settled_actions": rows}, speaker_name="Caleb Wilson") == refusal


def test_open_personal_history_can_use_one_checked_own_journey_but_not_pair_attendance():
    journey_id = str(uuid4())
    journey = {
        "evidence_ref": f"journey:{journey_id}", "semantic_type": "settled_action",
        "basis": "settled_travel_journey", "event_id": None, "journey_id": journey_id,
        "origin_name": "森林", "destination_name": "神社", "at_tick": 100,
        "outcome": "succeeded", "text": "Traveled from 森林 to 神社.",
    }
    question = "这几天亲自做过的一件事是什么？"
    answer = "这件事我现在说不准。"
    selection = {"requested_facets": [_facet("personal_action", question,
                                               answer_kind="uncertain", answered_excerpt=answer)]}
    result = _complete(question, selection, answer, experience={"settled_actions": [journey]})
    assert result == "我从森林到了神社。"

    meeting_id = str(uuid4())
    meeting = {
        "evidence_ref": f"meeting-attendance:{meeting_id}", "semantic_type": "settled_action",
        "basis": "pair_meeting_attendance", "invitation_id": meeting_id,
        "speaker_id": str(uuid4()), "listener_id": str(uuid4()),
        "speaker_name": "美铃", "listener_name": "林禾", "meeting_start_tick": 100,
        "registrations": {}, "at_tick": 100, "outcome": "succeeded",
        "text": "I registered my attendance for our meeting.",
    }
    attendance_selection = {"retell_event_ref": meeting["evidence_ref"],
                            "requested_facets": [_facet("personal_action", question,
                                                         answer_kind="uncertain", answered_excerpt=answer)]}
    assert _complete(question, attendance_selection, answer,
                     experience={"settled_actions": [meeting]}) == answer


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


def test_partial_receipt_gets_specific_inspection_back_without_generic_doubts():
    ref = uuid4()
    row = _actor_action(ref, "我提醒同事关机，检查过机组的轴承。", at_tick=100, days_before_current_date=3)
    said = "我提醒同事关机"
    question = "关于机组，你自己做过什么？你是否检查过机组的轴承？这与后来的邀请有什么关系？"
    result = _complete(
        question,
        {"requested_facets": [_facet("personal_action", "你自己做过什么", answer_kind="supported",
                                     answered_excerpt=said, evidence_refs=[row["evidence_ref"]])]},
        said + "。这件事我现在说不准。",
        [_review(0, said, "settled_action", [row["evidence_ref"]])],
        experience={"settled_actions": [row]}, previously_cleared_action_refs=(row["evidence_ref"],),
    )
    assert result.count("我提醒同事关机") == 1
    assert "检查过机组的轴承" in result and "关系" in result
    assert "这件事我现在说不准" not in result


def test_uncertain_later_invitation_does_not_need_a_second_generic_closing():
    scope = "这与她最近邀请你去验收有什么关系？"
    answer = "签收是上个月的事。后来她有没有邀请我去验收，我这边还没有新消息。"
    assert _complete(scope, {"requested_facets": [_facet("event_relation", scope)]}, answer) == answer


def test_unqualified_that_after_an_affirmation_is_bound_to_the_unresolved_connection():
    scope = "这与她最近邀请你去验收有什么关系？"
    vague = "这件事我现在说不准。"
    question = "你自己做过什么？" + scope
    answer = "我当时检查过轴承。" + vague
    selection = {"requested_facets": [_facet("personal_action", "你自己做过什么", answer_kind="supported"),
                  _facet("event_relation", scope, answer_kind="uncertain", answered_excerpt=vague)]}
    result = _complete(question, selection, answer)
    assert "检查过轴承" in result and "邀约跟那回有没有关系" in result
    assert vague not in result


def test_shared_compound_doubt_does_not_drop_the_selected_own_action_receipt():
    event_id = uuid4()
    row = _actor_action(
        event_id,
        "美铃笑着向琪露诺提起旧约，蹲下敲冰测厚，约定等冰层真正冻实再按符卡规矩比一场，"
        "还叮嘱她别让冰面延伸到送茶车的道上。",
        at_tick=100,
        days_before_current_date=10,
    )
    question = (
        "你能按先后说说自己亲自做过什么、和琪露诺谈过什么吗？"
        "你是否敲过冰或检查过厚度？这与琪露诺最近叫你来看冰或提出的邀请有什么关系（如果有）？"
    )
    generic = "这我可说不准，手上没新消息。"
    selection = {
        "retell_event_ref": row["evidence_ref"],
        "requested_facets": [
            _facet("personal_action", "你能按先后说说自己亲自做过什么", answer_kind="uncertain",
                   answered_excerpt=generic, evidence_refs=[row["evidence_ref"]]),
            _facet("first_hand_observation", "你是否敲过冰或检查过厚度？", answer_kind="uncertain",
                   answered_excerpt=generic, evidence_refs=[row["evidence_ref"]]),
            _facet("event_relation", "这与琪露诺最近叫你来看冰或提出的邀请有什么关系（如果有）？",
                   answer_kind="uncertain", answered_excerpt=generic),
        ],
    }

    result = _complete(
        question, selection, generic, experience={"settled_actions": [row]},
    )

    assert "敲冰测厚" in result
    assert result.count("敲冰测厚") == 1
    assert "邀约跟那回有没有关系" in result
    assert generic not in result


def test_generic_doubt_after_semicolon_adds_nothing_to_specific_doubt():
    from world_engine.application.testimony_coverage import (
        drop_redundant_doubt,
        is_unscoped_testimony_doubt,
    )
    assert drop_redundant_doubt("我检查过。至于新订单，我说不准；这件事我现在说不准。") == (
        "我检查过。至于新订单，我说不准。"
    )
    assert drop_redundant_doubt(
        "我检查过。新订单我说不准。关于这件事，我目前还不能确认它现在的情况。"
    ) == "我检查过。新订单我说不准。"
    assert drop_redundant_doubt("我检查过。这件事我现在说不准。这件事我现在说不准。") == (
        "我检查过。这件事我现在说不准。"
    )
    assert is_unscoped_testimony_doubt("这我可说不准，手上没新消息。")
    assert is_unscoped_testimony_doubt("关于这件事，我目前还不能确认它现在的情况。")
    assert not is_unscoped_testimony_doubt("新订单我说不准。")
    quoted = "他告诉我：『没有盖章；这件事我现在说不准。』至于后来的邀请，我说不准。"
    assert drop_redundant_doubt(quoted) == quoted


def test_actor_action_cited_as_supported_inspection_does_not_grow_an_eyewitness_disclaimer():
    ref = uuid4()
    text = "我检查过水泵的压力"
    row = _actor_action(ref, text, at_tick=100, days_before_current_date=3)
    question = "你自己做过什么？你是否检查过水泵的压力？这与她最近邀请你去验收有什么关系？"
    answer = text + "。后来她有没有邀请我去验收，我还没有新消息。"
    requests = [
        _facet("personal_action", "你自己做过什么", answer_kind="supported", answered_excerpt=text,
               evidence_refs=[row["evidence_ref"]]),
        _facet("first_hand_observation", "你是否检查过水泵的压力？", answer_kind="supported",
               answered_excerpt=text, evidence_refs=[row["evidence_ref"]]),
        _facet("event_relation", "你自己做过什么", answer_kind="supported", answered_excerpt=text),
    ]
    assert _complete(question, {"requested_facets": requests, "retell_event_ref": row["evidence_ref"]},
                     answer, [_review(0, text, "settled_action", [row["evidence_ref"]])],
                     experience={"settled_actions": [row]}) == answer


def test_other_occasion_doubt_is_bound_to_the_later_invitation_without_losing_firm_tone():
    scope = "这与她最近邀请你回来复核水泵有什么关系？"
    vague = "你要问的若是别的场合，我记不清就是记不清。"
    answer = f"上回我检查过泵的密封圈。{vague}"
    selection = {"requested_facets": [
        # The selector can call this supported even though the selected text
        # is only a vague uncertainty.
        _facet("event_relation", scope, answer_kind="supported", answered_excerpt=vague),
    ]}

    result = _complete(scope, selection, answer)

    assert result.startswith("上回我检查过泵的密封圈。")
    assert "你问的那次邀约跟那回有没有关系" in result
    assert "她最近邀请你回来" not in result
    assert result.endswith("我就是记不清。")
    assert "记不清就是记不清" not in result
    assert result.count("记不清") == 1


def test_missing_relation_slot_scopes_generic_doubt_to_a_non_invitation_event():
    question = "这与维修完成后的复检有什么关系？"
    answer = "你要问的若是别的场合，我记不清就是记不清。"

    result = _complete(question, {"requested_facets": []}, answer)

    assert "后来的复检跟那回有没有关系" in result
    assert "邀请" not in result and "邀约" not in result
    assert result.count("记不清") == 1


def test_english_relation_doubt_names_the_later_invitation_not_this():
    question = "How does this relate to the later invitation?"
    answer = "If you mean some other occasion, I just can't remember."

    result = _complete(question, {"requested_facets": []}, answer)

    assert "the later invitation" in result
    assert "whether this had anything" not in result
    assert "I just can't recall." in result


def test_generic_relation_doubt_with_a_mixed_refusal_is_preserved_verbatim():
    scope = "这与她最近邀请你回来复核水泵有什么关系？"
    answer = "你要问的若是别的场合，我不想谈，记不清就是记不清。"
    selection = {
        "requested_facets": [
            _facet("event_relation", scope, answer_kind="uncertain", answered_excerpt=answer),
        ],
        "refused_facets": [_facet("event_relation", scope, answer_kind="refused")],
    }

    assert _complete(scope, selection, answer) == answer

def test_open_question_about_own_work_is_not_a_second_eyewitness_question():
    from world_engine.application.testimony_coverage import _scope_asks_facet

    assert not _scope_asks_facet("first_hand_observation", "你能按先后说说自己亲自做过什么")
    assert not _scope_asks_facet("first_hand_observation", "和维修员谈过什么")
    assert _scope_asks_facet("first_hand_observation", "检修时你亲眼看到什么？")

def test_one_generic_nonanswer_cannot_fill_both_the_inspection_and_invitation():
    event = uuid4()
    action = _actor_action(event, "工程师检查过水泵。", at_tick=100, days_before_current_date=2)
    own, inspection, relation = "水泵那一回，你亲自做过什么？", "你是否检查过水泵？", "这与后来提出的邀请有什么关系？"
    generic = "这事我说不准。"
    selection = {"retell_event_ref": str(action["evidence_ref"]), "requested_facets": [
        _facet(facet, text, answer_kind="uncertain", answered_excerpt=generic)
        for facet, text in (("first_hand_observation", own), ("personal_action", inspection), ("event_relation", relation))
    ]}
    result = _complete(own + inspection + relation, selection, generic, experience={"settled_actions": [action]})
    assert "检查过水泵" in result and "邀约" in result
    assert "我亲眼见到什么" not in result


def test_recent_unscoped_question_can_recall_partial_result_with_attribution_only():
    row = _actor_action(uuid4(), "看板少了一张告示，有人说是风吹的，原因还不确定。",
                        at_tick=38, days_before_current_date=4) | {"outcome": "partial"}
    question = "小雨，最近你自己在忙什么？有什么你愿意说的吗？"
    answer = "我说不准。"
    def reply(prompt, rows, **selection):
        menu = {"requested_facets": [_facet("personal_action", prompt)], **selection}
        return _complete(prompt, menu, answer, experience={"settled_actions": rows}, speaker_name="小雨")

    for selection in ({}, {"retell_event_ref": row["evidence_ref"]}):
        assert row["text"] in reply(question, [row], **selection)
    assert row["text"] not in reply(question, [row], declines=True)
    assert row["text"] not in reply(question, [row | {"days_before_current_date": 50}])
    assert row["text"] not in reply("你最近帮车站忙了些什么？", [row])
    assert row["text"] not in reply(question, [row, row | {"event_id": str(uuid4())}])
