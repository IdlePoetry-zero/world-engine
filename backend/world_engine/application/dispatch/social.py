"""Social."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid5
from world_engine.adapters.models import TraceContext
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.components import SkillsComponent
from world_engine.domain.gameplay_events import (
    AccusationRepairKeyReview,
    AccusationRepairResolvedEvent,
    GoalUpdatedEvent,
)
from world_engine.domain.models import CommandEnvelope
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.private_gift_validation import NPC_GIFT_REPLY_COMMAND
from world_engine.domain.leadership_ballot_events import LeadershipBallotChangedEvent
from world_engine.domain.leadership_ballot_state import NPC_BALLOT_VOTE_COMMAND
from world_engine.domain.safe_conduct_events import SafeConductChangedEvent
from world_engine.domain.safe_conduct import safe_conduct_counter_options
from world_engine.domain.safe_conduct_state import NPC_SAFE_CONDUCT_COMMAND
from world_engine.domain.combat_truce import current_combat_truce_offer, plan_combat_truce
from world_engine.domain.relationship_invitation_events import RelationInvitationChangedEvent
from world_engine.domain.relationship_invitation_state import NPC_ATTENDANCE_COMMAND, NPC_REPLY_COMMAND
from world_engine.domain.relationship_invitations import relationship_invitation_blocks_pair_at_tick
from world_engine.domain.relationship_reflection_events import (
    MeetingReflectionRecordedEvent,
    NPC_REFLECTION_COMMAND,
)
from world_engine.domain.relationship_reflections import plan_meeting_reflection
from world_engine.domain.relationship_partnership_events import (
    NPC_PARTNERSHIP_RESPONSE_COMMAND,
    RelationshipPartnershipChangedEvent,
)
from world_engine.simulation import LongActionPlan
from ..accusation_repair_decisions import (
    ACCUSATION_REPAIR_RESPONSE_FEEDBACK,
    choose_accusation_repair_response,
)
from ..conversation import ConversationApplication
from ..errors import ApplicationFailure
from ..life_arrangements import append_arrangement_acknowledgment
from ..leadership_ballot_decisions import choose_leadership_vote
from ..meeting_reflection_decisions import choose_meeting_reflection
from ..private_gift_decisions import NPC_GIFT_FEEDBACK, choose_private_gift_reply
from ..relationship_decisions import (
    NPC_MEETING_ATTENDANCE_RECORDED,
    NPC_MEETING_REFLECTION_REQUESTED,
    HostedPartnershipCounter,
    partnership_hosted_feedback,
    choose_invitation_response,
    choose_meeting_attendance,
    choose_partnership_response,
)
from ..combat_truce_context import TRUCE_FEEDBACK
from ..safe_conduct_context import safe_conduct_response_feedback
from ..study_chat import (
    MAX_TICK,
    STUDY_SAFETY_TEXT,
    QueueStudyIntent,
    study_duration_seconds,
    study_message_key,
    study_queue_reply,
    study_safety_stop,
)
from .context import _MEETING_UNAVAILABLE_CODE, _MEETING_UNAVAILABLE_TEXT

class SocialHandlers:
    def _queue_study(
        self, scope, view, request, version, action: QueueStudyIntent, state, *, stationary_only=False,
        arrangement=None, interrupts=(),
    ):
        response = ConversationApplication._response
        actor = view.state.entities.get(request.actor_id)
        if actor is None:
            return response(request, "clarification", "当前角色无法开始这项学习。", False)
        try:
            raw_skills = actor.components.get("skills")
            skills = SkillsComponent.model_validate(raw_skills) if raw_skills is not None else SkillsComponent()
        except Exception as error:
            raise ApplicationFailure(
                "SKILLS_UNAVAILABLE", "角色的技能资料暂不可用，本次未安排学习。", status_code=422,
            ) from error
        registered_skills = set(skills.skills)
        projected_skills = {
            row.get("skill_id") for row in state.get("own_study_skills", [])
            if isinstance(row, dict) and isinstance(row.get("skill_id"), str)
        }
        if action.skill_id not in registered_skills or action.skill_id not in projected_skills:
            return response(request, "clarification", "请选择你已登记的一项技能来安排学习。", False)
        try:
            duration = study_duration_seconds(action.amount, action.unit, view.state.calendar)
        except ValueError:
            return response(request, "clarification", "学习时长超出世界时钟可处理范围，请缩短时长后重试。", False)
        start_tick = view.state.current_tick
        target_tick = start_tick + duration
        if target_tick > MAX_TICK:
            return response(request, "clarification", "学习目标时间超出世界时钟范围，请缩短时长后重试。", False)
        safety_threshold = action.study_stop_safety_at_or_below
        written_thresholds = {int(value) for value in STUDY_SAFETY_TEXT.findall(request.text)}
        if written_thresholds != ({safety_threshold} if safety_threshold is not None else set()):
            return response(request, "clarification", "请明确是否要设暂停条件，例如‘安全值不高于 40 时暂停’。", False)
        if safety_threshold is not None:
            needs = actor.components.get("needs")
            if not isinstance(needs, dict) or needs.get("safety") is None:
                return response(request, "clarification", "当前角色没有安全值，无法按这项条件暂停。", False)
        plan = LongActionPlan(
            actor_id=request.actor_id,
            started_tick=start_tick,
            target_tick=target_tick,
            activity="study",
            skill_id=action.skill_id,
            stop_conditions=study_safety_stop(request.actor_id, safety_threshold),
            stationary_only=stationary_only,
        )
        if arrangement is not None:
            plan = plan.model_copy(update={
                "arrangement": arrangement,
                "stop_conditions": (*plan.stop_conditions, *interrupts),
            })
        job = self.simulation_jobs.enqueue(
            scope,
            request.world_id,
            request.branch_id,
            plan,
            idempotency_key=study_message_key(scope, request.request_id),
            speed=request.profile.speed,
            depth=request.profile.depth,
            expected_state_version=version,
        )
        return append_arrangement_acknowledgment(study_queue_reply(request.request_id, job), plan)

    async def _request_combat_truce_response(self, scope, view, request, action, version):
        from ..combat_truce_decisions import choose_combat_truce_response

        reply = ConversationApplication._response
        offer = current_combat_truce_offer(view.state, request.actor_id, view.state.combat_truce_offers)
        if (offer is None or offer.offer_id != action.offer_id or offer.proposer_id != request.actor_id
                or offer.recipient_id == view.state.player_id):
            return reply(request, "clarification", "只能请你当前的停战提议所对应的 NPC 自行回应。", False)
        self.repository.authorize_hosted_npc(scope, request.world_id, offer.recipient_id)
        choice = await choose_combat_truce_response(self.models, scope, request, view.state, offer)
        if choice == "defer":
            return reply(request, "action", TRUCE_FEEDBACK[choice], False) | {"action_status": "partial"}
        event = plan_combat_truce(
            view.state, operation=choice, actor_id=offer.recipient_id,
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            ruleset_version=view.world.ruleset_version, existing_offers=view.state.combat_truce_offers,
            offer_id=offer.offer_id, requested_by=request.actor_id,
        )
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type="action.request_combat_truce_response",
            payload=action.model_dump(mode="json"), causation_ids=[offer.offer_id],
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        return reply(request, "action", TRUCE_FEEDBACK[choice], True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0", "references": [str(offer.offer_id)],
        }

    async def _respond_to_accusation_repair(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        hosted = action.kind == "request_accusation_repair_response"
        offer = next((item for item in view.state.accusation_repair_offers
                      if item.offer_id == action.offer_id and item.revision == action.expected_revision
                      and item.status == "pending"
                      and request.actor_id == (item.accuser_id if hosted else item.suspect_id)), None)
        if offer is None:
            return reply(request, "clarification", "请选择与你有关且仍待回应的解释。", False)

        requested_by = request.actor_id if hosted else None
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=offer.suspect_id, ruleset_version=view.world.ruleset_version,
            accusation_repair_requested_by=requested_by,
        )
        intent = {"kind": "resolve_accusation_repair", "offer_id": str(offer.offer_id),
                  "expected_revision": offer.revision}
        if hosted:
            self.repository.authorize_hosted_npc(scope, request.world_id, offer.suspect_id)
            preflight = self.engine.evaluate(view.state, intent | {"operation": "defer"}, context)
            if preflight.outcome.status != "succeeded":
                return reply(request, "action", "目前无法回应这次解释。", False) | {"action_status": "rejected"}
            operation = await choose_accusation_repair_response(self.models, scope, request, view.state, offer)
        else:
            operation = action.operation

        if operation == "accept":
            proof = self.repository.find_accusation_repair_trust_proof(
                scope, request.world_id, request.branch_id, offer.offer_id, offer.suspect_id, requested_by=requested_by,
            )
            review = await self._review_accusation_relationship(scope, view.state, request, offer, proof) if hosted else None
            context = context.model_copy(update={
                "accusation_repair_trust_proof": proof, "accusation_repair_key_review": review,
            })
        resolution = self.engine.evaluate(view.state, intent | {"operation": operation}, context)
        if resolution.outcome.status != "succeeded":
            return reply(request, "action", "目前无法回应这次解释。", False) | {"action_status": "rejected"}
        event = next((item for item in resolution.events if isinstance(item, AccusationRepairResolvedEvent)), None)
        if event is None:
            raise ApplicationFailure("INVALID_ACCUSATION_REPAIR_RESPONSE", "对方的回应无法写入世界。", status_code=422)
        causes = [offer.offer_id]
        if event.trust_recovery is not None and event.trust_recovery.applied_delta > 0:
            causes.append(event.trust_recovery.proof.source_relation_effect_event_id)
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=f"action.{action.kind}",
            payload=action.model_dump(mode="json"), causation_ids=causes,
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, resolution.events)
        return reply(request, "action", ACCUSATION_REPAIR_RESPONSE_FEEDBACK[operation], True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0", "references": [str(offer.offer_id)],
        }

    async def _review_accusation_relationship(self, scope, state, request, offer, proof):
        if proof is None or state.metadata.get("social_world_v1") is not True:
            return None
        relations = [row for row in state.relations
                     if (row.from_id, row.to_id) == (offer.suspect_id, offer.accuser_id)]
        if len(relations) != 1:
            return None
        current = relations[0].dimensions.get("trust", Decimal(0))
        if (current.copy_abs() < 76 or proof.baseline_trust - current < 1
            or proof.baseline_trust - proof.post_effect_trust < 9):
            return None
        from ..social_relationship_decisions import ValidatedRelationshipFact, interpret_key_relationship_evidence

        result = await interpret_key_relationship_evidence(
            self.models, scope, state,
            TraceContext(request_id=str(uuid5(request.request_id, "accusation-repair-key-review")),
                         world_id=str(request.world_id), branch_id=str(request.branch_id)),
            observer_id=offer.suspect_id, counterpart_id=offer.accuser_id, dimension="trust",
            evidence=(
                ValidatedRelationshipFact(
                    offer.correction_event_id, offer.suspect_id, offer.accuser_id, "trust",
                    "core.public_accusation_correction_recorded.v1",
                    "对方已公开撤回一项被调查证据否定且确曾伤害信任的指认。",
                ),
                ValidatedRelationshipFact(
                    offer.offer_id, offer.suspect_id, offer.accuser_id, "trust", "core.accusation_repair_offer_recorded.v1",
                    f"对方在更正后私下给予当事人的解释：{offer.statement[:270]}",
                ),
            ),
        )
        if result.reason_class == "relationship_repair" and result.model_call_id is not None:
            return AccusationRepairKeyReview(evidence_event_ids=result.evidence_event_ids, model_call_id=result.model_call_id)
        return None

    async def _request_partnership_response(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        partnership = next((row for row in view.state.relationship_partnerships
                            if row.partnership_id == action.partnership_id and row.status == "pending"
                            and row.current_proposal_author_id == request.actor_id
                            and row.revision == action.expected_revision), None)
        if partnership is None or partnership.current_proposal_recipient_id == view.state.player_id:
            return reply(request, "clarification", "请选择你提出、等待托管 NPC 回应的伴侣提议。", False)
        recipient_id = partnership.current_proposal_recipient_id
        self.repository.authorize_hosted_npc(scope, request.world_id, recipient_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=recipient_id, ruleset_version=view.world.ruleset_version,
        )
        decision = {"kind": "resolve_relationship_partnership", "partnership_id": str(partnership.partnership_id),
                    "expected_revision": partnership.revision}
        refusal = self.engine.evaluate(view.state, decision | {"operation": "decline"}, context)
        if refusal.outcome.status != "succeeded":
            return reply(request, "action", "对方目前无法回应这份伴侣提议。", False) | {"action_status": "rejected"}
        acceptance = self.engine.evaluate(view.state, decision | {"operation": "accept"}, context)
        choice = await choose_partnership_response(
            self.models, scope, request, view.state, partnership, can_accept=acceptance.outcome.status == "succeeded",
        )
        if choice == "defer":
            return reply(request, "action", partnership_hosted_feedback(choice), False) | {"action_status": "partial"}
        if isinstance(choice, HostedPartnershipCounter):
            resolution = self.engine.evaluate(view.state, {
                "kind": "update_relationship_partnership_proposal",
                "partnership_id": str(partnership.partnership_id),
                "expected_revision": partnership.revision,
                "operation": "counter",
                "proposal_terms": list(choice.proposal_terms),
            }, context)
            operation = "counter"
            terms = choice.proposal_terms
        else:
            resolution = acceptance if choice == "accept" else refusal
            operation = choice
            terms = ()
        if (resolution.outcome.status != "succeeded" or len(resolution.events) != 1
            or not isinstance(resolution.events[0], RelationshipPartnershipChangedEvent)):
            raise ApplicationFailure("INVALID_PARTNERSHIP_RESPONSE", "无法应用这次伴侣提议回应。", status_code=422)
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_PARTNERSHIP_RESPONSE_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        return reply(request, "action", partnership_hosted_feedback(operation, terms), True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0",
            "references": [str(partnership.partnership_id)],
        }

    async def _request_safe_conduct_response(self, scope, view, request, action, version):
        from ..safe_conduct_decisions import choose_safe_conduct_response

        reply = ConversationApplication._response
        treaty = next((item for item in view.state.safe_conduct_treaties
                       if item.treaty_id == action.treaty_id and item.proposer_actor_id == request.actor_id
                       and item.status == "pending" and item.revision == action.expected_revision), None)
        if treaty is None or treaty.recipient_actor_id == view.state.player_id:
            return reply(request, "clarification", "请选择你发起、对方尚未回应的通行协定。", False)
        self.repository.authorize_hosted_npc(scope, request.world_id, treaty.recipient_actor_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=treaty.recipient_actor_id, ruleset_version=view.world.ruleset_version,
        )
        intent = {"kind": "resolve_safe_conduct", "treaty_id": str(treaty.treaty_id),
                  "expected_revision": treaty.revision, "operation": "ratify"}
        ratification = self.engine.evaluate(view.state, intent, context)
        if ratification.outcome.status != "succeeded":
            return reply(request, "action", "这份提案目前无法由对方代表回应。", False) | {"action_status": "rejected"}
        choice = await choose_safe_conduct_response(self.models, scope, request, view.state, treaty)
        if choice == "defer":
            return reply(request, "action", "对方暂缓决定，通行许可尚未生效。", False) | {"action_status": "partial"}
        if choice == "ratify":
            resolution = ratification
        elif choice == "decline":
            resolution = self.engine.evaluate(view.state, intent | {"operation": "decline"}, context)
        else:
            expiry = safe_conduct_counter_options(view.state, treaty).get(choice)
            if expiry is None:
                return reply(request, "action", "对方暂未提出有效的期限反提案。", False) | {"action_status": "partial"}
            resolution = self.engine.evaluate(view.state, intent | {
                "operation": "counter", "counter_expires_at_tick": expiry,
            }, context)
        if len(resolution.events) != 1 or not isinstance(resolution.events[0], SafeConductChangedEvent):
            raise ApplicationFailure("INVALID_NPC_TREATY_RESPONSE", "无法记录对方的协定回应。", status_code=422)
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_SAFE_CONDUCT_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        feedback = safe_conduct_response_feedback(event.operation, event.resulting_treaty.counter_expires_at_tick)
        return reply(request, "action", feedback, True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0", "references": [str(treaty.treaty_id)],
        }

    async def _request_leadership_ballot_vote(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        ballot = next((item for item in view.state.leadership_ballots
                       if item.ballot_id == action.ballot_id and item.procedural_actor_id == request.actor_id
                       and item.status == "open" and item.revision == action.expected_ballot_revision), None)
        if ballot is None or action.voter_id not in ballot.eligible_voter_ids or action.voter_id == view.state.player_id:
            return reply(request, "clarification", "请选择仍开放的本人表决和合资格 NPC。", False)
        self.repository.authorize_hosted_npc(scope, request.world_id, action.voter_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=action.voter_id, ruleset_version=view.world.ruleset_version,
        )
        vote = {"kind": "cast_leadership_ballot_vote", "ballot_id": str(ballot.ballot_id),
                "expected_ballot_revision": ballot.revision, "choice": "abstain"}
        abstention = self.engine.evaluate(view.state, vote, context)
        if abstention.outcome.status != "succeeded":
            return reply(request, "action", "该角色目前不能就这项提名投票。", False) | {"action_status": "rejected"}
        choice = await choose_leadership_vote(self.models, scope, request, view.state, ballot, action.voter_id)
        if choice == "defer":
            return reply(request, "action", "该角色暂未投票。", False) | {"action_status": "partial"}
        resolution = abstention if choice == "abstain" else self.engine.evaluate(view.state, vote | {"choice": choice}, context)
        if len(resolution.events) != 1 or not isinstance(resolution.events[0], LeadershipBallotChangedEvent):
            raise ApplicationFailure("INVALID_NPC_BALLOT_VOTE", "无法记录该角色的投票。", status_code=422)
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_BALLOT_VOTE_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        return reply(request, "action", "该角色已投票。", True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0", "references": [str(ballot.ballot_id)],
        }

    async def _request_private_gift_reply(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        offer = next((row for row in view.state.private_gifts
                      if row.gift_id == action.gift_id and row.giver_id == request.actor_id
                      and row.revision == action.expected_revision and row.status == "pending"), None)
        if offer is None:
            return reply(request, "clarification", "请选择你本人发起、仍待对方回应的赠与。", False)
        self.repository.authorize_hosted_npc(scope, request.world_id, offer.recipient_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=offer.recipient_id, ruleset_version=view.world.ruleset_version,
        )
        decision = {"kind": "resolve_private_gift", "gift_id": str(offer.gift_id),
                    "expected_revision": offer.revision, "operation": "decline"}
        decline = self.engine.evaluate(view.state, decision, context)
        if decline.outcome.status != "succeeded":
            return reply(request, "action", "对方当前无法回应这份赠与。", False) | {"action_status": "rejected"}
        choice = await choose_private_gift_reply(self.models, scope, request, view.state, offer)
        if choice == "defer":
            return reply(request, "action", NPC_GIFT_FEEDBACK[choice], False) | {"action_status": "partial"}
        resolution = decline if choice == "decline" else self.engine.evaluate(
            view.state, decision | {"operation": "accept"}, context,
        )
        if resolution.outcome.status != "succeeded":
            return reply(request, "action", "当前无法交接物资，赠与仍待处理。", False) | {"action_status": "rejected"}
        gift_events = [event for event in resolution.events if isinstance(event, PrivateGiftChangedEvent)]
        goal_updates = [event for event in resolution.events if isinstance(event, GoalUpdatedEvent)]
        if (
            len(gift_events) != 1 or len(gift_events) + len(goal_updates) != len(resolution.events)
            or gift_events[0].operation != "accept" and goal_updates
            or any(
                event.status != "succeeded" or event.progress != 100
                or event.evidence_refs != [gift_events[0].event_id]
                for event in goal_updates
            )
        ):
            raise ApplicationFailure("INVALID_NPC_GIFT_RESULT", "无法记录对方的赠与回应。", status_code=422)
        event = gift_events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_GIFT_REPLY_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(
            scope, request.world_id, request.branch_id, command, [event, *goal_updates],
        )
        return reply(request, "action", NPC_GIFT_FEEDBACK[choice], True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0", "references": [str(offer.gift_id)],
        }

    async def _request_relationship_reply(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        invitation = next((item for item in view.state.relationship_invitations
                           if item.invitation_id == action.invitation_id and item.proposer_id == request.actor_id
                           and item.status == "pending"), None)
        if invitation is None or invitation.invitee_id == view.state.player_id:
            return reply(request, "clarification", "请选择你本人发起、仍在等待对方回应的邀约。", False)
        if not relationship_invitation_blocks_pair_at_tick(invitation, view.state.current_tick):
            return reply(request, "action", _MEETING_UNAVAILABLE_TEXT, False) | {"action_status": "rejected"}
        self.repository.authorize_hosted_npc(scope, request.world_id, invitation.invitee_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=invitation.invitee_id, ruleset_version=view.world.ruleset_version,
        )
        decision_intent = {"kind": "resolve_relationship_invitation", "invitation_id": str(invitation.invitation_id),
                           "operation": "decline"}
        decline = self.engine.evaluate(view.state, decision_intent, context)
        if decline.outcome.status != "succeeded":
            return reply(request, "action", "目前无法请对方作出回应。", False) | {"action_status": "rejected"}
        choice = await choose_invitation_response(self.models, scope, request, view.state, invitation)
        if choice == "defer":
            return reply(request, "action", "对方尚未明确答复，邀约仍待回应。", False) | {"action_status": "partial"}
        resolution = decline if choice == "decline" else self.engine.evaluate(
            view.state, decision_intent | {"operation": "accept"}, context,
        )
        if resolution.outcome.code == _MEETING_UNAVAILABLE_CODE:
            return reply(request, "action", _MEETING_UNAVAILABLE_TEXT, False) | {"action_status": "rejected"}
        if len(resolution.events) != 1 or not isinstance(resolution.events[0], RelationInvitationChangedEvent):
            raise ApplicationFailure("INVALID_NPC_INVITATION_RESULT", "无法记录对方的回应。", status_code=422)
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_REPLY_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        feedback = "对方明确接受了这份邀约。" if choice == "accept" else "对方明确拒绝了这份邀约。"
        return reply(request, "action", feedback, True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0",
            "references": [str(invitation.invitation_id)],
        }

    async def _request_relationship_meeting_attendance(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        invitation = next((row for row in view.state.relationship_invitations
                           if row.invitation_id == action.invitation_id and row.status == "accepted"
                           and request.actor_id in {row.proposer_id, row.invitee_id}), None)
        if invitation is None:
            return reply(request, "clarification", "请选择你本人参与且已接受的约会。", False)
        npc_id = invitation.invitee_id if invitation.proposer_id == request.actor_id else invitation.proposer_id
        self.repository.authorize_hosted_npc(scope, request.world_id, npc_id)
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=npc_id, ruleset_version=view.world.ruleset_version,
        )
        decision = {"kind": "attend_relationship_meeting", "invitation_id": str(invitation.invitation_id)}
        resolution = self.engine.evaluate(view.state, decision, context)
        if resolution.outcome.status != "succeeded":
            return reply(request, "action", "对方目前无法登记这份赴约。", False) | {"action_status": "rejected"}
        if len(resolution.events) != 1 or not isinstance(resolution.events[0], RelationInvitationChangedEvent):
            raise ApplicationFailure("INVALID_NPC_MEETING_RESULT", "无法记录对方的赴约。", status_code=422)
        if not await choose_meeting_attendance(self.models, scope, request, view.state, invitation, npc_id):
            return reply(request, "action", "对方暂未登记赴约。", False) | {"action_status": "partial"}
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(command_id=request.request_id, actor_id=request.actor_id,
            expected_state_version=version, idempotency_key=f"message:{request.request_id}",
            command_type=NPC_ATTENDANCE_COMMAND, payload=action.model_dump(mode="json"))
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        return reply(request, "action", NPC_MEETING_ATTENDANCE_RECORDED, True) | {
            "action_status": "succeeded", "command_id": str(committed.command_id),
            "state_version": str(committed.state_version), "elapsed_ticks": "0",
            "references": [str(invitation.invitation_id)],
        }

    async def _request_meeting_reflection(self, scope, view, request, action, version):
        reply = ConversationApplication._response
        invitation = next((row for row in view.state.relationship_invitations
                           if row.invitation_id == action.invitation_id
                           and request.actor_id in {row.proposer_id, row.invitee_id}), None)
        if invitation is None:
            return reply(request, "clarification", "请选择你本人参加的约会。", False)
        npc_id = invitation.invitee_id if invitation.proposer_id == request.actor_id else invitation.proposer_id
        if npc_id == view.state.player_id:
            return reply(request, "clarification", "这个角色由玩家控制。", False)
        self.repository.authorize_hosted_npc(scope, request.world_id, npc_id)
        acknowledged = reply(request, "action", NPC_MEETING_REFLECTION_REQUESTED, False) | {
            "action_status": "succeeded", "elapsed_ticks": "0", "references": [str(invitation.invitation_id)],
        }
        if any(row.actor_id == npc_id and row.invitation_id == invitation.invitation_id
               for row in view.state.relationship_reflections):
            return acknowledged
        try:
            plan_meeting_reflection(view.state, invitation_id=invitation.invitation_id,
                                    actor_id=npc_id, outlook="unchanged")
        except InvalidEvent:
            return reply(request, "action", "双方登记赴约且会面结束后，可以请对方自行回顾。", False) | {
                "action_status": "rejected",
            }
        outlook = await choose_meeting_reflection(self.models, scope, request, view.state, invitation, npc_id)
        if outlook is None:
            return acknowledged
        context = self.context_type(
            world_id=request.world_id, branch_id=request.branch_id, command_id=request.request_id,
            actor_id=npc_id, ruleset_version=view.world.ruleset_version,
        )
        decision = {"kind": "record_meeting_reflection", "invitation_id": str(invitation.invitation_id),
                    "outlook": outlook}
        resolution = self.engine.evaluate(view.state, decision, context)
        if (resolution.outcome.status != "succeeded" or len(resolution.events) != 1
            or not isinstance(resolution.events[0], MeetingReflectionRecordedEvent)):
            raise ApplicationFailure("INVALID_NPC_MEETING_REFLECTION", "暂时无法处理这次会后回顾。", status_code=422)
        event = resolution.events[0].model_copy(update={"requested_by": request.actor_id})
        command = CommandEnvelope(
            command_id=request.request_id, actor_id=request.actor_id, expected_state_version=version,
            idempotency_key=f"message:{request.request_id}", command_type=NPC_REFLECTION_COMMAND,
            payload=action.model_dump(mode="json"),
        )
        committed = self.repository.commit_command(scope, request.world_id, request.branch_id, command, [event])
        return acknowledged | {
            "world_effect": True, "command_id": str(committed.command_id), "state_version": str(committed.state_version),
        }
