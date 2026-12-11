"""Care."""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR
from world_engine.domain.gameplay_events import (
    ConsumedResourceFlow,
    HealthRestoredEvent,
    InjuryTreatedEvent,
    ProvenanceReference,
    ResourceConsumedEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.treatment import (
    INJURY_TREATMENT_DURATION,
    INJURY_TREATMENT_HEALING,
    INJURY_TREATMENT_MIN_CARE,
    INJURY_TREATMENT_POLICY,
    care_skill,
    is_medicine_resource,
    settled_treatment_place,
)
from world_engine.domain.needs import resource_matches_need
from ..contracts import ConsumeIntent, RuleContext, RuleResolution, TreatInjuryIntent
from .shared import _CONSUMPTION_SINK_TYPES, _observed_entities

class CareHandlers:
    def _consume(
        self, state: WorldState, actor: WorldEntity, intent: ConsumeIntent, context: RuleContext
    ) -> RuleResolution:
        duration = intent.duration_ticks
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        suitable = (
            is_medicine_resource(intent.resource_id) if intent.need == "health"
            else resource_matches_need(state.metadata, intent.resource_id, intent.need)
        )
        if not suitable:
            return self._rejected(context, "resource_not_suitable", f"{intent.resource_id} cannot restore {intent.need}.")
        source = self._holder_account(state, actor.id, intent.resource_id)
        sink = self._system_account(state, intent.resource_id, _CONSUMPTION_SINK_TYPES)
        if source is None or sink is None:
            return self._rejected(context, "resource_account_missing", "A matching holder or consumption sink account is missing.")
        if source.balance < intent.quantity:
            return self._rejected(context, "insufficient_resource", "The character does not hold enough of that resource.")
        try:
            inventory_event, _ = self._inventory_reduction(
                state,
                actor,
                [(self._account_id(state, source), intent.resource_id, intent.quantity)],
                context,
                "consume.inventory",
            )
        except ValueError as exc:
            return self._rejected(context, "inventory_insufficient", str(exc))
        consumed = ResourceConsumedEvent(
            event_id=self._event_id(context, "consume.resource"),
            consumer_id=actor.id,
            purpose=f"need:{intent.need}",
            flows=[
                ConsumedResourceFlow(
                    holder_account_id=self._account_id(state, source),
                    sink_account_id=self._account_id(state, sink),
                    resource_id=intent.resource_id,
                    quantity=intent.quantity,
                )
            ],
        )
        effects: list[DomainEvent] = [item for item in (inventory_event,) if item is not None]
        effects.append(consumed)
        restoration: dict[str, int] = {}
        if intent.need in {"food", "water"}:
            needs = self._needs(actor)
            need_value = getattr(needs, intent.need) if needs is not None else None
            if needs is None or need_value is None:
                return self._rejected(context, "need_missing", f"The character has no tracked {intent.need} need.")
            points = int((intent.quantity * Decimal("10")).to_integral_value(rounding=ROUND_FLOOR))
            if points <= 0:
                return self._rejected(context, "quantity_too_small", "The quantity is too small to restore a need.")
            if need_value.value >= 100:
                return self._rejected(context, "need_satisfied", f"The character's {intent.need} need is already satisfied.")
            restoration[intent.need] = points
        else:
            health = self._health(actor)
            if health is None or health.current >= health.maximum:
                return self._rejected(context, "healing_unavailable", "The character has no health deficit to treat.")
            points = int((intent.quantity * Decimal("10")).to_integral_value(rounding=ROUND_FLOOR))
            if points <= 0:
                return self._rejected(context, "quantity_too_small", "The quantity is too small to restore health.")
            points = min(points, health.maximum - health.current)

        needs_event, deprivation = self._time_need_effects(
            state, actor, duration, context, rest_delta=0, restore=restoration
        )
        if needs_event is not None:
            effects.append(needs_event)
        if intent.need == "health":
            health = self._health(actor)
            healing = HealthRestoredEvent(
                event_id=self._event_id(context, "consume.healing"),
                target_id=actor.id,
                amount=points,
                method="core.medicine",
                expected_health_revision=health.revision,
                source_event_ids=[consumed.event_id],
            )
            effects.append(healing)
            if deprivation is not None:
                deprivation = deprivation.model_copy(
                    update={"expected_health_revision": deprivation.expected_health_revision + 1}
                )
        if deprivation is not None:
            effects.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, effects)
        if life_event is not None:
            effects.append(life_event)
        killed = deprivation is not None and self._damage_is_lethal(actor, deprivation.damage)
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "The character reached the end of their lifespan while consuming the resource."
        elif killed:
            status, code, message = "failed", "died_of_deprivation", "The character died from hunger or thirst during the action."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "The resource was consumed, but hunger or thirst caused an injury."
        else:
            status, code, message = "succeeded", "consumed", f"The character consumed {intent.resource_id} to address {intent.need}."
        return self._resolution(
            state,
            context,
            status=status,
            code=code,
            message=message,
            details={"need": intent.need, "resource_id": intent.resource_id, "quantity": format(intent.quantity, "f")},
            elapsed_ticks=duration,
            events=effects,
        )

    def _treat_injury(
        self, state: WorldState, actor: WorldEntity, intent: TreatInjuryIntent, context: RuleContext
    ) -> RuleResolution:
        target = state.entities.get(intent.target_id)
        if actor.status != "active":
            return self._rejected(context, "healer_unavailable", "Injury treatment requires an active healer.")
        if (
            target is None or target.kind not in {"character", "person"}
            or target.status not in {"active", "incapacitated"}
        ):
            return self._rejected(
                context, "treatment_target_unavailable", "Injury treatment requires an active or incapacitated patient.",
            )
        if actor.location_id is None or target.location_id != actor.location_id:
            return self._rejected(context, "treatment_target_out_of_reach", "The healer and patient must be at the same place.")
        if target.id != actor.id and target.components.get("hidden") is True and target.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "target_unseen", "The treatment target is not visible to the healer.")
        if settled_treatment_place(state, actor.location_id) is None:
            return self._rejected(
                context,
                "treatment_location_unavailable",
                "Injury treatment requires an active registered settlement or building.",
            )
        skill = care_skill(actor)
        if skill is None:
            return self._rejected(context, "care_skill_unavailable", "The healer has no registered care skill.")
        skill_revision, skill_level = skill
        if skill_level < INJURY_TREATMENT_MIN_CARE:
            return self._rejected(context, "care_skill_insufficient", "Injury treatment requires skill.care level 10 or higher.")
        if not is_medicine_resource(intent.medicine_resource_id):
            return self._rejected(context, "resource_not_suitable", "The selected resource is not a registered medicine.")
        try:
            health = self._health(target)
        except Exception:
            health = None
        if health is None:
            return self._rejected(context, "health_unavailable", "The treatment target has no registered health component.")
        recovering_patient = target.status == "incapacitated"
        if recovering_patient and health.incapacitating_injury_id != intent.injury_id:
            return self._rejected(context, "injury_unavailable", "Treat the injury that incapacitated the patient first.")
        injury_index = next(
            (index for index, injury in enumerate(health.injuries) if injury.injury_id == intent.injury_id),
            None,
        )
        if injury_index is None or health.injuries[injury_index].treated:
            return self._rejected(context, "injury_unavailable", "Choose one known, existing injury that has not been treated.")
        duration = INJURY_TREATMENT_DURATION
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        source = self._holder_account(state, actor.id, intent.medicine_resource_id)
        sink = self._system_account(state, intent.medicine_resource_id, _CONSUMPTION_SINK_TYPES)
        if source is None or sink is None or source.balance < 1:
            return self._rejected(context, "medicine_unavailable", "The healer needs one unit of held medicine.")
        try:
            inventory_event, _ = self._inventory_reduction(
                state,
                actor,
                [(self._account_id(state, source), intent.medicine_resource_id, Decimal("1"))],
                context,
                "injury_treatment.inventory",
            )
        except ValueError as exc:
            return self._rejected(context, "medicine_unavailable", str(exc))
        consumed = ResourceConsumedEvent(
            event_id=self._event_id(context, "injury_treatment.supply"),
            consumer_id=actor.id,
            purpose="injury_treatment",
            flows=[ConsumedResourceFlow(
                holder_account_id=self._account_id(state, source),
                sink_account_id=self._account_id(state, sink),
                resource_id=intent.medicine_resource_id,
                quantity=Decimal("1"),
            )],
        )
        healing_amount = min(INJURY_TREATMENT_HEALING, health.maximum - health.current)
        treatment = InjuryTreatedEvent(
            event_id=self._event_id(context, "injury_treatment.applied"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            policy_version=INJURY_TREATMENT_POLICY,
            healer_id=actor.id,
            target_id=target.id,
            injury_id=intent.injury_id,
            location_id=actor.location_id,
            expected_health_revision=health.revision,
            expected_skills_revision=skill_revision,
            skill_level=skill_level,
            medicine_resource_id=intent.medicine_resource_id,
            consumed_event_id=consumed.event_id,
            started_tick=state.current_tick,
            resolved_tick=state.current_tick + duration,
            healing_amount=healing_amount,
            provenance=[ProvenanceReference(kind="rule", reference_id=INJURY_TREATMENT_POLICY)],
            visibility={"policy": "subject_ids", "subject_ids": sorted({str(actor.id), str(target.id)})},
        )
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events: list[DomainEvent] = [event for event in (inventory_event, consumed, needs_event) if event is not None]
        events.append(treatment)
        healing: HealthRestoredEvent | None = None
        if healing_amount > 0:
            healing = HealthRestoredEvent(
                event_id=self._event_id(context, "injury_treatment.heal"),
                target_id=target.id,
                amount=healing_amount,
                method="core.injury_treatment",
                expected_health_revision=health.revision + 1,
                source_event_ids=[consumed.event_id, treatment.event_id],
            )
            events.append(healing)
        if deprivation is not None:
            if deprivation.target_id == target.id:
                deprivation = deprivation.model_copy(update={
                    "expected_health_revision": deprivation.expected_health_revision + 1 + int(healing_amount > 0),
                })
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)

        actor_health = self._health(actor)
        effective_actor_health = (actor_health.current if actor_health is not None else 0)
        if target.id == actor.id:
            effective_actor_health += healing_amount
        died = deprivation is not None and deprivation.target_id == actor.id and deprivation.damage >= effective_actor_health
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "Treatment completed as the healer reached the end of their lifespan."
        elif died:
            status, code, message = "failed", "died_of_deprivation", "The healer died from hunger or thirst during treatment."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "Treatment completed, but hunger or thirst caused an injury."
        elif recovering_patient:
            status, code, message = "succeeded", "injury_treated", "Treatment of the disabling injury ended the patient's incapacitation."
        else:
            status, code, message = "succeeded", "injury_treated", (
                "The selected injury was treated and up to five health was restored."
                if healing_amount > 0
                else "The selected injury was treated at full health."
            )
        if recovering_patient and status != "succeeded":
            message += " Treatment of the disabling injury ended the patient's incapacitation."
        return self._resolution(
            state,
            context,
            status=status,
            code=code,
            message=message,
            details={
                "target_id": str(target.id),
                "injury_id": str(intent.injury_id),
                "resource_id": intent.medicine_resource_id,
                "healing_amount": healing_amount,
                "duration_seconds": duration,
                **({"patient_recovered": True} if recovering_patient else {}),
            },
            elapsed_ticks=duration,
            events=events,
        )
