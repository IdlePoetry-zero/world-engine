"""Health."""

from __future__ import annotations

from ..errors import InvalidEvent
from ..player_continuation import validate_player_character_continued_batch
from ..gameplay_events import (
    DamageAppliedEvent,
    HealthRestoredEvent,
    InjuryTreatedEvent,
    LifeEndedEvent,
    PlayerCharacterContinuedEvent,
)
from ..cultivation_breakthrough_events import CultivationBreakthroughResolvedEvent
from ..components import (
    CombatEncounterComponent,
    HealthComponent,
    LifeComponent,
    InventoryComponent,
    InjuryRecord,
    ProgressionComponent,
    SkillsComponent,
    LifeComponent,
)
from ..combat import combat_damage, combat_death_protection_enabled
from ..treatment import (
    INJURY_TREATMENT_DURATION,
    INJURY_TREATMENT_HEALING,
    INJURY_TREATMENT_MIN_CARE,
    care_skill,
    is_medicine_resource,
    settled_treatment_place,
)
from ..models import DomainEvent, WorldState
from ._population import _apply_population_departure
from . import _validated_state

def reduce_health(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, DamageAppliedEvent):
        target = state.entities.get(event.target_id)
        if target is None or target.kind not in {"character", "person"}:
            raise InvalidEvent("Damage target must be an existing character.")
        if target.status in {"dead", "retired"}:
            raise InvalidEvent("A terminal character cannot take damage.")
        if event.source_id is not None and event.source_id not in state.entities:
            raise InvalidEvent("Damage source entity does not exist.")
        if event.source_event_ids:
            if len(event.source_event_ids) != 1 or event.source_id is None:
                raise InvalidEvent("A causally linked combat injury must cite exactly one exchange and source character.")
            try:
                encounter = CombatEncounterComponent.model_validate(target.components.get("combat_encounter"))
            except Exception as exc:
                raise InvalidEvent("A combat injury must follow its registered exchange event.") from exc
            source = state.entities.get(event.source_id)
            allowed_damages = (
                {
                    combat_damage(source),
                    *(
                        (combat_damage(source, weapon_resource_id="combat.weapon"),)
                        if event.injury_type == "combat.weapon"
                        else ()
                    ),
                }
                if source is not None
                else set()
            )
            if (
                source is None
                or encounter.last_event_id != event.source_event_ids[0]
                or encounter.last_damage_event_id != event.event_id
                or encounter.opponent_id != source.id
                or encounter.last_outcome != "hit"
                or event.damage not in allowed_damages
            ):
                raise InvalidEvent("Combat injury does not match the referenced exchange outcome.")
        try:
            health = HealthComponent.model_validate(target.components.get("health"))
        except Exception as exc:
            raise InvalidEvent("Damage target has no valid health component.") from exc
        if health.revision != event.expected_health_revision:
            raise InvalidEvent("Damage expected_health_revision does not match current health revision.")
        remaining = max(0, health.current - event.damage)
        status = target.status
        incapacitating_injury_id = health.incapacitating_injury_id
        if remaining == 0:
            if event.source_event_ids and combat_death_protection_enabled(state, target):
                remaining = 1
                status = "incapacitated"
                incapacitating_injury_id = event.event_id
            else:
                status = "dead"
                incapacitating_injury_id = None
        severity = min(100, max(1, (event.damage * 100 + health.maximum - 1) // health.maximum))
        injury = InjuryRecord(
            injury_id=event.event_id,
            injury_type=event.injury_type,
            severity=severity,
            started_tick=state.current_tick,
            cause_event_id=event.event_id,
            treated=False,
            description=event.description,
        )
        updated_health = health.model_copy(update={
            "current": remaining,
            "injuries": [*health.injuries, injury],
            "incapacitating_injury_id": incapacitating_injury_id,
            "revision": health.revision + 1,
        })
        components = {**target.components, "health": updated_health.model_dump(mode="json")}
        updated_target = target.model_copy(update={"components": components, "status": status})
        entities = {**state.entities, event.target_id: updated_target}
        if remaining == 0:
            entities = _apply_population_departure(
                state,
                target,
                updated_target,
                expected_population_revision=event.expected_population_revision,
            )
        return _validated_state(state, {"entities": entities})

    if isinstance(event, InjuryTreatedEvent):
        try:
            event = InjuryTreatedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Injury treatment failed registered-policy validation: {exc}") from exc
        healer = state.entities.get(event.healer_id)
        target = state.entities.get(event.target_id)
        if (
            healer is None or healer.kind not in {"character", "person"} or healer.status != "active"
            or target is None or target.kind not in {"character", "person"}
            or target.status not in {"active", "incapacitated"}
        ):
            raise InvalidEvent("Injury treatment requires an active healer and a living patient eligible for treatment.")
        if (
            state.current_tick != event.resolved_tick
            or event.started_tick != state.current_tick - INJURY_TREATMENT_DURATION
        ):
            raise InvalidEvent("Injury treatment must resolve at its registered thirty-minute world-time boundary.")
        if (
            healer.location_id != event.location_id
            or target.location_id != event.location_id
            or settled_treatment_place(state, event.location_id) is None
        ):
            raise InvalidEvent("Injury treatment requires healer and patient at an active settlement or building.")
        if target.id != healer.id and target.components.get("hidden") is True and not any(
            record.subject_id == target.id
            and healer.id in {record.holder_id, record.owner_id}
            and record.kind == "observation"
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
            for record in state.knowledge
        ):
            raise InvalidEvent("An injury treatment target must be visible to the healer.")
        skill = care_skill(healer)
        if (
            skill is None
            or skill[0] != event.expected_skills_revision
            or skill[1] != event.skill_level
            or skill[1] < INJURY_TREATMENT_MIN_CARE
        ):
            raise InvalidEvent("Injury treatment requires current registered skill.care at level 10 or higher.")
        if not is_medicine_resource(event.medicine_resource_id):
            raise InvalidEvent("Injury treatment requires a registered medicine resource.")
        try:
            health = HealthComponent.model_validate(target.components.get("health"))
        except Exception as exc:
            raise InvalidEvent("Injury treatment target has no valid health component.") from exc
        if target.status == "incapacitated" and health.incapacitating_injury_id != event.injury_id:
            raise InvalidEvent("An incapacitated patient must receive treatment for the exact incapacitating injury.")
        if health.revision != event.expected_health_revision:
            raise InvalidEvent("Injury treatment health revision is stale.")
        if event.healing_amount != min(
            INJURY_TREATMENT_HEALING, health.maximum - health.current
        ):
            raise InvalidEvent("Injury treatment healing amount does not match the current health deficit.")
        injury_index = next((index for index, injury in enumerate(health.injuries)
                             if injury.injury_id == event.injury_id), None)
        if injury_index is None or health.injuries[injury_index].treated:
            raise InvalidEvent("Injury treatment must select one existing untreated injury.")
        injuries = list(health.injuries)
        injuries[injury_index] = injuries[injury_index].model_copy(update={
            "treated": True,
            "treated_event_id": event.event_id,
            "treated_tick": state.current_tick,
        })
        updated_health = health.model_copy(update={
            "injuries": injuries,
            "incapacitating_injury_id": None,
            "revision": health.revision + 1,
        })
        return _validated_state(state, {"entities": {
            **state.entities,
            target.id: target.model_copy(update={
                "components": {**target.components, "health": updated_health.model_dump(mode="json")},
                "status": "active",
            }),
        }})

    if isinstance(event, HealthRestoredEvent):
        target = state.entities.get(event.target_id)
        if target is None or target.kind not in {"character", "person"}:
            raise InvalidEvent("Healing target must be an existing character.")
        if target.status in {"dead", "retired"}:
            raise InvalidEvent("A terminal character cannot be healed.")
        try:
            health = HealthComponent.model_validate(target.components.get("health"))
        except Exception as exc:
            raise InvalidEvent("Healing target has no valid health component.") from exc
        if health.revision != event.expected_health_revision:
            raise InvalidEvent("Healing expected_health_revision does not match current health revision.")
        if health.current == health.maximum:
            raise InvalidEvent("A fully healthy character cannot benefit from healing.")
        if event.method == "core.injury_treatment":
            if len(event.source_event_ids) != 2 or event.amount > INJURY_TREATMENT_HEALING:
                raise InvalidEvent("Injury healing must cite its supply and treatment event and stay within the registered cap.")
            if event.expected_health_revision < 2:
                raise InvalidEvent("Injury healing must follow its health-revision treatment event.")
            if not any(
                injury.treated
                and injury.treated_event_id == event.source_event_ids[1]
                and injury.treated_tick == state.current_tick
                for injury in health.injuries
            ):
                raise InvalidEvent("Injury healing must follow treatment of a selected injury in this event batch.")
            if event.amount != min(INJURY_TREATMENT_HEALING, health.maximum - health.current):
                raise InvalidEvent("Injury healing amount does not match the registered health-recovery cap.")
        updated_health = health.model_copy(
            update={"current": min(health.maximum, health.current + event.amount), "revision": health.revision + 1}
        )
        components = {**target.components, "health": updated_health.model_dump(mode="json")}
        updated_target = target.model_copy(update={"components": components})
        return _validated_state(state, {"entities": {**state.entities, event.target_id: updated_target}})

    if isinstance(event, CultivationBreakthroughResolvedEvent):
        plan = event.plan
        actor = state.entities.get(plan.actor_id)
        if (
            actor is None
            or actor.kind not in {"character", "person"}
            or actor.status != "active"
            or state.current_tick != plan.resolved_tick
        ):
            raise InvalidEvent("A breakthrough outcome must resolve for its active actor at the registered tick.")
        try:
            progression = ProgressionComponent.model_validate(actor.components.get("progression"))
            skills = SkillsComponent.model_validate(actor.components.get("skills"))
            health = HealthComponent.model_validate(actor.components.get("health"))
            inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
        except Exception as exc:
            raise InvalidEvent("A breakthrough outcome requires valid actor progression, skills, health and inventory.") from exc
        if (
            progression.revision != plan.expected_progression_revision
            or progression.milestones != plan.expected_progression_milestones
            or skills.revision != plan.expected_skills_revision
            or health.revision != plan.expected_health_revision
            or inventory != plan.resulting_inventory
        ):
            raise InvalidEvent("Breakthrough outcome component expectations do not match its pre-state and FIFO effect.")
        for expectation in plan.account_expectations:
            account = state.resources.get(expectation.account_id)
            if (
                account is None
                or account.resource_id != expectation.resource_id
                or account.account_type != expectation.account_type
                or account.owner_id != expectation.owner_id
                or account.balance != expectation.resulting_balance
            ):
                raise InvalidEvent("Breakthrough outcome qi ledger does not match its exact consumed flows.")
        if plan.outcome == "failed":
            return state
        next_progression = plan.resulting_progression
        if next_progression is None:
            raise InvalidEvent("A successful breakthrough must carry its registered progression result.")
        components = {**actor.components, "progression": next_progression.model_dump(mode="json")}
        return _validated_state(state, {"entities": {
            **state.entities,
            actor.id: actor.model_copy(update={"components": components}),
        }})

    if isinstance(event, LifeEndedEvent):
        target = state.entities.get(event.entity_id)
        if target is None or target.kind not in {"character", "person"}:
            raise InvalidEvent("Life-expiry target must be an existing character.")
        if target.status in {"dead", "retired"}:
            raise InvalidEvent("A terminal character's lifespan cannot be resolved again.")
        try:
            life = LifeComponent.model_validate(target.components.get("life"))
        except Exception as exc:
            raise InvalidEvent("Life-expiry target has no valid registered life component.") from exc
        if life.revision != event.expected_life_revision:
            raise InvalidEvent("Life-expiry expected_life_revision does not match stored life.")
        if life.is_immortal or life.lifespan_ticks is None:
            raise InvalidEvent("An immortal or open-ended character has no fixed lifespan expiry.")
        if state.current_tick < life.birth_tick + life.lifespan_ticks:
            raise InvalidEvent("A character cannot die of lifespan before its registered lifespan expires.")
        components = dict(target.components)
        raw_health = components.get("health")
        if raw_health is not None:
            try:
                health = HealthComponent.model_validate(raw_health)
            except Exception as exc:
                raise InvalidEvent("Life-expiry target has an invalid health component.") from exc
            if health.current > 0:
                health = health.model_copy(update={
                    "current": 0, "incapacitating_injury_id": None, "revision": health.revision + 1,
                })
            components["health"] = health.model_dump(mode="json")
        updated = target.model_copy(update={"status": "dead", "components": components})
        entities = _apply_population_departure(
            state,
            target,
            updated,
            expected_population_revision=event.expected_population_revision,
        )
        return _validated_state(state, {"entities": entities})

    if isinstance(event, PlayerCharacterContinuedEvent):
        validate_player_character_continued_batch(
            state,
            event.actor_id,
            [event],
            world_id=event.world_id,
            branch_id=event.branch_id,
            command_id=event.command_id,
            ruleset_version=event.ruleset_version,
            command_type=None,
            command_payload=None,
        )
        return _validated_state(state, {"player_id": event.new_player_id})
    raise InvalidEvent(f"Unexpected event {event.type!r} in health reducer.")
