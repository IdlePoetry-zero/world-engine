import pytest

from world_engine.application.dialogue_references import (
    asks_about_previous_turn, reference_view, remove_spurious_comparison,
)
from world_engine.application.testimony_coverage import _requested_facets


@pytest.mark.parametrize("words", ["", "你怎么忽然想起问这个？", "我不想细谈。", "没什么。"])
def test_two_questions_do_not_establish_two_events(words):
    question = "刚才提到的事，哪些是你亲历的？你知道后来影响到谁了吗？"
    assert asks_about_previous_turn(question)
    view = reference_view(words, {})
    assert not view["prior_statement_only"] and view["candidate_count"] == 0
    false_comparison = {"requested_facets": [{"facet": "event_relation", "question_excerpt": question}]}
    assert not _requested_facets(question, false_comparison, "")
    assert "两件事" not in remove_spurious_comparison("这两件事有什么联系，我说不好。", question, view)


def test_same_words_do_not_merge_distinct_observations_or_an_invitation():
    experience = {
        "settled_actions": [{"text": "我巡查了旧仓库的窗户", "evidence_ref": "a"}],
        "intentions": [{"text": "打算再查账簿", "evidence_ref": "plan"}],
    }
    prior = "上周我巡查了旧仓库。"
    view = reference_view(prior, experience)
    assert view["candidate_count"] == 1
    assert view["matches"] == [{"ref": "a", "source": "settled_actions"}]
    experience["settled_actions"].append({"text": "再次巡查了旧仓库", "evidence_ref": "b"})
    assert reference_view(prior, experience)["candidate_count"] == 2
    assert reference_view("巡查了旧仓库，打算再查账簿。", experience)["candidate_count"] == 3
    assert reference_view("旧仓库吗？我不想提。", experience)["prior_declined"]


def test_keeps_explicit_relation_and_refusal():
    reply = "这两件事有什么联系，我说不好。"
    assert remove_spurious_comparison(reply, "你刚提到的两件事有什么联系？", {"x": 1}) == reply
    assert remove_spurious_comparison("我不愿谈。", "刚才提起的事呢？", {"x": 1}) == "我不愿谈。"


def test_recover_only_the_one_independently_settled_action_not_an_aftermath():
    from world_engine.application.dialogue_references import restore_mentioned_activity, order_qualification

    row = {"basis": "actor_action_receipt", "text": "Jo 翻出旧材料，核对副本编号。", "event_id": "a",
           "evidence_ref": "event:a", "outcome": "partial"}
    exp = {"settled_actions": [row, dict(row, text="Jo 问了别人。", evidence_ref="event:b", event_id="b")]}
    question = "刚刚说的事，哪些是你亲历的？你知道后来影响到谁了吗？"
    answer = "至于后来影响谁，我说不准。"
    prev = "不过这意味着什么，我也不敢下结论。我们还得再看看。我翻出旧材料，核对副本编号。"
    ref = reference_view(prev, exp)
    def recover(a=answer):
        return restore_mentioned_activity(question, a, ref, exp, "Jo Smith", None)
    assert recover() == "我翻出旧材料，核对副本编号。" + answer
    assert recover("我现在说不准自己亲眼见到了什么。") == "我翻出旧材料，核对副本编号。后来影响到谁，我说不准。"
    assert recover("我不想谈。") == "我不想谈。"
    exp["settled_actions"].append(dict(row, event_id="c", evidence_ref="event:c"))
    ref = reference_view(prev, exp)
    assert recover() == answer
    assert order_qualification("不过后面我不清楚。我当时只核对了编号。") == "我当时只核对了编号。不过后面我不清楚。"


def test_willingness_to_talk_does_not_imply_a_social_invitation():
    question = "最近你在忙什么？有什么你愿意说的吗？"
    raw = [{"facet": "invitation", "question_excerpt": "有什么你愿意说的吗？"}]
    assert {item.facet for item in _requested_facets(question, {"requested_facets": raw}, "")} == {"personal_action"}


def test_first_person_normalization_does_not_truncate_another_name():
    from world_engine.application.testimony_context import retell_selected_action

    row = {"evidence_ref": "event:1", "basis": "actor_action_receipt", "text": "Jo核对了记录。"}
    def tell():
        return retell_selected_action("event:1", {"settled_actions": [row]}, "Jo Smith", "你做过什么？")
    assert tell() == "我核对了记录。"
    row["text"] = "John核对了记录。"
    assert not tell().startswith("我hn")


