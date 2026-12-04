from pydantic import TypeAdapter, ValidationError
import pytest

from world_engine.application.actions import action_command_payload
from world_engine.application.scene_actions import (
    SceneActionSelection,
    scene_action_intent,
    scene_action_review,
    scene_action_source_text,
)
from world_engine.domain.open_actions import AsyncNotePrimitive, OpenOutcomePrimitives
from world_engine.rules.contracts import AsyncLetterIntent, OpenActionIntent


_SELECTIONS = TypeAdapter(SceneActionSelection)
GIFT_ID = "12345678-1234-4234-8234-123456789012"
INVITATION_ID = "22345678-1234-4234-8234-123456789012"


def test_revisioned_scene_choices_keep_decimal_versions_exact():
    selection = _SELECTIONS.validate_python({
        "kind": "resolve_private_gift",
        "gift_id": GIFT_ID,
        "expected_revision": "9007199254740993",
        "operation": "accept",
    })

    assert scene_action_intent(selection).expected_revision == 9007199254740993

    with pytest.raises(ValidationError):
        _SELECTIONS.validate_python({
            "kind": "request_private_gift_reply",
            "gift_id": GIFT_ID,
            "expected_revision": "9007199254740993",
            "choice": "accept",
        })


def test_async_letter_scene_actions_require_the_players_delivered_projection():
    letter_id = "72345678-1234-4234-8234-123456789012"
    read = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "async_letter", "letter_id": letter_id, "operation": "read",
    }))
    reply = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "async_letter", "letter_id": letter_id, "operation": "reply",
        "reply_text": "我收到信了。",
    }))
    pickup = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "async_letter", "letter_id": letter_id, "operation": "pickup",
    }))
    view = {"own_private_letters": [{
        "letter_id": letter_id,
        "sender_id": "sender",
        "sender_name": "寄信人",
        "recipient_id": "player",
        "text": "底片已经洗好，请到修理棚取件。",
        "can_read": True,
        "can_reply": True,
    }]}

    assert read.operation == "read" and read.reply_text is None
    assert scene_action_review(read, view, "player") == "阅读寄信人的信并标记已读：「底片已经洗好，请到修理棚取件。」"
    assert scene_action_source_text(read, "阅读寄信人的信") == "阅读寄信人的信 我已阅读并确认这封信。"
    assert scene_action_review(reply, view, "player") == "给寄信人回信：「我收到信了。」"
    assert scene_action_source_text(reply, "给寄信人回信") == "给寄信人回信 我的回信原文是：「我收到信了。」"

    pending = {"own_private_letters": [view["own_private_letters"][0] | {"can_read": False, "can_reply": False}]}
    assert scene_action_review(read, pending, "player") is None
    assert scene_action_review(reply, pending, "player") is None
    pickup_view = {"own_private_letters": [
        view["own_private_letters"][0] | {
            "delivery_status": "available_for_pickup", "can_pickup": True,
            "can_read": False, "can_reply": False,
        }
    ]}
    assert pickup.operation == "pickup" and pickup.reply_text is None
    assert scene_action_review(pickup, pickup_view, "player") == "领取寄信人留在这里的信封"
    assert scene_action_source_text(pickup, "领取一封信") == "领取一封信 我领取了这封封好的信。"
    assert scene_action_review(pickup, pending, "player") is None
    assert scene_action_review(read, view, "someone-else") is None
    with pytest.raises(ValidationError):
        _SELECTIONS.validate_python({"kind": "async_letter", "letter_id": letter_id, "operation": "reply"})


def test_letter_command_audit_payload_redacts_bodies_and_adjudicated_paraphrases():
    recipient = "82345678-1234-4234-8234-123456789012"
    body = "底片已经显影完成，请你到修理棚取走。"
    paraphrase = "底片已经洗好，等安宁到棚里取件。"
    action = OpenActionIntent(
        action_summary=paraphrase,
        on_success=OpenOutcomePrimitives(
            leave_note=AsyncNotePrimitive(recipient_id=recipient, text=body),
            witness_memory=paraphrase,
            rumor_seed=paraphrase,
        ),
    )
    payload = action_command_payload(action)
    serialized = str(payload)
    assert payload["action_summary"] == "处理一封信件"
    assert payload["on_success"]["leave_note"]["text"] == "[stored in pair-private letter event]"
    assert body not in serialized and paraphrase not in serialized

    reply_payload = action_command_payload(AsyncLetterIntent(
        operation="reply", letter_id=recipient, reply_text="我收到你的信了。",
    ))
    assert reply_payload["reply_text"] == "[stored in pair-private letter event]"


