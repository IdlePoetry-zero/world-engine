from types import SimpleNamespace

from world_engine.application.material_questions import (
    MaterialAnswer, actual_refusals, material_questions, material_reply, material_selection_schema,
)
from world_engine.application.npc_autobiography import validate_autobiography_review


def test_all_explicit_material_questions_need_independent_selected_answers():
    question = "合同上写的是什么？谁动过条款？有关工期的消息是谁说的？记不清可以直说。"
    questions = material_questions(question)
    choices = {
        "terms": MaterialAnswer("describe", "artifact-description:1", "contract", "合同定了三个月的期限。"),
        "history": MaterialAnswer("editing", "artifact:1", "contract", "我说不准条款后来有没有变。"),
        "report": MaterialAnswer("report", "memory:a", "Li", "李工说他亲自去看过工地。"),
    }
    decision = {"0": ["terms"], "1": ["history"], "2": ["report"]}
    schema = material_selection_schema(questions, choices, {})
    assert schema["required"] == ["0", "1", "2"]
    assert material_reply(decision, questions, choices, {}, [], "这里还有别的纸。") == "".join(
        row.text for row in choices.values()
    )
    for invalid in ({"2": ["aside"]}, {"2": ["made-up"]}, {"2": ["other"]}, {"2": []}):
        assert material_reply(decision | invalid, questions, choices, {}, [], "") is None
    del decision["1"]
    assert material_reply(decision, questions, choices, {}, [], "") is None


def test_reviewed_refusal_and_spoken_item_description_can_be_preserved():
    questions = material_questions("What was printed on the receipt? Who told you?")
    answer = "It still says two bushels, plain as day. I’d rather not say."
    text, ending = "It still says two bushels, plain as day", "."
    review = [SimpleNamespace(index=0, text=text, ending=ending, basis="artifact_description",
                              action="keep", evidence_refs=("ref",)),
              SimpleNamespace(index=1, text="I’d rather not say", ending=".", basis="non_factual",
                              action="keep", evidence_refs=())]
    refusals = actual_refusals(review, answer)
    choices = {"a": MaterialAnswer("describe", "ref", "receipt", "Two bushels.")}
    assert material_reply({"0": ["a"], "1": ["decline1"]}, questions, choices, refusals, review, answer) == answer


def test_relative_day_is_checked_against_the_actual_receipt():
    source = {"evidence_ref": "event:7", "semantic_type": "settled_action", "basis": "actor_action_receipt",
              "text": "I repaired the piston seal.", "days_before_current_date": 0}
    selection = {"sentences": [{"index": 0, "action": "keep", "basis": "settled_action",
                                "evidence_refs": ["event:7"]}]}
    for day, expected in [(0, "replace"), (1, "keep")]:
        checked = validate_autobiography_review("Yesterday I repaired the piston seal.", selection,
                    experience={"settled_actions": [source | {"days_before_current_date": day}]})
        assert checked[0].action == expected


def test_coordinated_questions_can_share_one_question_mark():
    assert material_questions("合同写了哪些条件，还有谁核实过工期？") == ["合同写了哪些条件", "还有谁核实过工期？"]
    assert material_questions("Who signed it and what does it say?") == ["Who signed it", "what does it say?"]
    assert not material_questions("Who signed it?")


def test_a_receipt_from_today_does_not_license_several_days_ago():
    source = {"semantic_type": "settled_action", "basis": "actor_action_receipt",
              "text": "I repaired the clock.", "days_before_current_date": 0, "evidence_ref": "event:clock"}
    checked = validate_autobiography_review("I repaired the clock a few days ago.", {"sentences": [
        {"index": 0, "action": "keep", "basis": "settled_action", "evidence_refs": ["event:clock"]},
    ]}, experience={"settled_actions": [source]})
    assert checked[0].action == "replace"


def test_true_but_unrelated_quotation_does_not_answer_a_source_question():
    from world_engine.application.material_questions import screen_selected_reports, selected_reports
    questions = ["What was painted on the sign?", "Who had news of the train?"]
    choices = {"sign": MaterialAnswer("describe", "artifact-description:s", "", "Two mountains."),
               "words": MaterialAnswer("report", "memory:b", "Lee", "Lee said she wanted to change the subject.")}
    selection = {"0": ["sign"], "1": ["words"]}
    checks = selected_reports(selection, questions, choices)
    assert set(checks) == {"1_words"}
    assert screen_selected_reports(selection, checks, {"1_words": False}) == {"0": ["sign"], "1": ["unknown_report"]}
    assert screen_selected_reports(selection, checks, {})["1"] == ["unknown_report"]
    assert screen_selected_reports(selection, checks, {"1_words": True}) == selection


def test_source_can_answer_part_of_the_question_even_when_another_quote_is_irrelevant():
    from world_engine.application.material_questions import screen_selected_reports, selected_reports
    questions = ["关于近期的设备状况，消息从哪来？"]
    choices = {
        "unknown_report": MaterialAnswer("report", "", "", "我说不准。"),
        "greeting": MaterialAnswer("report", "memory:a", "Chen", "我先不聊排班了。"),
        "inspection": MaterialAnswer("report", "memory:b", "Chen", "我亲自检查了设备。备用机我没有核实。"),
    }
    selected = {"0": ["unknown_report"]}
    checks = selected_reports(selected, questions, choices)
    assert set(checks) == {"0_greeting", "0_inspection"}
    assert screen_selected_reports(selected, checks, {"0_greeting": False, "0_inspection": False}) == {"0": ["inspection"]}

def test_hearsay_slots_cannot_replace_a_question_about_the_speakers_own_work():
    questions = material_questions("你自己做过什么维修？是谁告诉你线路后来恢复了？")
    choices = {"unknown_report": MaterialAnswer("report", "", "", "来源不清楚。")}
    decision = {str(i): ["unknown_report"] for i in range(len(questions))}
    assert len(questions) == 2
    assert material_reply(decision, questions, choices, {}, [], "") is None