def test_scope_keeps_a_non_claim_but_never_imports_a_rejected_consequence():
    from types import SimpleNamespace
    from world_engine.application.dialogue_references import retain_qualified_uncertainty

    q = "你刚才提到的事，到底影响到谁了？"
    answer = "我亲自看了旧账本。"
    ref = {"prior_statement_only": "上回我在看账本。"}

    def recover(words, prior=answer):
        return retain_qualified_uncertainty(q, prior, ref, [SimpleNamespace(text=words)])

    suffix = "至于这件事后来影响到谁，我说不准。"
    assert recover(suffix) == answer + suffix
    assert recover(suffix, answer + suffix) == answer + suffix
    assert recover(suffix, "这事我不愿意谈。") == "这事我不愿意谈。"
    assert recover("后来影响到了同事，至于这件事后来影响到谁，我说不准。") == answer


def test_recurring_person_and_workplace_alone_do_not_copy_a_different_conversation():
    from world_engine.application.dialogue_references import restore_mentioned_activity
    row = dict(text="Jo 一边理货一边问起 Amelia 那份标注有没有新消息，说起摊子客流的变化。",
               event_id="x", basis="actor_action_receipt", evidence_ref="event:x", outcome="succeeded")
    other = dict(row, event_id="y", evidence_ref="event:y", text="Jo 一边理货一边跟 Amelia 讨论摊子旁的积水。")
    exp = {"settled_actions": [row, other]}
    prior = "我一边理货，一边问 Amelia 那份标注有没有新消息，说起摊子客流的变化。"
    ref = reference_view(prior, exp)
    assert ref["candidate_count"] == 1
    answer = "后来影响到谁，我不知道。我亲眼见到什么，我现在说不准。"
    repaired = restore_mentioned_activity("刚才提起的事，哪些是你亲历的？后来影响到谁呢？",
                                         answer, ref, exp, "Jo", None)
    assert "标注" in repaired and "积水" not in repaired and "亲眼" not in repaired
    assert repaired.endswith("后来影响到谁，我不知道。")
    from world_engine.application.dialogue_references import remove_duplicate_witness_fallback
    doubled = repaired + "我亲眼见到什么，我现在说不准。"
    q = "刚才的话哪些是你亲历的？"
    assert remove_duplicate_witness_fallback(q, doubled, ref, exp) == repaired
    assert remove_duplicate_witness_fallback(q + "还看见了什么？", doubled, ref, exp) == doubled


@pytest.mark.parametrize("words", ["这阵子没什么特别的事可说呢。", "近来嘛，没什么特别想讲的事。",
                                   "我自己实际做过什么，我现在说不准。", "我不想谈。"])
def test_no_specific_episode_stays_empty_for_followup(words):
    from world_engine.application.dialogue_references import no_episode_reply
    assert no_episode_reply(words)
    assert reference_view(words, {})["prior_statement_only"] == ""
    assert not no_episode_reply(words + "我沿路查了三座桥。")
    assert "三座桥" in reference_view(words + "我沿路查了三座桥。", {})["prior_statement_only"]


@pytest.mark.parametrize("words", [
    "还行，日子照常过。最近没什么特别想聊的事，你呢？",
    "这阵子嘛……没什么值得特意拿出来说的。倒是难得清静，正适合偷个懒。你呢，近来可还顺心？",
    "最近没什么新鲜的。你怎么想起问这个？",
])
def test_small_talk_status_and_reciprocal_questions_do_not_become_event_anchors(words):
    from world_engine.application.dialogue_references import no_episode_reply, statement_excerpt

    assert no_episode_reply(words)
    assert statement_excerpt(words) == ("", False)
    assert reference_view(words, {})["anchor_status"] == "no_narrative_anchor"


@pytest.mark.parametrize("question", [
    "就你刚才说的，哪些是自己做的？",
    "回到你前面提到的那件事，哪些是你本人做的？",
    "上回你聊起的事，哪些是你亲手做的？",
    "As you mentioned earlier, what did you do?",
])
def test_previous_turn_reference_forms_are_recognized(question):
    assert asks_about_previous_turn(question)


def test_volunteered_retry_source_excludes_guesses_and_has_real_relative_date():
    from uuid import uuid4
    from world_engine.application.dialogue_references import volunteered_action_for_review

    eid = str(uuid4())
    row = dict(text="阿远核对了三座桥的通行记录。", event_id=eid, basis="actor_action_receipt",
               semantic_type="settled_action", evidence_ref="event:" + eid, outcome="succeeded",
               at_tick=3300, days_before_current_date=18)
    question = "阿远，最近你自己在忙什么？有什么你愿意说的吗？"
    draft = "我核对了三座桥的通行记录，大概是风吹坏了桥。"

    def source(q=question, words=draft, candidates=None):
        return volunteered_action_for_review(q, "阿远", words, {"settled_actions": candidates or [row]})

    hint = source()
    assert hint["source_ref"] == "event:" + eid
    assert "18天前" in hint["recorded_activity"] and "通行记录" in hint["recorded_activity"]
    assert "风吹" not in str(hint)
    assert source(words="我不愿谈。" + draft) is None
    assert source("你这周在忙什么？") is None
    assert source("你还在调查哪座桥？") is None
    assert source(candidates=[dict(row, outcome="failed")]) is None
    other = str(uuid4())
    assert source(candidates=[row, dict(row, event_id=other, evidence_ref="event:"+other)]) is None


