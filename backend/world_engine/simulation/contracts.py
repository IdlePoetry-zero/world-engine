"""Public immutable contracts for deterministic, event-bounded simulation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal, TypeAlias
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StrictBool, StrictInt, model_validator
from world_engine.domain.ambient_events import AmbientDeferralReason, AmbientEventProposal
from world_engine.domain.macro_evolution import MacroEvolutionRecordedEvent
from world_engine.domain.components import ExactDecimal, ResourceName
from world_engine.rules.contracts import ConsumeIntent, ExploreIntent, RuleResolution

from world_engine.domain.models import DomainEvent
from world_engine.domain.npc_plan_review import NpcPlanningPolicyReason, NpcPlanningRejection
from world_engine.domain.npc_plans import NPC_EXPLORATION_TICKS, NpcPlan
from world_engine.domain.relationship_promises import PromiseReviewChoice
from world_engine.domain.travel_itinerary import TravelItinerary
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


NeedName = Literal["food", "water", "rest", "shelter", "safety", "health", "social", "belonging"]
ActivityName = Literal["wait", "rest", "eat", "drink", "travel", "work", "study", "produce", "socialize"]
PlanConstraint = Literal["do_not_eat", "do_not_drink", "do_not_rest"]


class StopCondition(FrozenModel):
    kind: Literal[
        "need_at_or_below", "need_at_or_above", "entity_status", "goal_completed",
        "contact_arrives", "message_received", "combat_started",
    ]
    subject_id: UUID | None = None
    need: NeedName | None = None
    threshold: int | None = Field(default=None, ge=0, le=100)
    status: str | None = Field(default=None, min_length=1, max_length=64)
    goal_id: UUID | None = None
    contact_id: UUID | None = None
    contact_name: str | None = Field(default=None, min_length=1, max_length=120)
    after_tick: StrictInt | None = Field(default=None, ge=-(2**63), le=2**63 - 1)
    known_message_ids: tuple[UUID, ...] = Field(default=(), max_length=512)

    @model_validator(mode="after")
    def condition_shape(self) -> StopCondition:
        if self.kind in {"need_at_or_below", "need_at_or_above"}:
            if self.subject_id is None or self.need is None or self.threshold is None:
                raise ValueError("need stop conditions require subject_id, need, and threshold")
        elif self.kind == "entity_status" and (self.subject_id is None or self.status is None):
            raise ValueError("entity_status stop conditions require subject_id and status")
        elif self.kind == "goal_completed" and self.goal_id is None:
            raise ValueError("goal_completed stop conditions require goal_id")
        elif self.kind in {"contact_arrives", "message_received"}:
            if (self.subject_id is None or self.contact_id is None or self.contact_name is None
                    or self.after_tick is None or self.subject_id == self.contact_id):
                raise ValueError("contact and message stop conditions require the player, contact, name, and start tick")
            if self.kind == "contact_arrives" and self.known_message_ids:
                raise ValueError("contact-arrival conditions cannot carry a message cursor")
        elif self.kind == "combat_started" and (
            self.subject_id is None or self.after_tick is None or self.contact_id is not None
            or self.contact_name is not None or self.known_message_ids
        ):
            raise ValueError("combat stop conditions require only the player and start tick")
        return self


class LongActionArrangement(FrozenModel):
    """Player-authored intent preserved beside a durable, bounded action."""

    intent_text: str | None = Field(default=None, min_length=1, max_length=4000)
    goal_text: str | None = Field(default=None, min_length=1, max_length=1000)
    routine_text: str | None = Field(default=None, min_length=1, max_length=1000)
    report_topics: tuple[str, ...] = Field(default=(), max_length=12)
    revision: StrictInt = Field(default=1, ge=1, le=2**31 - 1)

    @model_validator(mode="after")
    def report_topics_are_bounded(self) -> LongActionArrangement:
        if any(not value.strip() or len(value) > 160 for value in self.report_topics):
            raise ValueError("arrangement report topics must be nonempty and at most 160 characters")
        if len(set(self.report_topics)) != len(self.report_topics):
            raise ValueError("arrangement report topics must be unique")
        return self


class WorkPurchaseTarget(FrozenModel):
    """Named listing and exact quantity a recurring work job is saving for."""

    market_id: UUID
    listing_id: UUID
    resource_id: ResourceName
    currency_resource_id: ResourceName
    seller_id: UUID
    quantity: ExactDecimal = Field(gt=Decimal("0"))


class RoutineWorkSchedule(FrozenModel):
    """Explicit recurring paid-shift schedule bound to one active assignment.

    ``first_shift_tick`` is an absolute world tick. Later shifts begin at the
    same time of day every ``repeat_every_days`` calendar days. The wage and
    wage account are deliberately resolved from the registered assignment and
    posting at execution time rather than being caller-selected values.
    """

    assignment_id: UUID
    first_shift_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    repeat_every_days: StrictInt = Field(gt=0, le=2**31 - 1)
    balance_target: ExactDecimal | None = Field(default=None, ge=Decimal("0"), exclude_if=lambda value: value is None)
    purchase_target: WorkPurchaseTarget | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def only_one_savings_target(self) -> RoutineWorkSchedule:
        if self.balance_target is not None and self.purchase_target is not None:
            raise ValueError("routine work cannot set both a balance_target and purchase_target")
        return self


class RoutineStudySchedule(FrozenModel):
    """One registered training window repeated on the work schedule cadence."""

    skill_id: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    first_study_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    duration_seconds: StrictInt = Field(gt=0, le=8 * 60 * 60)

    @model_validator(mode="after")
    def session_end_fits_clock(self) -> RoutineStudySchedule:
        if self.first_study_tick > 2**63 - 1 - self.duration_seconds:
            raise ValueError("the routine study session exceeds the supported world clock")
        return self


class RoutineStudySessionReceipt(FrozenModel):
    """Evidence that a planned study session produced actual training events."""

    skill_id: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    start_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    end_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)
    duration_seconds: StrictInt = Field(gt=0, le=8 * 60 * 60)
    experience_gained: StrictInt = Field(ge=0, le=2**31 - 1)

    @model_validator(mode="after")
    def interval_matches_duration(self) -> RoutineStudySessionReceipt:
        if self.end_tick - self.start_tick != self.duration_seconds:
            raise ValueError("a study receipt must span exactly its attended training duration")
        return self


class LongActionPlan(FrozenModel):
    """A bounded player/NPC action request. It is not itself a world event."""

    kind: Literal["long_action"] = "long_action"
    actor_id: UUID
    target_tick: int = Field(ge=-(2**63), le=2**63 - 1)
    activity: ActivityName | Literal["consume", "explore"]
    commitment_conflict_preference: Literal["remind", "allow_miss"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    constraints: tuple[PlanConstraint, ...] = Field(default=(), max_length=64)
    stop_conditions: tuple[StopCondition, ...] = Field(default=(), max_length=256)
    arrangement: LongActionArrangement | None = Field(default=None, exclude_if=lambda value: value is None)
    route_id: UUID | None = None
    travel_itinerary: TravelItinerary | None = Field(default=None, exclude_if=lambda value: value is None)
    itinerary_auto_care: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    depart_immediately: bool = Field(default=False, exclude_if=lambda value: not value)
    skill_id: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    producer_id: UUID | None = None
    recipe_id: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    work_schedule: RoutineWorkSchedule | None = Field(default=None, exclude_if=lambda value: value is None)
    routine_study_schedule: RoutineStudySchedule | None = Field(default=None, exclude_if=lambda value: value is None)
    started_tick: int | None = Field(default=None, ge=-(2**63), le=2**63 - 1)
    consumption: ConsumeIntent | None = Field(default=None, exclude_if=lambda value: value is None)
    exploration: ExploreIntent | None = Field(default=None, exclude_if=lambda value: value is None)
    stationary_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def action_has_parameters(self) -> LongActionPlan:
        if self.commitment_conflict_preference is not None and self.activity not in {
            "wait", "rest", "travel", "study", "work",
        }:
            raise ValueError("commitment_conflict_preference is only valid for player long actions")
        if self.stationary_only and (self.activity not in {"wait", "rest", "study"} or self.started_tick is None
                                    or self.target_tick - self.started_tick < (60 if self.activity == "rest" else 1)):
            raise ValueError("An explicit stationary action requires a fixed wait, rest or study interval.")
        if self.activity == "consume":
            if (self.consumption is None or self.started_tick is None
                or self.target_tick - self.started_tick != self.consumption.duration_ticks
                or self.constraints or self.stop_conditions):
                raise ValueError("consumption jobs require one exact bounded intent with no adaptive policy")
        elif self.consumption is not None:
            raise ValueError("consumption is only valid for an exact consumption job")
        if self.activity == "explore":
            if (self.exploration is None or self.started_tick is None
                or self.target_tick - self.started_tick != NPC_EXPLORATION_TICKS
                or self.constraints or self.stop_conditions):
                raise ValueError("exploration requires one site and a fixed search interval")
        elif self.exploration is not None:
            raise ValueError("exploration is only valid for a search job")
        if self.activity == "travel" and (self.route_id is None) == (self.travel_itinerary is None):
            raise ValueError("travel actions require exactly one of route_id or travel_itinerary")
        if self.activity == "travel" and self.travel_itinerary is not None:
            if self.started_tick is None:
                raise ValueError("itinerary travel requires a fixed started_tick")
            if self.travel_itinerary.actor_id != self.actor_id:
                raise ValueError("the persisted itinerary actor must match the long action actor")
            if self.travel_itinerary.created_tick != self.started_tick:
                raise ValueError("the persisted itinerary start must match the long action started_tick")
            if self.travel_itinerary.deadline_tick != self.target_tick:
                raise ValueError("the persisted itinerary deadline must match the long action target_tick")
        if self.activity == "study" and self.skill_id is None:
            raise ValueError("study actions require a skill_id")
        if self.activity == "produce" and (self.producer_id is None or self.recipe_id is None):
            raise ValueError("produce actions require producer_id and recipe_id")
        if self.activity == "work" and self.work_schedule is None:
            raise ValueError("work actions require an explicit recurring work schedule")
        if self.activity != "work" and self.work_schedule is not None:
            raise ValueError("work_schedule is only valid for work actions")
        if self.activity == "work" and self.routine_study_schedule is not None and self.work_schedule is None:
            raise ValueError("a recurring study window requires a recurring paid-work schedule")
        if self.activity != "work" and self.routine_study_schedule is not None:
            raise ValueError("routine_study_schedule is only valid with paid work")
        if (
            self.activity == "work"
            and self.started_tick is not None
            and self.work_schedule is not None
            and self.work_schedule.first_shift_tick < self.started_tick
        ):
            raise ValueError("the first work shift cannot precede the long action start")
        if (self.routine_study_schedule is not None and self.started_tick is not None
                and self.routine_study_schedule.first_study_tick < self.started_tick):
            raise ValueError("the first study window cannot precede the long action start")
        if (self.routine_study_schedule is not None
                and self.routine_study_schedule.first_study_tick + self.routine_study_schedule.duration_seconds > self.target_tick):
            raise ValueError("the first recurring study window must finish within the work plan")
        if self.activity != "travel" and self.route_id is not None:
            raise ValueError("route_id is only valid for travel actions")
        if self.activity != "travel" and self.travel_itinerary is not None:
            raise ValueError("travel_itinerary is only valid for travel actions")
        if self.itinerary_auto_care and self.travel_itinerary is None:
            raise ValueError("itinerary_auto_care requires a persisted travel_itinerary")
        if self.depart_immediately and self.activity != "travel":
            raise ValueError("immediate departure is only valid for travel actions")
        if self.activity != "study" and self.skill_id is not None:
            raise ValueError("skill_id is only valid for study actions")
        if self.activity != "produce" and (self.producer_id is not None or self.recipe_id is not None):
            raise ValueError("producer_id and recipe_id are only valid for produce actions")
        return self


class WorldAdvancePlan(FrozenModel):
    """Advance the world under ordinary agent policy, without a focal actor."""

    kind: Literal["world_advance"] = "world_advance"
    target_tick: int = Field(ge=-(2**63), le=2**63 - 1)
    started_tick: int | None = Field(default=None, ge=-(2**63), le=2**63 - 1)
    stop_conditions: tuple[StopCondition, ...] = Field(default=(), max_length=256)

    @model_validator(mode="after")
    def player_interrupts_are_not_world_advance_policy(self) -> WorldAdvancePlan:
        if any(condition.kind in {"contact_arrives", "message_received", "combat_started"}
               for condition in self.stop_conditions):
            raise ValueError("player-specific interrupts are only valid on player long actions")
        return self


SimulationPlan: TypeAlias = LongActionPlan | WorldAdvancePlan


class DecisionOption(FrozenModel):
    option_id: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    label: str = Field(min_length=1, max_length=240)
    effect_summary: str = Field(default="", max_length=1000)


class GovernanceDecisionTarget(FrozenModel):
    """Internal mapping from safe option IDs to a governance slot and candidates."""

    organization_id: UUID
    slot: Literal["leader", "office"]
    office_id: str | None = None
    predecessor_id: UUID
    decision_basis: Literal["election", "appointment", "inheritance", "council", "none"]
    expected_governance_revision: int = Field(ge=1)
    candidate_ids: tuple[UUID, ...] = Field(default=(), max_length=63)


class DecisionRequest(FrozenModel):
    request_id: UUID
    kind: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]*$")
    decision_owner: Literal["model", "user"] = "model"
    causal_subject_id: UUID | None = Field(default=None, exclude=True)
    resolution_target: GovernanceDecisionTarget | None = Field(default=None, exclude=True)
    actor_id: UUID | None = None
    at_tick: int = Field(ge=-(2**63), le=2**63 - 1)
    state_version: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=240)
    reason_code: str = Field(min_length=1, max_length=120)
    options: tuple[DecisionOption, ...] = Field(default=(), max_length=64)
    evidence_ids: tuple[UUID, ...] = Field(default=(), max_length=1000)
    is_living_npc_prefetch: StrictBool = Field(default=False, exclude=True)


class DecisionResponse(FrozenModel):
    """A model/user choice tied to exactly one request snapshot."""

    request_id: UUID
    state_version: int = Field(ge=0)
    at_tick: int = Field(ge=-(2**63), le=2**63 - 1)
    source: Literal["model", "user", "policy"] = "model"
    option_id: str = Field(min_length=1, max_length=120)
    explanation: str = Field(default="", max_length=2000)
    npc_planning_status: Literal["ready", "defer", "declined", "invalid"] | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_planning_rejection: NpcPlanningRejection | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_planning_policy_reason: NpcPlanningPolicyReason | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_plan: NpcPlan | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_planning_defer_reason: str | None = Field(default=None, min_length=1, max_length=1200,
                                                    exclude_if=lambda value: value is None)
    npc_retryable_failure: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    npc_declined_goal_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_decline_reason: str | None = Field(default=None, min_length=1, max_length=1200,
                                             exclude_if=lambda value: value is None)
    npc_plan_state_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    promise_choice: PromiseReviewChoice | None = Field(default=None, exclude_if=lambda value: value is None)
    npc_model_call_id: str | None = Field(default=None, min_length=1, max_length=128,
                                           pattern=r"^[a-zA-Z0-9_.:-]+$", exclude_if=lambda value: value is None)
    ambient_outcome: Literal["accepted", "deferred", "unavailable"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    ambient_deferral_reason: AmbientDeferralReason | None = Field(default=None, exclude_if=lambda value: value is None)
    ambient_proposal: AmbientEventProposal | None = Field(default=None, exclude_if=lambda value: value is None)
    ambient_state_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    ambient_model_call_id: str | None = Field(default=None, min_length=1, max_length=128,
                                               pattern=r"^[a-zA-Z0-9_.:-]+$", exclude_if=lambda value: value is None)
    living_npc_decision: Literal["execute", "travel", "defer", "impossible"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    living_npc_intent: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    living_npc_travel_destination_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    living_npc_carried_rumor: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None,
    )
    living_npc_carried_rumor_source_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    living_npc_state_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    living_npc_context_hash: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None,
    )
    macro_evolution_decision: Literal["record", "defer"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    macro_evolution_event: MacroEvolutionRecordedEvent | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    macro_evolution_state_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def ambient_response_is_complete(self):
        if self.ambient_deferral_reason is not None and self.ambient_outcome != "deferred":
            raise ValueError("Only deferred opportunities may carry a deferral reason.")
        if self.ambient_outcome is None:
            if any(value is not None for value in (self.ambient_proposal, self.ambient_model_call_id, self.ambient_state_hash)):
                raise ValueError("Ambient fields require a typed ambient outcome.")
            return self
        if self.npc_planning_status is not None or self.option_id != "ambient" or self.ambient_state_hash is None:
            raise ValueError("An ambient outcome must belong to its own snapshot-bound decision.")
        if self.source != ("model" if self.ambient_model_call_id is not None else "policy"):
            raise ValueError("A model-sourced ambient outcome requires its actual call ID.")
        if (self.ambient_outcome == "accepted") != (self.ambient_proposal is not None):
            raise ValueError("Only accepted ambient outcomes contain a proposal.")
        if self.ambient_outcome == "accepted" and self.ambient_model_call_id is None:
            raise ValueError("Accepted ambient events require a real model call receipt.")
        return self

    @model_validator(mode="after")
    def npc_planning_response_is_complete(self):
        if self.promise_choice is not None and self.npc_planning_status != "defer":
            raise ValueError("A promise choice requires a typed NPC deferral.")
        if self.npc_planning_defer_reason is not None and self.npc_planning_status != "defer":
            raise ValueError("A recorded NPC decision reason requires a typed defer.")
        if self.npc_retryable_failure:
            provider_defer = (
                self.npc_planning_status == "defer" and self.source == "policy"
                and self.npc_planning_policy_reason == "npc_model_unavailable"
            )
            unusable_model_output = (
                self.source == "model" and self.npc_model_call_id is not None
                and self.npc_planning_status == "defer"
                and self.npc_planning_rejection in {"invalid_npc_plan_output", "npc_plan_semantic_unavailable"}
            )
            invalid_model_plan = (
                self.source == "model" and self.npc_model_call_id is not None
                and self.npc_planning_status == "invalid" and self.npc_planning_rejection is not None
            )
            if not (provider_defer or unusable_model_output or invalid_model_plan):
                raise ValueError("A retryable NPC failure must record a provider fault or unusable model proposal.")
        if self.npc_planning_status == "declined":
            if self.source != "model" or self.npc_declined_goal_id is None or self.npc_plan is not None:
                raise ValueError("An explicit NPC work refusal requires a model choice bound to one goal.")
        elif self.npc_declined_goal_id is not None or self.npc_decline_reason is not None:
            raise ValueError("Work refusal fields require an explicit declined planning status.")
        if self.npc_planning_rejection is not None and self.npc_planning_status != "invalid":
            valid_deferred_output_failure = (
                self.npc_planning_status == "defer"
                and self.source == "model"
                and self.npc_planning_rejection in {
                    "invalid_npc_plan_output", "npc_plan_semantic_unavailable",
                }
                and self.npc_model_call_id is not None
            )
            if not valid_deferred_output_failure:
                raise ValueError("Only invalid NPC planning responses or traced output-failure deferrals can contain a rejection code.")
        if self.npc_planning_policy_reason is not None and (
            self.npc_planning_status != "defer" or self.source != "policy"
        ):
            raise ValueError("NPC planning policy reasons require a policy-sourced defer.")
        if self.npc_planning_status is None:
            if any(value is not None for value in (
                self.npc_plan, self.npc_plan_state_hash, self.npc_model_call_id,
                self.npc_planning_policy_reason, self.npc_planning_defer_reason,
                self.npc_declined_goal_id, self.npc_decline_reason,
            )):
                raise ValueError("NPC planning fields require a typed planning status.")
            if (
                self.source == "policy"
                and self.ambient_outcome is None
                and self.macro_evolution_decision is None
                and not (
                    self.option_id == "living_npc" and self.living_npc_decision == "defer"
                    and self.living_npc_state_hash is not None and self.living_npc_intent is None
                    and self.living_npc_travel_destination_id is None
                    and self.living_npc_carried_rumor is None and self.living_npc_carried_rumor_source_id is None
                )
            ):
                raise ValueError("Policy responses require a typed planning, ambient, or macro review.")
            return self
        if self.option_id != "plan" or self.source == "user" or self.npc_plan_state_hash is None:
            raise ValueError("NPC planning responses require a snapshot-bound planning option.")
        if (self.npc_planning_status == "ready") != (self.npc_plan is not None):
            raise ValueError("Only a ready NPC planning response can contain a plan.")
        if (self.source == "model") != (self.npc_model_call_id is not None):
            raise ValueError("Model planning responses require their actual call receipt.")
        return self

    @model_validator(mode="after")
    def macro_evolution_response_is_complete(self):
        if self.macro_evolution_decision is None:
            if self.macro_evolution_event is not None or self.macro_evolution_state_hash is not None:
                raise ValueError("Macro evolution fields require a typed decision.")
            return self
        if self.option_id != "macro_evolution" or self.macro_evolution_state_hash is None:
            raise ValueError("Macro evolution decisions require their own snapshot-bound option.")
        if (self.macro_evolution_decision == "record") != (self.macro_evolution_event is not None):
            raise ValueError("Only a recorded macro evolution decision can contain an event.")
        if self.source == "policy" and self.macro_evolution_decision != "defer":
            raise ValueError("Policy macro evolution decisions may only defer safely.")
        if self.macro_evolution_event is not None and self.macro_evolution_event.recorded_tick != self.at_tick:
            raise ValueError("Macro evolution events must match the decision tick.")
        return self


class SimulationContext(FrozenModel):
    world_id: UUID
    branch_id: UUID
    command_id: UUID
    command_actor_id: UUID | None = None
    externally_controlled_actor_ids: frozenset[UUID] = frozenset()
    allow_autonomous_vacancy: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    allow_autonomous_meeting_attendance: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    allow_npc_routine_mobility: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    work_job_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    world_seed: str = Field(min_length=1, max_length=256)
    state_version: int = Field(ge=0)
    ruleset_version: str = Field(default="1.0.0", min_length=1, max_length=100)
    depth: Literal["standard", "deep", "exhaustive"] = "deep"
    speed: Literal["fast", "balanced", "patient"] = "balanced"
    max_step_ticks: int = Field(default=31_622_400, ge=60, le=2**63 - 1)
    max_steady_macro_days: StrictInt | None = Field(
        default=None, ge=1, le=2**31 - 1, exclude_if=lambda value: value is None,
    )
    decision_responses: tuple[DecisionResponse, ...] = Field(default=(), max_length=64)
    living_npc_prefetch_limit: StrictInt = Field(default=0, ge=0, le=4, exclude=True)
    living_npc_prefetch_horizon_tick: StrictInt | None = Field(
        default=None, ge=-(2**63), le=2**63 - 1, exclude=True,
    )
    handled_commitment_ticks: frozenset[StrictInt] = Field(
        default_factory=frozenset, exclude_if=lambda value: not value,
    )
    causal_death_event_ids: dict[UUID, UUID] = Field(default_factory=dict, max_length=1000)
    journey_resolution_receipts: dict[UUID, TravelJourneyChangedEvent] = Field(default_factory=dict, max_length=1000)
    journey_receipt_branch_ids: frozenset[UUID] = frozenset()
    itinerary_journey_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    itinerary_auto_care: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    _itinerary_transit_projection_binding: tuple[UUID, str, int, str] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def itinerary_auto_care_has_verified_journey(self) -> SimulationContext:
        if self.itinerary_auto_care and self.itinerary_journey_id is None:
            raise ValueError("itinerary_auto_care requires a verified itinerary_journey_id")
        return self


class Interruption(FrozenModel):
    kind: Literal["decision_required", "rule_required", "stop_condition", "boundary"]
    tick: int = Field(ge=-(2**63), le=2**63 - 1)
    reason_code: str = Field(min_length=1, max_length=120)
    subject_id: UUID | None = None
    reference_id: UUID | None = None


class WorkPurchaseAffordabilityReceipt(FrozenModel):
    """Historical evidence that a named market target was affordable."""

    listing_id: UUID
    quantity: ExactDecimal = Field(gt=Decimal("0"))
    currency_resource_id: ResourceName
    total_price_minor: ExactDecimal = Field(ge=Decimal("0"))
    wage_balance: ExactDecimal = Field(ge=Decimal("0"))
    confirmed_tick: StrictInt = Field(ge=-(2**63), le=2**63 - 1)

    @model_validator(mode="after")
    def validates_affordability(self) -> WorkPurchaseAffordabilityReceipt:
        if self.total_price_minor != self.total_price_minor.to_integral_value():
            raise ValueError("the purchase affordability receipt total must be an integer minor-unit amount")
        if self.wage_balance < self.total_price_minor:
            raise ValueError("the recorded wage balance must cover the purchase target quote")
        return self


class ResolutionMetrics(FrozenModel):
    from_tick: int
    to_tick: int
    ticks_advanced: int = Field(ge=0)
    integration_boundary: str
    event_count: int = Field(ge=0)
    depth: Literal["standard", "deep", "exhaustive"]
    speed: Literal["fast", "balanced", "patient"]
    needs_changed: tuple[str, ...] = ()
    resources_consumed: tuple[tuple[str, str], ...] = ()
    work_purchase_affordability: WorkPurchaseAffordabilityReceipt | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    routine_study_session: RoutineStudySessionReceipt | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )


class SimulationJobProgress(FrozenModel):
    current_tick: str = Field(pattern=r"^-?(0|[1-9][0-9]*)$")
    current_date: str = Field(min_length=1, max_length=120)
    processed_beats: StrictInt = Field(ge=0)
    pending_beats: StrictInt = Field(ge=0)
    stage: Literal[
        "waiting_model_decision", "replaying", "waiting_player_authorization",
    ]


class SimulationResolution(FrozenModel):
    outcome: Literal["advanced", "completed", "stopped", "decision_required", "rule_required"]
    events: tuple[DomainEvent, ...]
    next_tick: int
    interruption: Interruption | None = None
    decision_requests: tuple[DecisionRequest, ...] = ()
    prefetch_requests: tuple[DecisionRequest, ...] = Field(default=(), max_length=3, exclude=True)
    accepted_decisions: tuple[DecisionResponse, ...] = ()
    continuation: SimulationPlan | None = None
    rule_resolution: RuleResolution | None = None
    metrics: ResolutionMetrics
    _itinerary_care_receipt: object | None = PrivateAttr(default=None)
    _itinerary_transit_projection_receipt: object | None = PrivateAttr(default=None)
