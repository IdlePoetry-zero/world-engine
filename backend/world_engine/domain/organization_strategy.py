"""Typed, deterministic strategy reviews for autonomous organizations.

Strategies state a descriptive mission and a finite set of conditional goals.
They do not predict a narrative or create resources: a qualifying review may
move an existing reserve, administer an authored posting or vacancy, provide
registered local service, or deliver an optional skill-practice goal. Review
receipts are recomputed by the event reducer.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, model_validator

from .components import (
    DailyRoutineComponent,
    GoalCondition,
    GoalRecord,
    GovernanceComponent,
    InventoryComponent,
    NeedValue,
    NeedsComponent,
    OfficeRecord,
    PlaceComponent,
    ResourceName,
    ScheduledEventRecord,
    SkillsComponent,
)

if TYPE_CHECKING:
    from .models import WorldState

ORGANIZATION_STRATEGY_DIAGNOSTICS_POLICY = "organization_strategy_diagnostics_v1"
ORGANIZATION_ACTION_NEED_POLICY = "organization_action_need_solvent_v1"


ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID = "organization.strategy_review"
ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION = "1.0.0"
ORGANIZATION_STRATEGY_REVIEW_PHASE = "decision"
ORGANIZATION_STRATEGY_REVIEW_EVENT_TYPE = "core.organization_strategy_review_resolved.v1"

_ORGANIZATION_KINDS = frozenset({"organization", "polity", "government", "faction", "company"})
_MAX_REVIEWS = 100_000
_MAX_TICK = 2**63 - 1
_MAX_DECIMAL_SCALE = 6
_MAX_DECIMAL_INTEGER_DIGITS = 30


class StrategyModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        validate_assignment=True,
        allow_inf_nan=False,
    )


def _exact_decimal(value: object) -> Decimal:
    if isinstance(value, (bool, float)) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("strategy quantities and thresholds must be decimal strings or integers")
    try:
        result = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("strategy quantities and thresholds must be finite decimals") from exc
    if not result.is_finite():
        raise ValueError("strategy quantities and thresholds must be finite decimals")
    parts = result.as_tuple()
    digits = parts.digits
    exponent = parts.exponent
    digit_count = len(digits)
    while digit_count and digits[digit_count - 1] == 0:
        digit_count -= 1
        exponent += 1
    scale = max(0, -exponent)
    integer_digits = max(1, digit_count + exponent)
    if scale > _MAX_DECIMAL_SCALE or integer_digits > _MAX_DECIMAL_INTEGER_DIGITS:
        raise ValueError("strategy decimals support at most 30 integer and 6 fractional digits")
    return result


StrategyDecimal = Annotated[Decimal, BeforeValidator(_exact_decimal)]
StrategyReviewFeedback = Literal[
    "action_executed", "no_action", "no_previous_review", "organization_inactive",
    "no_current_authority", "no_conditions_met", "insufficient_resources", "action_unavailable",
]


class StrategyCondition(StrategyModel):
    """One current-state condition used to decide whether a goal applies."""

    condition_id: ResourceName
    kind: Literal[
        "account_balance_at_least",
        "account_balance_below",
        "organization_status_is",
        "active_member_count_at_least",
        "office_is_vacant",
        "work_posting_status_is",
        "local_service_demand_exists",
        "strategy_action_need_exists",
        "previous_review_action_feedback_is",
    ]
    account_id: UUID | None = None
    threshold: StrategyDecimal | None = None
    expected_status: str | None = Field(default=None, min_length=1, max_length=64)
    office_id: ResourceName | None = Field(default=None, exclude_if=lambda value: value is None)
    posting_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    region_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    service_site_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    resource_id: ResourceName | None = Field(default=None, exclude_if=lambda value: value is None)
    need_name: Literal["food", "water"] | None = Field(default=None, exclude_if=lambda value: value is None)
    maximum_recipient_stock: StrategyDecimal | None = Field(default=None, exclude_if=lambda value: value is None)
    expected_feedback: StrategyReviewFeedback | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def condition_shape_matches_kind(self) -> StrategyCondition:
        if self.kind in {"account_balance_at_least", "account_balance_below"}:
            if (self.account_id is None or self.threshold is None or self.threshold < 0
                or any(value is not None for value in (
                    self.expected_status, self.office_id, self.posting_id, self.region_id, self.service_site_id,
                    self.resource_id,
                    self.need_name, self.maximum_recipient_stock,
                ))):
                raise ValueError("account balance conditions require account_id and a nonnegative threshold only")
        elif self.kind == "organization_status_is":
            if (self.account_id is not None or self.threshold is not None or self.expected_status is None
                    or any(value is not None for value in (
                        self.office_id, self.posting_id, self.region_id, self.service_site_id, self.resource_id,
                        self.need_name, self.maximum_recipient_stock,
                    ))):
                raise ValueError("organization status conditions require expected_status only")
        elif self.kind == "active_member_count_at_least":
            if (
                self.account_id is not None
                or self.threshold is None
                or self.threshold < 0
                or self.threshold != self.threshold.to_integral_value()
                or self.expected_status is not None
                or self.office_id is not None
                or self.posting_id is not None
                or self.region_id is not None
                or self.service_site_id is not None
                or self.resource_id is not None
                or self.need_name is not None
                or self.maximum_recipient_stock is not None
            ):
                raise ValueError("active member count conditions require a nonnegative integer threshold only")
        elif self.kind == "office_is_vacant":
            if (self.account_id is not None or self.threshold is not None or self.expected_status is not None
                    or self.office_id is None or self.posting_id is not None or self.region_id is not None
                    or self.service_site_id is not None
                    or self.resource_id is not None or self.need_name is not None
                    or self.maximum_recipient_stock is not None):
                raise ValueError("office vacancy conditions require office_id only")
        elif self.kind == "work_posting_status_is":
            if (self.account_id is not None or self.threshold is not None or self.office_id is not None
                    or self.posting_id is None or self.expected_status not in {"open", "closed"}
                    or self.region_id is not None or self.service_site_id is not None
                    or self.resource_id is not None or self.need_name is not None
                    or self.maximum_recipient_stock is not None):
                raise ValueError("work posting status conditions require posting_id and an open/closed expected status")
        elif self.kind == "strategy_action_need_exists":
            if any(value is not None for value in (
                self.account_id, self.threshold, self.expected_status, self.office_id, self.posting_id,
                self.region_id, self.service_site_id, self.need_name, self.maximum_recipient_stock, self.expected_feedback,
            )):
                raise ValueError("strategy action need conditions may only select a resource")
        elif self.kind == "previous_review_action_feedback_is":
            if (self.expected_feedback is None or any(value is not None for value in (
                self.account_id, self.threshold, self.expected_status, self.office_id, self.posting_id,
                self.region_id, self.service_site_id, self.resource_id, self.need_name,
                self.maximum_recipient_stock,
            ))):
                raise ValueError("previous-review feedback conditions require expected_feedback only")
        elif (
            self.account_id is not None or self.threshold is not None or self.expected_status is not None
            or self.office_id is not None or self.posting_id is not None or self.region_id is None
            or self.resource_id is None or self.need_name is None or self.maximum_recipient_stock is None
            or self.maximum_recipient_stock <= 0
        ):
            raise ValueError("local service demand conditions require region, resource, need, and stock limit")
        return self


class StrategyTransferAction(StrategyModel):
    """A fixed, exact transfer between two accounts owned by one organization."""

    kind: Literal["transfer_resource"] = "transfer_resource"
    from_account_id: UUID
    to_account_id: UUID
    resource_id: ResourceName
    quantity: StrategyDecimal = Field(gt=Decimal("0"))
    source_reserve_floor: StrategyDecimal = Field(default=Decimal("0"), ge=Decimal("0"))

    @model_validator(mode="after")
    def distinct_transfer_accounts(self) -> StrategyTransferAction:
        if self.from_account_id == self.to_account_id:
            raise ValueError("a strategy transfer requires two different accounts")
        with localcontext() as context:
            context.prec = 80
            _exact_decimal(self.quantity + self.source_reserve_floor)
        return self


class StrategyOfficeAppointmentAction(StrategyModel):
    """Fill one registered vacant office from existing organization members."""

    kind: Literal["appoint_office_holder"] = "appoint_office_holder"
    office_id: ResourceName
    member_id: UUID
    required_office_authority_tag: ResourceName
    required_reserve_account_id: UUID
    minimum_reserve: StrategyDecimal = Field(gt=Decimal("0"))


class StrategyWorkPostingStatusAction(StrategyModel):
    """Open or close one employer-owned posting under a reserve threshold."""

    kind: Literal["set_work_posting_status"] = "set_work_posting_status"
    posting_id: UUID
    status: Literal["open", "closed"]
    required_reserve_account_id: UUID
    minimum_reserve: StrategyDecimal = Field(ge=Decimal("0"))


class StrategyWorkApplicationOfferAction(StrategyModel):
    """Deliver one optional application goal for a live employer-owned opening."""

    kind: Literal["offer_work_application"] = "offer_work_application"
    posting_id: UUID


class StrategyServiceProvisionAction(StrategyModel):
    """Deliver existing same-resource stock to a local person with a live need."""

    kind: Literal["provide_existing_supply"] = "provide_existing_supply"
    from_account_id: UUID
    resource_id: ResourceName
    quantity: StrategyDecimal = Field(gt=Decimal("0"))
    source_reserve_floor: StrategyDecimal = Field(default=Decimal("0"), ge=Decimal("0"))
    region_id: UUID
    service_site_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    need_name: Literal["food", "water"]
    maximum_recipient_stock: StrategyDecimal = Field(gt=Decimal("0"))

    @model_validator(mode="after")
    def service_amount_is_exact(self) -> StrategyServiceProvisionAction:
        with localcontext() as context:
            context.prec = 80
            _exact_decimal(self.quantity + self.source_reserve_floor)
        return self


class StrategySkillDevelopmentAction(StrategyModel):
    """Offer one optional practice session for a charter-registered skill gap."""

    kind: Literal["offer_skill_development"] = "offer_skill_development"
    capability_id: Literal["world.action.train.v1"] = "world.action.train.v1"
    skill_id: ResourceName
    mission_skill_floor: StrategyDecimal = Field(gt=Decimal("0"), le=Decimal("100"))
    practice_ticks: StrictInt = Field(gt=0, le=8 * 60 * 60)
    cooldown_ticks: StrictInt = Field(gt=0, le=_MAX_TICK)
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=1000)


StrategyAction = Annotated[
    StrategyTransferAction | StrategyOfficeAppointmentAction | StrategyWorkPostingStatusAction
    | StrategyWorkApplicationOfferAction | StrategyServiceProvisionAction | StrategySkillDevelopmentAction,
    Field(discriminator="kind"),
]


class OrganizationalStrategyGoal(StrategyModel):
    """A ranked goal that applies only when every typed condition is true."""

    goal_id: ResourceName
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    priority: StrictInt = Field(default=50, ge=0, le=100)
    conditions: tuple[StrategyCondition, ...] = Field(min_length=1, max_length=32)
    action: StrategyAction

    @model_validator(mode="after")
    def unique_conditions(self) -> OrganizationalStrategyGoal:
        ids = [condition.condition_id for condition in self.conditions]
        if len(ids) != len(set(ids)):
            raise ValueError("strategy goal condition IDs must be unique")
        return self


class OrganizationalStrategy(StrategyModel):
    """One organization’s recurring mission, review cadence, and goal set."""

    strategy_id: ResourceName
    organization_id: UUID
    mission: str = Field(min_length=1, max_length=2000)
    charter_clause_id: ResourceName
    authority_tag: ResourceName
    rules_version: Literal["organization_strategy.v1", "organization_strategy.v2", "organization_strategy.v3", "organization_strategy.v4"] = Field(
        default="organization_strategy.v1",
        exclude_if=lambda value: value == "organization_strategy.v1",
    )
    first_review_tick: Annotated[StrictInt, Field(ge=-(2**63), le=_MAX_TICK)]
    review_interval_ticks: Annotated[StrictInt, Field(gt=0, le=_MAX_TICK)]
    max_reviews: StrictInt = Field(default=_MAX_REVIEWS, ge=1, le=_MAX_REVIEWS)
    goals: tuple[OrganizationalStrategyGoal, ...] = Field(min_length=2, max_length=64)
    allow_current_leader: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def unique_goals(self) -> OrganizationalStrategy:
        ids = [goal.goal_id for goal in self.goals]
        if len(ids) != len(set(ids)):
            raise ValueError("strategy goal IDs must be unique")
        if self.first_review_tick + self.max_reviews * self.review_interval_ticks > _MAX_TICK:
            raise ValueError("the configured strategy review series exceeds the signed world-clock range")
        if self.rules_version == "organization_strategy.v1" and any(
            goal.action.kind != "transfer_resource" for goal in self.goals
        ):
            raise ValueError("organization strategy v1 only supports resource transfers")
        if self.rules_version == "organization_strategy.v2" and any(
            isinstance(goal.action, (StrategySkillDevelopmentAction, StrategyWorkApplicationOfferAction))
            for goal in self.goals
        ):
            raise ValueError("organization strategy v2 does not support registered opportunity offers")
        if self.rules_version != "organization_strategy.v4" and any(
            condition.kind == "previous_review_action_feedback_is"
            for goal in self.goals for condition in goal.conditions
        ):
            raise ValueError("previous-review feedback conditions require organization strategy v4")
        return self


class StrategyConditionEvaluation(StrategyModel):
    """The exact current value checked for one condition at formal review."""

    condition_id: ResourceName
    kind: Literal[
        "account_balance_at_least",
        "account_balance_below",
        "organization_status_is",
        "active_member_count_at_least",
        "office_is_vacant",
        "work_posting_status_is",
        "local_service_demand_exists",
        "strategy_action_need_exists",
        "previous_review_action_feedback_is",
    ]
    account_id: UUID | None = None
    threshold: StrategyDecimal | None = None
    expected_status: str | None = None
    observed_balance: StrategyDecimal | None = None
    observed_status: str | None = None
    observed_active_member_count: StrictInt | None = Field(default=None, ge=0)
    office_id: ResourceName | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_office_holder_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    posting_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_posting_status: Literal["open", "closed"] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    region_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    service_site_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    resource_id: ResourceName | None = Field(default=None, exclude_if=lambda value: value is None)
    need_name: Literal["food", "water"] | None = Field(default=None, exclude_if=lambda value: value is None)
    maximum_recipient_stock: StrategyDecimal | None = Field(default=None, exclude_if=lambda value: value is None)
    expected_feedback: StrategyReviewFeedback | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_previous_review_index: StrictInt | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)
    observed_previous_review_selected_goal_id: ResourceName | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_previous_review_reason: Literal[
        "action_executed", "organization_inactive", "no_current_authority", "no_conditions_met",
        "insufficient_resources", "action_unavailable",
    ] | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_previous_review_feedback: StrategyReviewFeedback | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_service_recipient_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_need_value: StrictInt | None = Field(default=None, ge=0, le=100, exclude_if=lambda value: value is None)
    observed_inventory_quantity: StrategyDecimal | None = Field(default=None, ge=Decimal("0"), exclude_if=lambda value: value is None)
    observed_active_paid_assignment_count: StrictInt | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    observed_next_shift_wage_total: StrategyDecimal | None = Field(default=None, ge=Decimal("0"), exclude_if=lambda value: value is None)
    satisfied: bool


class StrategyGoalEvaluation(StrategyModel):
    """Condition and funding evidence captured for one candidate goal."""

    goal_id: ResourceName
    action_kind: Literal[
        "transfer_resource", "appoint_office_holder", "set_work_posting_status",
        "offer_work_application", "provide_existing_supply", "offer_skill_development",
    ] = Field(
        default="transfer_resource",
        exclude_if=lambda value: value == "transfer_resource",
    )
    priority: StrictInt = Field(ge=0, le=100)
    conditions: tuple[StrategyConditionEvaluation, ...] = Field(min_length=1, max_length=32)
    conditions_satisfied: bool
    source_account_id: UUID | None = None
    observed_source_balance: StrategyDecimal | None = None
    required_source_balance: StrategyDecimal | None = None
    action_fundable: bool
    observed_opportunity_candidate_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    observed_opportunity_skill_level: StrategyDecimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), exclude_if=lambda value: value is None)
    observed_opportunity_trained_ticks: StrictInt | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def funding_evidence_matches_action(self) -> StrategyGoalEvaluation:
        has_source_evidence = any(value is not None for value in (
            self.source_account_id, self.observed_source_balance, self.required_source_balance,
        ))
        if self.action_kind in {"offer_skill_development", "offer_work_application"}:
            if has_source_evidence or self.action_fundable != (self.observed_opportunity_candidate_id is not None):
                raise ValueError("opportunity offers use a qualified recipient, not a treasury account")
            has_skill_state = (
                self.observed_opportunity_skill_level is not None
                and self.observed_opportunity_trained_ticks is not None
            )
            if self.action_kind == "offer_skill_development" and (
                (self.observed_opportunity_candidate_id is not None) != has_skill_state
            ):
                raise ValueError("skill-development offer evidence must include the candidate's registered skill state")
            if self.action_kind == "offer_work_application" and has_skill_state:
                raise ValueError("work application evidence does not carry skill practice state")
        elif (
            not has_source_evidence
            or self.source_account_id is None
            or self.observed_source_balance is None
            or self.required_source_balance is None
            or self.observed_opportunity_candidate_id is not None
            or self.observed_opportunity_skill_level is not None
            or self.observed_opportunity_trained_ticks is not None
        ):
            raise ValueError("resource-backed strategy actions require exact source-account evidence only")
        return self


class StrategyTransferReceipt(StrategyModel):
    """Actual before/after account balances for a successful internal transfer."""

    goal_id: ResourceName
    from_account_id: UUID
    to_account_id: UUID
    resource_id: ResourceName
    quantity: StrategyDecimal = Field(gt=Decimal("0"))
    source_balance_before: StrategyDecimal
    source_balance_after: StrategyDecimal
    target_balance_before: StrategyDecimal
    target_balance_after: StrategyDecimal


class StrategyOfficeAppointmentReceipt(StrategyModel):
    """Exact office vacancy and current member filled by a strategy review."""

    goal_id: ResourceName
    office_id: ResourceName
    required_office_authority_tag: ResourceName
    previous_holder_id: None = None
    member_id: UUID


class StrategyWorkPostingReceipt(StrategyModel):
    """Exact before/after status change on a registered local work posting."""

    goal_id: ResourceName
    posting_id: UUID
    previous_status: Literal["open", "closed"]
    resulting_status: Literal["open", "closed"]
    previous_revision: StrictInt = Field(ge=1)
    resulting_revision: StrictInt = Field(ge=2)


class StrategyServiceProvisionReceipt(StrategyModel):
    """Exact account, need, and inventory result of an actual local provision."""

    goal_id: ResourceName
    recipient_id: UUID
    from_account_id: UUID
    to_account_id: UUID
    resource_id: ResourceName
    need_name: Literal["food", "water"]
    service_site_id: UUID
    quantity: StrategyDecimal = Field(gt=Decimal("0"))
    recipient_need_value: StrictInt = Field(ge=0, le=100)
    recipient_need_critical_below: StrictInt = Field(ge=0, le=100)
    recipient_inventory_quantity_before: StrategyDecimal = Field(ge=Decimal("0"))
    recipient_inventory_lot_id: UUID
    source_inventory_quantity_before: StrategyDecimal = Field(ge=Decimal("0"))
    source_balance_before: StrategyDecimal
    source_balance_after: StrategyDecimal
    recipient_balance_before: StrategyDecimal
    recipient_balance_after: StrategyDecimal


class StrategySkillDevelopmentOfferReceipt(StrategyModel):
    """Delivery of one optional practice choice to a qualified organization member."""

    goal_id: ResourceName
    recipient_id: UUID
    capability_id: Literal["world.action.train.v1"] = "world.action.train.v1"
    skill_id: ResourceName
    mission_skill_floor: StrategyDecimal = Field(gt=Decimal("0"), le=Decimal("100"))
    skill_level_before: StrategyDecimal = Field(ge=Decimal("0"), le=Decimal("100"))
    trained_ticks_before: StrictInt = Field(ge=0)
    skill_revision_before: StrictInt = Field(ge=1)
    offered_goal: GoalRecord

    @model_validator(mode="after")
    def offer_matches_registered_gap(self) -> StrategySkillDevelopmentOfferReceipt:
        if (
            self.skill_level_before >= self.mission_skill_floor
            or self.offered_goal.owner_id != self.recipient_id
            or len(self.offered_goal.conditions) != 1
            or self.offered_goal.conditions[0].kind != "skill_practice_minimum"
            or self.offered_goal.conditions[0].subject_id != self.recipient_id
            or self.offered_goal.conditions[0].skill_id != self.skill_id
            or self.offered_goal.conditions[0].quantity is None
            or self.offered_goal.conditions[0].quantity <= self.trained_ticks_before
        ):
            raise ValueError("skill-development offer must name an active member with a real registered skill shortfall")
        return self


class StrategyWorkApplicationOfferReceipt(StrategyModel):
    """Delivery of one optional, posting-bound application choice to an eligible person."""

    goal_id: ResourceName
    posting_id: UUID
    recipient_id: UUID
    offered_goal: GoalRecord

    @model_validator(mode="after")
    def offer_matches_posting_and_recipient(self) -> StrategyWorkApplicationOfferReceipt:
        if (
            self.offered_goal.owner_id != self.recipient_id
            or len(self.offered_goal.conditions) != 1
            or self.offered_goal.conditions[0].kind != "npc_action_completed"
            or self.offered_goal.conditions[0].subject_id != self.recipient_id
            or self.offered_goal.conditions[0].capability_id != "world.action.take_job.v1"
            or self.offered_goal.conditions[0].argument_key != "posting_id"
            or self.offered_goal.conditions[0].argument_value != str(self.posting_id)
        ):
            raise ValueError("work-application offer must bind the recipient's choice to this exact posting")
        return self


def diagnose_strategy_goal_evaluation(evaluation: StrategyGoalEvaluation) -> dict[str, object]:
    """Explain the recorded business blockers without proposing or performing an action."""
    if not isinstance(evaluation, StrategyGoalEvaluation):
        raise TypeError("strategy diagnostics require a typed goal evaluation")
    unmet_conditions = [row.condition_id for row in evaluation.conditions if not row.satisfied]
    if unmet_conditions or not evaluation.conditions_satisfied:
        blocker = "conditions_unmet"
    elif evaluation.action_fundable:
        blocker = "ready"
    elif evaluation.action_kind in {"offer_skill_development", "offer_work_application"}:
        blocker = "eligible_candidate_unavailable"
    elif evaluation.observed_source_balance is None or evaluation.required_source_balance is None:
        blocker = "reserve_account_unavailable"
    elif evaluation.observed_source_balance < evaluation.required_source_balance:
        blocker = "reserve_below_required"
    else:
        blocker = "action_unavailable"
    return {
        "blocker": blocker,
        "unmet_condition_ids": unmet_conditions,
        "action_reachable": blocker == "ready",
    }


class OrganizationalStrategyReviewRecord(StrategyModel):
    """Latest formal review projection; the append-only event log retains history."""

    strategy_id: ResourceName
    organization_id: UUID
    review_index: StrictInt = Field(ge=1, le=_MAX_REVIEWS)
    reviewed_tick: Annotated[StrictInt, Field(ge=-(2**63), le=_MAX_TICK)]
    governance_revision: StrictInt | None = Field(default=None, ge=1)
    charter_clause_id: ResourceName
    charter_clause_present: bool
    authority_tag: ResourceName
    organization_authority_present: bool
    authorized_actor_id: UUID | None = None
    reason: Literal[
        "action_executed",
        "organization_inactive",
        "no_current_authority",
        "no_conditions_met",
        "insufficient_resources",
        "action_unavailable",
    ]
    goal_evaluations: tuple[StrategyGoalEvaluation, ...] = Field(min_length=2, max_length=64)
    selected_goal_id: ResourceName | None = None
    transfer: StrategyTransferReceipt | None = None
    office_appointment: StrategyOfficeAppointmentReceipt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    work_posting_change: StrategyWorkPostingReceipt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    service_provision: StrategyServiceProvisionReceipt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    skill_development_offer: StrategySkillDevelopmentOfferReceipt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    work_application_offer: StrategyWorkApplicationOfferReceipt | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def action_matches_review_reason(self) -> OrganizationalStrategyReviewRecord:
        if self.reason == "action_executed":
            if (self.selected_goal_id is None or self.authorized_actor_id is None
                    or sum(value is not None for value in (
                    self.transfer, self.office_appointment, self.work_posting_change, self.service_provision,
                    self.skill_development_offer, self.work_application_offer,
                    )) != 1):
                raise ValueError("an executed strategy review requires authority, a selected goal, and one action receipt")
            if self.transfer is not None and self.transfer.goal_id != self.selected_goal_id:
                raise ValueError("strategy review transfer must belong to its selected goal")
            if self.office_appointment is not None and self.office_appointment.goal_id != self.selected_goal_id:
                raise ValueError("strategy office appointment must belong to its selected goal")
            if self.work_posting_change is not None and self.work_posting_change.goal_id != self.selected_goal_id:
                raise ValueError("work posting change must belong to its selected goal")
            if self.service_provision is not None and self.service_provision.goal_id != self.selected_goal_id:
                raise ValueError("service provision must belong to its selected goal")
            if self.skill_development_offer is not None and self.skill_development_offer.goal_id != self.selected_goal_id:
                raise ValueError("skill-development offer must belong to its selected goal")
            if self.work_application_offer is not None and self.work_application_offer.goal_id != self.selected_goal_id:
                raise ValueError("work-application offer must belong to its selected goal")
        elif (self.selected_goal_id is not None or self.transfer is not None or self.office_appointment is not None
              or self.work_posting_change is not None or self.service_provision is not None
              or self.skill_development_offer is not None or self.work_application_offer is not None):
            raise ValueError("an abstaining strategy review cannot contain an action")
        if self.reason == "no_current_authority" and self.authorized_actor_id is not None:
            raise ValueError("a strategy review without current authority cannot record an authorized actor")
        return self


def organization_strategy_schedule_id(strategy: OrganizationalStrategy) -> UUID:
    """Return the stable schedule ID for a strategy profile."""

    if not isinstance(strategy, OrganizationalStrategy):
        raise ValueError("strategy schedule IDs require an OrganizationalStrategy profile")
    return uuid5(strategy.organization_id, f"organization.strategy_review.v1:{strategy.strategy_id}")


def organization_strategy_review_event_id(schedule_id: UUID, review_index: int) -> UUID:
    """Return a retry-stable event ID for one scheduled review occurrence."""

    if not isinstance(schedule_id, UUID) or type(review_index) is not int or not 1 <= review_index <= _MAX_REVIEWS:
        raise ValueError("strategy review event IDs require a schedule UUID and positive bounded review index")
    return uuid5(schedule_id, f"review.v1:{review_index}")


def _skill_development_opportunity_ref(organization_id: UUID, recipient_id: UUID, skill_id: str) -> UUID:
    return uuid5(organization_id, f"organization.skill_development.v1:{recipient_id}:{skill_id}")


def _find_skill_development_candidate(
    state: WorldState,
    strategy: OrganizationalStrategy,
    action: StrategySkillDevelopmentAction,
    governance: GovernanceComponent | None = None,
) -> tuple[object, object] | None:
    """Find one current member whose registered mission skill is below its floor.

    The whole active membership must lack a qualified member. A candidate who
    practiced recently or already has an unresolved offer is not re-notified.
    The skill and the mission floor are both registered content; this does not
    inspect private knowledge or infer an external crisis.
    """
    organization = state.entities.get(strategy.organization_id)
    if organization is None:
        return None
    if governance is None:
        raw = organization.components.get("governance")
        try:
            governance = GovernanceComponent.model_validate(raw) if raw is not None else None
        except Exception:
            return None
    if governance is None:
        return None

    members = []
    for member_id in sorted(governance.members, key=str):
        member = state.entities.get(member_id)
        if (
            member is None or member.kind not in {"character", "person"}
            or member.status != "active" or member.id == state.player_id
        ):
            continue
        try:
            skills = SkillsComponent.model_validate(member.components.get("skills", {}))
        except Exception:
            continue
        value = skills.skills.get(action.skill_id)
        if value is not None:
            members.append((member, value))

    if not members or any(value.level >= action.mission_skill_floor for _, value in members):
        return None

    candidates = []
    for member, value in members:
        if (
            value.last_practiced_tick is not None
            and (value.last_practiced_tick > state.current_tick
                 or state.current_tick - value.last_practiced_tick < action.cooldown_ticks)
        ):
            continue
        opportunity_ref = _skill_development_opportunity_ref(
            strategy.organization_id, member.id, action.skill_id,
        )
        earlier_offers = [
            goal for goal in state.goals
            if goal.owner_id == member.id and goal.counterpart_id == strategy.organization_id
            and any(
                condition.kind == "skill_practice_minimum" and condition.skill_id == action.skill_id
                for condition in goal.conditions
            )
            and opportunity_ref in goal.evidence_refs
        ]
        if any(
            goal.status == "active"
            and (goal.deadline is None or goal.deadline >= state.current_tick)
            for goal in earlier_offers
        ):
            continue
        last_offer_tick = max((goal.created_tick for goal in earlier_offers), default=None)
        if last_offer_tick is not None and (
            value.last_practiced_tick is None or value.last_practiced_tick <= last_offer_tick
        ):
            continue
        candidates.append((value.level, value.trained_ticks, str(member.id), member, value))
    if not candidates:
        return None
    _, _, _, member, value = min(candidates)
    return member, value


def _find_work_application_candidate(
    state: WorldState,
    action: StrategyWorkApplicationOfferAction,
) -> tuple[UUID, GoalRecord] | None:
    """Select one eligible person for the action's exact live local posting."""
    if not isinstance(action, StrategyWorkApplicationOfferAction):
        return None
    from .npc_personal_initiative import work_application_opportunity_for_posting

    return work_application_opportunity_for_posting(state, action.posting_id)


