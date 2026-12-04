"""Selections for scene controls that already identify an authoritative record."""

from typing import Annotated, Literal
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field, model_validator

from world_engine.rules.contracts import (
    AsyncLetterIntent,
    AttendRelationshipMeetingIntent,
    AttemptCultivationBreakthroughIntent,
    AttachCaseEvidenceIntent,
    CloseInvestigationCaseIntent,
    WeighEvidenceIntent,
    OfferCombatTruceIntent,
    RequestCombatTruceResponseIntent,
    MobilizeTreasuryReserveIntent,
    OfferInstitutionalCreditIntent,
    ProposeCreditExtensionIntent,
    ResolveCreditExtensionIntent,
    CastLeadershipBallotVoteIntent,
    CloseLeadershipBallotIntent,
    DiscloseRelationshipPartnershipIntent,
    DistributeShipmentReliefIntent,
    FulfillReturnPromiseIntent,
    LateReturnPromiseIntent,
    OpenLeadershipBallotIntent,
    OpenVacantLeadershipBallotIntent,
    ProposeRelationshipPartnershipIntent,
    ProposeSafeConductIntent,
    ReceiveShipmentIntent,
    RecordMeetingReflectionIntent,
    ReleaseReturnPromiseIntent,
    RequestLeadershipBallotVoteIntent,
    RequestMeetingReflectionIntent,
    RequestRelationshipMeetingAttendanceIntent,
    RequestRelationshipReplyIntent,
    RequestPrivateGiftReplyIntent,
    RequestSafeConductResponseIntent,
    RequestRelationshipPartnershipResponseIntent,
    ResolveCombatTruceIntent,
    ResolveAccusationRepairIntent,
    RequestAccusationRepairResponseIntent,
    ResolvePrivateGiftIntent,
    ResolveRelationshipInvitationIntent,
    ResolveRelationshipPartnershipIntent,
    ResolveSafeConductIntent,
    ResignJobIntent,
    TakeJobIntent,
    UpdateRelationshipPartnershipProposalIntent,
    WorkShiftIntent,
)
from world_engine.domain.institutional_credit import MAX_INSTITUTIONAL_CREDIT_MINOR


class RevisionSelection(BaseModel):
    """Wire revisions stay decimal strings so browsers never round them."""

    model_config = ConfigDict(extra="forbid")
    expected_revision: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]

    @model_validator(mode="after")
    def revision_fits_signed_64_bit(self):
        if int(self.expected_revision) > 2**63 - 1:
            raise ValueError("The scene revision exceeds the supported range.")
        return self


class BallotRevisionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_ballot_revision: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]

    @model_validator(mode="after")
    def revision_fits_signed_64_bit(self):
        if int(self.expected_ballot_revision) > 2**63 - 1:
            raise ValueError("The ballot revision exceeds the supported range.")
        return self


_SIGNED_TICK_TEXT = r"^-?(0|[1-9][0-9]*)$"
_POSITIVE_MINOR_TEXT = r"^[1-9][0-9]{0,29}$"


class InstitutionalCreditOfferSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["offer_institutional_credit"]
    lender_organization_id: str
    borrower_organization_id: str
    currency_resource_id: str
    principal_minor: Annotated[str, Field(pattern=_POSITIVE_MINOR_TEXT)]
    total_repayable_minor: Annotated[str, Field(pattern=_POSITIVE_MINOR_TEXT)] | None = None
    accepted_through_tick: Annotated[str, Field(pattern=_SIGNED_TICK_TEXT)]
    maturity_tick: Annotated[str, Field(pattern=_SIGNED_TICK_TEXT)]

    @model_validator(mode="after")
    def exact_financial_values_fit_rule_range(self):
        principal = int(self.principal_minor)
        total = int(self.total_repayable_minor) if self.total_repayable_minor is not None else None
        if principal > MAX_INSTITUTIONAL_CREDIT_MINOR or (total is not None and total > MAX_INSTITUTIONAL_CREDIT_MINOR):
            raise ValueError("The credit amount exceeds the supported range.")
        if total is not None and total < principal:
            raise ValueError("The total repayable amount cannot be less than principal.")
        if not -(2**63) <= int(self.accepted_through_tick) <= 2**63 - 1:
            raise ValueError("The acceptance deadline is outside the world tick range.")
        if not -(2**63) <= int(self.maturity_tick) <= 2**63 - 1:
            raise ValueError("The maturity deadline is outside the world tick range.")
        return self

    def rule_intent(self) -> OfferInstitutionalCreditIntent:
        return OfferInstitutionalCreditIntent(
            lender_organization_id=self.lender_organization_id,
            borrower_organization_id=self.borrower_organization_id,
            currency_resource_id=self.currency_resource_id,
            principal_minor=int(self.principal_minor),
            total_repayable_minor=int(self.total_repayable_minor) if self.total_repayable_minor is not None else None,
            accepted_through_tick=int(self.accepted_through_tick),
            maturity_tick=int(self.maturity_tick),
        )


class TreasuryReserveSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["mobilize_treasury_reserve"]
    organization_id: str
    currency_resource_id: str
    amount_minor: Annotated[str, Field(pattern=_POSITIVE_MINOR_TEXT)]

    @model_validator(mode="after")
    def amount_fits_rule_range(self):
        if int(self.amount_minor) > MAX_INSTITUTIONAL_CREDIT_MINOR:
            raise ValueError("The treasury amount exceeds the supported range.")
        return self

    def rule_intent(self) -> MobilizeTreasuryReserveIntent:
        return MobilizeTreasuryReserveIntent(
            organization_id=self.organization_id, currency_resource_id=self.currency_resource_id,
            amount_minor=int(self.amount_minor),
        )


class ProposeCreditExtensionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["propose_credit_extension"]
    credit_id: str
    organization_id: str
    expected_revision: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    new_maturity_tick: Annotated[str, Field(pattern=_SIGNED_TICK_TEXT)]
    accept_through_tick: Annotated[str, Field(pattern=_SIGNED_TICK_TEXT)]

    @model_validator(mode="after")
    def exact_versions_and_ticks_fit(self):
        if int(self.expected_revision) >= 2**63 - 1:
            raise ValueError("The credit revision exceeds the extension range.")
        for value in (self.new_maturity_tick, self.accept_through_tick):
            if not -(2**63) <= int(value) <= 2**63 - 1:
                raise ValueError("A credit extension deadline is outside the world tick range.")
        return self

    def rule_intent(self) -> ProposeCreditExtensionIntent:
        return ProposeCreditExtensionIntent(
            credit_id=self.credit_id, organization_id=self.organization_id,
            expected_revision=int(self.expected_revision), new_maturity_tick=int(self.new_maturity_tick),
            accept_through_tick=int(self.accept_through_tick),
        )


class ResolveCreditExtensionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["resolve_credit_extension"]
    credit_id: str
    extension_id: str
    operation: Literal["accept", "decline", "withdraw"]
    expected_revision: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]

    @model_validator(mode="after")
    def revision_fits_credit_range(self):
        if int(self.expected_revision) >= 2**63 - 1:
            raise ValueError("The credit revision exceeds the extension range.")
        return self

    def rule_intent(self) -> ResolveCreditExtensionIntent:
        return ResolveCreditExtensionIntent(
            credit_id=self.credit_id, extension_id=self.extension_id, operation=self.operation,
            expected_revision=int(self.expected_revision),
        )


class SafeConductProposalSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["propose_safe_conduct"]
    proposer_organization_id: str
    recipient_organization_id: str
    from_place_id: str
    route_id: str
    expires_at_tick: Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]*)$")]

    @model_validator(mode="after")
    def expiry_fits_world_tick(self):
        if not -(2**63) <= int(self.expires_at_tick) <= 2**63 - 1:
            raise ValueError("The safe conduct expiry is outside the world tick range.")
        return self

    def rule_intent(self) -> ProposeSafeConductIntent:
        return ProposeSafeConductIntent(
            proposer_organization_id=self.proposer_organization_id,
            recipient_organization_id=self.recipient_organization_id,
            from_place_id=self.from_place_id,
            route_id=self.route_id,
            expires_at_tick=int(self.expires_at_tick),
        )


class ResolveSafeConductSelection(RevisionSelection):
    kind: Literal["resolve_safe_conduct"]
    treaty_id: str
    operation: Literal["ratify", "decline", "withdraw", "revoke", "counter", "accept_counter"]
    counter_expires_at_tick: Annotated[str, Field(pattern=r"^-?(0|[1-9][0-9]*)$")] | None = None

    @model_validator(mode="after")
    def counter_requires_expiry(self):
        if (self.operation == "counter") != (self.counter_expires_at_tick is not None):
            raise ValueError("Only a counteroffer specifies a new expiry.")
        if self.counter_expires_at_tick is not None and not -(2**63) <= int(self.counter_expires_at_tick) <= 2**63 - 1:
            raise ValueError("The safe conduct expiry is outside the world tick range.")
        return self

    def rule_intent(self) -> ResolveSafeConductIntent:
        return ResolveSafeConductIntent(
            treaty_id=self.treaty_id,
            expected_revision=int(self.expected_revision),
            operation=self.operation,
            counter_expires_at_tick=int(self.counter_expires_at_tick) if self.counter_expires_at_tick is not None else None,
        )


class ResolvePrivateGiftSelection(RevisionSelection):
    kind: Literal["resolve_private_gift"]
    gift_id: str
    operation: Literal["accept", "decline", "withdraw"]

    def rule_intent(self) -> ResolvePrivateGiftIntent:
        return ResolvePrivateGiftIntent(
            gift_id=self.gift_id, expected_revision=int(self.expected_revision), operation=self.operation,
        )


class AsyncLetterSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    kind: Literal["async_letter"]
    letter_id: str
    operation: Literal["pickup", "read", "reply"]
    reply_text: str | None = Field(default=None, min_length=1, max_length=320)

    @model_validator(mode="after")
    def reply_text_matches_operation(self):
        if (self.operation == "reply") != (self.reply_text is not None):
            raise ValueError("a scene letter reply needs text, while pickup/read must omit it")
        return self

    def rule_intent(self) -> AsyncLetterIntent:
        return AsyncLetterIntent(
            operation=self.operation,
            letter_id=self.letter_id,
            reply_text=self.reply_text,
        )


