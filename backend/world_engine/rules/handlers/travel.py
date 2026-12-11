"""Travel."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
from uuid import UUID, uuid5
from world_engine.domain.modern_opening_goal import opening_arrival_event
from world_engine.domain.macro_evolution import MacroEvolutionRecordedEvent, RumorNote
from world_engine.domain.travel_journey_events import (
    TravelJourneyChangedEvent,
    travel_event_id,
    travel_journey_visibility,
)
from world_engine.domain.travel_journeys import (
    TravelHazardTiming,
    plan_travel_departure,
    plan_travel_resolution,
)
from world_engine.domain.components import CombatEncounterComponent, PlaceComponent
from world_engine.domain.errors import DomainError
from world_engine.domain.gameplay_events import (
    CombatRetreatResolvedEvent,
    DamageAppliedEvent,
    MovementCompletedEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.combat import active_combat_opponent
from world_engine.domain.async_letters import plan_async_letter_arrival_opportunities
from world_engine.domain.npc_plans import occupied_npc_ids
from ..contracts import MoveIntent, RetreatIntent, RuleContext, RuleInterruption, RuleResolution, RuleRoll
from .shared import _observed_entities, route_access_reason

class TravelHandlers:
    def evaluate_travel_departure(
        self,
        state: WorldState,
        route_id: UUID,
        context: RuleContext,
        *,
        itinerary_journey_id: UUID | None = None,
        carried_rumor: str | None = None,
        carried_rumor_source_id: UUID | None = None,
    ) -> RuleResolution:
        """Record durable departure without advancing through the route duration.

        Ordinary callers retain command-scoped journey and risk-roll identity.
        The durable itinerary worker may supply its fixed per-leg journey ID so
        retries after unrelated commits or speed changes keep the same route
        risk sample. Event identity and scope remain bound to ``context``.
        """
        if itinerary_journey_id is not None and not isinstance(itinerary_journey_id, UUID):
            return self._rejected(
                context,
                "travel_itinerary_identity_invalid",
                "The itinerary journey identity must be a UUID.",
            )
        actor = state.entities.get(context.actor_id)
        if actor is None or actor.kind not in {"character", "person"}:
            return self._rejected(context, "actor_missing", "The requested actor is not a character in this world.")
        if actor.status in {"dead", "retired"}:
            return self._rejected(context, "actor_terminal", "A dead or retired character cannot travel.")
        if actor.status == "incapacitated":
            return self._rejected(context, "actor_incapacitated", "An incapacitated character cannot begin traveling.")
        if actor.id in occupied_npc_ids(state, state.current_tick):
            return self._rejected(context, "actor_busy", "The character already has an action in progress.")
        if active_combat_opponent(state, actor) is not None:
            return self._rejected(
                context,
                "combat_encounter_active",
                "An active co-located threat requires an explicit retreat action.",
            )
        if actor.location_id is None:
            return self._rejected(context, "actor_has_no_location", "The character has no current location.")
        origin = state.entities.get(actor.location_id)
        if origin is None or origin.kind not in {"place", "location"}:
            return self._rejected(context, "origin_not_traversable", "The current place has no valid route map.")
        try:
            place = PlaceComponent.model_validate(origin.components.get("place"))
        except Exception:
            return self._rejected(context, "origin_not_traversable", "The current place has no valid route map.")
        route = next((item for item in place.routes if item.route_id == route_id), None)
        if route is None:
            return self._rejected(context, "route_unavailable", "There is no registered route from the current place.")
        destination = state.entities.get(route.to_place_id)
        access_issue = route_access_reason(state, actor, route, destination)
        if access_issue is not None:
            return self._rejected(context, *access_issue)

        rolls: list[RuleRoll] = []
        hazard = False
        hazard_timing: TravelHazardTiming | None = None
        threshold = int((route.risk * Decimal("100")).to_integral_value(rounding=ROUND_CEILING))
        if threshold > 0:
            roll_context = (
                context
                if itinerary_journey_id is None
                else context.model_copy(update={"command_id": itinerary_journey_id})
            )
            roll = self._roll(roll_context, "movement.route_risk", 100)
            hazard = roll.value <= threshold
            rolls.append(roll.model_copy(update={"outcome": "hazard" if hazard else "safe"}))
        if hazard and itinerary_journey_id is not None:
            hazard_timing = "journey_seed_v1"

        journey_id = itinerary_journey_id or uuid5(context.command_id, "travel-journey")
        try:
            journey = plan_travel_departure(
                state,
                journey_id=journey_id,
                actor_id=actor.id,
                route_id=route.route_id,
                hazard=hazard,
                hazard_timing=hazard_timing,
                carried_rumor=carried_rumor,
                carried_rumor_source_id=carried_rumor_source_id,
            )
        except DomainError:
            return self._rejected(
                context,
                "travel_departure_unavailable",
                "The selected route cannot be started in the current state.",
            )

        event = TravelJourneyChangedEvent(
            event_id=travel_event_id(context.command_id, context.ruleset_version, "depart", journey.journey_id),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=actor.id,
            ruleset_version=context.ruleset_version,
            operation="depart",
            journey=journey,
            hazard_timing=hazard_timing,
            visibility=travel_journey_visibility(actor.id),
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="travel_departed",
            message="The character began traveling on the registered route.",
            details={"journey_id": str(journey.journey_id)},
            events=[event],
            rolls=rolls,
        )

    def evaluate_travel_resolution(
        self,
        state: WorldState,
        journey_id: UUID,
        context: RuleContext,
    ) -> RuleResolution:
        """Arrive or interrupt one durable journey at its declared resolution tick."""
        matches = [item for item in state.travel_journeys if item.journey_id == journey_id]
        if len(matches) != 1:
            return self._rejected(
                context,
                "travel_journey_unavailable",
                "The requested travel journey is unavailable in this state.",
            )
        journey = matches[0]
        if journey.status != "in_transit":
            return self._rejected(
                context,
                "travel_journey_resolved",
                "The requested travel journey has already been resolved.",
            )

        due_tick = journey.hazard_tick if journey.hazard_tick is not None else journey.arrival_tick
        if state.current_tick != due_tick:
            return self._rejected(
                context,
                "travel_journey_not_due",
                "The travel journey resolves only at its registered boundary.",
            )
        actor = state.entities.get(journey.actor_id)
        if actor is None:
            return self._rejected(
                context,
                "travel_journey_unavailable",
                "The requested travel journey is unavailable in this state.",
            )
        operation = "interrupt" if journey.hazard_tick is not None or actor.status in {"dead", "retired"} else "arrive"
        try:
            resolved = plan_travel_resolution(
                state,
                journey_id=journey.journey_id,
                actor_id=journey.actor_id,
                operation=operation,
            )
        except DomainError:
            return self._rejected(
                context,
                "travel_journey_unavailable",
                "The requested travel journey cannot be resolved in this state.",
            )

        event = TravelJourneyChangedEvent(
            event_id=travel_event_id(
                context.command_id,
                context.ruleset_version,
                operation,
                resolved.journey_id,
            ),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            actor_id=resolved.actor_id,
            ruleset_version=context.ruleset_version,
            operation=operation,
            journey=resolved,
            visibility=travel_journey_visibility(resolved.actor_id),
        )
        if operation == "arrive":
            goal_event = opening_arrival_event(state, actor.id, journey.to_place_id, event.event_id)
            arrival_events: list[DomainEvent] = [event]
            arrival_events.extend(plan_async_letter_arrival_opportunities(
                state,
                actor_id=actor.id,
                place_id=journey.to_place_id,
                tick=state.current_tick,
                delivery_event_id=event.event_id,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
            ))
            if goal_event is not None:
                arrival_events.append(goal_event)
            if journey.carried_rumor is not None and journey.carried_rumor_source_id is not None:
                rumor_event_id = uuid5(event.event_id, "travel.carried_rumor.record")
                rumor = RumorNote(
                    rumor_id=uuid5(event.event_id, "travel.carried_rumor.note"),
                    text=journey.carried_rumor,
                    subject_ids=(),
                    source_refs=(journey.carried_rumor_source_id,),
                    source_event_id=rumor_event_id,
                    updated_tick=state.current_tick,
                )
                arrival_events.append(MacroEvolutionRecordedEvent(
                    event_id=rumor_event_id,
                    region_id=journey.to_place_id,
                    recorded_tick=state.current_tick,
                    add_rumor=rumor,
                    reason="A traveler repeated a public rumor from the journey's origin.",
                    visibility={"policy": "public"},
                ))
            return self._resolution(
                state,
                context,
                status="succeeded",
                code="travel_arrived",
                message="The character arrived at the registered destination.",
                details={"journey_id": str(resolved.journey_id)},
                events=arrival_events,
            )

        hazard_interruption = (
            [RuleInterruption(
                code="route_hazard",
                message="A route hazard interrupted the journey before arrival.",
                at_tick=state.current_tick,
            )]
            if journey.hazard_tick is not None
            else []
        )
        resolution_events: list[DomainEvent] = [event]
        if journey.hazard_tick is not None and actor.status == "active":
            health = self._health(actor)
            if health is not None and health.current > 0:
                resolution_events.append(DamageAppliedEvent(
                    event_id=self._event_id(context, "movement.hazard_damage"),
                    target_id=actor.id,
                    damage=min(1_000_000, max(1, health.maximum // 20)),
                    injury_type="travel.route_hazard",
                    description="Injury sustained during a route hazard.",
                    expected_health_revision=health.revision,
                    expected_population_revision=self._population_revision(state, actor),
                ))
        return self._resolution(
            state,
            context,
            status="partial",
            code="route_hazard" if journey.hazard_tick is not None else "travel_interrupted",
            message="The journey was interrupted before arrival.",
            details={"journey_id": str(resolved.journey_id)},
            events=resolution_events,
            interruptions=hazard_interruption,
        )

    def _retreat(
        self, state: WorldState, actor: WorldEntity, intent: RetreatIntent, context: RuleContext
    ) -> RuleResolution:
        encounter = active_combat_opponent(state, actor)
        if encounter is None:
            return self._rejected(
                context,
                "combat_encounter_unavailable",
                "A retreat requires an active, co-located registered threat.",
            )
        return self._move(
            state,
            actor,
            MoveIntent(destination_id=intent.destination_id, route_id=intent.route_id),
            context,
            retreat_pair=encounter,
        )

    def _move(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: MoveIntent,
        context: RuleContext,
        *,
        retreat_pair: tuple[CombatEncounterComponent, WorldEntity] | None = None,
    ) -> RuleResolution:
        if retreat_pair is None and active_combat_opponent(state, actor) is not None:
            return self._rejected(
                context,
                "combat_encounter_active",
                "An active co-located threat requires an explicit retreat action.",
            )
        if actor.location_id is None:
            return self._rejected(context, "actor_has_no_location", "The character has no current location.")
        origin = state.entities.get(actor.location_id)
        destination = state.entities.get(intent.destination_id)
        if origin is None or destination is None or destination.kind not in {"place", "location"}:
            return self._rejected(context, "destination_unavailable", "The destination is not a registered place.")
        if destination.components.get("hidden") is True and destination.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "destination_unseen", "The character has not discovered that destination.")
        try:
            place = PlaceComponent.model_validate(origin.components.get("place"))
        except Exception:
            return self._rejected(context, "origin_not_traversable", "The current place has no valid route map.")
        candidates = [
            route
            for route in place.routes
            if route.to_place_id == intent.destination_id
            and (intent.route_id is None or route.route_id == intent.route_id)
        ]
        if not candidates:
            return self._rejected(context, "route_unavailable", "There is no registered route to that destination.")
        route = sorted(candidates, key=lambda item: (item.travel_ticks, str(item.route_id)))[0]
        access_issue = route_access_reason(state, actor, route, destination)
        if access_issue is not None:
            return self._rejected(context, *access_issue)
        duration_issue = self._duration_issue(state, actor, route.travel_ticks)
        if duration_issue is not None:
            return self._rejected(context, *duration_issue)

        rolls: list[RuleRoll] = []
        interruptions: list[RuleInterruption] = []
        followup: list[DomainEvent] = []
        threshold = int((route.risk * Decimal("100")).to_integral_value(rounding=ROUND_CEILING))
        if threshold > 0:
            roll = self._roll(context, "movement.route_risk", 100)
            roll = roll.model_copy(update={"outcome": "hazard" if roll.value <= threshold else "safe"})
            rolls.append(roll)
            if roll.value <= threshold:
                hazard_duration = max(1, route.travel_ticks // 2)
                interruptions.append(
                    RuleInterruption(
                        code="route_hazard",
                        message="A route hazard forces the character to stop before reaching the destination.",
                        at_tick=state.current_tick + hazard_duration,
                    )
                )
                health = self._health(actor)
                needs_event, deprivation = self._time_need_effects(
                    state, actor, hazard_duration, context, rest_delta=0
                )
                followup = []
                if needs_event is not None:
                    followup.append(needs_event)
                hazard_damage = next((event for event in followup if isinstance(event, DamageAppliedEvent)), None)
                if health is not None and health.current > 0:
                    followup.append(
                        DamageAppliedEvent(
                            event_id=self._event_id(context, "movement.hazard_damage"),
                            target_id=actor.id,
                            damage=max(1, health.maximum // 20),
                            injury_type="travel.route_hazard",
                            description="Injury sustained during a route hazard.",
                            expected_health_revision=health.revision,
                            expected_population_revision=self._population_revision(state, actor),
                        )
                    )
                    hazard_damage = followup[-1]
                if deprivation is not None and not self._damage_is_lethal(actor, hazard_damage.damage if hazard_damage else 0):
                    if hazard_damage is not None:
                        deprivation = deprivation.model_copy(
                            update={"expected_health_revision": deprivation.expected_health_revision + 1}
                        )
                    followup.append(deprivation)
                life_event = self._lifespan_event(state, actor, hazard_duration, context, followup)
                if life_event is not None:
                    followup.append(life_event)
                return self._resolution(
                    state,
                    context,
                    status="partial",
                    code="retreat_interrupted" if retreat_pair is not None else "route_hazard",
                    message=(
                        "A route hazard interrupted the retreat; the threat remains close."
                        if retreat_pair is not None
                        else "Travel was interrupted by a route hazard."
                    ),
                    details={"from_place_id": str(actor.location_id), "to_place_id": str(intent.destination_id)},
                    elapsed_ticks=hazard_duration,
                    events=followup,
                    rolls=rolls,
                    interruptions=interruptions,
                )

        if retreat_pair is not None:
            encounter, opponent = retreat_pair
            try:
                opponent_encounter = CombatEncounterComponent.model_validate(
                    opponent.components.get("combat_encounter")
                )
            except Exception:
                return self._rejected(
                    context,
                    "combat_encounter_unavailable",
                    "The registered encounter is no longer available.",
                )
            followup.append(
                CombatRetreatResolvedEvent(
                    event_id=self._event_id(context, "combat.retreat"),
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    ruleset_version=context.ruleset_version,
                    encounter_id=encounter.encounter_id,
                    actor_id=actor.id,
                    opponent_id=opponent.id,
                    route_id=route.route_id,
                    from_place_id=actor.location_id,
                    to_place_id=intent.destination_id,
                    expected_actor_encounter_revision=encounter.revision,
                    expected_opponent_encounter_revision=opponent_encounter.revision,
                    started_tick=state.current_tick,
                    arrived_tick=state.current_tick + route.travel_ticks,
                    visibility={
                        "policy": "subject_ids",
                        "subject_ids": sorted((str(actor.id), str(opponent.id))),
                    },
                )
            )
        movement = MovementCompletedEvent(
            event_id=self._event_id(context, "movement.completed"),
            actor_id=actor.id,
            route_id=route.route_id,
            from_place_id=actor.location_id,
            to_place_id=intent.destination_id,
            started_tick=state.current_tick,
            arrived_tick=state.current_tick + route.travel_ticks,
        )
        followup.append(movement)
        followup.extend(plan_async_letter_arrival_opportunities(
            state,
            actor_id=actor.id,
            place_id=intent.destination_id,
            tick=movement.arrived_tick,
            delivery_event_id=movement.event_id,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
        ))
        goal_event = opening_arrival_event(state, actor.id, intent.destination_id, movement.event_id)
        if goal_event is not None:
            followup.append(goal_event)
        needs_event, deprivation = self._time_need_effects(state, actor, route.travel_ticks, context, rest_delta=0)
        if needs_event is not None:
            followup.append(needs_event)
        if deprivation is not None:
            followup.append(deprivation)
        life_event = self._lifespan_event(state, actor, route.travel_ticks, context, followup)
        if life_event is not None:
            followup.append(life_event)
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="retreated" if retreat_pair is not None else "arrived",
            message=(
                "The character escaped the active encounter over the registered route."
                if retreat_pair is not None
                else "The character arrived by the registered route."
            ),
            details={"from_place_id": str(actor.location_id), "to_place_id": str(intent.destination_id)},
            elapsed_ticks=route.travel_ticks,
            events=followup,
            rolls=rolls,
        )