def build_skill_development_offer_goal(
    state: WorldState,
    strategy: OrganizationalStrategy,
    action: StrategySkillDevelopmentAction,
    *,
    review_index: int,
    member_id: UUID,
    trained_ticks_before: int,
) -> GoalRecord:
    """Build the exact optional planner goal recorded by a strategy review."""
    if type(review_index) is not int or not 1 <= review_index <= strategy.max_reviews:
        raise ValueError("skill-development goal IDs require a bounded strategy review index")
    opportunity_ref = _skill_development_opportunity_ref(
        strategy.organization_id, member_id, action.skill_id,
    )
    goal_id = uuid5(
        organization_strategy_schedule_id(strategy),
        f"skill-development-goal.v1:{review_index}:{opportunity_ref}",
    )
    if trained_ticks_before + action.practice_ticks > _MAX_TICK:
        raise ValueError("skill-development goal exceeds the registered skill practice range")
    return GoalRecord(
        id=goal_id,
        owner_id=member_id,
        counterpart_id=strategy.organization_id,
        title=action.title,
        description=(
            f"{action.description} Skill: {action.skill_id}. The registered mission floor is "
            f"{action.mission_skill_floor}; the current level is below it. This is an optional practice offer: "
            "choosing it is up to you, creates no appointment or work obligation, and reserves no resources."
        ),
        priority=48,
        deadline=min(_MAX_TICK, state.current_tick + action.cooldown_ticks),
        auto_complete=True,
        conditions=[GoalCondition(
            kind="skill_practice_minimum",
            subject_id=member_id,
            skill_id=action.skill_id,
            quantity=trained_ticks_before + action.practice_ticks,
        )],
        evidence_refs=[opportunity_ref],
        created_tick=state.current_tick,
        updated_tick=state.current_tick,
    )