def test_proposal_and_npc_requests_require_exact_options_and_self_decide():
    proposal = _SELECTIONS.validate_python({
        "kind": "propose_safe_conduct",
        "proposer_organization_id": "32345678-1234-4234-8234-123456789012",
        "recipient_organization_id": "42345678-1234-4234-8234-123456789012",
        "from_place_id": "52345678-1234-4234-8234-123456789012",
        "route_id": "62345678-1234-4234-8234-123456789012",
        "expires_at_tick": "9007199254740993",
    })
    assert scene_action_intent(proposal).expires_at_tick == 9007199254740993

    reply_request = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "request_private_gift_reply",
        "gift_id": GIFT_ID,
        "expected_revision": "8",
    }))
    view = {
        "current_tick": 10,
        "own_private_gifts": [{
            "gift_id": GIFT_ID, "status": "pending", "revision": 8, "can_request_reply": True,
        }],
    }
    assert scene_action_review(reply_request, view, "giver") == "请求收礼人自行决定是否回应私人赠与"
    assert scene_action_review(reply_request, view | {
        "own_private_gifts": [{"gift_id": GIFT_ID, "status": "pending", "revision": 9, "can_request_reply": True}],
    }, "giver") is None


def test_meeting_attendance_selection_is_bound_to_current_authorized_meeting():
    action = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "attend_relationship_meeting",
        "invitation_id": INVITATION_ID,
    }))
    view = {
        "current_tick": 15,
        "own_relationship_invitations": [{
            "invitation_id": INVITATION_ID,
            "proposer_id": "player",
            "invitee_id": "npc",
            "status": "accepted",
            "meeting": {"start_tick": 10, "end_tick": 20},
            "meeting_attendance": [{"actor_id": "npc", "attended_tick": 15}],
        }],
    }
    assert scene_action_review(action, view, "player") == "登记本人出席关系会面"
    assert scene_action_review(action, view | {"current_tick": 20}, "player") is None


def test_remaining_fixed_scene_choices_require_authoritative_projected_options():
    cultivation = _SELECTIONS.validate_python({
        "kind": "attempt_cultivation_breakthrough", "policy_id": "foundation_breakthrough",
    })
    cultivation_view = {"cultivation_breakthrough_options": [{
        "policy_id": "foundation_breakthrough", "target_realm_name": "筑基", "available": True,
    }]}
    assert scene_action_review(cultivation, cultivation_view, "player") == "尝试突破至筑基"
    assert scene_action_review(cultivation, cultivation_view | {
        "cultivation_breakthrough_options": [{
            "policy_id": "foundation_breakthrough", "target_realm_name": "筑基", "available": False,
        }],
    }, "player") is None

    shipment_id = "32345678-1234-4234-8234-123456789012"
    organization_id = "42345678-1234-4234-8234-123456789012"
    recipient_id = "52345678-1234-4234-8234-123456789012"
    shipment = _SELECTIONS.validate_python({
        "kind": "distribute_shipment_relief", "shipment_id": shipment_id,
        "organization_id": organization_id, "recipient_id": recipient_id, "quantity": "2.500",
    })
    shipment_view = {"shipment_relief_options": [{
        "shipment_id": shipment_id, "available_quantity": "2.5",
        "organizations": [{"organization_id": organization_id, "name": "北境"}],
        "recipients": [{"recipient_id": recipient_id, "name": "林"}],
    }]}
    assert "2.500" in scene_action_review(shipment, shipment_view, "player")
    assert scene_action_review(shipment, shipment_view | {
        "shipment_relief_options": [shipment_view["shipment_relief_options"][0] | {"available_quantity": "2.499"}],
    }, "player") is None


