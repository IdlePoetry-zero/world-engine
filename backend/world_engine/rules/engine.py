"""Pure, deterministic rules for explicit player actions.

This layer has no repository, model-provider, or process-global randomness access.
It returns a complete event batch for the application to commit atomically.
All elapsed ticks are seconds, as defined by CalendarConfig and the world contract.
"""

from __future__ import annotations

from contextlib import contextmanager
from world_engine.domain.institutional_credit import InstitutionalCreditError
from world_engine.domain.promise_trust_settlement import build_trusted_promise_settlement
from world_engine.domain.shipment_relief import plan_shipment_relief
from world_engine.domain.errors import DomainError
from world_engine.domain.models import WorldState
from world_engine.domain.npc_plans import occupied_npc_ids
from world_engine.domain.reducers import apply_event
from .contracts import (
    AsyncLetterIntent,
    ActionIntent,
    AttemptCultivationBreakthroughIntent,
    AttendRelationshipMeetingIntent,
    AskNpcClaimIntent,
    OpenInvestigationCaseIntent,
    AttachCaseEvidenceIntent,
    CloseInvestigationCaseIntent,
    CorrectPublicAccusationIntent,
    OfferAccusationRepairIntent,
    ResolveAccusationRepairIntent,
    DestroyHistoricalEvidenceIntent,
    DistributeShipmentReliefIntent,
    DispatchShipmentIntent,
    ReceiveShipmentIntent,
    RecordReturnPromiseIntent,
    FulfillReturnPromiseIntent,
    LateReturnPromiseIntent,
    ReleaseReturnPromiseIntent,
    OfferPrivateGiftIntent,
    ResolvePrivateGiftIntent,
    TakeJobIntent,
    ResignJobIntent,
    WorkShiftIntent,
    AttackIntent,
    CoverAllyIntent,
    ConsumeIntent,
    DiscloseRelationshipPartnershipIntent,
    ExploreIntent,
    HandoverLeadershipIntent,
    OpenLeadershipBallotIntent,
    OpenVacantLeadershipBallotIntent,
    CastLeadershipBallotVoteIntent,
    CloseLeadershipBallotIntent,
    ProposeSafeConductIntent,
    OfferCombatTruceIntent,
    ResolveCombatTruceIntent,
    ResolveSafeConductIntent,
    ImprovisedCheckIntent,
    OpenActionIntent,
    LeaveOrganizationIntent,
    MoveIntent,
    RetreatIntent,
    ProduceIntent,
    RestIntent,
    ProposeRelationshipInvitationIntent,
    ProposeRelationshipPartnershipIntent,
    RecordMeetingReflectionIntent,
    ResolveRelationshipInvitationIntent,
    ResolveRelationshipPartnershipIntent,
    UpdateRelationshipPartnershipProposalIntent,
    RuleContext,
    RuleResolution,
    SpeakIntent,
    TrainIntent,
    TradeIntent,
    OfferInstitutionalCreditIntent,
    ResolveInstitutionalCreditIntent,
    MobilizeTreasuryReserveIntent,
    ProposeCreditExtensionIntent,
    ResolveCreditExtensionIntent,
    TreatInjuryIntent,
    WaitIntent,
    WeighEvidenceIntent,
    parse_action,
)
from .promise_actions import (
    build_record_return_promise_event,
    build_fulfill_return_promise_event,
    build_late_return_promise_event,
    build_release_return_promise_event,
)
from .handlers.shared import (
    RULES_VERSION,
    _CAPTURE_VALIDATED_PROJECTION,
    _CONSUMPTION_SINK_TYPES,
    _DAY_SECONDS,
    _HOUR_SECONDS,
    RuleInvariantError,
    _observed_entities,
    route_access_reason,
    route_accessible,
    _trunc_div,
    _fits_resource_balance,
)
from .handlers.scheduled import ScheduledHandlers
from .handlers.relationships import RelationshipsHandlers
from .handlers.background import BackgroundHandlers
from .handlers.travel import TravelHandlers
from .handlers.exploration import ExplorationHandlers
from .handlers.open_actions import OpenActionsHandlers
from .handlers.correspondence import CorrespondenceHandlers
from .handlers.investigation import InvestigationHandlers
from .handlers.shipments import ShipmentsHandlers
from .handlers.care import CareHandlers
from .handlers.trade import TradeHandlers
from .handlers.agreements import AgreementsHandlers
from .handlers.combat import CombatHandlers
from .handlers.training import TrainingHandlers
from .handlers.resolution import ResolutionHandlers


