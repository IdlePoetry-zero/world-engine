from world_engine.application.scene_leads import observation_leads, participant_leads


def _view():
    return {"entities": {"p": {"id": "p", "name": "Jo", "kind": "person", "status": "active", "location_id": "L"}}}


def test_subject_is_a_lead_and_claim_is_not_a_result():
    view = _view()
    assert not observation_leads(view, "me", "L", 20)
    view["knowledge"] = [
        {"id": "a", "kind": "claim", "claim": "UNSUPPORTED"},
        {"id": "b", "kind": "observation", "claim": "门还关着。", "investigation": {"subject_id": "p"}},
        {"id": "c", "received_tick": 15, "investigation": {
            "finding": "conflicts", "claim_id": "a", "observation_id": "b", "effective_tick": 14,
        }},
    ]
    lead, = observation_leads(view, "me", "L", 20)
    assert lead["evidence_ids"] == ["a", "b", "c"]
    assert lead["people"][0]["id"] == "p"
    assert "UNSUPPORTED" not in str(lead)
    assert not observation_leads(view, "me", "L", 14)
    view["knowledge"].pop(0)
    assert not observation_leads(view, "me", "L", 20)


def test_only_current_participants_and_verified_stage():
    view = _view()
    row = {"invitation_id": "i", "proposer_id": "me", "invitee_id": "p", "updated_tick": 8, "status": "pending"}
    view["own_relationship_invitations"] = [row]
    assert not participant_leads(view, "other", "L", 10)
    assert not participant_leads(view, "me", "elsewhere", 10)
    assert not participant_leads(view, "me", "L", 7)
    assert "没答复" in participant_leads(view, "me", "L", 10)[0]["summary"]
    row["status"] = "declined"
    assert "谢绝" in participant_leads(view, "me", "L", 10)[0]["summary"]
    row["status"] = "accepted"
    assert "另查" in participant_leads(view, "me", "L", 10)[0]["summary"]
    row["meeting_attendance"] = [{"actor_id": "me"}]
    assert "一方" in participant_leads(view, "me", "L", 10)[0]["summary"]
    row["meeting_attendance"].append({"actor_id": "p"})
    assert "双方" in participant_leads(view, "me", "L", 10)[0]["summary"]


def test_own_result_not_private_terms_or_implied_receipt():
    view = _view()
    view["own_promises"] = [{"promise_id": "a", "counterparty_id": "p", "status": "breached",
                             "text": "PRIVATE", "resolved_tick": 10}]
    view["own_private_gifts"] = [{"gift_id": "b", "giver_id": "me", "recipient_id": "p", "status": "pending",
                                  "expired": True, "offered_tick": 4}]
    leads = participant_leads(view, "me", "L", 20)
    assert "未能履行" in leads[0]["summary"] and "未见接收" in leads[1]["summary"]
    assert "PRIVATE" not in str(leads)
    view["entities"]["p"]["status"] = "dead"
    assert not participant_leads(view, "me", "L", 20)
