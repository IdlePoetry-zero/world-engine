import pytest

from world_engine.application.life_arrangements import (
    ArrangementResolutionError,
    PlayerInterruptIntent,
    _require_contact_text,
    _require_explicit_interrupt_language,
    arrangement_report_receipt,
)
from world_engine.domain.models import JobStatus
from world_engine.simulation import LongActionPlan
from world_engine.simulation.contracts import LongActionArrangement, StopCondition


def test_received_new_letter_phrasing_is_an_explicit_inbound_interrupt():
    text = "我想安顿下来，就在这里等两天。期间如果收到Beatriz Davis写给我的新信，就暂停让我自己决定。结束时我想知道有没有收到信。现在开始。"
    _require_explicit_interrupt_language(text, (PlayerInterruptIntent(
        kind="message_received", contact_id="b9a2ecb1-2036-432f-930a-21a7b657324c",
    ),))


def test_outbound_letter_does_not_count_as_an_inbound_message_interrupt():
    with pytest.raises(ArrangementResolutionError, match="interrupt_not_explicit"):
        _require_explicit_interrupt_language(
            "如果我给Beatriz Davis写信，就暂停。",
            (PlayerInterruptIntent(
                kind="message_received", contact_id="b9a2ecb1-2036-432f-930a-21a7b657324c",
            ),),
        )


def test_message_contact_must_appear_in_the_inbound_clause_not_an_outgoing_one():
    text = "收到A的信时暂停，我另给B写信。"
    _require_contact_text(text, "A", "message_received", "b9a2ecb1-2036-432f-930a-21a7b657324c", ())
    with pytest.raises(ArrangementResolutionError, match="contact_not_named"):
        _require_contact_text(text, "B", "message_received", "b9a2ecb1-2036-432f-930a-21a7b657324c", ())


def test_final_report_reads_bounded_trigger_receipts_after_resume_and_completion():
    contact_id = "b9a2ecb1-2036-432f-930a-21a7b657324c"
    plan = LongActionPlan(
        actor_id="2b6d561e-4785-40d5-85c5-52c553982421", activity="rest",
        started_tick=0, target_tick=100,
        arrangement=LongActionArrangement(report_topics=("Beatriz Davis的来信", "有没有见到师门长老")),
        stop_conditions=(StopCondition(
            kind="message_received", subject_id="2b6d561e-4785-40d5-85c5-52c553982421",
            contact_id=contact_id, contact_name="Beatriz Davis", after_tick=50,
        ),),
    )
    # This payload is retained when the job resumes; its current result has since
    # changed from the earlier pause to successful completion.
    job = type("Job", (), {
        "status": JobStatus.SUCCEEDED,
        "committed_through_tick": 100,
        "result": {"reason_code": "completed"},
        "payload": {"arrangement_interrupt_receipts": [{
            "kind": "message_received", "tick": 50, "contact_id": contact_id,
            "contact_name": "Beatriz Davis",
        }]},
    })()
    receipt = arrangement_report_receipt(plan, job)
    assert receipt is not None
    assert receipt["through_tick"] == "100"
    assert receipt["entries"][0]["matches"][0]["tick"] == "50"
    assert receipt["entries"][0]["matches"][0]["contact_name"] == "Beatriz Davis"
    assert receipt["entries"][1]["outcome"] == "no_verified_receipt"
    assert "此作业没有相应可核实回执" in receipt["entries"][1]["summary"]


def test_structural_repair_preserves_explicit_end_report_without_changing_authority():
    from world_engine.application.dispatch.proposal import _restore_report_topic
    from world_engine.application.life_arrangements import PlayerArrangementIntent

    intent = PlayerArrangementIntent(goal_text="在原地等两天")
    text = "在原地等两天。结束时我想知道有没有收到信。现在开始。"
    amended = _restore_report_topic(intent, text)
    assert amended.report_topics == ("有没有收到信",)
    assert amended.interrupt_when == ()
    assert _restore_report_topic(amended, "结束后请汇报收到的包裹。") == amended
    assert _restore_report_topic(None, text) is None
    assert _restore_report_topic(intent, "结束后不需要汇报。") == intent
