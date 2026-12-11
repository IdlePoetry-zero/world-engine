"""Scheduled."""

from __future__ import annotations

from uuid import UUID, uuid5
from world_engine.domain import DomainEvent, LifeEndedEvent, WorldState
from world_engine.domain.components import (
    LifeComponent,
    NeedPressureComponent,
    NeedsComponent,
    ScheduledEventRecord,
)
from world_engine.domain.social_contact_settlement import (
    SOCIAL_CONTACT_HANDLER,
    SOCIAL_CONTACT_LEGACY_VERSION,
    SOCIAL_CONTACT_VERSION,
    plan_social_contact_settlement,
)
from world_engine.domain.market_pricing import PRICE_REVIEW_HANDLER_ID, PRICE_REVIEW_HANDLER_VERSION
from world_engine.domain.story_nodes import STORY_NODE_HANDLER, STORY_NODE_VERSION
from world_engine.domain.institutional_credit_state import (
    CREDIT_MATURITY_HANDLER,
    CREDIT_MATURITY_HANDLER_VERSION,
)
from world_engine.domain.needs import need_rates_per_day
from world_engine.domain.relationship_promises import PROMISE_TRUST_DEADLINE_HANDLER_VERSION
from world_engine.domain.npc_commitments import MEETING_COMMITMENT_HANDLER, MEETING_COMMITMENT_VERSION
from world_engine.domain.travel_journeys import (
    TRAVEL_RESOLUTION_HANDLER_ID,
    TRAVEL_RESOLUTION_HANDLER_VERSION,
)
from world_engine.domain.travel_journey_events import TravelJourneyChangedEvent
from world_engine.domain.reducers import apply_event
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from world_engine.rules.engine import RULES_VERSION
from ..contracts import (
    Interruption,
    LongActionPlan,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
    StopCondition,
    WorldAdvancePlan,
)


