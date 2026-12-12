from world_engine.application.testimony_context import asks_open_personal_history, ground_testimony_context


def test_broad_recent_activity_question_is_recognized_as_personal_history():
    question = "这几天你自己忙了些什么事？"
    assert asks_open_personal_history(question)
    assert asks_open_personal_history("阿林，你这几天做了些什么？")
    assert asks_open_personal_history("您这周干过什么呢？")

    from world_engine.application.npc_autobiography import is_npc_autobiographical_question

    assert is_npc_autobiographical_question(question)
    assert is_npc_autobiographical_question("最近你尝试过什么？")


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


def _autobiography_review(candidate, source, basis="settled_action"):
    from world_engine.application.npc_autobiography import (
        autobiography_review_spans, validate_autobiography_review,
    )

    spans = autobiography_review_spans(candidate)
    source_excerpt = next((
        source[key] for key in ("text", "summary", "action", "claim", "description")
        if isinstance(source.get(key), str) and source[key]
    ), "")
    review = {
        "sentences": [
            {"index": row["index"], "action": "keep", "basis": basis,
             "evidence_refs": [source["evidence_ref"]],
             "claim_support": [
                 {"claim_text": claim, "evidence_ref": source["evidence_ref"], "source_excerpt": source_excerpt}
                 for claim in row["claim_spans"]
             ]}
            for row in spans
        ],
    }
    return validate_autobiography_review(candidate, review, experience={
        "settled_actions": [source] if source["semantic_type"] == "settled_action" else [],
        "witnessed_actions": [source] if source["semantic_type"] == "witnessed_action" else [],
    })


def test_request_receipt_does_not_prove_the_recipient_carried_it_out():
    from uuid import uuid4

    from world_engine.application.npc_autobiography import (
        is_npc_autobiographical_question, requires_autobiographical_review,
    )

    receipt = {
        "evidence_ref": f"event:{uuid4()}",
        "semantic_type": "settled_action",
        "basis": "actor_action_receipt",
        "outcome": "succeeded",
        "text": "我请过美铃来核对这张地图。",
    }
    candidate = "我请过美铃来核对这张地图。美铃检查过地图。美铃接受了邀请。还特意叫美铃来看过呢。请对方核对过了。还招手叫美铃来验过呢。还招呼她来验了。"
    review = _autobiography_review(candidate, receipt)

    assert is_npc_autobiographical_question("Did you ask anyone to inspect the map?")
    assert is_npc_autobiographical_question("你请过美铃来核对这张地图吗？")
    assert requires_autobiographical_review("你说什么？", "还特意叫美铃来看过呢")
    assert [row.action for row in review] == ["keep", "replace", "replace", "replace", "replace", "replace", "replace"]


def test_exact_self_receipts_still_support_own_inspection_and_travel():
    from uuid import uuid4

    own_inspection = {
        "evidence_ref": f"event:{uuid4()}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "outcome": "succeeded", "text": "我自己检查过了。",
    }
    own_travel = {
        "evidence_ref": f"event:{uuid4()}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "outcome": "succeeded", "text": "I arrived at the station.",
    }
    own_call = {
        "evidence_ref": f"event:{uuid4()}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "outcome": "succeeded", "text": "我叫她过来。",
    }
    own_report_request = {
        "evidence_ref": f"event:{uuid4()}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "outcome": "succeeded", "text": "我请人看这份过期报告。",
    }

    inspection = _autobiography_review("我自己检查过了。", own_inspection)
    travel = _autobiography_review("I arrived at the station.", own_travel)
    call = _autobiography_review("我叫她过来。", own_call)
    report_request = _autobiography_review("我请人看这份过期报告。", own_report_request)

    assert inspection[0].action == "keep"
    assert travel[0].action == "keep"
    assert call[0].action == "keep"
    assert report_request[0].action == "keep"


