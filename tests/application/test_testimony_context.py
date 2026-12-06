from world_engine.application.testimony_context import ground_testimony_context


def test_repetition_across_dialogue_and_cards_does_not_become_evidence():
    assertion = "I repaired the lock."
    experience = {"settled_actions": [{"outcome": "failed", "text": "The lock remained stuck."}]}
    context = {
        "speech": "Did you manage to repair it?",
        "earlier_own_words": [assertion],
        "earlier_words_from_this_speaker": ["Could you mend it?"],
        "shared_knowledge": [{"kind": "memory", "claim": assertion}],
        "shared_followup_topics": [{"summary": assertion}],
        "npc_experience": experience,
        "fixed_personality": {"traits": ["proud"]},
    }
    reply = ground_testimony_context(context)
    assert assertion not in str(reply)
    assert reply["npc_experience"] == experience
    assert reply["fixed_personality"] == context["fixed_personality"]
    assert context["earlier_own_words"] == [assertion]
    quoted = ground_testimony_context(context | {"speech": "What did you say about it before?"})
    assert quoted["previous_statements_only"] == [
        {"utterance": assertion, "proves": "speaker_said_these_words_only"}
    ]

def test_hearsay_question_does_not_reinsert_unconfirmed_prior_self_words():
    report = {"text": "我自己看到了班车。站牌我没核实。", "speaker_name": "林", "evidence_ref": "memory:1"}
    question = {"text": "我亲眼看见过吗？", "speaker_name": "林", "evidence_ref": "memory:2"}
    context = {
        "speech": "关于班车，你从谁那里听说了什么？原图看起来怎么样？",
        "earlier_own_words": ["我已经改了时刻表。"],
        "npc_experience": {"heard_claims": [question, report]},
    }
    reply = ground_testimony_context(context)
    assert "previous_statements_only" not in reply
    rows = reply["npc_experience"]["heard_claims"]
    assert [r["explicit_first_person_report"] for r in rows] == [True, False]
    assert rows[0]["speaker_name"] == "林" and rows[0]["evidence_ref"] == "memory:1"
    assert rows[0]["text"] == report["text"]

def test_recount_uses_selected_own_outcome_without_promoting_a_report():
    from world_engine.application.testimony_context import retell_selected_action

    evidence = {
        "settled_actions": [{"evidence_ref": "event:test", "basis": "actor_action_receipt",
                             "text": "阿白的修理没成功，门锁仍然卡着。"}],
        "heard_claims": [{"evidence_ref": "memory:test", "text": "听说门已经开了。"}],
    }
    assert retell_selected_action("event:test", evidence, "阿白", "你修过什么？") == "我的修理没成功，门锁仍然卡着。"
    assert retell_selected_action("memory:test", evidence, "阿白", "你修过什么？") == ""

def test_recalling_own_words_requires_a_unique_matching_report():
    from world_engine.application.testimony_context import listener_quote_match

    q = "我有没有跟你说过我实际修过哪扇门？"
    report = {"basis": "heard_from_listener", "evidence_ref": "a", "text": "我自己修过西门。东门我没核实。"}
    question = {**report, "evidence_ref": "b", "text": "我自己修过哪扇门？"}
    rival = {**report, "evidence_ref": "c", "text": "我自己修过北门。"}
    assert listener_quote_match(q, {"heard_claims": [question, report]}) == {
        "report_ref": "a", "report_excerpt": "我自己修过西门。",
    }
    assert listener_quote_match(q, {"heard_claims": [question]}) == {}
    assert listener_quote_match(q, {"heard_claims": [rival, report]}) == {}
