"""Versioned, deterministic combat policy helpers shared by rules and reducers."""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from .components import AttributesComponent, CombatCoverComponent, CombatEncounterComponent, SkillsComponent
from .models import WorldEntity, WorldState


COMBAT_ATTACK_POLICY_V1 = "combat.attack.v1"
COMBAT_ATTACK_POLICY = "combat.attack.v2"
COMBAT_ATTACK_POLICY_COVER = "combat.attack.v3"
COMBAT_ATTACK_POLICIES = frozenset({
    COMBAT_ATTACK_POLICY_V1, COMBAT_ATTACK_POLICY, COMBAT_ATTACK_POLICY_COVER,
})
COMBAT_ATTACK_ROLL_LABEL = "combat.attack"
COMBAT_EXCHANGE_DURATION = 10
COMBAT_WEAPON_HIT_BONUS = 8
COMBAT_WEAPON_DAMAGE_BONUS = 4
COMBAT_COVER_POLICY = "combat.cover.v1"
COMBAT_COVER_DURATION = 10
COMBAT_COVER_WINDOW = 300
COMBAT_COVER_ATTACK_PENALTY = 25


def combat_roll_digest(
    *, world_id: UUID, branch_id: UUID, command_id: UUID, ruleset_version: str, label: str,
) -> str:
    """Match the stable command-scoped roll derivation used by RuleEngine._roll."""
    material = ":".join(
        (str(world_id), str(branch_id), str(command_id), ruleset_version, label)
    ).encode("utf-8")
    return sha256(material).hexdigest()


def combat_roll_value(digest: str, maximum: int) -> int:
    return int(digest, 16) % maximum + 1


def combat_skill_level(entity: WorldEntity, skill_ids: tuple[str, ...]) -> Decimal:
    raw = entity.components.get("skills")
    if raw is None:
        return Decimal("0")
    try:
        skills = SkillsComponent.model_validate(raw)
    except Exception:
        return Decimal("0")
    return max((skills.skills[item].level for item in skill_ids if item in skills.skills), default=Decimal("0"))


def combat_attribute_int(entity: WorldEntity, attribute_id: str, default: int = 0) -> int:
    raw = entity.components.get("attributes")
    if raw is None:
        return default
    try:
        attributes = AttributesComponent.model_validate(raw)
        value = attributes.values.get(attribute_id, default)
        if isinstance(value, bool):
            return default
        number = Decimal(str(value))
    except Exception:
        return default
    if not number.is_finite():
        return default
    return max(-100, min(100, int(number)))


def combat_weapon_bonuses(weapon_resource_id: str | None) -> tuple[int, int]:
    """Return deterministic (hit_bonus, damage_bonus) when attacking with a registered weapon resource."""
    if weapon_resource_id is None:
        return (0, 0)
    return (COMBAT_WEAPON_HIT_BONUS, COMBAT_WEAPON_DAMAGE_BONUS)


def combat_attack_chance(
    actor: WorldEntity, target: WorldEntity, *, weapon_resource_id: str | None = None,
) -> int:
    attack_skill = max(
        combat_skill_level(actor, ("skill.combat", "skill.melee", "skill.accuracy")),
        Decimal("0"),
    )
    defense_skill = max(
        combat_skill_level(target, ("skill.defense", "skill.evasion")),
        Decimal("0"),
    )
    strength = combat_attribute_int(actor, "attribute.strength", 0)
    agility = combat_attribute_int(target, "attribute.agility", 0)
    weapon_hit_bonus, _ = combat_weapon_bonuses(weapon_resource_id)
    return max(
        5,
        min(
            95,
            55
            + int(attack_skill // Decimal("2"))
            + strength
            + weapon_hit_bonus
            - int(defense_skill // Decimal("2"))
            - agility,
        ),
    )


def combat_covered_attack_chance(base_chance: int) -> int:
    """Apply the registered one-shot cover penalty without dropping below 5%."""
    return max(5, base_chance - COMBAT_COVER_ATTACK_PENALTY)


def combat_damage(actor: WorldEntity, *, weapon_resource_id: str | None = None) -> int:
    attack_skill = max(
        combat_skill_level(actor, ("skill.combat", "skill.melee", "skill.accuracy")),
        Decimal("0"),
    )
    strength = combat_attribute_int(actor, "attribute.strength", 0)
    _, weapon_damage_bonus = combat_weapon_bonuses(weapon_resource_id)
    return max(
        1,
        min(
            1_000_000,
            5 + int(attack_skill // Decimal("20")) + max(-4, min(15, strength // 5)) + weapon_damage_bonus,
        ),
    )


def combat_death_protection_enabled(state: WorldState, target: WorldEntity) -> bool:
    if target.id == state.player_id or target.status != "active":
        return False
    capabilities = target.components.get("capabilities")
    if isinstance(capabilities, dict) and capabilities.get("combat_death_protection") is True:
        return True
    from .world_constraints import actor_has_hard_guard

    return actor_has_hard_guard(state, target.id, "no_death")


def active_combat_opponent(state: WorldState, actor: WorldEntity) -> tuple[CombatEncounterComponent, WorldEntity] | None:
    """Return a live, symmetric, co-located encounter; ignore stale closed-off threats."""
    raw = actor.components.get("combat_encounter")
    if raw is None:
        return None
    try:
        encounter = CombatEncounterComponent.model_validate(raw)
    except Exception:
        return None
    if encounter.status != "active" or actor.location_id != encounter.location_id:
        return None
    opponent = state.entities.get(encounter.opponent_id)
    if (
        opponent is None
        or opponent.kind not in {"character", "person"}
        or opponent.status != "active"
        or opponent.location_id != encounter.location_id
    ):
        return None
    try:
        other = CombatEncounterComponent.model_validate(opponent.components.get("combat_encounter"))
    except Exception:
        return None
    if (
        other.status != "active"
        or other.encounter_id != encounter.encounter_id
        or other.opponent_id != actor.id
        or other.location_id != encounter.location_id
        or other.started_tick != encounter.started_tick
        or other.exchange_count != encounter.exchange_count
        or other.last_event_id != encounter.last_event_id
        or other.last_damage_event_id != encounter.last_damage_event_id
    ):
        return None
    return encounter, opponent


def combat_cover_for_exchange(
    state: WorldState,
    target: WorldEntity,
    *,
    attacker_id: UUID,
    encounter_id: UUID,
    location_id: UUID,
    started_tick: int,
) -> CombatCoverComponent | None:
    """Return a live guard only for its named protector and exact current encounter."""
    raw = target.components.get("combat_cover")
    if raw is None:
        return None
    cover = CombatCoverComponent.model_validate(raw)
    if (
        not cover.active
        or cover.protected_id != target.id
        or cover.opponent_id != attacker_id
        or cover.encounter_id != encounter_id
        or cover.location_id != location_id
        or cover.placed_tick > started_tick
        or cover.expires_tick < started_tick
        or target.location_id != location_id
    ):
        return None
    pair = active_combat_opponent(state, target)
    protector = state.entities.get(cover.protector_id)
    if (
        pair is None
        or pair[0].encounter_id != encounter_id
        or pair[1].id != attacker_id
        or protector is None
        or protector.kind not in {"character", "person"}
        or protector.status != "active"
        or protector.location_id != location_id
        or active_combat_opponent(state, protector) is not None
    ):
        return None
    return cover