def test_typed_own_action_refs_repair_mislabeled_basis_before_claim_validation():
    from uuid import uuid4

    from world_engine.application.npc_autobiography import (
        autobiography_review_spans, validate_autobiography_review,
    )
    from world_engine.application.testimony_context import canonicalize_typed_review_bases

    request_id, outcome_id = uuid4(), uuid4()
    request = {
        "evidence_ref": f"event:{request_id}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "event_id": str(request_id), "at_tick": 100,
        "days_before_current_date": 6, "outcome": "succeeded",
        "text": "Caleb蹲到比阿特丽斯身边，看过她摊开的站务纸页后，开口讨要誊完的边角料，说手头正缺材料。",
    }
    outcome = {
        "evidence_ref": f"event:{outcome_id}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "event_id": str(outcome_id), "at_tick": 349_200,
        "days_before_current_date": 3, "outcome": "failed",
        "text": "比阿特丽斯说这几页还要留着对班次，边角料不能随便给，Caleb 只好收回手。",
    }
    experience = {"settled_actions": [request, outcome], "witnessed_actions": []}
    candidate = request["text"] + outcome["text"]
    spans = autobiography_review_spans(candidate)
    support_by_index = {
        0: [
            ("Caleb蹲到比阿特丽斯身边", request["evidence_ref"]),
            ("看过她摊开的站务纸页后", request["evidence_ref"]),
            ("开口讨要誊完的边角料", request["evidence_ref"]),
            ("说手头正缺材料", request["evidence_ref"]),
        ],
        1: [
            ("比阿特丽斯说这几页还要留着对班次", outcome["evidence_ref"]),
            ("边角料不能随便给", outcome["evidence_ref"]),
            ("Caleb 只好收回手", outcome["evidence_ref"]),
        ],
    }
    wrong_basis = {"sentences": [
        {
            "index": row["index"], "action": "keep", "basis": "witnessed_action",
            "evidence_refs": [support_by_index[row["index"]][0][1]],
            "claim_support": [
                {"claim_text": claim, "evidence_ref": reference, "source_excerpt": excerpt}
                for claim, (excerpt, reference) in zip(row["claim_spans"], support_by_index[row["index"]], strict=True)
            ],
        }
        for row in spans
    ]}

    repaired = canonicalize_typed_review_bases(wrong_basis, experience)
    checked = validate_autobiography_review(candidate, repaired, experience=experience)

    assert [row["basis"] for row in repaired["sentences"]] == ["settled_action"] * len(spans)
    assert [row.action for row in checked] == ["keep"] * len(spans)


def test_typed_basis_repair_does_not_change_mixed_or_unreferenced_authorship():
    from uuid import uuid4

    from world_engine.application.testimony_context import canonicalize_typed_review_bases

    event_id, witness_id = uuid4(), uuid4()
    actor_ref, witness_ref = f"event:{event_id}", f"witness:{witness_id}"
    experience = {
        "settled_actions": [{"evidence_ref": actor_ref, "semantic_type": "settled_action"}],
        "witnessed_actions": [{"evidence_ref": witness_ref, "semantic_type": "witnessed_action"}],
    }
    review = {"sentences": [
        {"index": 0, "action": "keep", "basis": "witnessed_action",
         "evidence_refs": [actor_ref, witness_ref], "claim_support": []},
        {"index": 1, "action": "replace", "basis": "witnessed_action",
         "evidence_refs": [actor_ref], "claim_support": []},
    ]}

    normalized = canonicalize_typed_review_bases(review, experience)

    assert normalized["sentences"] == review["sentences"]