class ResolveRelationshipPartnershipSelection(RevisionSelection):
    kind: Literal["resolve_relationship_partnership"]
    partnership_id: str
    operation: Literal["accept", "decline", "withdraw", "end"]

    def rule_intent(self) -> ResolveRelationshipPartnershipIntent:
        return ResolveRelationshipPartnershipIntent(
            partnership_id=self.partnership_id,
            expected_revision=int(self.expected_revision),
            operation=self.operation,
        )


class CastLeadershipBallotVoteSelection(BallotRevisionSelection):
    kind: Literal["cast_leadership_ballot_vote"]
    ballot_id: str
    choice: Literal["yes", "no", "abstain"]

    def rule_intent(self) -> CastLeadershipBallotVoteIntent:
        return CastLeadershipBallotVoteIntent(
            ballot_id=self.ballot_id,
            expected_ballot_revision=int(self.expected_ballot_revision),
            choice=self.choice,
        )


class CloseLeadershipBallotSelection(BallotRevisionSelection):
    kind: Literal["close_leadership_ballot"]
    ballot_id: str

    def rule_intent(self) -> CloseLeadershipBallotIntent:
        return CloseLeadershipBallotIntent(
            ballot_id=self.ballot_id,
            expected_ballot_revision=int(self.expected_ballot_revision),
        )


class RequestLeadershipBallotVoteSelection(BallotRevisionSelection):
    kind: Literal["request_leadership_ballot_vote"]
    ballot_id: str
    voter_id: str

    def rule_intent(self) -> RequestLeadershipBallotVoteIntent:
        return RequestLeadershipBallotVoteIntent(
            ballot_id=self.ballot_id,
            voter_id=self.voter_id,
            expected_ballot_revision=int(self.expected_ballot_revision),
        )


class RequestPrivateGiftReplySelection(RevisionSelection):
    kind: Literal["request_private_gift_reply"]
    gift_id: str

    def rule_intent(self) -> RequestPrivateGiftReplyIntent:
        return RequestPrivateGiftReplyIntent(
            kind=self.kind, gift_id=self.gift_id, expected_revision=int(self.expected_revision),
        )


class RequestSafeConductResponseSelection(RevisionSelection):
    kind: Literal["request_safe_conduct_response"]
    treaty_id: str

    def rule_intent(self) -> RequestSafeConductResponseIntent:
        return RequestSafeConductResponseIntent(
            treaty_id=self.treaty_id, expected_revision=int(self.expected_revision),
        )


class RequestRelationshipPartnershipResponseSelection(RevisionSelection):
    kind: Literal["request_relationship_partnership_response"]
    partnership_id: str

    def rule_intent(self) -> RequestRelationshipPartnershipResponseIntent:
        return RequestRelationshipPartnershipResponseIntent(
            partnership_id=self.partnership_id, expected_revision=int(self.expected_revision),
        )


class ResolveAccusationRepairSelection(RevisionSelection):
    kind: Literal["resolve_accusation_repair"]
    offer_id: str
    operation: Literal["accept", "decline", "defer"]

    def rule_intent(self) -> ResolveAccusationRepairIntent:
        return ResolveAccusationRepairIntent(
            offer_id=self.offer_id, expected_revision=int(self.expected_revision), operation=self.operation,
        )


class RequestAccusationRepairResponseSelection(RevisionSelection):
    kind: Literal["request_accusation_repair_response"]
    offer_id: str

    def rule_intent(self) -> RequestAccusationRepairResponseIntent:
        return RequestAccusationRepairResponseIntent(
            offer_id=self.offer_id, expected_revision=int(self.expected_revision),
        )


class DiscloseRelationshipPartnershipSelection(RevisionSelection):
    kind: Literal["disclose_relationship_partnership"]
    partnership_id: str
    recipient_id: str

    def rule_intent(self) -> DiscloseRelationshipPartnershipIntent:
        return DiscloseRelationshipPartnershipIntent(
            partnership_id=self.partnership_id,
            expected_revision=int(self.expected_revision),
            recipient_id=self.recipient_id,
        )


class UpdateRelationshipPartnershipProposalSelection(RevisionSelection):
    kind: Literal["update_relationship_partnership_proposal"]
    partnership_id: str
    operation: Literal["revise", "counter"]
    proposal_terms: Annotated[tuple[str, ...], Field(min_length=1, max_length=6)]

    def rule_intent(self) -> UpdateRelationshipPartnershipProposalIntent:
        return UpdateRelationshipPartnershipProposalIntent(
            partnership_id=self.partnership_id,
            expected_revision=int(self.expected_revision),
            operation=self.operation,
            proposal_terms=self.proposal_terms,
        )


