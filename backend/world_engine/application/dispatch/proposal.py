"""Proposal."""

from __future__ import annotations

from dataclasses import replace
import re
from uuid import UUID, uuid5
from pydantic import ValidationError
from world_engine.adapters.models import TraceContext
from world_engine.domain.artifacts import artifact_holder_id
from world_engine.domain.errors import InvalidEvent, StaleVersion
from world_engine.domain.gameplay_events import (
    AccusationRepairOfferRecordedEvent,
    EntityDiscoveredEvent,
    ImprovisedCheckResolvedEvent,
    KnowledgeAcquiredEvent,
    MarketTradeExecutedEvent,
    InvestigationCaseOpenedEvent,
    InvestigationCaseEvidenceAttachedEvent,
    InvestigationCaseClosedEvent,
    HistoricalEvidenceDestroyedEvent,
)
from world_engine.domain.institutional_credit_events import InstitutionalCreditChangedEvent
from world_engine.domain.institutional_credit_extension_events import InstitutionalCreditExtensionChangedEvent
from world_engine.domain.institutional_treasury_reserve_events import InstitutionalTreasuryMobilizedEvent
from world_engine.domain.models import CommandEnvelope
from world_engine.domain.async_letters import AsyncLetterChangedEvent
from world_engine.domain.open_actions import OpenActionResolvedEvent
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.leadership_ballot_events import LeadershipBallotChangedEvent
from world_engine.domain.safe_conduct_events import SafeConductChangedEvent
from world_engine.domain.combat_truce import CombatTruceChangedEvent
from world_engine.domain.relationship_partnership_events import RelationshipPartnershipChangedEvent
from world_engine.domain.relationship_partnerships import eligible_partnership_proposal_ids
from world_engine.domain.relationship_disclosure_events import RelationshipDisclosureRecordedEvent
from world_engine.domain.shipment_relief_events import ShipmentReliefDistributedEvent
from world_engine.domain.promise_late_return_event import PromiseItemReturnedLateEvent
from world_engine.domain.work_shift_events import WorkShiftPaidEvent
from world_engine.rules.contracts import (
    MobilizeTreasuryReserveIntent,
    OfferInstitutionalCreditIntent,
    ProposeCreditExtensionIntent,
    ResolveCreditExtensionIntent,
    ResolveInstitutionalCreditIntent,
    TradeIntent,
)
from world_engine.simulation import LongActionPlan
from world_engine.domain.npc_plans import NPC_EXPLORATION_TICKS
from ..accusation_repair_decisions import ACCUSATION_REPAIR_OFFER_FEEDBACK
from ..conversation import (
    ConversationApplication,
    PUBLIC_ACCUSATION_CORRECTION_FEEDBACK,
    RELATIONSHIP_DISCLOSURE_FEEDBACK,
)
from ..consumption_chat import consumption_message_key, consumption_queue_reply
from ..stationary_chat import stationary_message_key, stationary_queue_reply
from ..errors import ApplicationFailure
from ..evidence_destruction_chat import evidence_destruction_matches
from ..institutional_credit_chat import credit_action_matches_context, reserve_mobilization_matches_context
from ..institutional_credit_extension_chat import credit_extension_action_matches
from ..institutional_finance_context import institutional_finance_context
from ..itinerary_chat import (
    QueueItineraryIntent,
    build_itinerary_chat_plan,
    itinerary_message_key,
    itinerary_queue_reply,
)
from ..life_arrangements import (
    ArrangementResolutionError,
    PlayerArrangementIntent,
    build_player_arrangement,
    append_arrangement_acknowledgment,
)
from ..market_price_ceiling import PriceCeilingEvidenceError, bind_trade_price_ceiling
from ..private_gift_decisions import GIFT_FEEDBACK, RequestPrivateGiftReplyIntent
from ..relationship_decisions import (
    MEETING_ATTENDANCE_RECORDED,
    MEETING_REFLECTION_RECORDED,
    partnership_action_feedback,
)
from ..combat_truce_context import TRUCE_FEEDBACK
from ..cultivation_breakthrough_context import (
    cultivation_breakthrough_feedback,
    cultivation_breakthrough_options,
)
from ..safe_conduct_context import safe_conduct_closure_matches
from ..shipment_relief_context import shipment_relief_options
from ..travel_chat import enqueue_travel_for_move
from ..study_chat import MAX_TICK, QueueStudyIntent
from ..work_chat import (
    FollowWorkRoutineIntent,
    QueueWorkIntent,
    SavedWorkRoutineError,
    build_saved_work_routine_plan,
    build_work_chat_plan,
    work_message_key,
    work_queue_reply,
)
from ..worlds import WorldApplication
from .instructions import proposal_request
from .context import (
    _ATTENDANCE_UNAVAILABLE_TEXT,
    _MEETING_UNAVAILABLE_CODE,
    _MEETING_UNAVAILABLE_TEXT,
    action_command_payload,
    action_scene,
)

def _restore_report_topic(arrangement, text):
    """Retain a quoted reporting request if a model omitted the optional list.

    This can only add a readback topic to an existing plan, never an interrupt
    or an action. Keep the exact player wording and the domain length limit.
    """
    if arrangement is None or arrangement.report_topics:
        return arrangement
    match = re.search(
        r"(?:^|[。！？；，,;!?\n])\s*(?:结束|完成|到期|回来)(?:时|后)[，, ]*"
        r"(?:我想知道|请告诉我|告诉我|请汇报|汇报)\s*([^。！？；;!?\n]{1,160})(?=[。！？；;!?\n]|$)",
        text,
    )
    if not match or not match.group(1).strip():
        return arrangement
    return arrangement.model_copy(update={"report_topics": (match.group(1).strip(),)})