class RuleEngine(
    ScheduledHandlers,
    RelationshipsHandlers,
    BackgroundHandlers,
    TravelHandlers,
    ExplorationHandlers,
    OpenActionsHandlers,
    CorrespondenceHandlers,
    InvestigationHandlers,
    ShipmentsHandlers,
    CareHandlers,
    TradeHandlers,
    AgreementsHandlers,
    CombatHandlers,
    TrainingHandlers,
    ResolutionHandlers,
):
    """Evaluate one typed semantic intent without mutating or persisting state."""

    _capture_itinerary_care_projection = False

    @contextmanager
    def _capture_validated_projection(self):
        """Retain the validated final state for one trusted in-process caller."""

        token = _CAPTURE_VALIDATED_PROJECTION.set(True)
        try:
            yield
        finally:
            _CAPTURE_VALIDATED_PROJECTION.reset(token)

    def evaluate(
        self,
        state: WorldState,
        intent: ActionIntent | dict[str, object],
        context: RuleContext,
    ) -> RuleResolution:
        try:
            action = parse_action(intent)
        except ValueError:
            return self._rejected(
                context,
                "invalid_action",
                "The action is malformed or does not match a registered action.",
            )

        actor = state.entities.get(context.actor_id)
        if actor is None or actor.kind not in {"character", "person"}:
            return self._rejected(context, "actor_missing", "The requested actor is not a character in this world.")
        if actor.status in {"dead", "retired"}:
            return self._rejected(context, "actor_terminal", "A dead or retired character cannot act.")
        if actor.status == "incapacitated":
            return self._rejected(context, "actor_incapacitated", "An incapacitated character cannot act.")
        if actor.id in occupied_npc_ids(state, state.current_tick):
            return self._rejected(context, "actor_busy", "The character already has an action in progress.")

        if isinstance(action, MoveIntent):
            return self._move(state, actor, action, context)
        if isinstance(action, RetreatIntent):
            return self._retreat(state, actor, action, context)
        if isinstance(action, ExploreIntent):
            return self._explore(state, actor, action, context)
        if isinstance(action, SpeakIntent):
            return self._speak(state, actor, action, context)
        if isinstance(action, AsyncLetterIntent):
            return self._async_letter_action(state, actor, action, context)
        if isinstance(action, ImprovisedCheckIntent):
            return self._improvised_check(state, actor, action, context)
        if isinstance(action, OpenActionIntent):
            return self._open_action(state, actor, action, context)
        if isinstance(action, WeighEvidenceIntent):
            return self._weigh_evidence(state, actor, action, context)
        if isinstance(action, AskNpcClaimIntent):
            return self._ask_npc_claim(state, actor, action, context)
        if isinstance(action, OpenInvestigationCaseIntent):
            return self._open_investigation_case(state, actor, action, context)
        if isinstance(action, AttachCaseEvidenceIntent):
            return self._attach_case_evidence(state, actor, action, context)
        if isinstance(action, CloseInvestigationCaseIntent):
            return self._close_investigation_case(state, actor, action, context)
        if isinstance(action, CorrectPublicAccusationIntent):
            return self._correct_public_accusation(state, actor, action, context)
        if isinstance(action, (OfferAccusationRepairIntent, ResolveAccusationRepairIntent)):
            return self._accusation_repair(state, action, context)
        if isinstance(action, DestroyHistoricalEvidenceIntent):
            return self._destroy_historical_evidence(state, actor, action, context)
        if isinstance(action, DispatchShipmentIntent):
            return self._dispatch_shipment(state, actor, action, context)
        if isinstance(action, ReceiveShipmentIntent):
            return self._receive_shipment(state, actor, action, context)
        if isinstance(action, DistributeShipmentReliefIntent):
            return self._distribute_shipment_relief(state, actor, action, context)
        if isinstance(action, (RecordReturnPromiseIntent, FulfillReturnPromiseIntent, LateReturnPromiseIntent, ReleaseReturnPromiseIntent)):
            try:
                if isinstance(action, RecordReturnPromiseIntent):
                    event = build_record_return_promise_event(
                        state, context, promisee_id=action.promisee_id, resource_id=action.resource_id,
                        quantity=action.quantity, deadline_tick=action.deadline_tick, private_text=action.private_text,
                    )
                elif isinstance(action, FulfillReturnPromiseIntent):
                    event = build_trusted_promise_settlement(
                        state, build_fulfill_return_promise_event(state, context, promise_id=action.promise_id),
                    )
                elif isinstance(action, LateReturnPromiseIntent):
                    event = build_late_return_promise_event(state, context, promise_id=action.promise_id)
                else:
                    event = build_release_return_promise_event(state, context, promise_id=action.promise_id)
            except DomainError:
                return self._rejected(context, "promise_action_unavailable", "The promise action cannot be completed in the current state.")
            return self._resolution(state, context, status="succeeded", code=action.kind,
                                    message="A private promise action was recorded.", events=[event])
        if isinstance(action, (OfferPrivateGiftIntent, ResolvePrivateGiftIntent)):
            return self._private_gift_change(state, actor, action, context)
        if isinstance(action, (
            ProposeRelationshipInvitationIntent,
            ResolveRelationshipInvitationIntent,
            AttendRelationshipMeetingIntent,
        )):
            return self._relationship_invitation_change(state, actor, action, context)
        if isinstance(action, (
            ProposeRelationshipPartnershipIntent,
            ResolveRelationshipPartnershipIntent,
            UpdateRelationshipPartnershipProposalIntent,
        )):
            return self._relationship_partnership_change(state, actor, action, context)
        if isinstance(action, DiscloseRelationshipPartnershipIntent):
            return self._disclose_relationship_partnership(state, actor, action, context)
        if isinstance(action, RecordMeetingReflectionIntent):
            return self._record_meeting_reflection(state, actor, action, context)
        if isinstance(action, (TakeJobIntent, ResignJobIntent)):
            return self._occupation_change(state, action, context)
        if isinstance(action, WorkShiftIntent):
            return self._work_shift(state, actor, action, context)
        if isinstance(action, (ConsumeIntent, RestIntent, WaitIntent)):
            return self._stationary_action(state, actor, action, context)
        if isinstance(action, TradeIntent):
            return self._trade(state, actor, action, context)
        if isinstance(action, MobilizeTreasuryReserveIntent):
            from .institutional_credit_rules import plan_institutional_reserve_action

            try:
                event = plan_institutional_reserve_action(state, action, context)
            except InstitutionalCreditError as error:
                return self._rejected(context, f"treasury_reserve_{error.code}", "The reserve could not be mobilized.")
            except DomainError:
                return self._rejected(context, "treasury_reserve_unavailable", "The reserve could not be mobilized.")
            return self._resolution(
                state, context, status="succeeded", code="treasury_reserve_mobilized",
                message="The institution moved its own reserves to its treasury.", events=[event],
            )
        if isinstance(action, (ProposeCreditExtensionIntent, ResolveCreditExtensionIntent)):
            from .institutional_credit_rules import plan_institutional_credit_extension

            try:
                event = plan_institutional_credit_extension(state, action, context)
            except InstitutionalCreditError as error:
                return self._rejected(context, f"credit_extension_{error.code}", "The extension could not settle.")
            except DomainError:
                return self._rejected(context, "credit_extension_unavailable", "The extension could not settle.")
            return self._resolution(
                state, context, status="succeeded", code=f"credit_extension_{event.operation}",
                message="The institutional credit extension was recorded.", events=[event],
            )
        if isinstance(action, (OfferInstitutionalCreditIntent, ResolveInstitutionalCreditIntent)):
            from .institutional_credit_rules import plan_institutional_credit_action

            try:
                event = plan_institutional_credit_action(state, action, context)
            except InstitutionalCreditError as error:
                return self._rejected(context, f"institutional_credit_{error.code}", "The credit action could not settle.")
            except DomainError:
                return self._rejected(context, "institutional_credit_unavailable", "The credit action could not settle.")
            return self._resolution(
                state, context, status="succeeded", code=f"institutional_credit_{event.operation}",
                message="The institutional credit action was recorded.", events=[event],
            )
        if isinstance(action, ProduceIntent):
            return self._produce(state, actor, action, context)
        if isinstance(action, LeaveOrganizationIntent):
            return self._leave_organization(state, actor, action, context)
        if isinstance(action, HandoverLeadershipIntent):
            return self._handover_leadership(state, actor, action, context)
        if isinstance(action, (OpenLeadershipBallotIntent, OpenVacantLeadershipBallotIntent,
                               CastLeadershipBallotVoteIntent, CloseLeadershipBallotIntent)):
            return self._leadership_ballot_change(state, action, context)
        if isinstance(action, (ProposeSafeConductIntent, ResolveSafeConductIntent)):
            return self._safe_conduct_change(state, action, context)
        if isinstance(action, (OfferCombatTruceIntent, ResolveCombatTruceIntent)):
            return self._combat_truce_change(state, action, context)
        if isinstance(action, CoverAllyIntent):
            return self._cover_ally(state, actor, action, context)
        if isinstance(action, AttackIntent):
            return self._attack(state, actor, action, context)
        if isinstance(action, TreatInjuryIntent):
            return self._treat_injury(state, actor, action, context)
        if isinstance(action, TrainIntent):
            return self._train(state, actor, action, context)
        if isinstance(action, AttemptCultivationBreakthroughIntent):
            return self._attempt_cultivation_breakthrough(state, actor, action, context)
        return self._rejected(context, "unsupported_action", "The action is not registered.")