def test_case_file_controls_only_attach_owned_evidence_or_close_unresolved():
    case_id = "62345678-1234-4234-8234-123456789012"
    assessment_id = "72345678-1234-4234-8234-123456789012"
    case = {"id": case_id, "owner_id": "player", "status": "open", "title": "失窃案", "evidence_refs": []}
    view = {
        "case_files": [case],
        "knowledge": [{"id": assessment_id, "investigation": {"finding": "conflict"}}],
    }
    attach = _SELECTIONS.validate_python({
        "kind": "attach_case_evidence", "case_file_id": case_id, "assessment_id": assessment_id,
    })
    close = _SELECTIONS.validate_python({
        "kind": "close_investigation_case", "case_file_id": case_id, "suspect_id": None,
        "public_accusation": False,
    })
    assert "失窃案" in scene_action_review(attach, view, "player")
    assert "失窃案" in scene_action_review(close, view, "player")
    assert scene_action_review(close, view, "other-player") is None
    assert scene_action_review(attach, view | {
        "case_files": [case | {"evidence_refs": [assessment_id]}],
    }, "player") is None


def test_institutional_finance_choices_are_exact_and_bound_to_visible_authority():
    lender_id = "82345678-1234-4234-8234-123456789012"
    borrower_id = "92345678-1234-4234-8234-123456789012"
    credit_id = "a2345678-1234-4234-8234-123456789012"
    extension_id = "b2345678-1234-4234-8234-123456789012"
    currency = "silver_coin"
    precise = "9007199254740993"
    offer = _SELECTIONS.validate_python({
        "kind": "offer_institutional_credit", "lender_organization_id": lender_id,
        "borrower_organization_id": borrower_id, "currency_resource_id": currency,
        "principal_minor": precise, "accepted_through_tick": precise,
        "maturity_tick": "9007199254740994",
    })
    assert scene_action_intent(offer).principal_minor == int(precise)
    assert "借款方案" in scene_action_review(offer, {
        "current_tick": int(precise),
        "institutional_credit": {
            "represented_institutions": [{"organization_id": lender_id, "name": "南境", "currency_resource_ids": [currency]}],
            "visible_credit_counterparties": [{
                "represented_organization_id": lender_id, "counterparty_organization_id": borrower_id,
                "counterparty_name": "商会", "shared_currency_resource_ids": [currency],
            }],
        },
    }, "player")
    assert scene_action_review(offer, {
        "current_tick": int(precise),
        "institutional_credit": {"represented_institutions": [], "visible_credit_counterparties": []},
    }, "player") is None

    reserve = _SELECTIONS.validate_python({
        "kind": "mobilize_treasury_reserve", "organization_id": lender_id,
        "currency_resource_id": currency, "amount_minor": precise,
    })
    assert scene_action_intent(reserve).amount_minor == int(precise)
    reserve_view = {"institutional_finance": {"organizations": [{
        "organization_id": lender_id, "name": "南境",
        "currencies": [{"currency_resource_id": currency, "treasury_balance_minor": "0", "reserve_cash_minor": precise}],
    }]}}
    assert "调入财库" in scene_action_review(reserve, reserve_view, "player")
    assert scene_action_review(reserve, {"institutional_finance": {"organizations": [{
        "organization_id": lender_id, "name": "南境",
        "currencies": [{"currency_resource_id": currency, "treasury_balance_minor": "0", "reserve_cash_minor": "9007199254740992"}],
    }]}}, "player") is None

    extension = _SELECTIONS.validate_python({
        "kind": "propose_credit_extension", "credit_id": credit_id, "organization_id": lender_id,
        "expected_revision": precise, "new_maturity_tick": "9007199254740995",
        "accept_through_tick": "9007199254740994",
    })
    extension_action = scene_action_intent(extension)
    assert extension_action.expected_revision == int(precise)
    contract = {
        "credit_id": credit_id, "revision": int(precise), "status": "active", "maturity_tick": 20,
        "extension_options": [{"organization_id": lender_id, "name": "南境"}],
        "extensions": [{"extension_id": extension_id, "can_accept": True}],
    }
    ext_view = {"current_tick": 10, "institutional_credit": {"institutional_credit_contracts": [contract]}}
    assert "展期方案" in scene_action_review(extension_action, ext_view, "player")
    resolve_extension = _SELECTIONS.validate_python({
        "kind": "resolve_credit_extension", "credit_id": credit_id, "extension_id": extension_id,
        "expected_revision": precise, "operation": "accept",
    })
    resolve_extension_action = scene_action_intent(resolve_extension)
    assert scene_action_review(resolve_extension_action, ext_view, "player") == f"接受借款展期方案（借款 {credit_id}）"
    assert scene_action_review(resolve_extension_action, {"institutional_credit": {"institutional_credit_contracts": [
        contract | {"extensions": [{"extension_id": extension_id, "can_accept": False}]},
    ]}}, "player") is None