SceneIntent = Annotated[
    TakeJobIntent | WorkShiftIntent | ResignJobIntent | ReceiveShipmentIntent
    | FulfillReturnPromiseIntent | LateReturnPromiseIntent | ReleaseReturnPromiseIntent
    | ResolvePrivateGiftIntent | RequestPrivateGiftReplyIntent | ResolveCombatTruceIntent | ResolveRelationshipInvitationIntent
    | OfferCombatTruceIntent | RequestCombatTruceResponseIntent
    | ResolveAccusationRepairIntent | RequestAccusationRepairResponseIntent | WeighEvidenceIntent
    | AttemptCultivationBreakthroughIntent | DistributeShipmentReliefIntent
    | AttachCaseEvidenceIntent | CloseInvestigationCaseIntent
    | OfferInstitutionalCreditIntent | MobilizeTreasuryReserveIntent
    | ProposeCreditExtensionIntent | ResolveCreditExtensionIntent
    | ProposeRelationshipPartnershipIntent | ResolveRelationshipPartnershipIntent
    | UpdateRelationshipPartnershipProposalIntent | DiscloseRelationshipPartnershipIntent
    | OpenLeadershipBallotIntent | OpenVacantLeadershipBallotIntent | CastLeadershipBallotVoteIntent
    | CloseLeadershipBallotIntent | RequestLeadershipBallotVoteIntent
    | ProposeSafeConductIntent | ResolveSafeConductIntent | RequestSafeConductResponseIntent
    | AttendRelationshipMeetingIntent | RecordMeetingReflectionIntent | RequestMeetingReflectionIntent
    | RequestRelationshipMeetingAttendanceIntent | RequestRelationshipReplyIntent | AsyncLetterIntent,
    Field(discriminator="kind"),
]

SceneActionSelection = Annotated[
    TakeJobIntent | WorkShiftIntent | ResignJobIntent | ReceiveShipmentIntent
    | FulfillReturnPromiseIntent | LateReturnPromiseIntent | ReleaseReturnPromiseIntent
    | ResolveCombatTruceIntent | ResolveRelationshipInvitationIntent
    | OfferCombatTruceIntent | RequestCombatTruceResponseIntent
    | AttemptCultivationBreakthroughIntent | DistributeShipmentReliefIntent
    | AttachCaseEvidenceIntent | CloseInvestigationCaseIntent
    | InstitutionalCreditOfferSelection | TreasuryReserveSelection
    | ProposeCreditExtensionSelection | ResolveCreditExtensionSelection
    | ProposeRelationshipPartnershipIntent | OpenLeadershipBallotIntent | OpenVacantLeadershipBallotIntent
    | AttendRelationshipMeetingIntent | RecordMeetingReflectionIntent | RequestMeetingReflectionIntent
    | RequestRelationshipMeetingAttendanceIntent | RequestRelationshipReplyIntent
    | SafeConductProposalSelection | ResolveSafeConductSelection
    | ResolvePrivateGiftSelection | ResolveRelationshipPartnershipSelection
    | CastLeadershipBallotVoteSelection | CloseLeadershipBallotSelection
    | RequestLeadershipBallotVoteSelection | RequestSafeConductResponseSelection
    | RequestRelationshipPartnershipResponseSelection | DiscloseRelationshipPartnershipSelection
    | UpdateRelationshipPartnershipProposalSelection | RequestPrivateGiftReplySelection
    | ResolveAccusationRepairSelection | RequestAccusationRepairResponseSelection | WeighEvidenceIntent
    | AsyncLetterSelection,
    Field(discriminator="kind"),
]


def scene_action_intent(selection):
    """Convert the lossless wire selection into its authoritative rule intent."""
    converter = getattr(selection, "rule_intent", None)
    return converter() if callable(converter) else selection


def scene_action_source_text(action, summary: str) -> str:
    """Keep hidden, rule-facing evidence compatible with the normal action checks."""
    if action.kind == "async_letter":
        if action.operation == "read":
            return f"{summary} 我已阅读并确认这封信。"
        if action.operation == "pickup":
            return f"{summary} 我领取了这封封好的信。"
        return f"{summary} 我的回信原文是：「{action.reply_text}」"
    if action.kind == "resolve_safe_conduct":
        return f"{summary} {action.treaty_id}"
    if action.kind == "offer_institutional_credit":
        return (
            f"请提出借款方案，出借方机构 ID {action.lender_organization_id}，"
            f"借方机构 ID {action.borrower_organization_id}，币种 {action.currency_resource_id}。"
            f"本金 {action.principal_minor}。"
            + (f"应还总额 {action.total_repayable_minor}。" if action.total_repayable_minor is not None else "")
            + f"接受截止于世界第 {action.accepted_through_tick} 秒。"
            + f"到期于世界第 {action.maturity_tick} 秒。"
        )
    if action.kind == "mobilize_treasury_reserve":
        return (f"请从机构 {action.organization_id} 的储备调入财库 "
                f"{action.amount_minor} {action.currency_resource_id}。")
    if action.kind == "propose_credit_extension":
        return (
            f"我代表机构 {action.organization_id} 提出借款 {action.credit_id} 的展期方案。"
            f"新的到期时刻为世界第 {action.new_maturity_tick} 秒。"
            f"接受截止于世界第 {action.accept_through_tick} 秒。"
        )
    if action.kind == "resolve_credit_extension":
        choice = {"accept": "接受", "decline": "拒绝", "withdraw": "撤回"}[action.operation]
        return f"我{choice}借款展期方案 {action.extension_id}。"
    return summary


def _record(records, key, ident):
    return next((row for row in records or () if row.get(key) == str(ident)), None)


def _meeting_is_current(record, view):
    meeting = record.get("meeting")
    current = view.get("current_tick")
    if not isinstance(meeting, dict) or not isinstance(current, (int, str)):
        return False
    try:
        now = int(current)
        return int(meeting["start_tick"]) <= now < int(meeting["end_tick"])
    except (KeyError, TypeError, ValueError):
        return False