class ProposalHandlers:
    def _validated_action(self, proposal):
        proposed = proposal.get("action")
        proposed_kind = proposed.get("kind") if isinstance(proposed, dict) else None
        special_intent = {
            "queue_study": QueueStudyIntent,
            "queue_work": QueueWorkIntent,
            "follow_work_routine": FollowWorkRoutineIntent,
            "queue_itinerary": QueueItineraryIntent,
            "request_private_gift_reply": RequestPrivateGiftReplyIntent,
        }.get(proposed_kind) if isinstance(proposed_kind, str) else None
        if special_intent is not None:
            return special_intent.model_validate(proposed)
        return self.intent_adapter.validate_python(proposal["action"])

    def _validate_proposal(self, proposal):
        if isinstance(proposal, dict) and proposal.get("action") is not None:
            self._validated_action(proposal)
        if isinstance(proposal, dict) and proposal.get("life_arrangement") is not None:
            PlayerArrangementIntent.model_validate(proposal["life_arrangement"])

    async def execute(self, scope, view, request, intent, *, approved_action=None, review_action=None):
        version = int(request.expected_state_version)
        if version != view.branch.state_version:
            raise StaleVersion(version, view.branch.state_version)
        if intent == "dialogue":
            return await self._dialogue(scope, view, request, version)

        state = action_scene(view.state.model_dump(mode="json"), str(request.actor_id), authoritative=view.state)

        held_artifacts = {
            str(item.id): item.name for item in view.state.entities.values()
            if artifact_holder_id(item) == request.actor_id
        }
        owned_resource_ids = {
            str(account.resource_id) for account in view.state.resources.values()
            if account.owner_id == request.actor_id and account.account_type == "holder"
        }
        if held_artifacts:
            state["own_unique_items"] = held_artifacts
        state["itinerary_route_options"] = WorldApplication.itinerary_route_options(
            view.state, view.state.entities[request.actor_id], state["entities"],
        )
        state["partnership_proposal_target_ids"] = [
            str(target) for target in eligible_partnership_proposal_ids(
                view.state, request.actor_id, map(UUID, state["entities"]),
            )
        ]
        breakthrough_options = cultivation_breakthrough_options(view, request.actor_id)
        if breakthrough_options:
            state["cultivation_breakthrough_options"] = breakthrough_options
        state["shipment_relief_options"] = shipment_relief_options(
            view.state, request.actor_id, set(map(UUID, state["entities"])),
        )
        actor_location = view.state.entities[request.actor_id].location_id
        cases = [case for case in view.state.investigation_cases
                 if case.owner_id == request.actor_id and case.status == "closed" and case.public_accusation
                 and case.outcome == "disconfirmed" and actor_location is not None
                 and (suspect := view.state.entities.get(case.suspect_id)) is not None
                 and suspect.status == "active" and suspect.location_id == actor_location
                 and str(suspect.id) in state["entities"]]
        correction_options = []
        if cases:
            prior_corrections = {item.case_file_id for item in view.state.public_accusation_corrections}
            cases = [case for case in cases if case.id not in prior_corrections]
            if cases:
                sources = self.repository.find_public_accusation_closures(
                    scope, request.world_id, request.branch_id, request.actor_id, tuple(case.id for case in cases),
                )
                correction_options = [{
                    "case_file_id": str(case.id), "expected_revision": case.revision,
                    "source_closure_event_id": str(sources[case.id]), "title": case.title,
                    "suspect_name": state["entities"][str(case.suspect_id)].get("name"),
                } for case in cases if case.id in sources]
        if correction_options:
            state["public_accusation_correction_options"] = correction_options
        prior_offers = {offer.correction_event_id for offer in view.state.accusation_repair_offers}
        repair_options = [
            {"correction_event_id": str(item.event_id), "suspect_name": suspect.name,
             "corrected_tick": item.corrected_tick}
            for item in view.state.public_accusation_corrections
            if item.actor_id == request.actor_id and item.event_id not in prior_offers
            and (suspect := view.state.entities.get(item.suspect_id)) is not None
            and actor_location is not None and suspect.status == "active" and suspect.location_id == actor_location
            and str(suspect.id) in state["entities"]
        ]
        if repair_options:
            state["accusation_repair_options"] = repair_options
        credit_context = state.get("institutional_credit")
        reserve_options = []
        if credit_context is not None and "储备" in request.text:
            finance = institutional_finance_context(view.state, request.actor_id, credit_context)
            reserve_options = [
                {"organization_id": organization["organization_id"], "name": organization["name"],
                 "currency_resource_id": row["currency_resource_id"], "reserve_cash_minor": row["reserve_cash_minor"]}
                for organization in finance["organizations"] for row in organization["currencies"]
                if row["treasury_balance_minor"] is not None
            ]
            if reserve_options:
                state["treasury_reserve_options"] = reserve_options
        result = None
        if approved_action is None:
            model_request = proposal_request(
                view, request, state, credit_context=credit_context, reserve_options=reserve_options,
                default_schema=self.schema, arrangement_schema=self.life_arrangement_schema,
                allow_narrowing=review_action is None,
            )
            result = await self.models.generate(scope, replace(model_request, validate_structure=self._validate_proposal))
        proposal = result.normalized_output if result is not None else {
            "action": approved_action.model_dump(mode="json"), "clarification": "",
        }
        if not isinstance(proposal, dict):
            raise ApplicationFailure("INVALID_ACTION_PROPOSAL", "行动提议未通过规则格式检查。", status_code=422)
        proposal_classification = proposal.get("classification")
        response = ConversationApplication._response
        proposal_action = proposal.get("action")
        if (approved_action is None and review_action is None and result is not None
                and isinstance(proposal_action, dict)
                and proposal_action.get("kind") == "offer_private_gift"
                and str(proposal_action.get("resource_id")) in held_artifacts
                and str(proposal_action.get("resource_id")) not in owned_resource_ids):
            # Preserve the original wording and let the adjudicator evaluate consent and custody.
            proposal_action = None
            proposal_classification = "unsupported"
        if proposal_action is None and proposal_classification == "unsupported":
            if (
                self.open_action_adjudicator is not None
                and review_action is None
                and intent == "action"
            ):
                adjudication = await self.open_action_adjudicator.adjudicate_player_action(
                    scope,
                    view.state,
                    request.actor_id,
                    request.text,
                    trace=TraceContext(
                        world_id=str(request.world_id),
                        branch_id=str(request.branch_id),
                        parent_trace=str(request.request_id),
                    ),
                )
                if adjudication.decision == "execute" and adjudication.intent is not None:
                    proposal = {
                        "action": adjudication.intent.model_dump(mode="json"),
                        "clarification": "",
                        "classification": "execute",
                    }
                else:
                    return response(
                        request,
                        "clarification",
                        proposal.get("clarification") or adjudication.reason or "当前条件下无法执行该行动。",
                        False,
                    )
            else:
                return response(
                    request,
                    "clarification",
                    proposal.get("clarification") or "这项行动超出当前支持的行动范围。请明确调整目标或选择其他行动。",
                    False,
                )
        elif proposal_action is None:
            # Legacy action proposals do not include classification. Treat a
            # null action as a clarification unless the newer contract
            # explicitly says the request is an unsupported action. This
            # avoids converting missing authorization/details into a freeform
            # proposal that could silently choose for the player.
            default_clarification = (
                "如果你是在询问可能结果，我可以先说明；若要执行，请明确当前要做的一项行动。"
                if proposal_classification == "inquiry"
                else "请补充执行这项行动所需的目标、授权或具体条件。"
            )
            return response(
                request,
                "clarification",
                proposal.get("clarification") or default_clarification,
                False,
            )
        elif proposal_classification in {"missing_detail", "inquiry", "unsupported"}:
            return response(
                request,
                "clarification",
                proposal.get("clarification") or "请先明确是否执行以及这项行动所需的具体条件。",
                False,
            )
        try:
            action = self._validated_action(proposal)
        except ValidationError as error:
            raise ApplicationFailure("INVALID_ACTION_PROPOSAL", "行动提议未通过规则格式检查。", status_code=422) from error
        try:
            raw_arrangement = proposal.get("life_arrangement")
            life_arrangement_intent = (
                PlayerArrangementIntent.model_validate(raw_arrangement)
                if isinstance(raw_arrangement, dict) else None
            )
        except ValidationError as error:
            raise ApplicationFailure("INVALID_ACTION_PROPOSAL", "行动提议未通过规则格式检查。", status_code=422) from error
        life_arrangement_intent = _restore_report_topic(life_arrangement_intent, request.text)
        if review_action is not None and action.kind not in {"trade", "propose_relationship_invitation"}:
            return response(request, "clarification", "目前可准备的草稿是本地物品交易和面对面邀约。请明确交易或邀约条件。", False)
        if life_arrangement_intent is not None and not (
            isinstance(action, (QueueStudyIntent, QueueWorkIntent, FollowWorkRoutineIntent, QueueItineraryIntent))
            or action.kind in {"move", "train", "wait", "idle", "rest"}
        ):
            return response(request, "clarification", "这项行动不能作为持续计划排队；请先明确要持续进行的工作、学习、旅行、等待或休息。", False)
        life_arrangement = None
        life_interrupts = ()
        try:
            if life_arrangement_intent is not None:
                life_arrangement, life_interrupts = build_player_arrangement(
                    view.state, request.actor_id, life_arrangement_intent,
                    request_text=request.text,
                    visible_entities=state.get("entities", {}),
                    present_contact_ids=tuple(
                        row["id"] for row in state.get("present_dialogue_targets", ())
                        if isinstance(row, dict) and isinstance(row.get("id"), str)
                    ),
                )
        except ArrangementResolutionError as error:
            explanation = {
                "interrupt_not_explicit": "请明确写出要在什么事件发生时暂停。",
                "contact_not_visible": "请从当前可见人物中指定要关注的对象。",
                "contact_name_unavailable": "目前无法核对这位联系人的身份，请明确说出名字。",
                "contact_not_named": "请明确写出要关注的联系人名字。",
                "ambiguous_contact": "当前有多位可能的联系人，请说明具体是哪一位。",
                "invalid_contact": "请指定一位可见、且不同于当前角色的联系人。",
                "message_baseline_too_large": "该联系人的历史消息过多，暂时无法建立精确的来信暂停点。",
            }.get(error.code, "请核对这项持续安排的目标、例行方式和暂停条件。")
            return response(request, "clarification", explanation, False)

        def with_life_arrangement(plan):
            if life_arrangement is None:
                return plan
            existing_interrupts = tuple(
                condition for condition in plan.stop_conditions
                if condition.kind not in {"contact_arrives", "message_received", "combat_started"}
            )
            return plan.model_copy(update={
                "arrangement": life_arrangement,
                "stop_conditions": (*existing_interrupts, *life_interrupts),
            })
        if action.kind == "treat_injury" and action.target_id != request.actor_id:
            treatment = state.get("nearby_incapacitated_treatment", {})
            if action.medicine_resource_id not in treatment.get("medicine_resource_ids", ()) or not any(
                row["target_id"] == str(action.target_id) and row["injury_id"] == str(action.injury_id)
                for row in treatment.get("targets", ())
            ):
                return response(request, "clarification", "请选择在场倒下的人物，以及你持有的药品。", False)
        if action.kind == "destroy_historical_evidence":
            sources = state["destroyable_sources"]
            if any(source["target_id"] == str(action.target_id) for source in sources) and not evidence_destruction_matches(
                request.text, action.target_id, sources,
            ):
                return response(request, "clarification", "请明确写出要销毁的在场实体材料名称。", False)
        if isinstance(action, (ProposeCreditExtensionIntent, ResolveCreditExtensionIntent)):
            if not credit_extension_action_matches(action, request.text, credit_context or {}):
                return response(request, "clarification", "请明确要展期的借款、新到期时刻与接受截止时刻，或选定一条已有展期方案回应。", False)
        if isinstance(action, (OfferInstitutionalCreditIntent, ResolveInstitutionalCreditIntent)):
            if "借款展期方案" in request.text or ("展期方案" in request.text and "提出借款" in request.text):
                return response(request, "clarification", "请在现有借款的展期方案中确认条款或回应。", False)
            if not credit_action_matches_context(action, request.text, credit_context or {}):
                return response(request, "clarification", "请明确要处理的借款，以及本轮同意的条款或还款金额。", False)
        if isinstance(action, MobilizeTreasuryReserveIntent):
            if not reserve_mobilization_matches_context(action, request.text, reserve_options):
                return response(request, "clarification", "请明确要从哪家机构的储备调入财库、币种和金额。", False)
        if isinstance(action, TradeIntent):
            currency = state["market_currency_resource_id"]
            resource_catalog = view.state.metadata.get("resource_catalog", {})
            currency_name = resource_catalog.get(currency) if isinstance(resource_catalog, dict) else None
            try:
                ceiling = bind_trade_price_ceiling(
                    request.text, local_currency_resource_id=currency, local_currency_name=currency_name,
                )
            except PriceCeilingEvidenceError:
                return response(request, "clarification", "请用当前市场币种写明这笔交易的唯一总价上限。", False)
            if action.price_ceiling is not None and action.price_ceiling != ceiling:
                return response(request, "clarification", "请核对这笔交易的总价上限与币种。", False)
            if ceiling is not None:
                action = action.model_copy(update={"price_ceiling": ceiling})
        if action.kind == "offer_private_gift":
            recipient = state["entities"].get(str(action.recipient_id))
            actor = state["entities"].get(str(request.actor_id), {})
            if (not recipient or recipient.get("location_id") != actor.get("location_id")
                or not any(row["resource_id"] == action.resource_id for row in state["resources"].values())):
                return response(request, "clarification", "请指定一名可见的在场收礼人和你本人持有的物资。", False)
        if action.kind in {"resolve_private_gift", "request_private_gift_reply"}:
            permission = "can_request_reply" if isinstance(action, RequestPrivateGiftReplyIntent) else f"can_{action.operation}"
            if not any(
                row["gift_id"] == str(action.gift_id) and row["revision"] == action.expected_revision and row[permission]
                for row in state.get("own_private_gifts", [])
            ):
                return response(request, "clarification", "请选择你本人可处理、仍待回应的赠与提议。", False)
            if isinstance(action, RequestPrivateGiftReplyIntent):
                return await self._request_private_gift_reply(scope, view, request, action, version)
        if isinstance(action, QueueStudyIntent):
            return self._queue_study(
                scope, view, request, version, action, state,
                arrangement=life_arrangement, interrupts=life_interrupts,
            )
        if isinstance(action, (QueueWorkIntent, FollowWorkRoutineIntent, QueueItineraryIntent)):
            if isinstance(action, (QueueWorkIntent, FollowWorkRoutineIntent)):
                key = work_message_key(scope, request.request_id)
                reply = work_queue_reply
                if isinstance(action, FollowWorkRoutineIntent):
                    try:
                        plan = build_saved_work_routine_plan(
                            view.state,
                            request.actor_id,
                            action,
                            explicit_text=request.text,
                            visible_market_offers=state["market_offers"],
                            existing_jobs=self.repository.list_jobs(scope, request.world_id, request.branch_id),
                        )
                    except SavedWorkRoutineError as error:
                        clarification = {
                            "missing_assignment": "我没有找到你本人当前有效的任职。请说明要沿用的任职，或先办理入职。",
                            "invalid_assignment": "你指定的任职不是本人当前有效且可排班的任职，请核对后再安排。",
                            "missing_routine": "你本人没有可沿用的已保存日常排班。请提供首班和重复间隔后再安排。",
                            "invalid_routine": "本人已保存的日常排班或登记班长资料不可用，请核对任职与排班。",
                            "wrong_workplace": "请先到你本人任职的工作地点，再沿用该项排班。",
                            "missing_work_window": "该任职没有匹配的已保存工作时段。请提供首班和重复间隔后再安排。",
                            "schedule_unavailable": "该任职目前没有可完成的已保存班次，请核对排班、任职期限和作业时长。",
                            "ambiguous_assignment": "你有多项可用任职。请明确说出要沿用的岗位名称。",
                            "ambiguous_work_window": "该任职有多个匹配的工作时段。请说明要沿用哪个时段。",
                            "active_work_job": "这项任职已有持续工作作业在排队或暂停。请先处理原作业，再安排新的排班。",
                        }.get(error.code, "请核对本人当前任职和已保存的日常工作排班。")
                        return response(request, "clarification", clarification, False)
                else:
                    try:
                        plan = build_work_chat_plan(
                            view.state, request.actor_id, action, visible_market_offers=state["market_offers"],
                        )
                    except (ValueError, InvalidEvent):
                        if action.purchase_target is not None:
                            return response(request, "clarification", "请核对本人任职、排班，以及工作地点当前可买的商品、数量与工资币种。", False)
                        return response(request, "clarification", "请核对本人任职、首班、重复间隔与作业期限。", False)
            else:
                key = itinerary_message_key(scope, request.request_id)
                reply = itinerary_queue_reply
                try:
                    plan = build_itinerary_chat_plan(
                        view.state, request.actor_id, action, itinerary_id=uuid5(request.branch_id, key),
                        visible_routes=state["itinerary_route_options"],
                    )
                except (ValueError, InvalidEvent):
                    return response(request, "clarification", "请核对连续的已知路线和授权的旅程时间。", False)
            plan = with_life_arrangement(plan)
            job = self.simulation_jobs.enqueue(
                scope, request.world_id, request.branch_id, plan, idempotency_key=key,
                speed=request.profile.speed, depth=request.profile.depth, expected_state_version=version,
            )
            return append_arrangement_acknowledgment(reply(request.request_id, job), plan)
        if action.kind == "open_vacant_leadership_ballot" and not any(
            membership["organization_id"] == str(action.organization_id)
            and any(nominee["member_id"] == str(action.nominee_id)
                    for nominee in membership.get("vacancy_ballot_nominees", ()))
            for membership in state["own_memberships"]
        ):
            return response(request, "clarification", "请选择你有资格提名的空缺席位与候选人。", False)
        if action.kind == "dispatch_shipment":
            fields = action.model_dump(mode="json", exclude={"kind", "quantity"})
            if not any(all(option[key] == value for key, value in fields.items())
                       for option in state["shipment_dispatch_options"]):
                return response(request, "clarification", "请选择可达收货点、你已有的货物和发运数量。", False)
        if action.kind == "receive_shipment" and not any(
            item["can_receive"] and item["shipment_id"] == str(action.shipment_id) for item in state["own_shipments"]
        ):
            return response(request, "clarification", "请前往收货地，并选择你的待收货物。", False)
        if action.kind == "record_return_promise":
            original = request.text.strip()
            if len(original) > 1000:
                return response(request, "clarification", "请用 1000 字以内的一项行动描述承诺。", False)
            participant = state["entities"].get(str(action.promisee_id))
            if participant is None or participant.get("kind") not in {"character", "person"}:
                return response(request, "clarification", "请选择你的角色能接触到的人物。", False)
            action = action.model_copy(update={"private_text": original})
        if action.kind in {"fulfill_return_promise", "release_return_promise"}:
            expected_role = "promisor" if action.kind == "fulfill_return_promise" else "promisee"
            if not any(item["promise_id"] == str(action.promise_id) and item["role"] == expected_role
                       and item["status"] == "active" for item in state["own_promises"]):
                return response(request, "clarification", "请选择你有权处理的未结承诺。", False)
        if action.kind == "late_return_promise" and not any(
            item["promise_id"] == str(action.promise_id) and item.get("can_return_late") is True
            for item in state["own_promises"]
        ):
            return response(request, "clarification", "请选择你作出的、仍可补还的逾期承诺。", False)
        if action.kind == "propose_relationship_invitation" and str(action.target_id) not in state["entities"]:
            return response(request, "clarification", "请选择当前能接触到的人物。", False)
        if action.kind in {"resolve_relationship_invitation", "attend_relationship_meeting", "record_meeting_reflection"} and not any(
            item["invitation_id"] == str(action.invitation_id) for item in state["own_relationship_invitations"]
        ):
            return response(request, "clarification", "请选择你本人参与的邀约。", False)
        if action.kind in {"offer_combat_truce", "resolve_combat_truce", "request_combat_truce_response"}:
            truce = state.get("combat_truce_options")
            if truce is None:
                return response(request, "clarification", "请选择你当前参与的交战遭遇。", False)
            if action.kind == "offer_combat_truce":
                if truce["expected_last_event_id"] != str(action.expected_last_event_id):
                    return response(request, "clarification", "当前遭遇已经变化。", False)
            elif truce["offer_id"] != str(action.offer_id):
                return response(request, "clarification", "请选择当前仍有效的停战提议。", False)
            elif action.kind == "request_combat_truce_response":
                return await self._request_combat_truce_response(scope, view, request, action, version)
        if action.kind == "cover_ally":
            cover = state.get("combat_cover_options")
            if cover is None or not any(
                target.get("protected_id") == str(action.protected_id)
                for target in cover.get("targets", [])
            ):
                return response(request, "clarification", "请选择当前地点中可见且正在交战的人物。", False)
        if action.kind == "attempt_cultivation_breakthrough":
            choice = next((row for row in breakthrough_options if row["policy_id"] == action.policy_id), None)
            if choice is None:
                return response(request, "clarification", "请选择当前境界对应的突破。", False)
            if not choice["available"]:
                return response(request, "action", choice["blocked_reason"], False) | {"action_status": "rejected"}
        if action.kind == "request_relationship_meeting_attendance":
            return await self._request_relationship_meeting_attendance(scope, view, request, action, version)
        if action.kind == "request_meeting_reflection":
            return await self._request_meeting_reflection(scope, view, request, action, version)
        if action.kind == "propose_relationship_partnership":
            if str(action.partner_id) not in state["partnership_proposal_target_ids"]:
                return response(request, "clarification", "请选择可提出伴侣关系的在场成年人物。", False)
        if action.kind in {"propose_relationship_partnership", "update_relationship_partnership_proposal"}:
            _, marker, written_terms = request.text.partition("\n提议条件：")
            if marker:
                terms = written_terms.strip()
                if not 1 <= len(terms) <= 400 or marker in written_terms:
                    return response(request, "clarification", "请在提议条件一栏写明 400 字以内的原话。", False)
                action = action.model_copy(update={"proposal_terms": (terms,)})
            remaining_text = request.text
            for term in action.proposal_terms:
                _, match, remaining_text = remaining_text.partition(term)
                if not match:
                    return response(request, "clarification", "请用原话写明要交给对方的交往条件。", False)
        if action.kind in {"resolve_relationship_partnership", "update_relationship_partnership_proposal",
                           "request_relationship_partnership_response"}:
            header = request.text.partition("\n提议条件：")[0]
            explicit_versions = re.findall(
                r"\b([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\s*[，,（(]\s*版本\s*([0-9]+)\b",
                header, re.IGNORECASE,
            )
            if explicit_versions and any(
                UUID(partnership_id) != action.partnership_id or revision != str(action.expected_revision)
                for partnership_id, revision in explicit_versions
            ):
                return response(request, "clarification", "这段文字指定的提议或版本与当前行动不一致，请确认你要回应的版本。", False)
            if not any(item["partnership_id"] == str(action.partnership_id)
                       and item["revision"] == action.expected_revision for item in state["own_relationship_partnerships"]):
                return response(request, "clarification", "请选择你参与的伴侣关系记录及其当前版本。", False)
        if action.kind == "request_relationship_partnership_response":
            return await self._request_partnership_response(scope, view, request, action, version)
        if action.kind in {"resolve_accusation_repair", "request_accusation_repair_response"}:
            return await self._respond_to_accusation_repair(scope, view, request, action, version)
        if action.kind == "offer_accusation_repair" and (
            action.statement not in request.text or not any(
                option["correction_event_id"] == str(action.correction_event_id) for option in repair_options
            )
        ):
            return response(request, "clarification", "请选择你已当面更正过的在场人物，并说明要交给对方的原话。", False)
        if action.kind == "correct_public_accusation" and not any(
            (option["case_file_id"], option["expected_revision"], option["source_closure_event_id"])
            == (str(action.case_file_id), action.expected_revision, str(action.source_closure_event_id))
            for option in correction_options
        ):
            return response(request, "clarification", "请选择你本人仍可当面更正的一项公开指认。", False)
        if action.kind == "disclose_relationship_partnership" and not any(
            option["partnership_id"] == str(action.partnership_id)
            and option["expected_revision"] == action.expected_revision
            and any(
                recipient["recipient_id"] == str(action.recipient_id)
                for recipient in option["recipient_options"]
            )
            for option in state["relationship_disclosure_options"]
        ):
            return response(request, "clarification", "请选择你当前参与的一段伴侣关系，以及同场的另一位人物。", False)
        if action.kind == "distribute_shipment_relief" and not any(
            option["shipment_id"] == str(action.shipment_id)
            and any(row["organization_id"] == str(action.organization_id) for row in option["organizations"])
            and any(row["recipient_id"] == str(action.recipient_id) for row in option["recipients"])
            for option in state["shipment_relief_options"]
        ):
            return response(request, "clarification", "请选择在此可发放的到货粮食、你代表的势力和在场领取人。", False)
        if action.kind == "take_job" and not any(
            posting["posting_id"] == str(action.posting_id) for posting in state.get("local_work_postings", [])
        ):
            return response(request, "clarification", "请选择当前地点有空缺的岗位。", False)
        if action.kind in {"resign_job", "work_shift"} and not any(
            item["assignment_id"] == str(action.assignment_id) and item["ended_tick"] is None
            for item in state.get("own_work_assignments", [])
        ):
            return response(request, "clarification", "请选择你当前在任的岗位。", False)

        if action.kind == "request_relationship_reply":
            return await self._request_relationship_reply(scope, view, request, action, version)
        if action.kind == "request_leadership_ballot_vote":
            return await self._request_leadership_ballot_vote(scope, view, request, action, version)
        if action.kind == "request_safe_conduct_response":
            return await self._request_safe_conduct_response(scope, view, request, action, version)
        if action.kind == "propose_safe_conduct":
            terms = action.model_dump(mode="json", exclude={"kind", "expires_at_tick"})
            if not any(all(option.get(key) == value for key, value in terms.items())
                       for option in state.get("safe_conduct_proposal_options", [])):
                return response(request, "clarification", "请选择当前角色可提议的已登记通行路线和缔约势力。", False)
        if action.kind == "resolve_safe_conduct" and not any(
            item["treaty_id"] == str(action.treaty_id) and item["revision"] == action.expected_revision
            for item in state["own_safe_conduct_treaties"]
        ):
            return response(request, "clarification", "请选择你当前可见的协定及其最新版本。", False)
        if action.kind == "resolve_safe_conduct" and action.operation in {"withdraw", "revoke"} and not safe_conduct_closure_matches(
            request.text, action.treaty_id, action.operation, state["own_safe_conduct_treaties"],
        ):
            return response(request, "clarification", "请指明要撤回或撤销哪份协定，可以说对方势力和路线，也可以在协定面板中选择。", False)

        context = self.context_type(world_id=request.world_id, branch_id=request.branch_id,
                                    command_id=request.request_id, actor_id=request.actor_id,
                                    ruleset_version=view.world.ruleset_version)
        if review_action is not None:
            return review_action(action, state)
        resolution = self.engine.evaluate(view.state, action, context)
        if action.kind == "consume" and resolution.outcome.code in {
            "scheduled_event_due", "lifespan_expiry_pending", "background_deprivation_pending", "npc_action_due",
        } and view.state.current_tick + action.duration_ticks <= MAX_TICK:
            start = view.state.current_tick
            job = self.simulation_jobs.enqueue(
                scope, request.world_id, request.branch_id,
                LongActionPlan(actor_id=request.actor_id, activity="consume", consumption=action,
                               started_tick=start, target_tick=start + action.duration_ticks),
                idempotency_key=consumption_message_key(scope, request.request_id),
                speed=request.profile.speed, depth=request.profile.depth, expected_state_version=version,
            )
            return consumption_queue_reply(request.request_id, job)
        hit_world_boundary = resolution.outcome.status == "rejected" and resolution.outcome.code in {
            "scheduled_event_due", "scheduled_boundary_required",
            "lifespan_expiry_pending", "lifespan_boundary_required",
            "background_deprivation_pending", "background_boundary_required",
            "npc_action_due", "npc_action_boundary",
        }
        if action.kind == "move" and (hit_world_boundary or life_arrangement is not None):
            return enqueue_travel_for_move(
                scope, view, request, action, self.simulation_jobs, self.engine,
                arrangement=life_arrangement, interrupts=life_interrupts,
            )
        if action.kind == "explore" and hit_world_boundary:
            start = view.state.current_tick
            job = self.simulation_jobs.enqueue(
                scope, request.world_id, request.branch_id,
                LongActionPlan(actor_id=request.actor_id, activity="explore", exploration=action,
                               started_tick=start, target_tick=start + NPC_EXPLORATION_TICKS),
                idempotency_key=stationary_message_key(scope, request.request_id),
                speed=request.profile.speed, depth=request.profile.depth, expected_state_version=version,
            )
            return stationary_queue_reply(request.request_id, job)
        if action.kind == "train" and hit_world_boundary:
            study = QueueStudyIntent(kind="queue_study", skill_id=action.skill_id, amount=action.duration_ticks, unit="second")
            return self._queue_study(
                scope, view, request, version, study, state, stationary_only=True,
                arrangement=life_arrangement, interrupts=life_interrupts,
            )
        if action.kind in {"wait", "idle", "rest"} and (
            life_arrangement is not None or hit_world_boundary
            or resolution.elapsed_ticks > view.state.calendar.day_seconds
        ):
            start = view.state.current_tick
            plan = with_life_arrangement(LongActionPlan(
                actor_id=request.actor_id, activity="rest" if action.kind == "rest" else "wait",
                started_tick=start, target_tick=start + action.duration_ticks, stationary_only=True,
            ))
            job = self.simulation_jobs.enqueue(
                scope, request.world_id, request.branch_id,
                plan,
                idempotency_key=stationary_message_key(scope, request.request_id),
                speed=request.profile.speed, depth=request.profile.depth, expected_state_version=version,
            )
            return append_arrangement_acknowledgment(stationary_queue_reply(request.request_id, job), plan)
        # Raw details and events can contain facts outside the player's view.
        status = resolution.outcome.status
        feedback = {
            "succeeded": "行动已完成。",
            "partial": "行动部分完成。",
            "failed": "行动未成功，已结算产生的后果。",
            "rejected": "当前条件下无法执行这项行动。",
        }[status]
        if action.kind == "async_letter" and status == "succeeded":
            receipt = next(event for event in resolution.events if isinstance(event, AsyncLetterChangedEvent))
            if action.operation == "pickup":
                feedback = "信件已领取，尚未阅读。"
            elif action.operation == "read":
                feedback = "信件已标记为已读。"
            elif receipt.resulting_letter.delivered_tick is None:
                feedback = "回信已留下，等待收件人领取。"
            else:
                feedback = "回信已送达。"
        if action.kind == "attack":
            feedback = {
                "attack_hit": "攻击命中，造成了伤害。",
                "attack_missed": "攻击落空，世界时间已推进。",
                "combat_target_incapacitated": "攻击命中，对方倒下，已无法继续交战。",
            }.get(resolution.outcome.code, feedback)
            if (resolution.outcome.details.get("target_incapacitated") is True
                    and resolution.outcome.code != "combat_target_incapacitated"):
                feedback = f"攻击命中，对方倒下，已无法继续交战。{feedback}"
        credit_event = next((event for event in resolution.events if isinstance(event, InstitutionalCreditChangedEvent)), None)
        extension_event = next((event for event in resolution.events if isinstance(event, InstitutionalCreditExtensionChangedEvent)), None)
        reserve_event = next((event for event in resolution.events if isinstance(event, InstitutionalTreasuryMobilizedEvent)), None)
        if reserve_event is not None:
            feedback = f"已从机构自有储备调入财库 {reserve_event.amount_minor} {reserve_event.currency_resource_id}。"
        if credit_event is not None:
            contract = credit_event.resulting_contract
            if credit_event.operation == "offer":
                feedback = (
                    f"已登记借款方案 {contract.credit_id}。本金 {contract.principal_minor}，应还 {contract.total_due_minor}，"
                    f"币种 {contract.currency_resource_id}。接受截止第 {contract.accepted_through_tick} 秒，"
                    f"第 {contract.maturity_tick} 秒到期。等待借方确认。"
                )
            elif credit_event.operation == "pay":
                feedback = f"已偿还 {credit_event.transfer.amount_minor} {contract.currency_resource_id}，剩余应还 {contract.remaining_total_minor}。"
            else:
                feedback = {"accept": "借款已接受，本金已入库。", "decline": "借款方案已拒绝。", "withdraw": "借款方案已撤回。"}[credit_event.operation]
        if extension_event is not None:
            extension = extension_event.resulting_contract.extensions[-1]
            feedback = {
                "propose": f"已登记展期方案 {extension.extension_id}，等候对方回应。拟改至第 {extension.new_maturity_tick} 秒到期。",
                "accept": f"展期已生效，新到期时刻为第 {extension.new_maturity_tick} 秒。",
                "decline": "展期方案已拒绝，借款沿用当前期限。",
                "withdraw": "展期方案已撤回，借款沿用当前期限。",
            }[extension_event.operation]
        if isinstance(action, TradeIntent):
            feedback = {
                "price_ceiling_exceeded": "当前总价超过你的上限，已跳过这笔交易。",
                "price_ceiling_currency_mismatch": "当前市场币种与上限不一致，已跳过这笔交易。",
                "insufficient_currency": "你的可用货币不足以支付这笔交易。可以减少数量或继续其他活动。",
                "insufficient_stock": "当前挂牌库存不足。可以减少数量或另选商品。",
                "below_minimum_quantity": "数量低于当前挂牌的最小交易量。",
                "listing_unavailable": "这条挂牌已不可用，请查看当前市集。",
                "seller_unavailable": "卖家当前不在市集，请稍后再询或另选商品。",
                "trade_own_listing": "这是你自己的商品挂牌，请选择其他卖家。",
            }.get(resolution.outcome.code, feedback)
        if action.kind == "explore" and resolution.outcome.code in {"nothing_hidden_found", "search_failed"}:
            feedback = f"你花了 {resolution.elapsed_ticks} 世界秒搜查，暂未发现新线索。"
        if action.kind in {"move", "retreat"}:
            feedback = {
                "route_hazard": f"途中遇到险情，未抵达目的地。已过去 {resolution.elapsed_ticks} 世界秒。",
                "retreated": "已沿指定路线撤离交战地点。",
                "retreat_interrupted": "撤退在途中受阻，遭遇仍在继续。",
                "combat_encounter_active": "角色仍在交战。请明确描述如何沿可达路线撤退。",
                "combat_encounter_unavailable": "角色当前没有正在进行的交战。",
            }.get(resolution.outcome.code, feedback)
        breakthrough_event = next((
            event for event in resolution.events if event.type == "core.cultivation_breakthrough_resolved.v1"
        ), None)
        if breakthrough_event is not None:
            plan = breakthrough_event.plan
            feedback = cultivation_breakthrough_feedback(plan.outcome, plan.target_realm, plan.duration_ticks, str(plan.qi_cost))
            if status == "partial":
                feedback += " 同时发生了其他生存后果，请查看角色档案。"
        if action.kind == "treat_injury" and resolution.outcome.code == "injury_treated":
            feedback = "已消耗一单位药品，处理了所选伤势。"
        if action.kind == "treat_injury" and resolution.outcome.details.get("patient_recovered") is True:
            feedback += "伤者已恢复行动能力。"
        if getattr(resolution.outcome, "code", None) == "shipment_dispatched":
            feedback = "货物已从你的库存发出，抵达前由在途货运保管。"
        if getattr(resolution.outcome, "code", None) == "shipment_received":
            feedback = "已接收货物，库存已入账。"
        if action.kind == "record_return_promise" and status == "succeeded":
            feedback = "已记录双方可见的归还承诺。"
        gift_event = next((event for event in resolution.events if isinstance(event, PrivateGiftChangedEvent)), None)
        if gift_event is not None:
            feedback = GIFT_FEEDBACK[gift_event.operation]
        if action.kind == "fulfill_return_promise" and status == "succeeded":
            feedback = "物资已归还，承诺已履行。"
        if action.kind == "late_return_promise" and status == "succeeded":
            feedback = "物资已补还，原逾期记录仍保留。"
        if action.kind == "propose_relationship_invitation" and status == "succeeded":
            feedback = "已提出私人邀约，等待对方明确回应。"
        if action.kind == "resolve_relationship_invitation" and status == "succeeded":
            feedback = {"accept": "已接受这份邀约。", "decline": "已拒绝这份邀约。",
                        "withdraw": "已撤回这份邀约。", "end": "已结束这份双方先前接受的邀约。"}[action.operation]
        if (action.kind in {"propose_relationship_invitation", "resolve_relationship_invitation"}
                and resolution.outcome.code == _MEETING_UNAVAILABLE_CODE):
            feedback = _MEETING_UNAVAILABLE_TEXT
        if action.kind == "attend_relationship_meeting":
            feedback = MEETING_ATTENDANCE_RECORDED if status == "succeeded" else _ATTENDANCE_UNAVAILABLE_TEXT
        if action.kind == "record_meeting_reflection":
            feedback = MEETING_REFLECTION_RECORDED if status == "succeeded" else "双方登记赴约且会面结束后，可在邀约仍有效时记录一次私人感受。"
        if action.kind == "take_job" and status == "succeeded":
            feedback = "已入职，任职记录已保存。"
        if action.kind == "resign_job" and status == "succeeded":
            feedback = "已离职，任职历史已保存。"
        if action.kind == "release_return_promise" and status == "succeeded":
            feedback = "你的角色已解除对方的归还承诺。"
        if action.kind == "leave_organization":
            if status == "succeeded":
                feedback = "你的角色已退出该势力。"
            elif resolution.outcome.code == "leader_handover_required":
                feedback = "你的角色仍担任该势力的领导，需要先完成交接。"
        if action.kind == "handover_leadership" and status == "succeeded":
            feedback = "领导职务已交接。"
        ballot_event = next((event for event in resolution.events if isinstance(event, LeadershipBallotChangedEvent)), None)
        if ballot_event is not None:
            feedback = {
                "open": "已记录交权提名，等待有资格的成员投票。",
                "open_vacant": "已为该空缺席位开票，等待符合资格的选民投票。",
                "cast": "已记录你的票。",
                "approved": "表决通过，领导职务已交接。",
                "rejected": "表决未通过，领导职务维持原状。",
            }[ballot_event.resulting_ballot.status if ballot_event.operation == "close" else ballot_event.operation]
        treaty_event = next((event for event in resolution.events if isinstance(event, SafeConductChangedEvent)), None)
        partnership_event = next((event for event in resolution.events if isinstance(event, RelationshipPartnershipChangedEvent)), None)
        if partnership_event is not None:
            feedback = partnership_action_feedback(partnership_event.operation, partnership_event.resulting_partnership.proposal_terms)
        relationship_disclosure_event = next((
            event for event in resolution.events if isinstance(event, RelationshipDisclosureRecordedEvent)
        ), None)
        if relationship_disclosure_event is not None:
            feedback = RELATIONSHIP_DISCLOSURE_FEEDBACK
        relief_event = next((event for event in resolution.events if isinstance(event, ShipmentReliefDistributedEvent)), None)
        if relief_event is not None:
            feedback = f"已从到货粮食发放 {relief_event.plan.quantity:f} 单位，进入领取人的库存。"
        if treaty_event is not None:
            feedback = {
                "propose": "已提出通行协定，等待另一方批准。",
                "ratify": "已批准通行协定，登记方向的通行许可现已生效。",
                "decline": "已拒绝通行协定，路线权限保持原状。",
                "withdraw": "已撤回未生效的通行提案。",
                "revoke": "已撤销协定的后续通行许可。",
                "counter": "已提出缩短期限的反提案，等待发起方同意。",
                "accept_counter": "发起方已接受缩短后的期限，通行许可现已生效。",
            }[treaty_event.operation]
        if action.kind == "destroy_historical_evidence" and status == "succeeded":
            feedback = "已销毁现场的历史材料；你已经取得的抄录和个人记录不会因此消失。"
        if action.kind == "open_investigation_case" and status == "succeeded":
            feedback = "已为这宗调查建立私人档案。"
        if action.kind == "attach_case_evidence" and status == "succeeded":
            feedback = "已将这条证据复核记录加入私人档案。"
        if action.kind == "correct_public_accusation" and status == "succeeded":
            feedback = PUBLIC_ACCUSATION_CORRECTION_FEEDBACK
        truce_event = next((event for event in resolution.events if isinstance(event, CombatTruceChangedEvent)), None)
        if truce_event is not None:
            feedback = TRUCE_FEEDBACK[truce_event.operation]
        repair_offer = next((event for event in resolution.events if isinstance(event, AccusationRepairOfferRecordedEvent)), None)
        if repair_offer is not None:
            feedback = ACCUSATION_REPAIR_OFFER_FEEDBACK
        if action.kind == "close_investigation_case" and status == "succeeded":
            outcome = resolution.outcome.details.get("outcome")
            feedback = {
                "supported": "档案中的独立证据路线支持你的判断。",
                "disconfirmed": "档案中的证据路线排除了你选定的嫌疑人。",
                "contested": "档案中的证据路线对该嫌疑人相互冲突，结论仍有争议。",
                "unresolved": "档案已结案，但现有记录不足以支持或排除这一判断。",
            }.get(outcome, feedback)
            if action.public_accusation:
                feedback = "你已当面公开提出这一指认。" + feedback
                if resolution.outcome.details.get("relation_effect_applied"):
                    feedback += " 对方对你的看法也按案件规则发生了变化。"
        if action.kind == "ask_npc_claim" and status == "succeeded":
            disclosed_event = next((
                event for event in resolution.events
                if isinstance(event, KnowledgeAcquiredEvent)
                and event.record.owner_id == request.actor_id
                and event.record.disclosure is not None
            ), None)
            if disclosed_event is not None:
                speaker = view.state.entities.get(disclosed_event.record.disclosure.speaker_id)
                speaker_name = speaker.name if speaker is not None and speaker.name else "在场人物"
                feedback = f"{speaker_name}向你转述：「{disclosed_event.record.claim}」"
        if action.kind == "weigh_evidence":
            finding = resolution.outcome.details.get("finding")
            feedback = {
                "evidence_corroborated": "两条独立来源在同一时刻支持相同说法；这表示相互印证，不是最终证明。",
                "evidence_conflict": "两条独立来源在同一时刻互相冲突，尚不能判断哪一项正确。",
            }.get(f"evidence_{finding}", feedback)
            if resolution.outcome.code == "lifespan_expired":
                feedback = "角色在复核期间寿终；复核结果已保存。" if finding == "corroborated" else "角色在复核期间寿终；冲突记录已保存。"
            elif status == "partial":
                feedback += " 复核期间还发生了其他生存后果，请检查角色状态。"
        open_action_event = next((event for event in resolution.events
                                  if isinstance(event, OpenActionResolvedEvent)
                                  and event.actor_id == request.actor_id), None)
        if (action.kind == "open_action" and status == "succeeded" and open_action_event is not None
                and open_action_event.outcome == "succeeded" and open_action_event.transfer_artifact is not None):
            artifact = view.state.entities.get(open_action_event.transfer_artifact.artifact_id)
            new_holder = view.state.entities.get(open_action_event.transfer_artifact.new_holder_id)
            if artifact is not None and new_holder is not None:
                artifact_name = artifact.name or "唯一物件"
                holder_name = new_holder.name or "指定地点"
                if new_holder.kind in {"place", "location"}:
                    feedback = f"已将{artifact_name}寄存在{holder_name}。"
                else:
                    feedback = f"已将{artifact_name}交给{holder_name}保管。"
        if not resolution.events:
            return response(request, intent, feedback, False) | {"action_status": status}

        wage = next((event for event in resolution.events if isinstance(event, WorkShiftPaidEvent)), None)
        if wage is not None:
            terms = wage.plan.terms
            feedback = f"已工作 {terms.duration_seconds} 秒，收到 {terms.wage:f} 单位 {terms.resource_id}。"
            if status == "partial":
                feedback += "同一时点还有其他事件，请查看当前世界状态。"

        causation = [event.source_breach_event_id for event in resolution.events if isinstance(event, PromiseItemReturnedLateEvent)]
        if action.kind == "correct_public_accusation":
            causation = [action.source_closure_event_id]
        if repair_offer is not None:
            causation = [repair_offer.record.correction_event_id]
        if truce_event is not None:
            truce_offer = truce_event.resulting_offer
            causation = [truce_offer.last_event_id if truce_event.operation == "offer" else truce_offer.offer_id]
        command = CommandEnvelope(command_id=request.request_id, actor_id=request.actor_id,
            idempotency_key=f"message:{request.request_id}", expected_state_version=version,
            command_type=f"action.{action.kind}", payload=action_command_payload(action),
            causation_ids=causation)
        trade = next((event for event in resolution.events
                      if isinstance(event, MarketTradeExecutedEvent) and event.buyer_id == request.actor_id), None)
        if trade is not None:
            amount = resolution.outcome.details["payment_minor"]
            feedback = f"已购入 {trade.quantity:f} 单位 {trade.resource_id}，支付 {amount} {trade.currency_resource_id}（最小货币单位）。"
            if status == "partial":
                feedback += " 交易期间还发生了其他后果，请查看角色状态。"
        discovery = next((event for event in resolution.events if isinstance(event, EntityDiscoveredEvent)
                          and event.discoverer_id == request.actor_id), None)
        destroyed_source = next((event for event in resolution.events
                                 if isinstance(event, HistoricalEvidenceDestroyedEvent)
                                 and event.actor_id == request.actor_id), None)
        if discovery is not None:
            observation = next((event.record for event in resolution.events
                                if isinstance(event, KnowledgeAcquiredEvent)
                                and event.record.owner_id == request.actor_id
                                and event.record.source_event_id == discovery.event_id), None)
            if observation is not None:
                feedback = observation.claim
        examined_target_id = None
        examination = next((event for event in resolution.events
                            if isinstance(event, ImprovisedCheckResolvedEvent)
                            and event.actor_id == request.actor_id), None)
        if examination is not None and examination.passed:
            observation = next((event.record for event in resolution.events
                                if isinstance(event, KnowledgeAcquiredEvent)
                                and event.record.owner_id == request.actor_id
                                and event.record.source_event_id == examination.event_id), None)
            if observation is not None:
                feedback = observation.claim
                examined_target_id = examination.target_id
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id,
                                                   command, resolution.events)
        disclosed_record = next((
            event.record for event in resolution.events
            if isinstance(event, KnowledgeAcquiredEvent)
            and event.record.owner_id == request.actor_id
            and event.record.disclosure is not None
        ), None)
        case_opened = next((event for event in resolution.events if isinstance(event, InvestigationCaseOpenedEvent)), None)
        case_attached = next((event for event in resolution.events if isinstance(event, InvestigationCaseEvidenceAttachedEvent)), None)
        case_closed = next((event for event in resolution.events if isinstance(event, InvestigationCaseClosedEvent)), None)
        case_references = []
        if case_opened is not None:
            case_references = [str(case_opened.case_file.id)]
        elif case_attached is not None:
            case_references = [str(case_attached.case_file_id), str(case_attached.assessment_id)]
        elif case_closed is not None:
            case_references = [str(case_closed.case_file_id)]
            if case_closed.suspect_id is not None:
                case_references.append(str(case_closed.suspect_id))
        elif action.kind == "correct_public_accusation":
            case_references = [str(action.case_file_id)]
        evidence_references = [
            str(event.record.id) for event in resolution.events
            if isinstance(event, KnowledgeAcquiredEvent) and event.record.owner_id == request.actor_id
            and (event.record.fact is not None or event.record.assessment is not None)
        ]
        return response(request, intent, feedback, True) | {
            "action_status": status,
            "command_id": str(committed.command_id),
            "state_version": str(committed.state_version),
            "elapsed_ticks": str(resolution.elapsed_ticks),
            **({"references": evidence_references} if evidence_references else {}),
            **({"references": [str(discovery.entity_id), *evidence_references]} if discovery is not None else {}),
            **({"references": [str(examined_target_id), *evidence_references]} if examined_target_id is not None else {}),
            **({"references": [str(disclosed_record.id)]} if disclosed_record is not None else {}),
            **({"references": [str(destroyed_source.target_id)]} if destroyed_source is not None else {}),
            **({"references": case_references} if case_references else {}),
            **({"references": [str(breakthrough_event.event_id)]} if breakthrough_event is not None else {}),
            **({"references": [str(truce_event.resulting_offer.offer_id)]} if truce_event is not None else {}),
            **({"references": [str(repair_offer.record.offer_id)]} if repair_offer is not None else {}),
            **({"references": [str(gift_event.offer.gift_id)]} if gift_event is not None else {}),
            **({"references": [str(action.invitation_id)]}
               if action.kind in {"attend_relationship_meeting", "record_meeting_reflection"} else {}),
            **({"references": [str(partnership_event.resulting_partnership.partnership_id)]}
               if partnership_event is not None else {}),
            **({"references": [str(relationship_disclosure_event.record.relationship_disclosure.recipient_id)]}
               if relationship_disclosure_event is not None
               and relationship_disclosure_event.record.relationship_disclosure is not None else {}),
            **({"references": [str(relief_event.plan.shipment_id), str(relief_event.plan.recipient_id)]}
               if relief_event is not None else {}),
        }