def test_combat_truce_controls_use_projected_offer_and_host_authorization():
    event_id = "c2345678-1234-4234-8234-123456789012"
    offer_id = "d2345678-1234-4234-8234-123456789012"
    offer = _SELECTIONS.validate_python({"kind": "offer_combat_truce", "expected_last_event_id": event_id})
    assert scene_action_review(offer, {"combat_truce_options": {
        "expected_last_event_id": event_id, "offer_id": None,
    }}, "player") == "向当前交战对手提出停战；对方自行决定是否接受"
    assert scene_action_review(offer, {"combat_truce_options": {
        "expected_last_event_id": event_id, "offer_id": offer_id,
    }}, "player") is None

    request = _SELECTIONS.validate_python({"kind": "request_combat_truce_response", "offer_id": offer_id})
    assert scene_action_review(request, {"combat_truce_options": {
        "offer_id": offer_id, "proposed_by_self": True, "can_request_response": True,
    }}, "player") == "请求对方自行决定是否回应停战提议"
    assert scene_action_review(request, {"combat_truce_options": {
        "offer_id": offer_id, "proposed_by_self": True, "can_request_response": False,
    }}, "player") is None


def test_finance_preview_source_keeps_existing_rule_authorization_checks_satisfied():
    from world_engine.application.institutional_credit_chat import (
        credit_offer_terms_match, reserve_mobilization_matches_context,
    )
    from world_engine.application.institutional_credit_extension_chat import credit_extension_action_matches

    lender_id = "82345678-1234-4234-8234-123456789012"
    borrower_id = "92345678-1234-4234-8234-123456789012"
    credit_id = "a2345678-1234-4234-8234-123456789012"
    extension_id = "b2345678-1234-4234-8234-123456789012"
    currency = "silver_coin"
    offer = _SELECTIONS.validate_python({
        "kind": "offer_institutional_credit", "lender_organization_id": lender_id,
        "borrower_organization_id": borrower_id, "currency_resource_id": currency,
        "principal_minor": "12", "total_repayable_minor": "14",
        "accepted_through_tick": "20", "maturity_tick": "30",
    })
    offer_action = scene_action_intent(offer)
    assert credit_offer_terms_match(offer_action, scene_action_source_text(offer_action, "preview"))

    reserve = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "mobilize_treasury_reserve", "organization_id": lender_id,
        "currency_resource_id": currency, "amount_minor": "9007199254740993",
    }))
    reserve_text = scene_action_source_text(reserve, "preview")
    assert reserve_mobilization_matches_context(reserve, reserve_text, [{
        "organization_id": lender_id, "name": "North", "currency_resource_id": currency,
        "reserve_cash_minor": "9007199254740993",
    }])

    contract = {
        "credit_id": credit_id, "revision": 5,
        "extension_options": [{"organization_id": lender_id, "name": "North"}],
        "extensions": [{"extension_id": extension_id, "can_accept": True, "can_decline": True, "can_withdraw": True}],
    }
    extension = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "propose_credit_extension", "credit_id": credit_id, "organization_id": lender_id,
        "expected_revision": "5", "new_maturity_tick": "40", "accept_through_tick": "35",
    }))
    extension_context = {"institutional_credit_contracts": [contract]}
    assert credit_extension_action_matches(
        extension, scene_action_source_text(extension, "preview"), extension_context,
    )
    resolve = scene_action_intent(_SELECTIONS.validate_python({
        "kind": "resolve_credit_extension", "credit_id": credit_id, "extension_id": extension_id,
        "operation": "accept", "expected_revision": "5",
    }))
    assert credit_extension_action_matches(
        resolve, scene_action_source_text(resolve, "preview"), extension_context,
    )