def _invitation_pending(record, view):
    if record.get("status") != "pending":
        return False
    meeting = record.get("meeting")
    current = view.get("current_tick")
    if not isinstance(meeting, dict) or current is None:
        return True
    try:
        return int(current) < int(meeting["start_tick"])
    except (KeyError, TypeError, ValueError):
        return False


def scene_action_review(action, view, actor_id):
    """Return a human review only when this exact choice is in the player's projection."""
    kind = action.kind
    if kind == "async_letter":
        letter = _record(view.get("own_private_letters"), "letter_id", action.letter_id)
        if letter is None or letter.get("recipient_id") != actor_id:
            return None
        sender_name = letter.get("sender_name") or "寄信人"
        if action.operation == "read":
            if letter.get("can_read") is not True or action.reply_text is not None:
                return None
            return f"阅读{sender_name}的信并标记已读：「{letter.get('text', '')}」"
        if action.operation == "pickup":
            if letter.get("can_pickup") is not True or action.reply_text is not None:
                return None
            return f"领取{sender_name}留在这里的信封"
        if action.operation == "reply" and letter.get("can_reply") is True and action.reply_text:
            return f"给{sender_name}回信：「{action.reply_text}」"
        return None
    if kind == "attempt_cultivation_breakthrough":
        option = _record(view.get("cultivation_breakthrough_options"), "policy_id", action.policy_id)
        if option is None or option.get("available") is not True:
            return None
        return f"尝试突破至{option.get('target_realm_name') or '下一境界'}"

    if kind == "distribute_shipment_relief":
        option = _record(view.get("shipment_relief_options"), "shipment_id", action.shipment_id)
        if option is None:
            return None
        organization = next((row for row in option.get("organizations", ())
                             if row.get("organization_id") == str(action.organization_id)), None)
        recipient = next((row for row in option.get("recipients", ())
                          if row.get("recipient_id") == str(action.recipient_id)), None)
        try:
            quantity = Decimal(str(action.quantity))
            available = Decimal(str(option.get("available_quantity")))
            if not quantity.is_finite() or quantity <= 0 or quantity > available:
                return None
        except (InvalidOperation, TypeError, ValueError):
            return None
        if organization is None or recipient is None:
            return None
        return (f"代表{organization.get('name') or '所选组织'}向{recipient.get('name') or '所选居民'}"
                f"分发 {format(quantity, 'f')} 单位粮食")

    if kind in {"attach_case_evidence", "close_investigation_case"}:
        case = _record(view.get("case_files"), "id", action.case_file_id)
        if case is None or case.get("status") != "open" or case.get("owner_id") != actor_id:
            return None
        if kind == "attach_case_evidence":
            assessment = _record(view.get("knowledge"), "id", action.assessment_id)
            if (assessment is None or not (assessment.get("investigation") or {}).get("finding")
                    or str(action.assessment_id) in {str(value) for value in case.get("evidence_refs") or ()}):
                return None
            return f"将一条复核记录附加到「{case.get('title') or '私人案卷'}」"
        if action.suspect_id is not None or action.public_accusation:
            return None
        return f"以未决结论关闭「{case.get('title') or '私人案卷'}」"

    if kind == "offer_institutional_credit":
        credit = view.get("institutional_credit") or {}
        lender = _record(credit.get("represented_institutions"), "organization_id", action.lender_organization_id)
        counterparty = next((row for row in credit.get("visible_credit_counterparties", ())
                             if row.get("represented_organization_id") == str(action.lender_organization_id)
                             and row.get("counterparty_organization_id") == str(action.borrower_organization_id)
                             and action.currency_resource_id in row.get("shared_currency_resource_ids", ())), None)
        if lender is None or action.currency_resource_id not in (lender.get("currency_resource_ids") or ()) or counterparty is None:
            return None
        now = view.get("current_tick")
        try:
            accepted_through = int(action.accepted_through_tick)
            maturity = int(action.maturity_tick)
            if now is None or accepted_through < int(now) or maturity <= accepted_through:
                return None
        except (TypeError, ValueError):
            return None
        total = action.total_repayable_minor
        terms = (f"本金 {action.principal_minor}，应还总额 {total}，" if total is not None
                 else f"本金 {action.principal_minor}，")
        return (f"提出机构借款方案（{lender.get('name') or '所选出借机构'} → "
                f"{counterparty.get('counterparty_name') or '所选借方机构'}，{action.currency_resource_id}；"
                f"{terms}接受截止 {accepted_through} 秒，到期 {maturity} 秒）")

    if kind == "mobilize_treasury_reserve":
        finance = view.get("institutional_finance") or {}
        organization = _record(finance.get("organizations"), "organization_id", action.organization_id)
        currency = next((row for row in (organization or {}).get("currencies", ())
                         if row.get("currency_resource_id") == action.currency_resource_id
                         and row.get("treasury_balance_minor") is not None), None)
        try:
            reserve = Decimal(str((currency or {}).get("reserve_cash_minor")))
            if currency is None or Decimal(action.amount_minor) > reserve:
                return None
        except (InvalidOperation, TypeError, ValueError):
            return None
        return (f"从{organization.get('name') or '所选机构'}的储备调入财库 "
                f"{action.amount_minor} {action.currency_resource_id} 最小单位")

    if kind == "propose_credit_extension":
        credit = view.get("institutional_credit") or {}
        record = _record(credit.get("institutional_credit_contracts"), "credit_id", action.credit_id)
        if (record is None or record.get("revision") != action.expected_revision
                or record.get("status") not in {"active", "overdue"}
                or str(action.organization_id) not in {row.get("organization_id") for row in record.get("extension_options") or ()}):
            return None
        now = view.get("current_tick")
        try:
            current = int(now)
            maturity = int(action.new_maturity_tick)
            accept_through = int(action.accept_through_tick)
            if maturity <= int(record.get("maturity_tick")) or maturity <= current or not current <= accept_through < maturity:
                return None
        except (TypeError, ValueError):
            return None
        organization = next(row for row in record.get("extension_options") or ()
                            if row.get("organization_id") == str(action.organization_id))
        return (f"提出借款展期方案（{organization.get('name') or '所选机构'}，借款 {action.credit_id}；"
                f"新到期 {maturity} 秒，接受截止 {accept_through} 秒）")

    if kind == "resolve_credit_extension":
        credit = view.get("institutional_credit") or {}
        record = _record(credit.get("institutional_credit_contracts"), "credit_id", action.credit_id)
        extension = _record((record or {}).get("extensions"), "extension_id", action.extension_id)
        if (record is None or extension is None or record.get("revision") != action.expected_revision
                or not extension.get(f"can_{action.operation}")):
            return None
        verb = {"accept": "接受", "decline": "拒绝", "withdraw": "撤回"}[action.operation]
        return f"{verb}借款展期方案（借款 {action.credit_id}）"

    if kind == "offer_combat_truce":
        option = view.get("combat_truce_options") or {}
        if option.get("offer_id") is not None or option.get("expected_last_event_id") != str(action.expected_last_event_id):
            return None
        return "向当前交战对手提出停战；对方自行决定是否接受"

    if kind == "request_combat_truce_response":
        option = view.get("combat_truce_options") or {}
        if not option.get("can_request_response") or not option.get("proposed_by_self"):
            return None
        if option.get("offer_id") != str(action.offer_id):
            return None
        return "请求对方自行决定是否回应停战提议"

    if kind in {"open_leadership_ballot", "open_vacant_leadership_ballot"}:
        membership = _record(view.get("own_memberships"), "organization_id", action.organization_id)
        if membership is None:
            return None
        field = "ballot_nominees" if kind == "open_leadership_ballot" else "vacancy_ballot_nominees"
        allowed = membership.get(field) or ()
        candidate = next((row for row in allowed if row.get("member_id") == str(action.nominee_id)), None)
        if candidate is None or (kind == "open_leadership_ballot" and not membership.get("is_leader")):
            return None
        policy = membership.get("ballot_policy")
        if policy not in {"election", "council"}:
            return None
        return f"{('选举' if policy == 'election' else '议会交权')}提名（{membership.get('name') or '组织'} → {candidate.get('name') or '成员'}）"

    if kind == "propose_safe_conduct":
        option = next((row for row in view.get("safe_conduct_proposal_options", ())
                       if row.get("proposer_organization_id") == str(action.proposer_organization_id)
                       and row.get("recipient_organization_id") == str(action.recipient_organization_id)
                       and row.get("from_place_id") == str(action.from_place_id)
                       and row.get("route_id") == str(action.route_id)), None)
        try:
            if option is None or int(action.expires_at_tick) <= int(view.get("current_tick")):
                return None
        except (TypeError, ValueError):
            return None
        return (f"提出通行协定（{option.get('proposer_name') or '提议方'} → "
                f"{option.get('recipient_name') or '对方'}，{option.get('from_place_name') or '起点'} → "
                f"{option.get('to_place_name') or '终点'}，到期 tick {action.expires_at_tick}）")

    if kind == "propose_relationship_partnership":
        if str(action.partner_id) not in set(view.get("partnership_proposal_target_ids") or ()):
            return None
        partner = view.get("entities", {}).get(str(action.partner_id), {})
        terms = "；".join(action.proposal_terms)
        return f"提出伴侣关系（{partner.get('name') or '所选人物'}）" + (f"，条件：{terms}" if terms else "")

    if kind == "attend_relationship_meeting" or kind == "request_relationship_meeting_attendance":
        record = _record(view.get("own_relationship_invitations"), "invitation_id", action.invitation_id)
        if record is None or record.get("status") != "accepted" or not _meeting_is_current(record, view):
            return None
        participants = {record.get("proposer_id"), record.get("invitee_id")}
        if actor_id not in participants:
            return None
        attendance = record.get("meeting_attendance") or ()
        attended = {row.get("actor_id") for row in attendance if isinstance(row, dict)}
        if kind == "attend_relationship_meeting":
            if actor_id in attended:
                return None
            return "登记本人出席关系会面"
        other = next((person for person in participants if person and person != actor_id), None)
        if other is None or other in attended:
            return None
        return "请求对方自行决定是否登记会面出席"

    if kind in {"record_meeting_reflection", "request_meeting_reflection"}:
        record = _record(view.get("own_relationship_invitations"), "invitation_id", action.invitation_id)
        if record is None or record.get("status") != "accepted" or not isinstance(record.get("meeting"), dict):
            return None
        try:
            if int(view.get("current_tick")) < int(record["meeting"]["end_tick"]):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        attended = {row.get("actor_id") for row in record.get("meeting_attendance") or () if isinstance(row, dict)}
        participants = {record.get("proposer_id"), record.get("invitee_id")}
        if not participants.issubset(attended) or actor_id not in participants:
            return None
        if kind == "record_meeting_reflection":
            if any(item.get("invitation_id") == str(action.invitation_id) and item.get("actor_id") == actor_id
                   for item in view.get("own_meeting_reflections", ())):
                return None
            label = {"closer": "更亲近", "unchanged": "没有改变", "uneasy": "感到不安"}[action.outlook]
            return f"记录本人会面感受：{label}"
        other = next((person for person in participants if person and person != actor_id), None)
        if other is None or any(item.get("invitation_id") == str(action.invitation_id) and item.get("actor_id") == other
                                for item in view.get("own_meeting_reflections", ())):
            return None
        return "请求对方自行决定是否记录会面感受"

    if kind == "request_relationship_reply":
        record = _record(view.get("own_relationship_invitations"), "invitation_id", action.invitation_id)
        if record is None or record.get("proposer_id") != actor_id or not _invitation_pending(record, view):
            return None
        return "请求受邀者自行决定是否回应关系邀约"

    if kind == "request_private_gift_reply":
        record = _record(view.get("own_private_gifts"), "gift_id", action.gift_id)
        if (record is None or record.get("status") != "pending" or not record.get("can_request_reply")
                or record.get("revision") != action.expected_revision):
            return None
        return "请求收礼人自行决定是否回应私人赠与"

    if kind in {"resolve_accusation_repair", "request_accusation_repair_response"}:
        record = _record(view.get("own_accusation_repair_offers"), "offer_id", action.offer_id)
        if record is None or record.get("status") != "pending" or record.get("revision") != action.expected_revision:
            return None
        if kind == "request_accusation_repair_response":
            if record.get("accuser_id") != actor_id:
                return None
            return "请求对方自行决定是否回应本人提交的解释"
        if record.get("suspect_id") != actor_id:
            return None
        return {"accept": "接受收到的解释", "decline": "拒绝收到的解释", "defer": "暂缓回应收到的解释"}[action.operation]

    if kind == "weigh_evidence":
        rows = view.get("knowledge", ())
        observation = _record(rows, "id", action.observation_id)
        claim = _record(rows, "id", action.claim_id)
        if observation is None or claim is None or observation is claim:
            return None
        observation_context = observation.get("investigation") or {}
        claim_context = claim.get("investigation") or {}
        if (observation.get("kind") != "observation" or not observation_context.get("predicate")
                or claim.get("kind") not in {"claim", "rumor", "belief"}
                or not claim_context.get("predicate")):
            return None
        if (observation_context.get("subject_id") != claim_context.get("subject_id")
                or observation_context.get("predicate") != claim_context.get("predicate")
                or observation_context.get("effective_tick") != claim_context.get("effective_tick")):
            return None
        if any((row.get("investigation") or {}).get("observation_id") == str(action.observation_id)
               and (row.get("investigation") or {}).get("claim_id") == str(action.claim_id)
               for row in rows):
            return None
        return "复核一条亲历观察与一条已有说法"

    if kind == "request_relationship_partnership_response":
        record = _record(view.get("own_relationship_partnerships"), "partnership_id", action.partnership_id)
        if record is None or not record.get("can_request_response") or record.get("status") != "pending":
            return None
        if record.get("current_proposal_author_id") != actor_id:
            return None
        return "请求对方自行决定是否回应伴侣关系提议"

    if kind == "request_safe_conduct_response":
        record = _record(view.get("own_safe_conduct_treaties"), "treaty_id", action.treaty_id)
        if record is None or not record.get("can_request_response") or record.get("status") != "pending" or record.get("expired"):
            return None
        if record.get("proposer_id") not in (None, actor_id) and not record.get("represents_proposer"):
            return None
        return "请求对方代表自行决定是否回应通行协定"

    if kind == "request_leadership_ballot_vote":
        record = _record(view.get("own_leadership_ballots"), "ballot_id", action.ballot_id)
        if record is None or record.get("status") != "open":
            return None
        if record.get("revision") != action.expected_ballot_revision:
            return None
        if not (record.get("is_incumbent") or record.get("is_vacancy_proposer")):
            return None
        if not any(row.get("voter_id") == str(action.voter_id) for row in record.get("waiting_voters") or ()):
            return None
        voter = next(row for row in record["waiting_voters"] if row.get("voter_id") == str(action.voter_id))
        return f"请求 {voter.get('name') or 'NPC 选民'} 独立决定票向"

    if kind == "disclose_relationship_partnership":
        record = _record(view.get("own_relationship_partnerships"), "partnership_id", action.partnership_id)
        if record is None or record.get("status") != "active" or record.get("revision") != action.expected_revision:
            return None
        option = next((row for row in view.get("relationship_disclosure_options", ())
                       if row.get("partnership_id") == str(action.partnership_id)
                       and row.get("expected_revision") == action.expected_revision), None)
        recipient = next((row for row in (option or {}).get("recipient_options", ())
                          if row.get("recipient_id") == str(action.recipient_id)), None)
        if option is None or recipient is None:
            return None
        return f"私下告知 {recipient.get('recipient_name') or '所选人物'} 本人的伴侣关系"

    if kind == "update_relationship_partnership_proposal":
        record = _record(view.get("own_relationship_partnerships"), "partnership_id", action.partnership_id)
        if record is None or record.get("status") != "pending" or record.get("revision") != action.expected_revision:
            return None
        if not record.get("can_revise" if action.operation == "revise" else "can_counter"):
            return None
        terms = "；".join(action.proposal_terms)
        return f"{('修改' if action.operation == 'revise' else '提出反提案')}伴侣关系条件：{terms}"

    catalog = {
        "receive_shipment": ("own_shipments", "shipment_id", "接收运单"),
        "resolve_private_gift": ("own_private_gifts", "gift_id", "赠与"),
        "resolve_combat_truce": ("own_combat_truces", "offer_id", "停战提议"),
        "resolve_relationship_invitation": ("own_relationship_invitations", "invitation_id", "关系邀约"),
        "take_job": ("local_work_postings", "posting_id", "申请入职"),
        "work_shift": ("own_work_assignments", "assignment_id", "完成一班工作"),
        "resign_job": ("own_work_assignments", "assignment_id", "辞去岗位"),
        "fulfill_return_promise": ("own_promises", "promise_id", "履行归还承诺"),
        "late_return_promise": ("own_promises", "promise_id", "补还逾期物资"),
        "release_return_promise": ("own_promises", "promise_id", "解除归还承诺"),
        "resolve_relationship_partnership": ("own_relationship_partnerships", "partnership_id", "伴侣关系"),
        "cast_leadership_ballot_vote": ("own_leadership_ballots", "ballot_id", "投票"),
        "close_leadership_ballot": ("own_leadership_ballots", "ballot_id", "结算表决"),
        "resolve_safe_conduct": ("own_safe_conduct_treaties", "treaty_id", "通行协定"),
    }
    group, key, label = catalog[kind]
    record = next((r for r in view.get(group, ()) if r.get(key) == str(getattr(action, key))), None)
    if record is None:
        return None
    if getattr(action, "expected_revision", record.get("revision")) != record.get("revision"):
        return None
    if group == "own_promises":
        available = {
            "fulfill_return_promise": record.get("status") == "active" and record.get("role") == "promisor",
            "release_return_promise": record.get("status") == "active" and record.get("role") == "promisee",
            "late_return_promise": record.get("can_return_late"),
        }
        if not available[kind]:
            return None
    if group == "own_leadership_ballots":
        if record["status"] != "open" or record["revision"] != action.expected_ballot_revision:
            return None
        if isinstance(action, CastLeadershipBallotVoteIntent):
            if not record["is_voter"] or record["own_vote"] is not None:
                return None
            label += " · " + {"yes": "赞成", "no": "反对", "abstain": "弃权"}[action.choice]
        elif not (record["is_incumbent"] or record.get("is_vacancy_proposer")):
            return None
    if group == "own_relationship_partnerships":
        if action.operation == "end":
            if record.get("status") != "active":
                return None
        elif not record.get(f"can_{action.operation}"):
            return None
    if group == "own_safe_conduct_treaties":
        allowed = {
            "ratify": record["represents_recipient"] and record["status"] == "pending",
            "decline": record["represents_recipient"] and record["status"] == "pending",
            "revoke": (record["represents_recipient"] or record["represents_proposer"]) and record["status"] == "active",
            "withdraw": record["represents_proposer"] and record["status"] in {"pending", "countered"},
            "counter": record["represents_recipient"] and record["status"] == "pending" and record.get("can_counter"),
            "accept_counter": record["represents_proposer"] and record["status"] == "countered",
        }
        if not allowed.get(action.operation) or record["expired"]:
            return None
    if kind == "receive_shipment" and not record.get("can_receive"):
        return None
    if kind == "work_shift" and not (record.get("work_shift") or {}).get("can_work_shift"):
        return None
    if kind == "resign_job" and record.get("ended_tick") is not None:
        return None
    if kind == "resolve_private_gift" and (
        not record.get(f"can_{action.operation}") or record.get("revision") != action.expected_revision
    ):
        return None
    if kind == "resolve_combat_truce" and (
        record.get("status") != "pending" or record.get("recipient_id") != actor_id
    ):
        return None
    if kind == "resolve_relationship_invitation":
        if action.operation == "end":
            if record.get("status") != "accepted":
                return None
        elif record.get("status") != "pending" or (
            record.get("proposer_id" if action.operation == "withdraw" else "invitee_id") != actor_id
        ):
            return None
    operation = getattr(action, "operation", None)
    verb = {"accept": "接受", "decline": "拒绝", "withdraw": "撤回", "end": "结束",
            "ratify": "批准", "revoke": "撤销", "accept_counter": "接受反提案", "counter": "提出反提案"}.get(operation, "")
    details = []
    for field in ("giver_id", "recipient_id", "proposer_id", "invitee_id", "employer_id",
                  "counterparty_id", "nominee_id", "partner_id", "from_place_id", "to_place_id"):
        other = record.get(field)
        name = view["entities"].get(other, {}).get("name") if other and other != actor_id else None
        if name and name not in details:
            details.append(name)
    if record.get("title"):
        details.append(record["title"])
    if record.get("resource_id"):
        details.append(f"{record.get('quantity', '')} {record['resource_id']}".strip())
    return f"{verb}{label}" + (f"（{'，'.join(details)}）" if details else "")
