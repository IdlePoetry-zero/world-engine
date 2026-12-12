"""Do not send a character searching their entire history to answer small talk."""

from world_engine.application.dialogue_references import followup_reference_judgment, reference_view
from world_engine.application.dispatch.dialogue import _clarification_view, _followup_scope


def _scope(previous, question, evidence):
    reference = reference_view(previous, evidence)
    return _followup_scope(
        question, {"requests_material_or_report_source": True},
        followup_reference_judgment(question, reference), evidence, "none",
    )


def test_generic_hearsay_contrast_cannot_turn_small_talk_into_an_event():
    evidence = {
        "heard_claims": [{"text": "议事厅正在修缮。", "evidence_ref": "report"}],
        "settled_actions": [{"text": "在庭院里整理书架。", "evidence_ref": "event:1"}],
    }
    question = "你刚才说的，哪些是自己做的，哪些是听来的？后来谁受了影响，你清楚吗？"
    for words in ("你呢？", "最近没什么特别想聊的事，你呢？", "我不想说。"):
        assert _scope(words, question, evidence) == (False, True)
    for followup in (
        "你刚才说的，谁告诉你这件事的？",
        "你刚才说的，原件什么样？是你亲手改过的吗？",
        "你刚才说的，在庭院里整理书架是你亲手做的吗？",
    ):
        assert _scope("你呢？", followup, evidence) == (True, False)
    assert _scope("我在庭院里整理书架。", question, evidence) == (True, False)


def test_clarifying_turns_keep_voice_and_do_not_surface_unmentioned_history():
    context = {
        "speaker": {"name": "M"}, "temperament": {"openness": 3}, "fixed_personality": "curious",
        "speech": "You just mentioned it. What did you do?",
        "npc_experience": {"settled_actions": ["some previous event"]},
        "pair_letters": ["not about this question"], "current_evidence": ["unrelated"],
    }
    kept = _clarification_view(context, "How about you?", {"anchor_status": "no_narrative_anchor"})
    assert kept["previous_utterance_only"] == "How about you?"
    for key in ("speaker", "temperament", "fixed_personality", "speech"):
        assert kept[key] == context[key]
    assert not {"pair_letters", "npc_experience", "current_evidence"} & set(kept)
    assert "npc_experience" in context


def test_only_a_verified_action_can_redirect_an_unscoped_generated_disclaimer():
    from types import SimpleNamespace

    from world_engine.application.dialogue_references import qualify_verified_reply

    action = "我核对了仓库台账上的借用编号"
    exp = {"settled_actions": [{"text": action, "event_id": "a", "basis": "actor_action_receipt",
                                 "outcome": "succeeded", "evidence_ref": "event:a"}]}
    ref = reference_view(action, exp)
    review = [
        SimpleNamespace(text=action, action="keep", basis="settled_action", evidence_refs=("event:a",)),
        SimpleNamespace(text="后来有没有人因此改了主意，我不知道。", action="replace"),
    ]
    generic = action + "。至于我自己实际做过什么，我现在说不准。"
    ask = "就刚才说的，你本人做过什么？后来还牵涉到谁，你知道吗？"
    assert qualify_verified_reply(ask, generic, ref, exp, review) == action + "。后来还牵涉到谁，我不知道。"
    alternative = "回到刚才那件事，你亲眼见到或亲手做了哪些？有没有人后来因此改了主意？"
    witness = generic.replace("自己实际做过", "亲眼见到")
    assert qualify_verified_reply(alternative, witness, ref, exp, review) == (
        action + "。有没有人后来因此改了主意，我不知道。"
    )
    assert qualify_verified_reply(alternative, witness.replace("见到什么", "见到了什么"), ref, exp, review) == (
        action + "。有没有人后来因此改了主意，我不知道。"
    )
    separate = "你亲手做了什么？还亲眼见到什么？后来影响到谁？"
    assert qualify_verified_reply(separate, witness, ref, exp, review) == witness
    assert qualify_verified_reply(ask, generic, ref, exp, []) == generic
    assert qualify_verified_reply(ask, generic, ref | {"candidate_count": 2}, exp, review) == generic
    assert qualify_verified_reply(ask, generic, ref | {"prior_declined": True}, exp, review) == generic
    assert qualify_verified_reply(ask, generic, ref, {}, review) == generic
    injected = "你本人做过什么？后来甲方已经答应了，你确认吗？"
    assert qualify_verified_reply(injected, generic, ref, exp, review) == generic

    from world_engine.application.dialogue_references import verified_followup_answer

    words = action + "。"
    assert verified_followup_answer(alternative, words, ref, exp, review) == (
        words + "有没有人后来因此改了主意，我不知道。"
    )
    assert verified_followup_answer(ask, words, ref, exp, review) == words + "后来还牵涉到谁，我不知道。"
    assert verified_followup_answer(separate, words, ref, exp, review) is None
    assert verified_followup_answer(ask, words, ref, exp, review[:1]) is None
    assert verified_followup_answer(ask, "我不想说。" + words, ref, exp, review) is None
    assert verified_followup_answer(ask, words, ref, exp, []) is None
    review[-1].text = "后来有人当上经理，我不知道。"
    assert verified_followup_answer(ask, words, ref, exp, review) is None


def test_recalled_identity_does_not_turn_a_new_topic_into_an_experience_interview():
    from world_engine.application.dialogue_references import asks_about_previous_turn

    assert not asks_about_previous_turn("你刚才说自己是向导。另外，那艘船还在吗？")
    assert asks_about_previous_turn("你刚才说自己是向导。另外，你刚才说的那次考察后来怎样了？")
    assert asks_about_previous_turn("你刚才说自己是谁？另外，那艘船还在吗？")


def test_two_matching_occasions_need_clarification_unless_the_question_identifies_one():
    prior = "我拜访过船厂，询问修复进度。"
    exp = {"settled_actions": [
        {"text": "我拜访过船厂，询问修复进度。这回是在东港码头。", "evidence_ref": "event:a"},
        {"text": "我拜访过船厂，询问修复进度。这回是在西港码头。", "evidence_ref": "event:b"},
    ]}
    assert _scope(prior, "刚才提到的事，哪些是你亲历的？你知道后来影响到谁了吗？", exp) == (False, True)
    assert _scope(prior, "你刚才说的东港码头那回，哪些是你亲历的？", exp) == (True, False)
    context = _clarification_view(
        {"previous_turn_reference": {"candidate_count": 2, "matches": ["internal"]}},
        prior, {"anchor_status": "ambiguous", "candidate_count": 2},
    )
    assert "previous_turn_reference" not in context
    assert context["previous_utterance_only"] == prior