def test_pair_attendance_registration_is_scoped_and_does_not_prove_meeting_outcome():
    from uuid import uuid4

    speaker_id, listener_id, invitation_id = uuid4(), uuid4(), uuid4()
    row = {
        "evidence_ref": f"meeting-attendance:{invitation_id}",
        "semantic_type": "settled_action", "basis": "pair_meeting_attendance",
        "invitation_id": str(invitation_id), "speaker_id": str(speaker_id),
        "listener_id": str(listener_id), "speaker_name": "Mara", "listener_name": "Morgan",
        "meeting_start_tick": 180, "at_tick": 190,
        "registrations": {str(speaker_id): 185, str(listener_id): 190},
        "outcome": "succeeded",
        "text": "I registered my attendance for our meeting starting at tick 180. You also registered your attendance for that same meeting.",
    }

    registered = _autobiography_review("I registered my attendance for our meeting starting at tick 180.", row)
    attended = _autobiography_review("I attended our meeting starting at tick 180.", row)
    inspected = _autobiography_review("I checked the map at our meeting starting at tick 180.", row)
    accepted = _autobiography_review("I accepted your invitation for our meeting.", row)
    wrong_tick = _autobiography_review("I registered my attendance for our meeting starting at tick 181.", row)

    assert registered[0].action == "keep"
    assert attended[0].action == "replace"
    assert inspected[0].action == "replace"
    assert accepted[0].action == "replace"
    assert wrong_tick[0].action == "replace"

    later_invitation_id = uuid4()
    later_row = {
        **row,
        "evidence_ref": f"meeting-attendance:{later_invitation_id}",
        "invitation_id": str(later_invitation_id),
        "meeting_start_tick": 181,
    }
    from world_engine.application.npc_autobiography import (
        validate_autobiography_review,
    )
    candidate = "I registered my attendance for our meeting starting at tick 180."
    result = {"sentences": [{
        "index": 0, "action": "keep", "basis": "settled_action",
        "evidence_refs": [later_row["evidence_ref"]],
    }]}
    assert validate_autobiography_review(
        candidate, result, experience={"settled_actions": [row, later_row]},
    )[0].action == "replace"


def test_pair_registration_needs_the_recipient_registration_before_saying_we_both_registered():
    from uuid import uuid4

    speaker_id, listener_id, invitation_id = uuid4(), uuid4(), uuid4()
    row = {
        "evidence_ref": f"meeting-attendance:{invitation_id}",
        "semantic_type": "settled_action", "basis": "pair_meeting_attendance",
        "invitation_id": str(invitation_id), "speaker_id": str(speaker_id),
        "listener_id": str(listener_id), "speaker_name": "Mara", "listener_name": "Morgan",
        "meeting_start_tick": 180, "at_tick": 185,
        "registrations": {str(speaker_id): 185}, "outcome": "succeeded",
        "text": "I registered my attendance for our meeting starting at tick 180.",
    }

    both = _autobiography_review("You also registered your attendance for that same meeting at tick 180.", row)

    assert both[0].action == "replace"


def test_witnessed_action_requires_the_exact_firsthand_event_and_named_subject():
    from uuid import uuid4

    speaker_id, listener_id, subject_id, event_id = (uuid4() for _ in range(4))
    witnessed = {
        "evidence_ref": f"witness:{event_id}", "semantic_type": "witnessed_action",
        "basis": "witnessed_action_receipt", "observer_id": str(speaker_id),
        "listener_id": str(listener_id), "subject_id": str(subject_id),
        "subject_name": "Mei", "event_id": str(event_id), "at_tick": 190,
        "outcome": "succeeded", "text": "Mei checked the blue map.",
    }

    seen = _autobiography_review("I saw Mei check the blue map.", witnessed, "witnessed_action")
    guessed = _autobiography_review("I think Mei checked the blue map.", witnessed, "witnessed_action")
    wrong_person = _autobiography_review("I saw Morgan check the blue map.", witnessed, "witnessed_action")

    assert seen[0].action == "keep"
    assert guessed[0].action == "replace"
    assert wrong_person[0].action == "replace"

def test_personal_journey_recollection_distinguishes_arrival_from_interruption():
    from world_engine.application.testimony_context import retell_selected_action

    trip = "058ee2ca-c1f4-53c4-a489-dd9ca6daac88"
    ref = f"journey:{trip}"
    row = {"evidence_ref": ref, "journey_id": trip, "basis": "settled_travel_journey",
           "origin_name": "码头", "destination_name": "书店", "outcome": "succeeded"}
    def answer(receipt):
        return retell_selected_action(ref, {"settled_actions": [receipt]}, "小叶", "后来到哪儿了？")
    assert answer(row) == "我从码头到了书店。"
    assert "中断" in answer(row | {"outcome": "partial"})
    assert not answer(row | {"outcome": "in_transit"})
    assert not answer(row | {"origin_name": None})