def build_organization_strategy_schedule(strategy: OrganizationalStrategy) -> ScheduledEventRecord:
    """Build the finite, recurring formal review schedule for a profile."""

    return ScheduledEventRecord(
        id=organization_strategy_schedule_id(strategy),
        due_tick=strategy.first_review_tick,
        phase=ORGANIZATION_STRATEGY_REVIEW_PHASE,
        priority=0,
        handler_id=ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID,
        handler_version=ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION,
        repeat_ticks=strategy.review_interval_ticks,
        max_runs=strategy.max_reviews,
        payload={
            "organization_id": str(strategy.organization_id),
            "strategy_id": strategy.strategy_id,
        },
    )


def install_organizational_strategy(
    state: WorldState,
    strategy: OrganizationalStrategy,
) -> WorldState:
    """Install a strategy and its recurring schedule into a new world state.

    This is a world-genesis helper for pack integration. Runtime strategy
    changes remain event-based; callers should not use this to edit a live
    saved world.
    """

    if not isinstance(strategy, OrganizationalStrategy):
        raise ValueError("strategy installation requires an OrganizationalStrategy profile")
    if strategy.first_review_tick < state.current_tick:
        raise ValueError("the first strategy review cannot precede the initial world clock")
    if strategy.organization_id in state.organizational_strategies:
        raise ValueError("an organization can have only one autonomous strategy profile")
    schedule = build_organization_strategy_schedule(strategy)
    if any(row.id == schedule.id for row in state.scheduled_events):
        raise ValueError("the strategy review schedule ID is already in use")
    validate_strategy_profile_state(state, strategy)
    return state.model_copy(update={
        "organizational_strategies": {
            **state.organizational_strategies,
            strategy.organization_id: strategy,
        },
        "scheduled_events": [*state.scheduled_events, schedule],
    })


