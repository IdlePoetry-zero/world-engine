from uuid import uuid4

import pytest

from world_engine.application.episode_recall import restore_episode_anchor


def receipt(text="周师傅蹲下检查水泵，随后登记了表号。"):
    key = str(uuid4())
    return {
        "evidence_ref": f"event:{key}", "semantic_type": "settled_action",
        "basis": "actor_action_receipt", "event_id": key, "at_tick": 1200,
        "days_before_current_date": 8, "outcome": "succeeded", "text": text,
    }


PROMPT = "你能按先后说说亲自做过什么？你是否检查过水泵？这与后来她提出的邀请有什么关系？"
UNCERTAIN = "她后来有没有邀请我，我现在拿不准。我自己实际做过什么、亲眼见到什么，我现在都说不准。"


def recover(answer=UNCERTAIN, question=PROMPT, rows=None, **picked):
    return restore_episode_anchor(
        question, answer, {"settled_actions": [receipt()] if rows is None else rows}, "周师傅", picked,
    )


def test_recall_retains_the_matching_act_without_asserting_its_result_or_the_episode_link():
    answer = recover()
    assert "8天前，我蹲下检查水泵" in answer
    assert "登记了表号" in answer and "修好" not in answer
    assert "邀约" in answer and answer.count("说不准") == 1
    assert "周师傅" not in answer


@pytest.mark.parametrize("answer", [
    "我不想谈这个。", "他告诉我那次检查后，他知道这事了。", "我只记得有人说过「我说不准」。",
    "她给我写过信。别的我不清楚。",
])
def test_real_answers_and_refusals_are_not_overwritten(answer):
    assert recover(answer) == answer


def test_recall_does_not_select_between_duplicate_episodes_or_launder_witness_records():
    assert recover(rows=[receipt(), receipt()]) == UNCERTAIN
    assert recover(rows=[receipt() | {"basis": "reported_claim"}]) == UNCERTAIN
    assert recover(rows=[receipt("周师傅在门口登记来客。")]) == UNCERTAIN
    assert recover(declines=True) == UNCERTAIN
    assert recover(question=PROMPT.replace("你是否", "邻居是否")) == UNCERTAIN
    assert recover(question=PROMPT.replace("你是否", "假设你是否")) == UNCERTAIN