class ScheduledHandlers:
    def _resolve_current_lifespan_boundary(
        self, state: WorldState, context: SimulationContext, subject_id: UUID | None, plan: SimulationPlan
    ) -> SimulationResolution:
        self._reject_unconsumed_decisions(context)
        events: list[DomainEvent] = []
        projected = state
        for actor_id in self._expiring_actors(state, state.current_tick):
            actor = projected.entities[actor_id]
            life = LifeComponent.model_validate(actor.components.get("life"))
            event = LifeEndedEvent(
                entity_id=actor_id,
                expected_life_revision=life.revision,
                expected_population_revision=self._population_revision(projected, actor),
                event_id=self._event_id(context, state.current_tick, f"life-expired:{actor_id}:{life.revision}"),
            )
            projected = apply_event(projected, event)
            events.append(event)
        if not events:
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason="life_expiry_requires_registered_life_event",
                interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code="life_expiry_requires_registered_life_event", subject_id=subject_id),
            )
        resolution = RuleResolution(
            events=events,
            outcome=RuleOutcome(
                status="partial",
                code="lifespan_expired",
                message="One or more characters reached their registered lifespan boundary.",
                details={
                    "expired_character_ids": [
                        str(actor_id) for actor_id in self._expiring_actors(state, state.current_tick)
                    ]
                },
            ),
            elapsed_ticks=0,
            ruleset_version=context.ruleset_version,
        )
        actor_id = plan.actor_id if isinstance(plan, LongActionPlan) else None
        actor_expired = actor_id in {event.entity_id for event in events} if actor_id is not None else False
        return self._resolved(
            state,
            context,
            resolution,
            outcome="stopped" if actor_expired else "advanced",
            boundary="lifespan_expired",
            interruption=Interruption(
                kind="boundary",
                tick=state.current_tick,
                reason_code="actor_lifespan_expired" if actor_expired else "npc_lifespan_expired",
                subject_id=actor_id if actor_expired else subject_id,
            ),
            continuation=None if actor_expired else self._continuation(plan, state.current_tick),
        )

    def _resolve_scheduled_event(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: SimulationContext,
        plan: SimulationPlan,
    ) -> SimulationResolution:
        self._reject_unconsumed_decisions(context)
        if scheduled.handler_id == SOCIAL_CONTACT_HANDLER and scheduled.handler_version in {
            SOCIAL_CONTACT_LEGACY_VERSION, SOCIAL_CONTACT_VERSION,
        }:
            event = plan_social_contact_settlement(
                state, scheduled, context.world_id, context.branch_id, context.externally_controlled_actor_ids,
            )
            resolution = RuleResolution(
                events=[event], elapsed_ticks=0, ruleset_version=context.ruleset_version,
                outcome=RuleOutcome(status="succeeded", code="social_contact_settled", message="Scheduled NPC contacts were resolved."),
            )
            return self._resolved(
                state, context, resolution, outcome="advanced", boundary="social_contact_settled",
                interruption=None, continuation=self._continuation(plan, state.current_tick),
            )
        if scheduled.handler_id == TRAVEL_RESOLUTION_HANDLER_ID and scheduled.handler_version == TRAVEL_RESOLUTION_HANDLER_VERSION:
            return self._resolve_scheduled_travel(state, scheduled, context, plan)
        # These typed events verify the persisted command ID at storage and replay boundaries.
        if scheduled.handler_id in {
            "shipment.spoilage", "relationship_promise.deadline", PRICE_REVIEW_HANDLER_ID, CREDIT_MATURITY_HANDLER,
        }:
            command_id = context.command_id
        else:
            command_id = uuid5(
                context.command_id,
                f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:scheduled:{scheduled.id}",
            )
        resolution = self.rule_engine.resolve_scheduled(
            state,
            scheduled,
            RuleContext(
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=command_id,
                actor_id=self._rule_actor_id(plan, context),
                ruleset_version=context.ruleset_version or RULES_VERSION,
            ),
        )
        if resolution.outcome.status == "succeeded":
            return self._resolved(
                state,
                context,
                resolution,
                outcome="advanced",
                boundary=resolution.outcome.code,
                interruption=None,
                continuation=self._continuation(plan, state.current_tick),
            )
        return self._resolved(
            state,
            context,
            resolution,
            outcome="rule_required",
            boundary=resolution.outcome.code,
            interruption=Interruption(
                kind="rule_required",
                tick=state.current_tick,
                reason_code=resolution.outcome.code,
                reference_id=scheduled.id,
            ),
            continuation=plan,
        )

    def _resolve_scheduled_travel(self, state, scheduled, context, plan) -> SimulationResolution:
        journey = next((row for row in state.travel_journeys if str(row.journey_id) == scheduled.payload.get("journey_id")), None)
        if journey is None:
            return self._empty(
                state, context, outcome="rule_required", reason="travel_journey_unavailable",
                interruption=Interruption(kind="rule_required", tick=state.current_tick, reason_code="travel_journey_unavailable"),
            )
        resolution = self.rule_engine.evaluate_travel_resolution(state, journey.journey_id, RuleContext(
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=journey.actor_id, ruleset_version=context.ruleset_version,
        ))
        self._validate_rule_batch(state, resolution)
        event = next((item for item in resolution.events if isinstance(item, TravelJourneyChangedEvent)), None)
        own_trip = isinstance(plan, LongActionPlan) and plan.activity == "travel" and plan.actor_id == journey.actor_id
        reason = resolution.outcome.code
        if event is not None and not own_trip:
            return self._resolved(state, context, resolution, outcome="advanced", boundary=reason,
                                  interruption=None, continuation=self._continuation(plan, state.current_tick))
        if event is not None and event.operation == "arrive":
            return self._resolved(state, context, resolution, outcome="completed", boundary=reason, interruption=None)
        return self._resolved(
            state, context, resolution, outcome="stopped" if event is not None else "rule_required",
            boundary=reason, interruption=Interruption(
                kind="boundary" if event is not None else "rule_required", tick=state.current_tick,
                reason_code=reason, subject_id=journey.actor_id,
            ),
        )

    def _resolve_background_deprivation(
        self,
        state: WorldState,
        plan: SimulationPlan,
        context: SimulationContext,
        subject_id: UUID | None,
    ) -> SimulationResolution:
        resolver = getattr(self.rule_engine, "resolve_background_deprivation", None)
        if not callable(resolver):
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason="background_deprivation_resolver_unavailable",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code="background_deprivation_resolver_unavailable", subject_id=subject_id,
                ),
            )
        command_id = uuid5(
            context.command_id,
            f"{context.world_seed}:simulation:{context.state_version}:{state.current_tick}:background-deprivation",
        )
        resolver_context = RuleContext(
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=command_id,
            actor_id=self._rule_actor_id(plan, context),
            ruleset_version=context.ruleset_version or RULES_VERSION,
        )
        if isinstance(plan, WorldAdvancePlan):
            resolution = resolver(state, resolver_context, include_actor=True)
        else:
            resolution = resolver(state, resolver_context)
        if resolution.outcome.status not in {"succeeded", "partial"} or not resolution.events:
            return self._resolved(
                state,
                context,
                resolution,
                outcome="rule_required",
                boundary=resolution.outcome.code,
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code=resolution.outcome.code, subject_id=subject_id,
                ),
            )
        self._validate_rule_batch(state, resolution)
        return self._resolved(
            state,
            context,
            resolution,
            outcome="advanced",
            boundary=resolution.outcome.code,
            interruption=None,
            continuation=self._continuation(plan, state.current_tick),
        )

    @staticmethod
    def _scheduled_handler_supported(scheduled: ScheduledEventRecord) -> bool:
        return (
            (scheduled.handler_id == "production.quota_renewal" and scheduled.handler_version == "1.0.0")
            or (scheduled.handler_id == "population.year_advance" and scheduled.handler_version == "1.0.0")
            or (scheduled.handler_id == "environmental.harvest" and scheduled.handler_version == "1.0.0")
            or (scheduled.handler_id == "shipment.arrival" and scheduled.handler_version == "1.0.0")
            or (scheduled.handler_id == TRAVEL_RESOLUTION_HANDLER_ID and scheduled.handler_version == TRAVEL_RESOLUTION_HANDLER_VERSION)
            or (scheduled.handler_id == "relationship_promise.deadline" and scheduled.handler_version in {
                "1.0.0", PROMISE_TRUST_DEADLINE_HANDLER_VERSION,
            })
            or (scheduled.handler_id == "shipment.spoilage" and scheduled.handler_version == "1.0.0")
            or (scheduled.handler_id == PRICE_REVIEW_HANDLER_ID and scheduled.handler_version == PRICE_REVIEW_HANDLER_VERSION)
            or (scheduled.handler_id == CREDIT_MATURITY_HANDLER and scheduled.handler_version == CREDIT_MATURITY_HANDLER_VERSION)
            or (scheduled.handler_id == STORY_NODE_HANDLER and scheduled.handler_version == STORY_NODE_VERSION)
            or (scheduled.handler_id, scheduled.handler_version) == (MEETING_COMMITMENT_HANDLER, MEETING_COMMITMENT_VERSION)
            or (scheduled.handler_id, scheduled.handler_version) == ("organization.strategy_review", "1.0.0")
            or (scheduled.handler_id == SOCIAL_CONTACT_HANDLER and scheduled.handler_version in {
                SOCIAL_CONTACT_LEGACY_VERSION, SOCIAL_CONTACT_VERSION,
            })
        )

    @staticmethod
    def _rule_actor_id(plan: SimulationPlan, context: SimulationContext) -> UUID:
        if isinstance(plan, LongActionPlan):
            return plan.actor_id
        # World advance has no focal character. The authenticated world owner is
        # the command actor; world_id is only a deterministic safe fallback for
        # direct pure-engine callers that omit application context.
        return context.command_actor_id or context.world_id

    @staticmethod
    def _next_background_stop_boundary(
        state: WorldState, conditions: tuple[StopCondition, ...]
    ) -> int | None:
        """Calculate exact downward need crossings from the registered integer rates."""
        valid_needs = {"food", "water", "rest"}
        day_seconds = state.calendar.day_seconds
        boundaries: list[int] = []
        for condition in conditions:
            if condition.kind != "need_at_or_below" or condition.need not in valid_needs:
                continue
            entity = state.entities.get(condition.subject_id)
            raw = entity.components.get("needs") if entity is not None else None
            if raw is None:
                continue
            needs = NeedsComponent.model_validate(raw)
            pressure_raw = entity.components.get("need_pressure") if entity is not None else None
            pressure = NeedPressureComponent.model_validate(pressure_raw) if pressure_raw is not None else None
            rate = need_rates_per_day(pressure)[condition.need]
            if rate <= 0:
                continue
            need = getattr(needs, condition.need)
            if need is None or need.value <= condition.threshold:
                continue
            required = (need.value - int(condition.threshold)) * day_seconds - need.decay_remainder
            if required <= 0:
                duration = 1
            else:
                duration = (required + rate - 1) // rate
            boundaries.append(state.current_tick + max(1, duration))
        return min(boundaries) if boundaries else None