def validate_strategy_profile_state(state: WorldState, strategy: OrganizationalStrategy) -> None:
    """Validate the organization and exact holder accounts referenced by a profile."""

    organization = state.entities.get(strategy.organization_id)
    if organization is None or organization.kind not in _ORGANIZATION_KINDS:
        raise ValueError("strategy must reference an existing organization, polity, government, faction, or company")
    raw_governance = organization.components.get("governance")
    try:
        governance = GovernanceComponent.model_validate(raw_governance) if raw_governance is not None else None
    except Exception as exc:
        raise ValueError("strategy organization has an invalid governance component") from exc
    for goal in strategy.goals:
        action = goal.action
        if isinstance(action, StrategyTransferAction):
            source = state.resources.get(action.from_account_id)
            target = state.resources.get(action.to_account_id)
            if (
                source is None
                or target is None
                or source.owner_id != organization.id
                or target.owner_id != organization.id
                or source.account_type != "holder"
                or target.account_type != "holder"
                or source.resource_id != action.resource_id
                or target.resource_id != action.resource_id
            ):
                raise ValueError("strategy transfers require existing same-resource holder accounts owned by the organization")
        elif isinstance(action, StrategyOfficeAppointmentAction):
            reserve = state.resources.get(action.required_reserve_account_id)
            if reserve is None or reserve.owner_id != organization.id or reserve.account_type != "holder":
                raise ValueError("office appointments require a registered organization reserve account")
            member = state.entities.get(action.member_id)
            if (
                member is None
                or member.kind not in {"character", "person"}
            ):
                raise ValueError("office appointment profile must reference an existing person as its candidate")
        elif isinstance(action, StrategyWorkPostingStatusAction):
            reserve = state.resources.get(action.required_reserve_account_id)
            posting = next((row for row in state.work_postings if row.posting_id == action.posting_id), None)
            if (
                reserve is None
                or reserve.owner_id != organization.id
                or reserve.account_type != "holder"
                or posting is None
                or posting.employer_id != organization.id
            ):
                raise ValueError("work posting actions require an organization reserve and its registered posting")
        elif isinstance(action, StrategyWorkApplicationOfferAction):
            posting = next((row for row in state.work_postings if row.posting_id == action.posting_id), None)
            offer_conditions = [
                condition for condition in goal.conditions
                if condition.kind == "work_posting_status_is" and condition.posting_id == action.posting_id
            ]
            if (
                strategy.rules_version not in {"organization_strategy.v3", "organization_strategy.v4"}
                or posting is None
                or posting.employer_id != organization.id
                or len(offer_conditions) != 1
                or offer_conditions[0].expected_status != "open"
            ):
                raise ValueError("work-application offers require v3/v4 and an employer-owned open posting condition")
        elif isinstance(action, StrategyServiceProvisionAction):
            source = state.resources.get(action.from_account_id)
            region = state.entities.get(action.region_id)
            try:
                place = PlaceComponent.model_validate(region.components.get("place")) if region is not None else None
            except Exception as exc:
                raise ValueError("service provision action requires a typed local service region") from exc
            if (
                source is None
                or source.owner_id != organization.id
                or source.account_type != "holder"
                or source.resource_id != action.resource_id
                or region is None
                or region.kind not in {"place", "region"}
                or place is None
                or place.place_type != "region"
                or _registered_public_service_site_id(
                    state, organization, action.region_id,
                    service_site_id=action.service_site_id,
                    need_name=action.need_name,
                ) is None
            ):
                raise ValueError("service provisions require organization-held stock, a registered region, and an open local service site")
            from .needs import resource_matches_need

            if not resource_matches_need(state.metadata, action.resource_id, action.need_name):
                raise ValueError("service provision resource must match the world's registered need resource")
            demand_conditions = [condition for condition in goal.conditions
                                 if condition.kind == "local_service_demand_exists"]
            if len(demand_conditions) != 1:
                raise ValueError("service provision goals require exactly one live local demand condition")
            demand = demand_conditions[0]
            if (
                demand.region_id != action.region_id
                or demand.service_site_id != action.service_site_id
                or demand.resource_id != action.resource_id
                or demand.need_name != action.need_name
                or demand.maximum_recipient_stock != action.maximum_recipient_stock
            ):
                raise ValueError("service demand condition must exactly match its provision action")
        elif isinstance(action, StrategySkillDevelopmentAction):
            if strategy.rules_version not in {"organization_strategy.v3", "organization_strategy.v4"}:
                raise ValueError("registered skill-development offers require organization strategy v3 or v4")
            if any(condition.kind == "strategy_action_need_exists" for condition in goal.conditions):
                raise ValueError("skill-development offers cannot be gated on reserve-transfer demand")
        for condition in goal.conditions:
            if condition.kind == "previous_review_action_feedback_is" and strategy.rules_version != "organization_strategy.v4":
                raise ValueError("previous-review feedback conditions require organization strategy v4")
            if condition.kind == "strategy_action_need_exists":
                if not isinstance(action, StrategyTransferAction):
                    raise ValueError("strategy action need conditions may gate only reserve transfers")
                if condition.resource_id is not None and condition.resource_id != action.resource_id:
                    raise ValueError("strategy action need resources must match the gated transfer resource")
            if condition.account_id is None:
                if condition.kind == "work_posting_status_is" and not any(
                    row.posting_id == condition.posting_id and row.employer_id == organization.id
                    for row in state.work_postings
                ):
                    raise ValueError("work posting conditions must reference a registered posting owned by the organization")
                if condition.kind == "local_service_demand_exists":
                    from .needs import resource_matches_need

                    region = state.entities.get(condition.region_id)
                    try:
                        place = PlaceComponent.model_validate(region.components.get("place")) if region is not None else None
                    except Exception as exc:
                        raise ValueError("service demand condition requires a typed local region") from exc
                    if (
                        region is None
                        or region.kind not in {"place", "region"}
                        or place is None
                        or place.place_type != "region"
                        or not resource_matches_need(state.metadata, condition.resource_id, condition.need_name)
                        or condition.service_site_id is not None
                        and _registered_public_service_site_id(
                            state, organization, condition.region_id,
                            service_site_id=condition.service_site_id,
                            need_name=condition.need_name,
                        ) is None
                    ):
                        raise ValueError("service demand conditions must reference a registered region, service site, and need resource")
                continue
            account = state.resources.get(condition.account_id)
            if account is None or account.owner_id != organization.id or account.account_type != "holder":
                raise ValueError("strategy account conditions must reference existing holder accounts owned by the organization")


@dataclass(frozen=True)
class OrganizationalStrategyCurrentAssessment:
    """Read-only authority and actionability facts evaluated from today's state."""

    organization_active: bool
    governance: GovernanceComponent | None
    governance_revision: int | None
    charter_clause_present: bool
    organization_authority_present: bool
    authorized_actor_id: UUID | None
    goal_evaluations: tuple[StrategyGoalEvaluation, ...]


def evaluate_organizational_strategy_current_state(
    state: WorldState,
    strategy: OrganizationalStrategy,
) -> OrganizationalStrategyCurrentAssessment:
    """Evaluate current conditions and action availability without selecting or applying an action."""

    organization = state.entities.get(strategy.organization_id)
    governance: GovernanceComponent | None = None
    if organization is not None and organization.components.get("governance") is not None:
        try:
            governance = GovernanceComponent.model_validate(organization.components["governance"])
        except Exception as exc:
            raise ValueError("strategy organization has an invalid governance component") from exc

    governance_revision = governance.revision if governance is not None else None
    clause_present = governance is not None and strategy.charter_clause_id in governance.charter_clause_ids
    organization_authority_present = governance is not None and strategy.authority_tag in governance.authority_tags
    authorized_actor_id = _strategy_authorized_actor(state, strategy, governance) if governance is not None else None

    evaluations: list[StrategyGoalEvaluation] = []
    for goal in sorted(strategy.goals, key=lambda item: (-item.priority, item.goal_id)):
        condition_evaluations = tuple(
            _evaluate_strategy_condition(state, strategy, condition)
            for condition in goal.conditions
        )
        conditions_satisfied = all(condition.satisfied for condition in condition_evaluations)
        if isinstance(goal.action, StrategyTransferAction):
            source_account_id = goal.action.from_account_id
            source = state.resources.get(source_account_id)
            target = state.resources.get(goal.action.to_account_id)
            source_balance = source.balance if source is not None else Decimal("0")
            with localcontext() as context:
                context.prec = 80
                required_source_balance = goal.action.quantity + goal.action.source_reserve_floor
                action_fundable = source is not None and source_balance >= required_source_balance
                if action_fundable:
                    action_fundable = _strategy_transfer_inventory_is_available(
                        state, strategy.organization_id, goal.action,
                    )
                if action_fundable and target is not None:
                    try:
                        _exact_decimal(source_balance - goal.action.quantity)
                        _exact_decimal(target.balance + goal.action.quantity)
                    except ValueError:
                        action_fundable = False
                else:
                    action_fundable = False
            action_kind = "transfer_resource"
        elif isinstance(goal.action, StrategyOfficeAppointmentAction):
            source_account_id = goal.action.required_reserve_account_id
            source = state.resources.get(source_account_id)
            source_balance = source.balance if source is not None else Decimal("0")
            required_source_balance = goal.action.minimum_reserve
            action_fundable = (
                source is not None
                and source_balance >= required_source_balance
                and _office_appointment_is_available(state, goal.action, governance)
            )
            action_kind = "appoint_office_holder"
        elif isinstance(goal.action, StrategyWorkPostingStatusAction):
            source_account_id = goal.action.required_reserve_account_id
            source = state.resources.get(source_account_id)
            source_balance = source.balance if source is not None else Decimal("0")
            required_source_balance = goal.action.minimum_reserve
            action_fundable = (
                source is not None
                and source_balance >= required_source_balance
                and _work_posting_status_action_is_available(
                    state, strategy.organization_id, goal.action,
                )
            )
            action_kind = "set_work_posting_status"
        elif isinstance(goal.action, StrategyServiceProvisionAction):
            source_account_id = goal.action.from_account_id
            source = state.resources.get(source_account_id)
            source_balance = source.balance if source is not None else Decimal("0")
            with localcontext() as context:
                context.prec = 80
                required_source_balance = goal.action.quantity + goal.action.source_reserve_floor
            recipient = _find_local_service_recipient(
                state,
                organization_id=strategy.organization_id,
                authorized_actor_id=authorized_actor_id,
                region_id=goal.action.region_id,
                service_site_id=goal.action.service_site_id,
                resource_id=goal.action.resource_id,
                need_name=goal.action.need_name,
                maximum_recipient_stock=goal.action.maximum_recipient_stock,
            )
            action_fundable = _service_action_is_fundable(
                state, strategy.organization_id, goal.action, recipient,
                authorized_actor_id=authorized_actor_id,
            )
            action_kind = "provide_existing_supply"
        elif isinstance(goal.action, StrategySkillDevelopmentAction):
            candidate = _find_skill_development_candidate(
                state, strategy, goal.action, governance,
            )
            source_account_id = None
            source_balance = None
            required_source_balance = None
            action_fundable = candidate is not None
            action_kind = "offer_skill_development"
        else:
            candidate = _find_work_application_candidate(state, goal.action)
            source_account_id = None
            source_balance = None
            required_source_balance = None
            action_fundable = candidate is not None
            action_kind = "offer_work_application"
        evaluations.append(StrategyGoalEvaluation(
            goal_id=goal.goal_id,
            action_kind=action_kind,
            priority=goal.priority,
            conditions=condition_evaluations,
            conditions_satisfied=conditions_satisfied,
            source_account_id=source_account_id,
            observed_source_balance=source_balance,
            required_source_balance=required_source_balance,
            action_fundable=action_fundable,
            **({
                "observed_opportunity_candidate_id": candidate[0].id,
                "observed_opportunity_skill_level": candidate[1].level,
                "observed_opportunity_trained_ticks": candidate[1].trained_ticks,
            } if action_kind == "offer_skill_development" and candidate is not None else {
                "observed_opportunity_candidate_id": candidate[0],
            } if action_kind == "offer_work_application" and candidate is not None else {}),
        ))

    return OrganizationalStrategyCurrentAssessment(
        organization_active=organization is not None and organization.status == "active",
        governance=governance,
        governance_revision=governance_revision,
        charter_clause_present=clause_present,
        organization_authority_present=organization_authority_present,
        authorized_actor_id=authorized_actor_id,
        goal_evaluations=tuple(evaluations),
    )


