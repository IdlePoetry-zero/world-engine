"""Pure, adaptive event-boundary simulation built on the registered RuleEngine."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol
from uuid import UUID, uuid5

from world_engine.agents import AgentPolicy, AmbiguousGoalPriority
from world_engine.domain import DomainEvent, GovernanceSuccessionEvent, LifeEndedEvent, WorldState
from world_engine.domain.ambient_events import (
    AMBIENT_EVENT_HANDLER, AMBIENT_EVENT_VERSION, AmbientEventPolicy, AmbientEventResolvedEvent,
    ambient_agenda_author_ids, ambient_event_id, ambient_participants, ambient_policy_result, ambient_roll,
    validate_ambient_follow_up, validate_ambient_proposal,
)
from world_engine.domain.macro_evolution import (
    MACRO_EVOLUTION_BEAT_HANDLER,
    MACRO_EVOLUTION_BEAT_VERSION,
)
from world_engine.domain.open_actions import (
    LIVING_NPC_BEAT_HANDLER,
    LIVING_NPC_BEAT_VERSION,
)
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
    collect_upcoming_commitments,
    plan_persisted_supporting_tier_promotions,
)
from world_engine.domain.components import (
    GovernanceComponent, InventoryComponent, LifeComponent, NeedPressureComponent, NeedsComponent, PlaceComponent,
    ScheduledEventRecord,
    leadership_office_ids_held_by,
)
from world_engine.domain.social_contact_settlement import (
    SOCIAL_CONTACT_HANDLER, SOCIAL_CONTACT_LEGACY_VERSION, SOCIAL_CONTACT_VERSION, plan_social_contact_settlement,
)
from world_engine.domain.gameplay_events import BackgroundNeedsAdvancedEvent, ComponentReplacedEvent
from world_engine.domain.events import parse_event
from world_engine.domain.market_pricing import PRICE_REVIEW_HANDLER_ID, PRICE_REVIEW_HANDLER_VERSION
from world_engine.domain.story_nodes import STORY_NODE_HANDLER, STORY_NODE_VERSION
from world_engine.domain.institutional_credit_state import CREDIT_MATURITY_HANDLER, CREDIT_MATURITY_HANDLER_VERSION
from world_engine.domain.models import TimeAdvancedEvent
from world_engine.domain.needs import need_rates_per_day, next_need_threshold_tick
from world_engine.domain.work_shift import WorkShiftError, WorkShiftTerms, registered_work_shift_terms, select_wage_holder_account
from world_engine.domain.work_shift_events import WorkShiftPaidEvent
from world_engine.domain.npc_attendance import NpcAttendance, npc_attendance_is_valid, plan_npc_attendance_start
from world_engine.domain.npc_attendance_events import (
    NpcAttendanceCancelledEvent, NpcAttendanceSettledEvent, NpcAttendanceStartedEvent, npc_attendance_event_id,
)
from world_engine.domain.npc_goal_completion import npc_goal_fulfillment_allows_continuation
from world_engine.domain.npc_work_shift import plan_attended_work_shift
from world_engine.domain.npc_plans import NpcTimedExecution
from world_engine.domain.relationship_promises import PROMISE_TRUST_DEADLINE_HANDLER_VERSION
from world_engine.domain.npc_commitments import MEETING_COMMITMENT_HANDLER, MEETING_COMMITMENT_VERSION
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    NPC_NO_SAME_PLAN_RETRY_POLICY,
    NPC_RECORD_PREFLIGHT_FAILURE_POLICY,
)
from world_engine.domain.travel_journeys import (
    TRAVEL_RESOLUTION_HANDLER_ID, TRAVEL_RESOLUTION_HANDLER_VERSION, active_travel_journey, travel_resolution_schedule_id,
)
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.domain.reducers import apply_event, state_hash, state_json, state_payload_hash
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from world_engine.rules import BackgroundAgentChoice
from world_engine.rules.engine import RULES_VERSION, RuleEngine, _observed_entities
from world_engine.rules.itinerary_care_validation import (
    _canonical_model_serialization,
    _ordered_prestate_digest,
    evaluate_itinerary_care,
)
from world_engine.rules.contracts import ConsumeIntent, MoveIntent, ProduceIntent, RestIntent, TrainIntent, WaitIntent, WorkShiftIntent

from .windows.shared import StaleDecisionResponse, _PHASE_ORDER
from .contracts import (
    DecisionOption,
    DecisionRequest,
    DecisionResponse,
    GovernanceDecisionTarget,
    Interruption,
    LongActionPlan,
    ResolutionMetrics,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
    StopCondition,
    WorkPurchaseAffordabilityReceipt,
    WorkPurchaseTarget,
    WorldAdvancePlan,
)
from .npc_work_schedule import NpcWorkTransition, next_npc_work_tick, npc_work_transition
from .npc_routine_departure import plan_npc_routine_departure
from .npc_routine_schedule import next_npc_routine_tick, npc_routine_candidate
from .npc_meeting_attendance import (
    NPC_MEETING_ATTENDANCE_DECISION_KIND,
    next_npc_meeting_attendance_boundary,
    next_npc_meeting_attendance_candidate,
    npc_meeting_attendance_request,
)
from .work_purchase import observe_work_purchase_quote


class RuleEvaluator(Protocol):
    """Injectable rule boundary for tests and explicit rule-package composition."""

    def evaluate(self, state, intent, context: RuleContext) -> RuleResolution: ...

    def resolve_scheduled(
        self, state: WorldState, scheduled: ScheduledEventRecord, context: RuleContext
    ) -> RuleResolution: ...


@dataclass(frozen=True, slots=True)
class SimulationPolicy:
    """Parameters for NPC candidate selection, separate from speed and depth."""

    rest_when_below: int = 30
    eat_when_below: int = 25
    max_macro_step_seconds: int = 31_622_400

    def __post_init__(self) -> None:
        if not 0 <= self.rest_when_below <= 100 or not 0 <= self.eat_when_below <= 100:
            raise ValueError("need thresholds must be in 0..100")
        if self.max_macro_step_seconds < 60:
            raise ValueError("max_macro_step_seconds must be at least one minute")


_ITINERARY_TRANSIT_PROJECTION_CAPABILITY = object()


def _is_ordinary_itinerary_transit_batch(
    events: tuple[DomainEvent, ...], *, actor_id: UUID, to_tick: int,
) -> bool:
    """Allow the bounded clock/background/focal-needs transit event shape."""

    if not 1 <= len(events) <= 3 or type(events[0]) is not TimeAdvancedEvent or events[0].to_tick != to_tick:
        return False
    index = 1
    if index < len(events) and type(events[index]) is BackgroundNeedsAdvancedEvent:
        if events[index].actor_id != actor_id:
            return False
        index += 1
    if index < len(events) and type(events[index]) is ComponentReplacedEvent:
        event = events[index]
        if event.component_name != "needs" or event.entity_id != actor_id:
            return False
        index += 1
    return index == len(events)


@dataclass(frozen=True, slots=True)
class _ItineraryTransitProjectionReceipt:
    """Ephemeral proof for one exact native, uninterrupted transit window."""

    world_id: UUID
    branch_id: UUID
    job_id: UUID
    worker_id: str
    fencing_token: int
    state_version: int
    command_id: UUID
    actor_id: UUID
    itinerary_journey_id: UUID
    route_id: UUID
    ruleset_version: str
    prestate_hash: str
    prestate_ordered_digest: str
    event_serializations: tuple[str, ...]
    event_ticks: tuple[int, ...]
    projected_payload: dict[str, object] = field(repr=False, compare=False)
    projected_state_hash: str
    projected_state_ordered_digest: str
    projected_current_tick: int
    _capability: object = field(repr=False, compare=False)

    def matches_execution(
        self,
        *,
        world_id: UUID,
        branch_id: UUID,
        job_id: UUID,
        worker_id: str,
        fencing_token: int,
        state_version: int,
        command_id: UUID,
        actor_id: UUID,
        itinerary_journey_id: UUID,
        route_id: UUID,
        ruleset_version: str,
        prestate_hash: str,
    ) -> bool:
        return (
            self._capability is _ITINERARY_TRANSIT_PROJECTION_CAPABILITY
            and self.world_id == world_id
            and self.branch_id == branch_id
            and self.job_id == job_id
            and self.worker_id == worker_id
            and self.fencing_token == fencing_token
            and self.state_version == state_version
            and self.command_id == command_id
            and self.actor_id == actor_id
            and self.itinerary_journey_id == itinerary_journey_id
            and self.route_id == route_id
            and self.ruleset_version == ruleset_version
            and self.prestate_hash == prestate_hash
        )

    def matches_events(self, events: tuple[DomainEvent, ...]) -> bool:
        return (
            self._capability is _ITINERARY_TRANSIT_PROJECTION_CAPABILITY
            and self.event_serializations == tuple(_canonical_model_serialization(event) for event in events)
        )

    def matches_prestate(self, state: WorldState) -> bool:
        return (
            self._capability is _ITINERARY_TRANSIT_PROJECTION_CAPABILITY
            and self.prestate_ordered_digest == _ordered_prestate_digest(state)
        )

    def matches_projected_payload(self, payload: dict[str, object]) -> bool:
        return (
            self._capability is _ITINERARY_TRANSIT_PROJECTION_CAPABILITY
            and self.projected_state_ordered_digest == _ordered_prestate_digest(payload)
        )


from .windows.planning import PlanningHandlers
from .windows.itinerary import ItineraryHandlers
from .windows.routines import RoutinesHandlers
from .windows.world_advance import WorldAdvanceHandlers
from .windows.work import WorkHandlers
from .windows.boundaries import BoundariesHandlers
from .windows.scheduled import ScheduledHandlers
from .windows.governance import GovernanceHandlers
from .windows.advancement import AdvancementHandlers
from .windows.decisions import DecisionGates
from .windows.plan_review import PlanReviewHandlers
from .windows.requests import RequestsHandlers


class SimulationEngine(
    PlanningHandlers,
    ItineraryHandlers,
    RoutinesHandlers,
    WorldAdvanceHandlers,
    WorkHandlers,
    BoundariesHandlers,
    ScheduledHandlers,
    GovernanceHandlers,
    AdvancementHandlers,
    DecisionGates,
    PlanReviewHandlers,
    RequestsHandlers,
):
    """Propose one validated event batch, without persistence or state mutation.

    Ordinary rest, eating, movement, training, and production are resolved by the
    domain RuleEngine. This class chooses a safe interval, stops at known event or
    life boundaries, validates decision freshness, and audits the returned batch.
    """

    def __init__(
        self,
        *,
        rule_engine: RuleEvaluator | None = None,
        agent_policy: AgentPolicy | None = None,
        policy: SimulationPolicy | None = None,
        npc_capability_registry=None,
    ) -> None:
        self.rule_engine = rule_engine or RuleEngine()
        self._native_rule_engine = type(self.rule_engine) is RuleEngine
        self.agent_policy = agent_policy or AgentPolicy(
            rest_when_below=(policy or SimulationPolicy()).rest_when_below,
            eat_when_below=(policy or SimulationPolicy()).eat_when_below,
        )
        self.policy = policy or SimulationPolicy()
        self.npc_capability_registry = npc_capability_registry

    def _eligible_itinerary_transit_projection(
        self, state: WorldState, plan: SimulationPlan, context: SimulationContext, *,
        activity: str, reason: str, reference: UUID | None, subject: UUID | None,
    ) -> bool:
        binding = context._itinerary_transit_projection_binding
        if (
            not self._native_rule_engine
            or not isinstance(plan, LongActionPlan)
            or plan.activity != "travel"
            or plan.route_id is None
            or activity != "travel"
            or reason not in {"travel_in_progress", "itinerary_auto_care_threshold"}
            or reference is not None
            or subject != plan.actor_id
            or context.itinerary_journey_id is None
            or context.decision_responses
            or not isinstance(binding, tuple)
            or len(binding) != 4
            or not isinstance(binding[0], UUID)
            or not isinstance(binding[1], str)
            or not isinstance(binding[2], int)
            or isinstance(binding[2], bool)
            or not isinstance(binding[3], str)
        ):
            return False
        journey = active_travel_journey(state, plan.actor_id)
        return bool(
            journey is not None
            and journey.journey_id == context.itinerary_journey_id
            and journey.route_id == plan.route_id
            and journey.status == "in_transit"
        )

    @staticmethod
    def _issue_itinerary_transit_projection_receipt(
        state: WorldState,
        context: SimulationContext,
        plan: LongActionPlan,
        resolution: RuleResolution,
        combined: RuleResolution,
        *,
        exact_events: tuple[DomainEvent, ...],
        boundary_tick: int,
        reference: UUID | None,
        subject: UUID | None,
    ) -> _ItineraryTransitProjectionReceipt | None:
        binding = context._itinerary_transit_projection_binding
        projected = resolution._validated_projection
        if (
            not isinstance(binding, tuple)
            or len(binding) != 4
            or not isinstance(projected, WorldState)
            or not exact_events
            or tuple(resolution.events) != exact_events
            or tuple(combined.events) != exact_events
            or combined.outcome != resolution.outcome
            or resolution.outcome.status != "succeeded"
            or resolution.interruptions
            or resolution.elapsed_ticks <= 0
            or state.current_tick + resolution.elapsed_ticks != boundary_tick
            or projected.current_tick != boundary_tick
            or resolution.ruleset_version != context.ruleset_version
            or context.itinerary_journey_id is None
            or plan.route_id is None
            or reference is not None
            or subject != plan.actor_id
            or not _is_ordinary_itinerary_transit_batch(
                exact_events, actor_id=plan.actor_id, to_tick=boundary_tick,
            )
        ):
            return None
        job_id, worker_id, fencing_token, prestate_hash = binding
        if (
            not isinstance(job_id, UUID)
            or not isinstance(worker_id, str)
            or type(fencing_token) is not int
            or fencing_token < 1
            or not isinstance(prestate_hash, str)
        ):
            return None
        payload = state_json(projected)
        return _ItineraryTransitProjectionReceipt(
            world_id=context.world_id,
            branch_id=context.branch_id,
            job_id=job_id,
            worker_id=worker_id,
            fencing_token=fencing_token,
            state_version=context.state_version,
            command_id=context.command_id,
            actor_id=plan.actor_id,
            itinerary_journey_id=context.itinerary_journey_id,
            route_id=plan.route_id,
            ruleset_version=resolution.ruleset_version,
            prestate_hash=prestate_hash,
            prestate_ordered_digest=_ordered_prestate_digest(state),
            event_serializations=tuple(_canonical_model_serialization(event) for event in exact_events),
            event_ticks=tuple(boundary_tick for _ in exact_events),
            projected_payload=payload,
            projected_state_hash=state_payload_hash(payload),
            projected_state_ordered_digest=_ordered_prestate_digest(payload),
            projected_current_tick=projected.current_tick,
            _capability=_ITINERARY_TRANSIT_PROJECTION_CAPABILITY,
        )

    def _stop_boundary(self, state: WorldState, condition: StopCondition, activity: str, plan, duration: int | None) -> int | None:
        if condition.kind not in {"need_at_or_above", "need_at_or_below"} or duration is None:
            return None
        if condition.subject_id != plan.actor_id:
            return None
        if activity != "rest" or condition.need != "rest" or condition.kind != "need_at_or_above":
            return None
        entity = state.entities[plan.actor_id]
        raw = entity.components.get("needs")
        if not isinstance(raw, dict) or raw.get("rest") is None:
            return None
        value = int(raw["rest"]["value"])
        if value >= int(condition.threshold or 0):
            return state.current_tick
        # RuleEngine's registered rest rule recovers 36 points per world day.
        ticks_needed = ((int(condition.threshold) - value) * state.calendar.day_seconds + 35) // 36
        return state.current_tick + max(60, ticks_needed)

    def _validate_rule_batch(self, state: WorldState, resolution: RuleResolution) -> None:
        """Check the clock contract without replaying native validated batches.

        RuleEngine._resolution validates its complete batch against the typed
        reducers before returning. Replaying it here built the same complete
        WorldState repeatedly in the profiled 453-entity path. Injected rule
        evaluators remain untrusted and continue through a full reducer replay.
        """
        events = tuple(parse_event(event) for event in resolution.events)
        if self._native_rule_engine:
            time_events = [event for event in events if isinstance(event, TimeAdvancedEvent)]
            if resolution.elapsed_ticks:
                delay = bool(events and isinstance(events[0], TravelJourneyChangedEvent) and events[0].operation == "delay")
                if len(time_events) != 1 or len(events) <= int(delay) or events[int(delay)] != time_events[0]:
                    raise RuntimeError("RuleEngine timed batches require one clock advance after any travel delay.")
                if time_events[0].to_tick != state.current_tick + resolution.elapsed_ticks:
                    raise RuntimeError("RuleEngine event batch time does not match elapsed_ticks.")
            elif time_events:
                raise RuntimeError("RuleEngine zero-duration batch cannot contain TimeAdvancedEvent.")
            return

        projected = state
        for event in events:
            projected = apply_event(projected, event)
        if projected.current_tick != state.current_tick + resolution.elapsed_ticks:
            raise RuntimeError("RuleEngine event batch time does not match elapsed_ticks.")

    @staticmethod
    def _stop_satisfied_after(state: WorldState, events: tuple[DomainEvent, ...], condition: StopCondition) -> bool:
        """Evaluate stop conditions from typed events without another full projection."""
        from world_engine.domain.async_letters import AsyncLetterChangedEvent
        from world_engine.domain.gameplay_events import (
            ComponentReplacedEvent,
            DamageAppliedEvent,
            GoalCreatedEvent,
            GoalUpdatedEvent,
            HealthRestoredEvent,
            MovementCompletedEvent,
        )
        from world_engine.domain.models import EntityFieldChangedEvent
        from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent

        if condition.kind in {"contact_arrives", "message_received"}:
            player = state.entities.get(condition.subject_id)
            if player is None:
                return False
            if condition.kind == "contact_arrives":
                for event in events:
                    if isinstance(event, TravelJourneyChangedEvent) and (
                        event.operation == "arrive" and event.actor_id == condition.contact_id
                        and event.journey.to_place_id == player.location_id
                        and event.journey.resolved_tick is not None
                        and event.journey.resolved_tick > condition.after_tick
                    ):
                        return True
                    if isinstance(event, MovementCompletedEvent) and (
                        event.actor_id == condition.contact_id and event.to_place_id == player.location_id
                        and event.arrived_tick > condition.after_tick
                    ):
                        return True
                return False
            for event in events:
                if not isinstance(event, AsyncLetterChangedEvent) or event.operation != "send":
                    continue
                letter = event.resulting_letter
                if (letter.sender_id != condition.contact_id or letter.recipient_id != condition.subject_id
                        or letter.delivered_tick is None):
                    continue
                if (letter.delivered_tick > condition.after_tick
                        or letter.delivered_tick == condition.after_tick
                        and letter.letter_id not in condition.known_message_ids):
                    return True
            return False

        if condition.kind in {"need_at_or_below", "need_at_or_above"}:
            entity = state.entities.get(condition.subject_id)
            raw = entity.components.get("needs") if entity is not None else None
            need_value = raw.get(condition.need) if isinstance(raw, dict) else None
            if not isinstance(need_value, dict):
                return False
            value = int(need_value["value"])
            for event in events:
                if isinstance(event, ComponentReplacedEvent) and event.entity_id == condition.subject_id and event.component_name == "needs":
                    replacement = event.replacement.get(condition.need)
                    if isinstance(replacement, dict):
                        value = int(replacement["value"])
            return value <= condition.threshold if condition.kind == "need_at_or_below" else value >= condition.threshold

        if condition.kind == "entity_status":
            entity = state.entities.get(condition.subject_id)
            if entity is None:
                return False
            status = entity.status
            health = entity.components.get("health")
            health_current = int(health["current"]) if isinstance(health, dict) else None
            for event in events:
                if isinstance(event, EntityFieldChangedEvent) and event.entity_id == condition.subject_id and event.field_name == "status":
                    status = event.value
                elif isinstance(event, LifeEndedEvent) and event.entity_id == condition.subject_id:
                    status = "dead"
                elif isinstance(event, DamageAppliedEvent) and event.target_id == condition.subject_id and health_current is not None:
                    health_current -= event.damage
                    if health_current <= 0:
                        status = "dead"
                elif isinstance(event, HealthRestoredEvent) and event.target_id == condition.subject_id and health_current is not None:
                    health_current += event.amount
            return status == condition.status

        if condition.kind == "goal_completed":
            goal = next((item for item in state.goals if item.id == condition.goal_id), None)
            status = goal.status if goal is not None else None
            for event in events:
                if isinstance(event, GoalCreatedEvent) and event.goal.id == condition.goal_id:
                    status = event.goal.status
                elif isinstance(event, GoalUpdatedEvent) and event.goal_id == condition.goal_id and event.status is not None:
                    status = event.status
            return status == "succeeded"
        return False

    def _resolved(
        self,
        state,
        context,
        resolution: RuleResolution,
        *,
        outcome: str,
        boundary: str,
        interruption: Interruption | None,
        continuation: SimulationPlan | None = None,
        accepted_decisions: tuple[DecisionResponse, ...] = (),
        work_purchase_affordability: WorkPurchaseAffordabilityReceipt | None = None,
    ) -> SimulationResolution:
        tick = state.current_tick + resolution.elapsed_ticks
        events = tuple(parse_event(event) for event in resolution.events)
        return SimulationResolution(
            outcome=outcome,  # type: ignore[arg-type]
            events=events,
            next_tick=tick,
            interruption=interruption,
            accepted_decisions=accepted_decisions,
            continuation=continuation,
            rule_resolution=resolution,
            metrics=ResolutionMetrics(
                from_tick=state.current_tick,
                to_tick=tick,
                ticks_advanced=resolution.elapsed_ticks,
                integration_boundary=boundary,
                event_count=len(events),
                depth=context.depth,
                speed=context.speed,
                needs_changed=tuple(self._needs_changed(events)),
                resources_consumed=tuple(self._resource_consumption(events)),
                work_purchase_affordability=work_purchase_affordability,
            ),
        )

    @staticmethod
    def _needs_changed(events: tuple[DomainEvent, ...]) -> list[str]:
        from world_engine.domain.gameplay_events import ComponentReplacedEvent

        return [event.component_name for event in events if isinstance(event, ComponentReplacedEvent) and event.component_name == "needs"]

    @staticmethod
    def _resource_consumption(events: tuple[DomainEvent, ...]) -> list[tuple[str, str]]:
        from world_engine.domain.gameplay_events import ResourceConsumedEvent, ResourceProducedEvent

        flows: list[tuple[str, str]] = []
        for event in events:
            if isinstance(event, ResourceConsumedEvent):
                flows.extend((flow.resource_id, str(flow.quantity)) for flow in event.flows)
            elif isinstance(event, ResourceProducedEvent):
                flows.extend((flow.resource_id, str(flow.quantity)) for flow in event.consumed_inputs)
        return flows

    def _empty(
        self,
        state: WorldState,
        context: SimulationContext,
        *,
        outcome: str,
        reason: str,
        interruption: Interruption | None = None,
        decision_requests: tuple[DecisionRequest, ...] = (),
        accepted_decisions: tuple[DecisionResponse, ...] = (),
        work_purchase_affordability: WorkPurchaseAffordabilityReceipt | None = None,
    ) -> SimulationResolution:
        tick = state.current_tick
        return SimulationResolution(
            outcome=outcome,  # type: ignore[arg-type]
            events=(),
            next_tick=tick,
            interruption=interruption,
            decision_requests=decision_requests,
            accepted_decisions=accepted_decisions,
            metrics=ResolutionMetrics(
                from_tick=tick,
                to_tick=tick,
                ticks_advanced=0,
                integration_boundary=reason,
                event_count=0,
                depth=context.depth,
                speed=context.speed,
                work_purchase_affordability=work_purchase_affordability,
            ),
        )

    @staticmethod
    def _event_id(context: SimulationContext, tick: int, key: str) -> UUID:
        return uuid5(context.command_id, f"{context.world_seed}:{context.state_version}:{tick}:{key}")

    @staticmethod
    def matching_stop_condition(
        state: WorldState, conditions: tuple[StopCondition, ...],
    ) -> StopCondition | None:
        """Return the first true saved interrupt, preserving its player choice."""

        from world_engine.domain.combat import active_combat_opponent

        for condition in conditions:
            if condition.kind in {"need_at_or_below", "need_at_or_above"}:
                entity = state.entities.get(condition.subject_id)
                raw = entity.components.get("needs") if entity is not None else None
                if not isinstance(raw, dict) or raw.get(condition.need) is None:
                    continue
                value = int(raw[condition.need]["value"])
                if condition.kind == "need_at_or_below" and value <= int(condition.threshold):
                    return True
                if condition.kind == "need_at_or_above" and value >= int(condition.threshold):
                    return True
            elif condition.kind == "entity_status":
                entity = state.entities.get(condition.subject_id)
                if entity is not None and entity.status == condition.status:
                    return True
            elif condition.kind == "goal_completed":
                if any(goal.id == condition.goal_id and goal.status == "succeeded" for goal in state.goals):
                    return condition
            elif condition.kind == "message_received":
                if any(
                    row.sender_id == condition.contact_id and row.recipient_id == condition.subject_id
                    and row.delivered_tick is not None
                    and (row.delivered_tick > condition.after_tick
                         or row.delivered_tick == condition.after_tick
                         and row.letter_id not in condition.known_message_ids)
                    for row in state.async_letters
                ):
                    return condition
            elif condition.kind == "contact_arrives":
                actor = state.entities.get(condition.subject_id)
                if actor is not None and actor.location_id is not None and any(
                    row.actor_id == condition.contact_id and row.to_place_id == actor.location_id
                    and row.status == "arrived" and row.resolved_tick is not None
                    and row.resolved_tick > condition.after_tick
                    for row in state.travel_journeys
                ):
                    return condition
            elif condition.kind == "combat_started":
                actor = state.entities.get(condition.subject_id)
                if actor is not None and active_combat_opponent(state, actor) is not None:
                    return condition
        return None

    @staticmethod
    def _stop_satisfied(state: WorldState, conditions: tuple[StopCondition, ...]) -> bool:
        return SimulationEngine.matching_stop_condition(state, conditions) is not None
