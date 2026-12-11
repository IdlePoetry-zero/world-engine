"""Combat."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid5
from world_engine.domain.components import CombatEncounterComponent
from world_engine.domain.gameplay_events import (
    ComponentReplacedEvent,
    ConsumedResourceFlow,
    CombatExchangeResolvedEvent,
    DamageAppliedEvent,
    ResourceConsumedEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.combat import (
    COMBAT_ATTACK_POLICY,
    COMBAT_ATTACK_POLICY_V1,
    COMBAT_ATTACK_POLICY_COVER,
    COMBAT_ATTACK_ROLL_LABEL,
    COMBAT_EXCHANGE_DURATION,
    active_combat_opponent,
    combat_attack_chance,
    combat_cover_for_exchange,
    combat_covered_attack_chance,
    combat_damage,
    combat_death_protection_enabled,
)
from ..contracts import AttackIntent, RuleContext, RuleResolution
from .shared import _CONSUMPTION_SINK_TYPES, _observed_entities

class CombatHandlers:
    def _attack(self, state: WorldState, actor: WorldEntity, intent: AttackIntent, context: RuleContext) -> RuleResolution:
        duration = COMBAT_EXCHANGE_DURATION
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        target = state.entities.get(intent.target_id)
        if target is None or target.kind not in {"character", "person"} or target.status != "active":
            return self._rejected(context, "target_unavailable", "The target is not an active character.")
        if target.id == actor.id or actor.location_id is None or target.location_id != actor.location_id:
            return self._rejected(context, "target_out_of_reach", "The character and target must be different and at the same location.")
        actor_encounter = active_combat_opponent(state, actor)
        if actor_encounter is not None and actor_encounter[1].id != target.id:
            return self._rejected(
                context,
                "combat_encounter_active",
                "This character is already engaged with a different co-located threat.",
            )
        target_encounter = active_combat_opponent(state, target)
        if target_encounter is not None and target_encounter[1].id != actor.id:
            return self._rejected(
                context,
                "target_engaged",
                "The target is already engaged with another co-located character.",
            )
        if target.components.get("hidden") is True and target.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "target_unseen", "The target has not been discovered.")
        if "world.combat" in self._capabilities(actor).restrictions:
            return self._rejected(context, "combat_restricted", "This character is not permitted to attack.")
        target_health = self._health(target)
        if target_health is None:
            return self._rejected(context, "target_has_no_health", "The target has no registered health component.")
        if actor_encounter is not None:
            encounter_id = actor_encounter[0].encounter_id
            exchange_number = actor_encounter[0].exchange_count + 1
        else:
            encounter_id = uuid5(context.command_id, f"{context.ruleset_version}:combat.encounter")
            exchange_number = 1
        try:
            active_cover = combat_cover_for_exchange(
                state,
                target,
                attacker_id=actor.id,
                encounter_id=encounter_id,
                location_id=actor.location_id,
                started_tick=state.current_tick,
            )
        except (TypeError, ValueError):
            return self._rejected(context, "combat_cover_state_invalid", "The target's cover record is invalid.")
        inventory_event: ComponentReplacedEvent | None = None
        consumed: ResourceConsumedEvent | None = None
        if intent.weapon_resource_id is not None:
            weapon = self._holder_account(state, actor.id, intent.weapon_resource_id)
            sink = self._system_account(state, intent.weapon_resource_id, _CONSUMPTION_SINK_TYPES)
            if weapon is None or sink is None or weapon.balance < 1:
                return self._rejected(context, "weapon_unavailable", "The character lacks one unit of the required weapon resource.")
            try:
                inventory_event, _ = self._inventory_reduction(
                    state, actor, [(self._account_id(state, weapon), intent.weapon_resource_id, Decimal("1"))],
                    context, "attack.weapon_inventory",
                )
            except ValueError as exc:
                return self._rejected(context, "weapon_unavailable", str(exc))
            consumed = ResourceConsumedEvent(
                event_id=self._event_id(context, "attack.weapon_cost"),
                consumer_id=actor.id,
                purpose="combat.weapon_resource",
                flows=[
                    ConsumedResourceFlow(
                        holder_account_id=self._account_id(state, weapon),
                        sink_account_id=self._account_id(state, sink),
                        resource_id=intent.weapon_resource_id,
                        quantity=Decimal("1"),
                    )
                ],
            )
        attack_policy = (
            COMBAT_ATTACK_POLICY_COVER
            if active_cover is not None
            else COMBAT_ATTACK_POLICY if intent.weapon_resource_id is not None else COMBAT_ATTACK_POLICY_V1
        )
        chance = combat_attack_chance(actor, target, weapon_resource_id=intent.weapon_resource_id)
        if active_cover is not None:
            chance = combat_covered_attack_chance(chance)
        roll = self._roll(context, COMBAT_ATTACK_ROLL_LABEL, 100)
        hit = roll.value <= chance
        roll = roll.model_copy(update={"outcome": "hit" if hit else "miss"})
        damage_amount = combat_damage(actor, weapon_resource_id=intent.weapon_resource_id) if hit else 0
        encounter_resolved = hit and damage_amount >= target_health.current
        target_incapacitated = encounter_resolved and combat_death_protection_enabled(state, target)
        incapacitation_message = "The hit incapacitated the target and ended the encounter."
        existing_actor_encounter = (
            CombatEncounterComponent.model_validate(actor.components["combat_encounter"])
            if actor.components.get("combat_encounter") is not None
            else None
        )
        existing_target_encounter = (
            CombatEncounterComponent.model_validate(target.components["combat_encounter"])
            if target.components.get("combat_encounter") is not None
            else None
        )
        exchange_event = CombatExchangeResolvedEvent(
            event_id=self._event_id(context, "combat.exchange"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            policy_version=attack_policy,
            encounter_id=encounter_id,
            exchange_number=exchange_number,
            actor_id=actor.id,
            target_id=target.id,
            location_id=actor.location_id,
            expected_actor_encounter_revision=(existing_actor_encounter.revision if existing_actor_encounter else None),
            expected_target_encounter_revision=(existing_target_encounter.revision if existing_target_encounter else None),
            started_tick=state.current_tick,
            resolved_tick=state.current_tick + duration,
            chance_percent=chance,
            roll=roll.value,
            roll_digest=roll.digest,
            outcome="hit" if hit else "miss",
            weapon_resource_id=intent.weapon_resource_id,
            encounter_status="resolved" if encounter_resolved else "active",
            damage_event_id=(self._event_id(context, "combat.damage") if hit else None),
            damage=damage_amount,
            expected_target_health_revision=(target_health.revision if hit else None),
            visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor.id), str(target.id)))},
        )
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events: list[DomainEvent] = [item for item in (inventory_event, needs_event, consumed) if item is not None]
        damage = None
        if hit:
            damage = DamageAppliedEvent(
                event_id=self._event_id(context, "combat.damage"),
                target_id=target.id,
                source_id=actor.id,
                damage=damage_amount,
                injury_type="combat.weapon" if intent.weapon_resource_id else "core.injury.blunt",
                description="Injury sustained in a registered combat action.",
                expected_health_revision=target_health.revision,
                expected_population_revision=self._population_revision(state, target),
                source_event_ids=[exchange_event.event_id],
            )
        events.append(exchange_event)
        if damage is not None:
            events.append(damage)
        if deprivation is not None:
            events.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "The attack resolved as the character reached the end of their lifespan."
        elif deprivation is not None and self._damage_is_lethal(actor, deprivation.damage):
            status, code, message = "failed", "died_of_deprivation", "The character died from hunger or thirst during the attack."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "The attack resolved, but hunger or thirst caused an injury."
        elif target_incapacitated:
            status, code, message = "succeeded", "combat_target_incapacitated", incapacitation_message
        elif hit:
            status, code, message = "succeeded", "attack_hit", "The attack hit and caused a registered injury."
        else:
            status, code, message = "failed", "attack_missed", "The attack missed."
        if target_incapacitated and status != "succeeded":
            message = f"{message} {incapacitation_message}"
        return self._resolution(
            state, context, status=status, code=code, message=message,
            details={"target_id": str(target.id), "hit_chance_percent": chance,
                     "damage": damage.damage if damage else 0,
                     "encounter_id": str(encounter_id), "exchange_number": exchange_number,
                     **({"target_incapacitated": True} if target_incapacitated else {})},
            elapsed_ticks=duration, events=events, rolls=[roll],
        )