def evaluate_organizational_strategy_review(
    state: WorldState,
    strategy: OrganizationalStrategy,
    review_index: int,
) -> OrganizationalStrategyReviewRecord:
    """Recompute live authority, conditions and the one permitted transfer."""

    if type(review_index) is not int or not 1 <= review_index <= strategy.max_reviews:
        raise ValueError("strategy review index is outside its configured finite series")
    expected_tick = strategy.first_review_tick + (review_index - 1) * strategy.review_interval_ticks
    if state.current_tick != expected_tick:
        raise ValueError("strategy reviews resolve only at their exact scheduled world-time boundary")

    organization = state.entities.get(strategy.organization_id)
    assessment = evaluate_organizational_strategy_current_state(state, strategy)
    governance = assessment.governance
    governance_revision = assessment.governance_revision
    clause_present = assessment.charter_clause_present
    organization_authority_present = assessment.organization_authority_present
    authorized_actor_id = assessment.authorized_actor_id
    evaluations = list(assessment.goal_evaluations)

    reason: Literal[
        "action_executed",
        "organization_inactive",
        "no_current_authority",
        "no_conditions_met",
        "insufficient_resources",
        "action_unavailable",
    ]
    selected_goal_id: str | None = None
    receipt: StrategyTransferReceipt | None = None
    office_appointment: StrategyOfficeAppointmentReceipt | None = None
    work_posting_change: StrategyWorkPostingReceipt | None = None
    service_provision: StrategyServiceProvisionReceipt | None = None
    skill_development_offer: StrategySkillDevelopmentOfferReceipt | None = None
    work_application_offer: StrategyWorkApplicationOfferReceipt | None = None
    if organization is None or organization.status != "active":
        reason = "organization_inactive"
        authorized_actor_id = None
    elif not clause_present or not organization_authority_present or authorized_actor_id is None:
        reason = "no_current_authority"
        authorized_actor_id = None
    else:
        evaluated_by_goal = {item.goal_id: item for item in evaluations}
        eligible = [
            goal for goal in sorted(strategy.goals, key=lambda item: (-item.priority, item.goal_id))
            if evaluated_by_goal[goal.goal_id].conditions_satisfied
        ]
        funded = [goal for goal in eligible if evaluated_by_goal[goal.goal_id].action_fundable]
        if not eligible:
            reason = "no_conditions_met"
        elif not funded:
            source_fundable = any(
                evaluated_by_goal[goal.goal_id].observed_source_balance is not None
                and evaluated_by_goal[goal.goal_id].required_source_balance is not None
                and evaluated_by_goal[goal.goal_id].observed_source_balance
                >= evaluated_by_goal[goal.goal_id].required_source_balance
                for goal in eligible
            )
            nonresource_action_unavailable = any(
                evaluated_by_goal[goal.goal_id].action_kind in {
                    "offer_skill_development", "offer_work_application",
                }
                and not evaluated_by_goal[goal.goal_id].action_fundable
                for goal in eligible
            )
            reason = (
                "action_unavailable" if source_fundable or nonresource_action_unavailable
                else "insufficient_resources"
            )
        else:
            chosen = funded[0]
            selected_goal_id = chosen.goal_id
            if isinstance(chosen.action, StrategyTransferAction):
                source = state.resources[chosen.action.from_account_id]
                target = state.resources[chosen.action.to_account_id]
                quantity = chosen.action.quantity
                with localcontext() as context:
                    context.prec = 80
                    source_after = source.balance - quantity
                    target_after = target.balance + quantity
                try:
                    _exact_decimal(source_after)
                    _exact_decimal(target_after)
                except ValueError:
                    return OrganizationalStrategyReviewRecord(
                        strategy_id=strategy.strategy_id,
                        organization_id=strategy.organization_id,
                        review_index=review_index,
                        reviewed_tick=state.current_tick,
                        governance_revision=governance_revision,
                        charter_clause_id=strategy.charter_clause_id,
                        charter_clause_present=clause_present,
                        authority_tag=strategy.authority_tag,
                        organization_authority_present=organization_authority_present,
                        authorized_actor_id=authorized_actor_id,
                        reason="action_unavailable",
                        goal_evaluations=tuple(evaluations),
                    )
                receipt = StrategyTransferReceipt(
                    goal_id=chosen.goal_id,
                    from_account_id=chosen.action.from_account_id,
                    to_account_id=chosen.action.to_account_id,
                    resource_id=chosen.action.resource_id,
                    quantity=quantity,
                    source_balance_before=source.balance,
                    source_balance_after=source_after,
                    target_balance_before=target.balance,
                    target_balance_after=target_after,
                )
            elif isinstance(chosen.action, StrategyOfficeAppointmentAction):
                office_appointment = StrategyOfficeAppointmentReceipt(
                    goal_id=chosen.goal_id,
                    office_id=chosen.action.office_id,
                    required_office_authority_tag=chosen.action.required_office_authority_tag,
                    member_id=chosen.action.member_id,
                )
            elif isinstance(chosen.action, StrategyWorkPostingStatusAction):
                posting = next(row for row in state.work_postings if row.posting_id == chosen.action.posting_id)
                work_posting_change = StrategyWorkPostingReceipt(
                    goal_id=chosen.goal_id,
                    posting_id=posting.posting_id,
                    previous_status=posting.status,
                    resulting_status=chosen.action.status,
                    previous_revision=posting.revision,
                    resulting_revision=posting.revision + 1,
                )
            elif isinstance(chosen.action, StrategyServiceProvisionAction):
                recipient = _find_local_service_recipient(
                    state,
                    organization_id=strategy.organization_id,
                    authorized_actor_id=authorized_actor_id,
                    region_id=chosen.action.region_id,
                    service_site_id=chosen.action.service_site_id,
                    resource_id=chosen.action.resource_id,
                    need_name=chosen.action.need_name,
                    maximum_recipient_stock=chosen.action.maximum_recipient_stock,
                )
                if recipient is None:
                    return _action_unavailable_review(
                        strategy, review_index, governance_revision, clause_present,
                        organization_authority_present, authorized_actor_id, evaluations,
                    )
                recipient_entity, recipient_account, need, inventory_quantity = recipient
                source = state.resources[chosen.action.from_account_id]
                source_inventory_quantity = _service_source_inventory_quantity(
                    state, strategy.organization_id, chosen.action.from_account_id, chosen.action.resource_id,
                )
                service_lot_id = uuid5(
                    organization_strategy_schedule_id(strategy),
                    f"service-provision-lot.v1:{review_index}:{recipient_entity.id}",
                )
                service_provision = StrategyServiceProvisionReceipt(
                    goal_id=chosen.goal_id,
                    recipient_id=recipient_entity.id,
                    from_account_id=chosen.action.from_account_id,
                    to_account_id=recipient_account[0],
                    resource_id=chosen.action.resource_id,
                    need_name=chosen.action.need_name,
                    service_site_id=chosen.action.service_site_id or _registered_public_service_site_id(
                        state,
                        state.entities[strategy.organization_id],
                        chosen.action.region_id,
                        need_name=chosen.action.need_name,
                    ),
                    quantity=chosen.action.quantity,
                    recipient_need_value=need.value,
                    recipient_need_critical_below=need.critical_below,
                    recipient_inventory_quantity_before=inventory_quantity,
                    recipient_inventory_lot_id=service_lot_id,
                    source_inventory_quantity_before=source_inventory_quantity,
                    source_balance_before=source.balance,
                    source_balance_after=source.balance - chosen.action.quantity,
                    recipient_balance_before=recipient_account[1].balance,
                    recipient_balance_after=recipient_account[1].balance + chosen.action.quantity,
                )
            elif isinstance(chosen.action, StrategySkillDevelopmentAction):
                candidate = _find_skill_development_candidate(
                    state, strategy, chosen.action, governance,
                )
                if candidate is None:
                    return _action_unavailable_review(
                        strategy, review_index, governance_revision, clause_present,
                        organization_authority_present, authorized_actor_id, evaluations,
                    )
                member, skill = candidate
                try:
                    skills = SkillsComponent.model_validate(member.components.get("skills", {}))
                except Exception:
                    return _action_unavailable_review(
                        strategy, review_index, governance_revision, clause_present,
                        organization_authority_present, authorized_actor_id, evaluations,
                    )
                offered_goal = build_skill_development_offer_goal(
                    state, strategy, chosen.action, review_index=review_index,
                    member_id=member.id, trained_ticks_before=skill.trained_ticks,
                )
                skill_development_offer = StrategySkillDevelopmentOfferReceipt(
                    goal_id=chosen.goal_id,
                    recipient_id=member.id,
                    skill_id=chosen.action.skill_id,
                    mission_skill_floor=chosen.action.mission_skill_floor,
                    skill_level_before=skill.level,
                    trained_ticks_before=skill.trained_ticks,
                    skill_revision_before=skills.revision,
                    offered_goal=offered_goal,
                )
            else:
                candidate = _find_work_application_candidate(state, chosen.action)
                if candidate is None:
                    return _action_unavailable_review(
                        strategy, review_index, governance_revision, clause_present,
                        organization_authority_present, authorized_actor_id, evaluations,
                    )
                recipient_id, offered_goal = candidate
                work_application_offer = StrategyWorkApplicationOfferReceipt(
                    goal_id=chosen.goal_id,
                    posting_id=chosen.action.posting_id,
                    recipient_id=recipient_id,
                    offered_goal=offered_goal,
                )
            reason = "action_executed"

    return OrganizationalStrategyReviewRecord(
        strategy_id=strategy.strategy_id,
        organization_id=strategy.organization_id,
        review_index=review_index,
        reviewed_tick=state.current_tick,
        governance_revision=governance_revision,
        charter_clause_id=strategy.charter_clause_id,
        charter_clause_present=clause_present,
        authority_tag=strategy.authority_tag,
        organization_authority_present=organization_authority_present,
        authorized_actor_id=authorized_actor_id,
        reason=reason,
        goal_evaluations=tuple(evaluations),
        selected_goal_id=selected_goal_id,
        transfer=receipt,
        office_appointment=office_appointment,
        work_posting_change=work_posting_change,
        service_provision=service_provision,
        skill_development_offer=skill_development_offer,
        work_application_offer=work_application_offer,
    )


