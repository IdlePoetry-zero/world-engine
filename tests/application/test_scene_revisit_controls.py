"""Read-only controls for mixed movement, private evidence and retrospective questions."""

import pytest
from world_engine.application.dialogue_references import (
    reference_view,
    restore_mentioned_activity,
)
from world_engine.application.scene_continuity import project_scene_continuity
from world_engine.application.scene_followups import project_scene_followups
from world_engine.application.visibility import scene_revisit_from_movements


@pytest.mark.parametrize("outgoing", ["direct", "journey"])
@pytest.mark.parametrize("incoming", ["direct", "journey"])
def test_last_return_uses_sequence_for_back_to_back_departures_and_arrivals(
    outgoing, incoming
):
    def move(ident, kind, start, stop, seq, leaving, actor="player"):
        journey = kind == "journey"
        return {
            "actor_id": actor,
            "movement_id": ident,
            "kind": kind,
            "from_place_id": "home" if leaving else "hill",
            "to_place_id": "hill" if leaving else "home",
            "departed_tick": start,
            "arrived_tick": stop,
            "departure_sequence": seq,
            "arrival_sequence": seq + int(journey),
            "departure_event_id": ident,
            "arrival_event_id": ident + "-arrival" if journey else ident,
        }

    moves = [
        move("first", "journey", 0, 4, 1, True),
        move("first-return", "journey", 4, 7, 3, False),
        move("last", outgoing, 12, 17, 5, True),
        move("last-return", incoming, 17, 21, 7, False),
        move("foreign", "direct", 21, 22, 9, True, "other"),
        move("foreign-return", "direct", 22, 23, 10, False, "other"),
    ]
    state = {
        "current_tick": 23,
        "entities": {
            "player": {
                "id": "player",
                "kind": "character",
                "status": "active",
                "location_id": "home",
            },
            "home": {"id": "home", "kind": "place", "status": "active", "name": "码头"},
        },
    }
    for history in (moves, list(reversed(moves))):
        revisit = scene_revisit_from_movements(history, "player", "home", 23, [])
        assert revisit["departed_tick"] == "12" and revisit["returned_tick"] == "21"
        projection = project_scene_continuity(
            state,
            "player",
            state | {"scene_revisit": revisit},
            movement_history=history,
        )
        window = projection["return_window"]
        assert (
            window["departure_event_id"] == "last"
            and window["arrival_event_id"] == moves[3]["arrival_event_id"]
        )
        assert projection["previous_visit"]["arrival_tick"] == "7"
        assert projection["previous_visit"]["departure_tick"] == "12"
        assert (
            project_scene_continuity(
                state,
                "player",
                state
                | {
                    "scene_revisit": revisit,
                    "own_active_travel": {"journey_id": "next"},
                },
                movement_history=history,
            )
            is None
        )
    assert scene_revisit_from_movements([moves[3]], "player", "home", 23, []) is None


@pytest.mark.parametrize(
    "outcome,label",
    [("partial", "部分落实"), ("failed", "尝试未成"), ("succeeded", "已有结果")],
)
def test_pair_observation_shares_stage_not_bystander_account(outcome, label):
    entities = {
        key: {
            "kind": "character",
            "name": key,
            "location_id": "home",
            "status": "active",
        }
        for key in ("resident", "visitor", "other")
    }

    def receipt(owner, subject, text):
        return {
            "id": "copy-" + owner,
            "owner_id": owner,
            "subject_id": subject,
            "kind": "observation",
            "claim": text,
            "summary": "不可靠的简写",
            "action_outcome": outcome,
            "source_event_id": "receipt",
            "visibility": {"policy": "private"},
            "received_tick": 10,
        }

    own = receipt("visitor", "resident", "柜台受理了请求。")
    private = receipt("resident", "resident", "另有个人原因。")
    state = {"entities": entities, "knowledge": [own, private], "current_tick": 12}
    (clue,) = project_scene_followups(state, "visitor", entities)
    assert clue["summary"] == label + " · 柜台受理了请求。"
    assert clue["person_id"] == "resident"
    assert "个人原因" not in str(clue) and "不可靠的简写" not in str(clue)
    assert not project_scene_followups(state, "other", entities)
    for patch in (
        {"received_tick": 15},
        {"source_event_id": "another"},
        {"visibility": {"policy": "author_only"}},
    ):
        assert not project_scene_followups(
            state | {"knowledge": [own, private | patch]}, "visitor", entities
        )


@pytest.mark.parametrize(
    "question",
    [
        "刚才说的，哪些是你亲历的？后来影响到谁了？",
        "刚刚你提到的那件事，你亲手做过什么？之后怎样了？",
        "刚才那事你自己做了什么，后来如何？",
    ],
)
def test_one_action_suffices_even_when_several_sources_are_accessible(question):
    exp = {
        "settled_actions": [
            {
                "text": "林舟核对了码头仓库的出入登记。",
                "basis": "actor_action_receipt",
                "outcome": "partial",
                "event_id": "a",
                "evidence_ref": "event:a",
            }
        ],
        "heard_claims": [{"text": "据说商店提前打烊。", "evidence_ref": "heard"}],
        "intentions": [{"text": "打算邀同事明天爬山。", "evidence_ref": "invite"}],
    }
    spoken = "我核对了码头仓库的出入登记。"
    plan = "打算邀同事明天爬山。"
    response = "后来的事，我不清楚。"

    def recovered(prior, answer=response):
        return restore_mentioned_activity(
            question, answer, reference_view(prior, exp), exp, "林舟", None
        )

    assert recovered(spoken) == spoken + response
    assert recovered(spoken, spoken + response) == spoken + response
    assert recovered(spoken, "我不愿谈。") == "我不愿谈。"
    assert recovered(plan) == recovered("据说商店提前打烊。") == response
    assert recovered(spoken + plan) == response