def test_genuine_question_back_without_prior_claim_should_not_trigger_supplemental_testimony():
    from world_engine.application.dialogue_references import respect_clarification
    previous = reference_view("你呢，近来还好吗？", {})
    assert respect_clarification("你说的是哪一件？", previous)
    assert not respect_clarification("我去了一趟车站。那你呢？", previous)
    assert not respect_clarification("你说的是哪一件？", reference_view("我去过车站。", {}))


def test_secondhand_classifier_alone_does_not_create_a_witness_when_nothing_was_mentioned():
    from world_engine.application.dialogue_references import (
        asks_for_concrete_evidence, followup_reference_judgment, unanchored_personal_followup,
    )

    prior = reference_view("你呢，近来还好吗？", {})
    question = "刚提的那些，哪些是你亲身经历的，后来怎样了？"
    assert unanchored_personal_followup(question, prior)
    assert not unanchored_personal_followup(question, reference_view("我去过车站。", {}))
    assert not unanchored_personal_followup(question, {})
    assert unanchored_personal_followup("刚才说的，哪些是自己做的，哪些是听来的？", prior)
    judgment = followup_reference_judgment("刚才说的，哪些是自己做的，哪些是听来的？", prior)
    assert judgment == {
        "anchor_status": "no_narrative_anchor", "unanchored_personal_followup": True,
        "concrete_evidence_request": False, "candidate_count": 0, "prior_declined": False,
    }
    assert not asks_for_concrete_evidence("刚才说的，哪些是自己做的，哪些是听来的？后来谁受了影响？")
    for new_source in ("那张纸上写了啥？", "你手里的票据记了什么？", "你亲耳听到谁说了这话？", "谁告诉你的？"):
        assert asks_for_concrete_evidence(new_source)
        assert not unanchored_personal_followup(question + new_source, prior)
    assert unanchored_personal_followup("哪些来自传闻？", prior)


def test_only_a_quoted_hypothetical_is_not_an_action_reference():
    experience = {
        "settled_actions": [{
            "text": "我把账本交给她。", "basis": "actor_action_receipt", "event_id": "e1",
            "evidence_ref": "event:e1", "outcome": "succeeded",
        }]
    }
    hypothetical = reference_view("要是我把账本交给她，她就会知道真相。", experience)
    assert hypothetical["anchor_status"] == "no_narrative_anchor"
    assert hypothetical["candidate_count"] == 0
    actual = reference_view("我把账本交给她。", experience)
    assert actual["anchor_status"] == "single_candidate"
    assert actual["matches"] == [{"ref": "event:e1", "source": "settled_actions"}]
    followed_by_a_hypothesis = reference_view("我把账本交给她了，如果她再看一遍就会知道真相。", experience)
    assert followed_by_a_hypothesis["matches"] == [{"ref": "event:e1", "source": "settled_actions"}]


def test_source_request_classifier_does_not_cross_question_clauses_or_mark_refusal_as_evidence():
    from world_engine.application.dialogue_references import asks_for_concrete_evidence, followup_reference_judgment

    composite = "你刚才说的，哪些是自己做的，哪些是听来的？后来谁受了影响，你清楚吗？"
    assert not asks_for_concrete_evidence(composite)
    declined = followup_reference_judgment("谁告诉你的？", reference_view("我不想谈。", {}))
    assert declined["anchor_status"] == "declined"
    assert declined["prior_declined"]
    assert declined["concrete_evidence_request"]


@pytest.mark.parametrize("question,topic", [
    ("就你刚才说的，你本人做过什么？后来还牵涉到谁，你知道吗？", "后来还牵涉到谁"),
    ("上回你提到的事情，哪些是你自己做的？之后谁受了影响，清楚吗？", "之后谁受了影响"),
])
def test_recovery_under_personal_action_and_aftermath_paraphrases(question, topic):
    from world_engine.application.dialogue_references import restore_mentioned_activity

    row = {"text": "林舟核对了码头仓库的出入登记。", "basis": "actor_action_receipt", "event_id": "x",
           "evidence_ref": "event:x", "outcome": "partial"}
    experience = {"settled_actions": [row]}
    previous = "我核对了码头仓库的出入登记。"
    answer = "我自己实际做过什么，我现在说不准。"
    repaired = restore_mentioned_activity(
        question, answer, reference_view(previous, experience), experience, "林舟", None,
    )
    assert repaired.startswith("我核对了码头仓库的出入登记。")
    assert repaired.endswith(topic + "，我说不准。")