def _strategy_authorized_actor(
    state: WorldState,
    strategy: OrganizationalStrategy,
    governance: GovernanceComponent,
) -> UUID | None:
    if (
        strategy.authority_tag not in governance.authority_tags
        or strategy.charter_clause_id not in governance.charter_clause_ids
    ):
        return None
    offices = {
        office.holder_id
        for office in governance.offices
        if office.holder_id is not None and strategy.authority_tag in office.authority
    }
    if strategy.allow_current_leader and governance.leader_id is not None:
        offices.add(governance.leader_id)
    candidate_ids = sorted(offices, key=str)
    for candidate_id in candidate_ids:
        if candidate_id not in governance.members:
            continue
        candidate = state.entities.get(candidate_id)
        if candidate is not None and candidate.kind in {"character", "person"} and candidate.status == "active":
            return candidate_id
    return None


def _evaluate_strategy_condition(
    state: WorldState,
    strategy: OrganizationalStrategy,
    condition: StrategyCondition,
) -> StrategyConditionEvaluation:
    common = {
        "condition_id": condition.condition_id,
        "kind": condition.kind,
        "account_id": condition.account_id,
        "threshold": condition.threshold,
        "expected_status": condition.expected_status,
        "office_id": condition.office_id,
        "posting_id": condition.posting_id,
        "region_id": condition.region_id,
        "service_site_id": condition.service_site_id,
        "resource_id": condition.resource_id,
        "need_name": condition.need_name,
        "maximum_recipient_stock": condition.maximum_recipient_stock,
        "expected_feedback": condition.expected_feedback,
    }
    if condition.kind == "previous_review_action_feedback_is":
        previous_raw = state.organizational_strategy_reviews.get(strategy.organization_id)
        previous = (
            OrganizationalStrategyReviewRecord.model_validate(previous_raw.model_dump(mode="python"))
            if previous_raw is not None else None
        )
        if previous is None:
            feedback: StrategyReviewFeedback = "no_previous_review"
        elif previous.reason == "action_executed":
            feedback = "action_executed"
        elif condition.expected_feedback in {"no_action", "action_executed", "no_previous_review"}:
            # Keep the original v4 aggregate feedback values stable. A rule
            # must opt into a concrete review reason to observe that detail.
            feedback = "no_action"
        else:
            feedback = previous.reason
        return StrategyConditionEvaluation(
            **common,
            observed_previous_review_index=previous.review_index if previous is not None else None,
            observed_previous_review_selected_goal_id=previous.selected_goal_id if previous is not None else None,
            observed_previous_review_reason=previous.reason if previous is not None else None,
            observed_previous_review_feedback=feedback,
            satisfied=feedback == condition.expected_feedback,
        )
    if condition.kind in {"account_balance_at_least", "account_balance_below"}:
        account = state.resources.get(condition.account_id)
        observed_balance = account.balance if account is not None else None
        met = False
        if observed_balance is not None and condition.threshold is not None:
            met = (
                observed_balance >= condition.threshold
                if condition.kind == "account_balance_at_least"
                else observed_balance < condition.threshold
            )
        return StrategyConditionEvaluation(**common, observed_balance=observed_balance, satisfied=met)
    organization = state.entities.get(strategy.organization_id)
    if condition.kind == "organization_status_is":
        observed_status = organization.status if organization is not None else None
        return StrategyConditionEvaluation(
            **common,
            observed_status=observed_status,
            satisfied=observed_status == condition.expected_status,
        )
    governance = None
    if organization is not None and organization.components.get("governance") is not None:
        try:
            governance = GovernanceComponent.model_validate(organization.components["governance"])
        except Exception:
            governance = None
    if condition.kind == "office_is_vacant":
        office = next(
            (row for row in governance.offices if row.office_id == condition.office_id),
            None,
        ) if governance is not None else None
        return StrategyConditionEvaluation(
            **common,
            observed_office_holder_id=office.holder_id if office is not None else None,
            satisfied=office is not None and office.holder_id is None,
        )
    if condition.kind == "work_posting_status_is":
        posting = next(
            (row for row in state.work_postings if row.posting_id == condition.posting_id),
            None,
        )
        return StrategyConditionEvaluation(
            **common,
            observed_posting_status=posting.status if posting is not None else None,
            satisfied=posting is not None and posting.status == condition.expected_status,
        )
    if condition.kind == "local_service_demand_exists":
        recipient = _find_local_service_recipient(
            state,
            organization_id=strategy.organization_id,
            authorized_actor_id=(
                _strategy_authorized_actor(state, strategy, governance)
                if governance is not None else None
            ),
            region_id=condition.region_id,
            service_site_id=condition.service_site_id,
            resource_id=condition.resource_id,
            need_name=condition.need_name,
            maximum_recipient_stock=condition.maximum_recipient_stock,
        )
        if recipient is None:
            return StrategyConditionEvaluation(**common, satisfied=False)
        recipient_entity, account, need, inventory_quantity = recipient
        return StrategyConditionEvaluation(
            **common,
            observed_service_recipient_id=recipient_entity.id,
            observed_need_value=need.value,
            observed_inventory_quantity=inventory_quantity,
            observed_balance=account[1].balance,
            satisfied=True,
        )
    if condition.kind == "strategy_action_need_exists":
        paid_assignment_count, wage_total = _organization_paid_work_need(
            state,
            strategy.organization_id,
            condition.resource_id,
        )
        solvent_need_policy = state.metadata.get(ORGANIZATION_ACTION_NEED_POLICY) is True
        action_need_exists = (
            _strategy_action_funding_need_exists(state, strategy, resource_id=condition.resource_id)
            if solvent_need_policy
            else _strategy_action_need_exists(state, strategy, resource_id=condition.resource_id)
        )
        paid_work_need_exists = (
            _organization_paid_work_shortfall_exists(state, strategy, condition.resource_id, wage_total)
            if solvent_need_policy
            else paid_assignment_count > 0
        )
        return StrategyConditionEvaluation(
            **common,
            observed_active_paid_assignment_count=paid_assignment_count,
            observed_next_shift_wage_total=wage_total if paid_assignment_count else None,
            satisfied=action_need_exists or paid_work_need_exists,
        )
    count = 0
    if governance is not None:
        count = sum(
            1
            for member_id in governance.members
            if (member := state.entities.get(member_id)) is not None
            and member.kind in {"character", "person"}
            and member.status == "active"
        )
    threshold = condition.threshold or Decimal("0")
    return StrategyConditionEvaluation(
        **common,
        observed_active_member_count=count,
        satisfied=Decimal(count) >= threshold,
    )


def _office_appointment_is_available(
    state: WorldState,
    action: StrategyOfficeAppointmentAction,
    governance: GovernanceComponent | None,
) -> bool:
    if governance is None:
        return False
    office = next((row for row in governance.offices if row.office_id == action.office_id), None)
    member = state.entities.get(action.member_id)
    return bool(
        office is not None
        and office.holder_id is None
        and action.required_office_authority_tag in office.authority
        and action.required_office_authority_tag in governance.authority_tags
        and action.member_id in governance.members
        and member is not None
        and member.kind in {"character", "person"}
        and member.status == "active"
    )


def _work_posting_status_action_is_available(
    state: WorldState,
    organization_id: UUID,
    action: StrategyWorkPostingStatusAction,
) -> bool:
    posting = next((row for row in state.work_postings if row.posting_id == action.posting_id), None)
    reserve = state.resources.get(action.required_reserve_account_id)
    return bool(
        posting is not None
        and posting.employer_id == organization_id
        and posting.status != action.status
        and posting.revision < 2**63 - 1
        and state.current_tick >= posting.valid_from_tick
        and (posting.valid_until_tick is None or state.current_tick < posting.valid_until_tick)
        and reserve is not None
        and reserve.owner_id == organization_id
        and reserve.account_type == "holder"
        and reserve.balance >= action.minimum_reserve
    )


def _service_source_inventory_quantity(
    state: WorldState,
    organization_id: UUID,
    account_id: UUID,
    resource_id: str,
) -> Decimal:
    organization = state.entities.get(organization_id)
    if organization is None:
        return Decimal("0")
    try:
        inventory = InventoryComponent.model_validate(organization.components.get("inventory"))
    except Exception:
        return Decimal("0")
    return sum(
        (lot.quantity for lot in inventory.lots
         if lot.account_id == account_id
         and lot.resource_id == resource_id
         and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)),
        Decimal("0"),
    )


def _strategy_transfer_inventory_is_available(
    state: WorldState,
    organization_id: UUID,
    action: StrategyTransferAction,
) -> bool:
    organization = state.entities.get(organization_id)
    if organization is None:
        return False
    try:
        inventory = InventoryComponent.model_validate(organization.components.get("inventory", {}))
    except Exception:
        return False
    tracked_lots = [
        lot for lot in inventory.lots
        if lot.account_id == action.from_account_id
        and lot.resource_id == action.resource_id
        and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)
    ]
    if not tracked_lots:
        return True
    return sum((lot.quantity for lot in tracked_lots), Decimal("0")) >= action.quantity


def _service_action_is_fundable(
    state: WorldState,
    organization_id: UUID,
    action: StrategyServiceProvisionAction,
    recipient: tuple[object, tuple[UUID, object], NeedValue, Decimal] | None = None,
    *,
    authorized_actor_id: UUID | None = None,
) -> bool:
    source = state.resources.get(action.from_account_id)
    target = recipient or _find_local_service_recipient(
        state,
        organization_id=organization_id,
        authorized_actor_id=authorized_actor_id,
        region_id=action.region_id,
        service_site_id=action.service_site_id,
        resource_id=action.resource_id,
        need_name=action.need_name,
        maximum_recipient_stock=action.maximum_recipient_stock,
    )
    if (
        source is None
        or source.owner_id != organization_id
        or source.account_type != "holder"
        or source.resource_id != action.resource_id
        or source.balance < action.quantity + action.source_reserve_floor
        or _service_source_inventory_quantity(
            state, organization_id, action.from_account_id, action.resource_id,
        ) < action.quantity
        or target is None
    ):
        return False
    recipient_account = target[1][1]
    try:
        with localcontext() as context:
            context.prec = 80
            _exact_decimal(source.balance - action.quantity)
            _exact_decimal(recipient_account.balance + action.quantity)
    except ValueError:
        return False
    return True


def _strategy_action_need_exists(
    state: WorldState,
    strategy: OrganizationalStrategy,
    *,
    resource_id: str | None = None,
) -> bool:
    """Check for a funded, current non-reserve action for one exact resource."""

    organization = state.entities.get(strategy.organization_id)
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance")) if organization else None
    except Exception:
        return False
    authorized_actor_id = _strategy_authorized_actor(state, strategy, governance) if governance is not None else None
    for goal in strategy.goals:
        action = goal.action
        if isinstance(action, StrategyTransferAction):
            continue
        if not all(_evaluate_strategy_condition(state, strategy, condition).satisfied for condition in goal.conditions):
            continue
        if isinstance(action, StrategyOfficeAppointmentAction):
            reserve = state.resources.get(action.required_reserve_account_id)
            if (
                reserve is not None
                and (resource_id is None or reserve.resource_id == resource_id)
                and reserve.balance >= action.minimum_reserve
                and _office_appointment_is_available(state, action, governance)
            ):
                return True
        elif isinstance(action, StrategyWorkPostingStatusAction):
            reserve = state.resources.get(action.required_reserve_account_id)
            if (
                reserve is not None
                and (resource_id is None or reserve.resource_id == resource_id)
                and reserve.balance >= action.minimum_reserve
                and _work_posting_status_action_is_available(state, strategy.organization_id, action)
            ):
                return True
        elif isinstance(action, StrategyServiceProvisionAction) and (
            (resource_id is None or (
                state.resources.get(action.from_account_id) is not None
                and state.resources[action.from_account_id].resource_id == resource_id
            ))
            and _service_action_is_fundable(
                state, strategy.organization_id, action,
                authorized_actor_id=authorized_actor_id,
            )
        ):
            return True
    return False


def _strategy_action_funding_need_exists(
    state: WorldState,
    strategy: OrganizationalStrategy,
    *,
    resource_id: str | None = None,
) -> bool:
    """Find an underfunded, otherwise executable paid action with a real top-up path."""

    organization = state.entities.get(strategy.organization_id)
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance")) if organization else None
    except Exception:
        return False
    authorized_actor_id = _strategy_authorized_actor(state, strategy, governance) if governance is not None else None
    for goal in strategy.goals:
        action = goal.action
        if isinstance(action, StrategyOfficeAppointmentAction):
            account_id, required = action.required_reserve_account_id, action.minimum_reserve
        elif isinstance(action, StrategyWorkPostingStatusAction):
            account_id, required = action.required_reserve_account_id, action.minimum_reserve
        elif isinstance(action, StrategyServiceProvisionAction):
            account_id = action.from_account_id
            required = action.quantity + action.source_reserve_floor
        else:
            # Work application, skill offers, reserve moves and other free actions
            # are not a reason to transfer funds.
            continue
        account = state.resources.get(account_id)
        if (
            account is None
            or account.owner_id != strategy.organization_id
            or account.account_type != "holder"
            or account.resource_id != getattr(action, "resource_id", account.resource_id)
            or (resource_id is not None and account.resource_id != resource_id)
            or account.balance >= required
            or required <= 0
            or not _strategy_transfer_can_fund_account(
                state, strategy, account_id=account_id, resource_id=account.resource_id,
            )
        ):
            continue
        if not all(
            condition.kind == "account_balance_at_least"
            and condition.account_id == account_id
            and condition.threshold is not None
            and condition.threshold <= required
            or _evaluate_strategy_condition(state, strategy, condition).satisfied
            for condition in goal.conditions
        ):
            continue
        funded_account = account.model_copy(update={"balance": required})
        funded_state = state.model_copy(update={
            "resources": state.resources | {account_id: funded_account},
        })
        if isinstance(action, StrategyOfficeAppointmentAction):
            available = _office_appointment_is_available(funded_state, action, governance)
        elif isinstance(action, StrategyWorkPostingStatusAction):
            available = _work_posting_status_action_is_available(
                funded_state, strategy.organization_id, action,
            )
        else:
            available = _service_action_is_fundable(
                funded_state, strategy.organization_id, action,
                authorized_actor_id=authorized_actor_id,
            )
        if available:
            return True
    return False


def _strategy_transfer_can_fund_account(
    state: WorldState,
    strategy: OrganizationalStrategy,
    *,
    account_id: UUID,
    resource_id: str,
) -> bool:
    """Require a currently executable, resource-matched transfer to the short account."""

    for goal in strategy.goals:
        action = goal.action
        if not isinstance(action, StrategyTransferAction) or action.to_account_id != account_id:
            continue
        source = state.resources.get(action.from_account_id)
        target = state.resources.get(action.to_account_id)
        if (
            action.resource_id != resource_id
            or source is None
            or target is None
            or source.owner_id != strategy.organization_id
            or source.account_type != "holder"
            or source.resource_id != resource_id
            or source.balance < action.quantity + action.source_reserve_floor
            or not _strategy_transfer_inventory_is_available(state, strategy.organization_id, action)
        ):
            continue
        transfer_conditions = (
            condition for condition in goal.conditions
            if condition.kind != "strategy_action_need_exists"
        )
        if not all(_evaluate_strategy_condition(state, strategy, condition).satisfied for condition in transfer_conditions):
            continue
        try:
            _exact_decimal(source.balance - action.quantity)
            _exact_decimal(target.balance + action.quantity)
        except ValueError:
            continue
        return True
    return False


def _organization_paid_work_shortfall_exists(
    state: WorldState,
    strategy: OrganizationalStrategy,
    resource_id: str | None,
    wage_total: Decimal,
) -> bool:
    if resource_id is None or wage_total <= 0:
        return False
    organization_id = strategy.organization_id
    organization = state.entities.get(organization_id)
    if organization is None:
        return False
    try:
        from .components import TreasuryComponent
        treasury = TreasuryComponent.model_validate(organization.components.get("treasury"))
    except Exception:
        return False
    account_id = treasury.accounts.get(resource_id)
    account = state.resources.get(account_id) if account_id is not None else None
    return bool(
        account is not None
        and account.owner_id == organization_id
        and account.account_type == "holder"
        and account.resource_id == resource_id
        and account.balance < wage_total
        and _strategy_transfer_can_fund_account(
            state, strategy, account_id=account_id, resource_id=resource_id,
        )
    )


def _organization_paid_work_need(
    state: WorldState,
    organization_id: UUID,
    resource_id: str | None,
) -> tuple[int, Decimal]:
    """Return paid assignments with an authored next shift in the selected resource.

    An open vacancy alone is not an operating cost. This requires an active
    employee, the employer's still-open posting, registered wage terms, and a
    current attendance or recurring daily work window at the posted workplace.
    The returned total is the exact wage exposure for those next shifts.
    """

    if resource_id is None:
        return 0, Decimal("0")
    organization = state.entities.get(organization_id)
    if organization is None or organization.status != "active":
        return 0, Decimal("0")
    try:
        from .work_shift import WorkShiftError, registered_work_shift_terms

        terms_by_posting = registered_work_shift_terms(state)
    except (WorkShiftError, TypeError, ValueError):
        return 0, Decimal("0")
    postings = {row.posting_id: row for row in state.work_postings}
    active_attendance = {row.assignment_id for row in state.npc_attendance
                         if row.starts_at_tick <= state.current_tick <= row.ends_at_tick}
    count = 0
    total = Decimal("0")
    for assignment in state.work_assignments:
        if assignment.ended_tick is not None or assignment.employer_id != organization_id:
            continue
        actor = state.entities.get(assignment.actor_id)
        posting = postings.get(assignment.posting_id)
        terms = terms_by_posting.get(assignment.posting_id)
        if (
            actor is None
            or actor.kind not in {"character", "person"}
            or actor.status != "active"
            or posting is None
            or posting.employer_id != organization_id
            or posting.status != "open"
            or state.current_tick < posting.valid_from_tick
            or posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick
            or terms is None
            or terms.resource_id != resource_id
            or not _assignment_has_current_paid_work(state, assignment, actor, posting, terms, active_attendance)
        ):
            continue
        count += 1
        total += terms.wage
    return count, total


def _assignment_has_current_paid_work(
    state: WorldState,
    assignment: object,
    actor: object,
    posting: object,
    terms: object,
    active_attendance: set[UUID],
) -> bool:
    if assignment.assignment_id in active_attendance:
        return True
    if actor.id == state.player_id:
        return False
    try:
        routine = DailyRoutineComponent.model_validate(actor.components.get("daily_routine"))
    except (TypeError, ValueError):
        return False
    day_seconds = state.calendar.day_seconds
    for window in routine.windows:
        if (
            window.activity != "work"
            or window.place_id != posting.location_id
            or window.duration_seconds < terms.duration_seconds
            or window.start_second + window.duration_seconds > day_seconds
        ):
            continue
        shift_phase = window.start_second + window.duration_seconds - terms.duration_seconds
        day_start = state.current_tick // day_seconds * day_seconds
        next_shift = day_start + shift_phase
        if next_shift < state.current_tick:
            next_shift += day_seconds
        if posting.valid_until_tick is not None and next_shift + terms.duration_seconds > posting.valid_until_tick:
            continue
        return True
    return False


def _find_local_service_recipient(
    state: WorldState,
    *,
    organization_id: UUID,
    authorized_actor_id: UUID | None,
    region_id: UUID | None,
    service_site_id: UUID | None,
    resource_id: str | None,
    need_name: Literal["food", "water"] | None,
    maximum_recipient_stock: Decimal | None,
) -> tuple[object, tuple[UUID, object], NeedValue, Decimal] | None:
    """Find the first current local person with critical need and little stock."""

    if (region_id is None or resource_id is None or need_name is None
            or maximum_recipient_stock is None or authorized_actor_id is None):
        return None
    organization = state.entities.get(organization_id)
    distributor = state.entities.get(authorized_actor_id)
    site_id = _registered_public_service_site_id(
        state,
        organization,
        region_id,
        service_site_id=service_site_id,
        need_name=need_name,
    ) if organization is not None else None
    site = state.entities.get(site_id) if site_id is not None else None
    if (
        organization is None
        or organization.status != "active"
        or site is None
        or distributor is None
        or distributor.kind not in {"character", "person"}
        or distributor.status != "active"
        or distributor.id not in GovernanceComponent.model_validate(
            organization.components.get("governance")
        ).members
        or distributor.location_id != site_id
    ):
        return None
    from .background_routine import _resource_for_need

    for person in sorted(state.entities.values(), key=lambda row: str(row.id)):
        if (
            person.id == state.player_id
            or person.kind not in {"character", "person"}
            or person.status != "active"
            or person.location_id != site_id
            or not _person_is_within_region(state, person, region_id)
        ):
            continue
        try:
            needs = NeedsComponent.model_validate(person.components.get("needs"))
            inventory = InventoryComponent.model_validate(person.components.get("inventory"))
        except Exception:
            continue
        need = getattr(needs, need_name)
        if (
            need is None
            or need.value >= need.critical_below
            or _resource_for_need(need_name, inventory, state.metadata) != resource_id
        ):
            continue
        account_row = next((
            (account_id, account)
            for account_id, account in state.resources.items()
            if account.owner_id == person.id
            and account.account_type == "holder"
            and account.resource_id == resource_id
        ), None)
        if account_row is None or account_row[1].balance >= maximum_recipient_stock:
            continue
        inventory_quantity = sum(
            (lot.quantity for lot in inventory.lots
             if lot.account_id == account_row[0]
             and lot.resource_id == resource_id
             and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)),
            Decimal("0"),
        )
        if inventory_quantity >= maximum_recipient_stock:
            continue
        return person, account_row, need, inventory_quantity
    return None


def _registered_public_service_site_id(
    state: WorldState,
    organization: object,
    region_id: UUID,
    *,
    service_site_id: UUID | None = None,
    need_name: Literal["food", "water"] | None = None,
    allow_semantic_registration: bool = False,
) -> UUID | None:
    if not _person_is_within_region(state, organization, region_id):
        return None
    explicit_site_id = service_site_id
    if explicit_site_id is None:
        organization_site_id = getattr(organization, "location_id", None)
        if organization_site_id is not None and _is_open_public_service_site(
            state, organization, organization_site_id, region_id,
            need_name=need_name,
            require_semantic_match=False,
        ):
            return organization_site_id
        if not allow_semantic_registration:
            return None
    if explicit_site_id is not None:
        return explicit_site_id if _is_open_public_service_site(
            state, organization, explicit_site_id, region_id,
            need_name=need_name,
            require_semantic_match=(service_site_id is not None),
        ) else None
    if not allow_semantic_registration or need_name is None:
        return None

    matching_sites = [
        entity.id for entity in state.entities.values()
        if entity.kind in {"place", "location"}
        and _is_open_public_service_site(
            state, organization, entity.id, region_id,
            need_name=need_name,
            require_semantic_match=True,
        )
    ]
    if len(matching_sites) != 1:
        return None
    return matching_sites[0]


def _is_open_public_service_site(
    state: WorldState,
    organization: object,
    site_id: UUID,
    region_id: UUID,
    *,
    need_name: Literal["food", "water"] | None,
    require_semantic_match: bool,
) -> bool:
    site = state.entities.get(site_id)
    if (
        site is None
        or site.kind not in {"place", "location"}
        or site.status != "active"
        or site.components.get("hidden") is True
        or not _person_is_within_region(state, site, region_id)
    ):
        return False
    try:
        place = PlaceComponent.model_validate(site.components.get("place"))
    except Exception:
        return False
    if place.place_type == "region" or place.access_policy != "open":
        return False
    if site_id == getattr(organization, "location_id", None):
        return True
    return bool(
        require_semantic_match
        and need_name is not None
        and _service_site_matches_charter(state, organization, site, need_name)
    )


def _service_site_matches_charter(
    state: WorldState,
    organization: object,
    site: object,
    need_name: Literal["food", "water"],
) -> bool:
    """Require the existing named place and institution charter to agree on service purpose."""
    role = str(getattr(organization, "components", {}).get("public_role", "")).casefold()
    org_name = str(getattr(organization, "name", "") or "").casefold()
    governance_raw = getattr(organization, "components", {}).get("governance")
    try:
        charter = GovernanceComponent.model_validate(governance_raw).charter.casefold()
    except Exception:
        charter = ""
    site_components = getattr(site, "components", {})
    place_raw = site_components.get("place") if isinstance(site_components, dict) else None
    try:
        place = PlaceComponent.model_validate(place_raw)
    except Exception:
        return False
    environment_terms = " ".join(str(value) for value in place.environment.values()).casefold()
    site_text = " ".join((
        str(getattr(site, "name", "") or ""),
        str(site_components.get("public_description", "")),
        str(place.terrain or ""),
        environment_terms,
    )).casefold()
    if need_name == "food":
        role_terms = ("food", "meal", "market", "farm", "grocery", "mutual aid", "食", "粮", "餐")
        charter_terms = ("food", "meal", "delivery", "refrigeration", "distribution", "aid", "supply", "食", "粮", "餐", "救助")
        site_terms = ("food", "market", "kitchen", "pantry", "grocery", "meal", "farm", "食", "粮", "餐", "市场", "厨房")
    else:
        role_terms = ("water", "clinic", "health", "medical", "care", "aid", "shelter", "水", "诊所", "医疗", "健康", "救助")
        charter_terms = ("water", "clinic", "health", "medical", "care", "aid", "shelter", "referral", "水", "诊所", "医疗", "健康", "救助")
        site_terms = ("water", "clinic", "health", "medical", "care", "aid", "shelter", "well", "水", "诊所", "医疗", "健康", "救助")
    role_match = any(term in role or term in org_name for term in role_terms)
    charter_match = any(term in charter for term in charter_terms)
    site_match = any(term in site_text for term in site_terms)
    return role_match and charter_match and site_match


def _person_is_within_region(state: WorldState, person: object, region_id: UUID) -> bool:
    entity_id = getattr(person, "id", None)
    if entity_id == region_id:
        return True
    components = getattr(person, "components", {})
    raw_place = components.get("place") if isinstance(components, dict) else None
    if raw_place is not None:
        try:
            place = PlaceComponent.model_validate(raw_place)
        except Exception:
            return False
        if place.region_id == region_id or place.parent_id == region_id:
            return True
        current_id = place.parent_id or place.region_id
    else:
        current_id = getattr(person, "location_id", None)
    seen: set[UUID] = set()
    while current_id is not None and current_id not in seen:
        if current_id == region_id:
            return True
        seen.add(current_id)
        entity = state.entities.get(current_id)
        if entity is None:
            return False
        raw_place = entity.components.get("place")
        if raw_place is not None:
            try:
                place = PlaceComponent.model_validate(raw_place)
            except Exception:
                return False
            if place.region_id == region_id:
                return True
            current_id = place.parent_id or place.region_id
            continue
        parent = entity.components.get("parent_id")
        try:
            current_id = UUID(str(parent)) if parent is not None else None
        except ValueError:
            return False
    return False


def _action_unavailable_review(
    strategy: OrganizationalStrategy,
    review_index: int,
    governance_revision: int | None,
    clause_present: bool,
    organization_authority_present: bool,
    authorized_actor_id: UUID,
    evaluations: list[StrategyGoalEvaluation],
) -> OrganizationalStrategyReviewRecord:
    return OrganizationalStrategyReviewRecord(
        strategy_id=strategy.strategy_id,
        organization_id=strategy.organization_id,
        review_index=review_index,
        reviewed_tick=strategy.first_review_tick + (review_index - 1) * strategy.review_interval_ticks,
        governance_revision=governance_revision,
        charter_clause_id=strategy.charter_clause_id,
        charter_clause_present=clause_present,
        authority_tag=strategy.authority_tag,
        organization_authority_present=organization_authority_present,
        authorized_actor_id=authorized_actor_id,
        reason="action_unavailable",
        goal_evaluations=tuple(evaluations),
    )


def validate_organization_strategy_state(state: WorldState, *, _typed_records: bool = False) -> None:
    """Validate profiles, repeating schedules, and latest review projections."""

    strategy_by_schedule: dict[UUID, OrganizationalStrategy] = {}
    for organization_id, raw_strategy in state.organizational_strategies.items():
        strategy = (raw_strategy if _typed_records else
                    OrganizationalStrategy.model_validate(raw_strategy.model_dump(mode="python")))
        if organization_id != strategy.organization_id:
            raise ValueError("strategy map key must match its organization ID")
        validate_strategy_profile_state(state, strategy)
        schedule_id = organization_strategy_schedule_id(strategy)
        if schedule_id in strategy_by_schedule:
            raise ValueError("organization strategy schedule IDs must be unique")
        strategy_by_schedule[schedule_id] = strategy

    strategy_schedules = {
        row.id: row
        for row in state.scheduled_events
        if row.handler_id == ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID
    }
    if set(strategy_schedules) != set(strategy_by_schedule):
        raise ValueError("each strategy profile must have exactly one registered recurring review schedule")
    for schedule_id, strategy in strategy_by_schedule.items():
        schedule = strategy_schedules[schedule_id]
        expected_schedule = build_organization_strategy_schedule(strategy)
        if (
            schedule.handler_version != expected_schedule.handler_version
            or schedule.phase != expected_schedule.phase
            or schedule.priority != expected_schedule.priority
            or schedule.repeat_ticks != expected_schedule.repeat_ticks
            or schedule.max_runs != expected_schedule.max_runs
            or schedule.payload != expected_schedule.payload
            or schedule.completed_runs > strategy.max_reviews
            or schedule.revision != schedule.completed_runs + 1
            or schedule.due_tick != strategy.first_review_tick + schedule.completed_runs * strategy.review_interval_ticks
            or schedule.status != ("queued" if schedule.completed_runs < strategy.max_reviews else "completed")
            or schedule.status == "queued" and schedule.due_tick < state.current_tick
        ):
            raise ValueError("strategy schedule does not match its profile and committed review count")
        latest_raw = state.organizational_strategy_reviews.get(strategy.organization_id)
        latest = latest_raw
        if latest_raw is not None and not _typed_records:
            latest = OrganizationalStrategyReviewRecord.model_validate(latest_raw.model_dump(mode="python"))
        if schedule.completed_runs == 0:
            if latest is not None:
                raise ValueError("an unreviewed strategy cannot have a latest review receipt")
        elif (
            latest is None
            or latest.strategy_id != strategy.strategy_id
            or latest.organization_id != strategy.organization_id
            or latest.review_index != schedule.completed_runs
            or latest.reviewed_tick != strategy.first_review_tick + (schedule.completed_runs - 1) * strategy.review_interval_ticks
            or latest.reviewed_tick > state.current_tick
        ):
            raise ValueError("latest strategy review receipt must match the recurring schedule")
    for organization_id in state.organizational_strategy_reviews:
        if organization_id not in state.organizational_strategies:
            raise ValueError("strategy review receipts cannot outlive their strategy profile")
