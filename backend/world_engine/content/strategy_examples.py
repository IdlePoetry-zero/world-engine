"""Authored operating policies with no required story outcome."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid5

from world_engine.domain.models import ResourceAccount, WorldState


@dataclass(frozen=True)
class _ReserveIntent:
    intent_id: str
    title: str
    minimum_members: int
    focus_floor_units: int
    action_units: int
    source_floor_units: int
    reserve_ceiling_units: int


_RESERVE_INTENTS = {
    "readiness": _ReserveIntent("readiness", "Safety and readiness", 3, 8, 2, 3, 6),
    "records": _ReserveIntent("records", "Evidence and records", 2, 7, 1, 2, 4),
    "access": _ReserveIntent("access", "Access and advice", 2, 5, 1, 2, 4),
    "stewardship": _ReserveIntent("stewardship", "Stewardship and recovery", 2, 7, 2, 3, 6),
    "maintenance": _ReserveIntent("maintenance", "Maintenance and repair", 2, 6, 2, 3, 6),
    "supply": _ReserveIntent("supply", "Supply coordination", 3, 5, 2, 2, 6),
    "practice": _ReserveIntent("practice", "Practice and learning", 3, 6, 1, 2, 4),
    "service": _ReserveIntent("service", "Service continuity", 2, 5, 2, 2, 6),
    "community": _ReserveIntent("community", "Local service", 2, 5, 1, 2, 4),
}


_RESERVE_INTENT_TERMS = (
    ("readiness", (
        "safety", "rescue", "evacuat", "emergency", "watch", "patrol", "warden", "hazard", "night shift",
        "worker", "警戒", "巡查", "值勤", "应急", "救援",
    )),
    ("records", (
        "record", "research", "lab", "monitor", "data", "measure", "verify", "survey", "evidence",
        "provenance", "档案", "调查", "研究", "记录", "测量", "核验",
    )),
    ("access", (
        "tenant", "access", "rights", "legal aid", "appeal", "rider", "accessibility", "hearing", "housing",
        "居民权", "租户", "无障碍", "申诉", "法律援助",
    )),
    ("stewardship", (
        "steward", "greenbelt", "trail", "environment", "forest", "habitat", "wetland", "ecology", "seed stock",
        "生态", "环境", "湿地", "林地", "绿地", "栖息地",
    )),
    ("maintenance", (
        "repair", "maintenance", "tool", "utility", "energy", "transit", "transport", "road", "crossing", "route",
        "mine", "equipment", "ferry", "水利", "维修", "工具", "矿务", "通勤", "航路",
    )),
    ("supply", (
        "market", "vendor", "merchant", "trade", "freight", "logistics", "cargo", "supplier", "credit union",
        "delivery", "商贸", "市场", "货运", "配送", "供应商",
    )),
    ("practice", (
        "ensemble", "performance", "music", "arts", "culture", "training", "apprentice", "education", "scholar",
        "temple", "shrine", "演出", "音乐", "训练", "学徒", "教育", "寺院", "神社",
    )),
    ("service", (
        "care", "health", "clinic", "food", "aid", "welfare", "household", "hospitality", "respite", "medicine",
        "family", "referral", "照护", "医疗", "救济", "口粮", "接待", "家庭", "供养",
    )),
)


# A reserve is tied to what the organization is trying to do, not to whichever
# non-currency account happens to sort first. Keep this mapping resource-neutral
# at the pack level: it matches the material role named by a resource suffix.
_INTENT_RESOURCE_PURPOSES = {
    "readiness": {"fuel", "medicine", "materials", "iron", "ore", "transit_capacity"},
    "records": {"data_bandwidth", "ink"},
    "access": {"transit_capacity", "data_bandwidth", "medicine"},
    "stewardship": {"food", "grain", "fresh_water", "water", "spirit_water", "timber", "herbs"},
    "maintenance": {"materials", "iron", "ore", "timber", "fuel", "transit_capacity"},
    "supply": {"food", "grain", "fuel", "transit_capacity", "medicine", "materials", "salt", "wool"},
    "practice": {"qi", "herbs", "ink", "medicine", "data_bandwidth"},
    "service": {"medicine", "herbs", "food", "grain", "fresh_water", "water", "spirit_water"},
    "community": set(),
}


def select_mission_focus_account(
    state: WorldState,
    organization_id: UUID,
    *,
    role: str,
    mission: str,
    currency_resource_id: str,
) -> UUID | None:
    """Choose a funded material account suited to an organization's mission.

    Only positive, organization-owned holder accounts are considered. Resource
    suitability is derived from the authored role and charter before looking at
    balances. If no material has an appropriate use, the organization's own
    currency account is returned; an unrelated commodity is never relabeled as
    a mission reserve merely because it sorts first.
    """

    if not isinstance(state, WorldState):
        raise TypeError("mission focus selection requires a WorldState")
    if not isinstance(currency_resource_id, str) or not currency_resource_id:
        raise ValueError("mission focus selection requires the pack currency resource ID")
    if organization_id not in state.entities:
        raise KeyError(organization_id)

    intent = _reserve_intent(role, mission, "").intent_id
    suitable_suffixes = _INTENT_RESOURCE_PURPOSES[intent]
    candidates = [
        (account_id, account)
        for account_id, account in state.resources.items()
        if account.owner_id == organization_id
        and account.account_type == "holder"
        and account.balance > 0
    ]
    material_candidates = [
        (account_id, account)
        for account_id, account in candidates
        if account.resource_id != currency_resource_id
        and account.resource_id.rsplit(".", 1)[-1] in suitable_suffixes
    ]
    if material_candidates:
        # Prefer sufficient stock, then a stable account ID tie-breaker.
        return max(material_candidates, key=lambda row: (row[1].balance, str(row[0])))[0]

    currency_candidates = [
        (account_id, account)
        for account_id, account in candidates
        if account.resource_id == currency_resource_id
    ]
    if currency_candidates:
        return max(currency_candidates, key=lambda row: (row[1].balance, str(row[0])))[0]
    return None


def _reserve_intent(role: str, mission: str, resource_id: str) -> _ReserveIntent:
    """Interpret an authored role, charter and resource without relying on pack IDs."""

    text = f"{role} {mission} {resource_id}".lower().replace("_", " ").replace("-", " ")
    for intent_id, terms in _RESERVE_INTENT_TERMS:
        if any(term in text for term in terms):
            return _RESERVE_INTENTS[intent_id]
    return _RESERVE_INTENTS["community"]


def reserve_strategy(
    state: WorldState, organization_id: UUID, source_id: UUID, *, mission: str,
    review_days: int = 30, scale: int = 1, officer_id: UUID | None = None, first_review_days: int = 2,
    allow_current_leader: bool = False,
) -> WorldState:
    from world_engine.domain.organization_strategy import (
        OrganizationalStrategy, OrganizationalStrategyGoal, StrategyCondition,
        StrategyTransferAction, install_organizational_strategy,
    )

    organization = state.entities[organization_id]
    governance = organization.components["governance"]
    officer_id = str(officer_id) if officer_id is not None else governance.get("leader_id")
    if not officer_id or officer_id not in governance.get("members", ()):
        if not allow_current_leader:
            return state
        officer_id = None
    authority = "authority.internal_reserves"
    clause = "charter.internal_reserves"
    source = state.resources[source_id]
    targets = {key: uuid5(organization_id, f"strategy-reserve:{key}:{source.resource_id}")
               for key in ("operations", "development")}
    resources = state.resources | {
        ident: ResourceAccount(resource_id=source.resource_id, owner_id=organization_id, balance=0)
        for ident in targets.values()
    }
    officers = [dict(office) for office in governance.get("offices", ())]
    if officer_id is not None:
        for office in officers:
            if office.get("holder_id") == officer_id:
                office["authority"] = list(dict.fromkeys([*office.get("authority", []), authority]))
                break
        else:
            officers.append({"office_id": "office.reserve_keeper", "title": "储备经办", "holder_id": officer_id,
                             "authority": [authority]})
    organization = organization.model_copy(update={"components": organization.components | {
        "governance": governance | {
            "offices": officers,
            "authority_tags": [*governance.get("authority_tags", []), authority],
            "charter_clause_ids": [*governance.get("charter_clause_ids", []), clause],
        },
    }})
    state = state.model_copy(update={"entities": state.entities | {organization_id: organization}, "resources": resources})

    def goal(key, title, priority, threshold, reserve_floor, members):
        return OrganizationalStrategyGoal(
            goal_id=f"reserve.{key}", title=title, priority=priority,
            conditions=[
                StrategyCondition(condition_id="target_below_minimum", kind="account_balance_below",
                                  account_id=targets[key], threshold=Decimal(scale * threshold)),
                StrategyCondition(condition_id="staffing", kind="active_member_count_at_least",
                                  threshold=Decimal(members)),
            ],
            action=StrategyTransferAction(
                from_account_id=source_id, to_account_id=targets[key], resource_id=source.resource_id,
                quantity=Decimal(scale * 2), source_reserve_floor=Decimal(scale * reserve_floor),
            ),
        )

    return install_organizational_strategy(state, OrganizationalStrategy(
        strategy_id="internal_reserves", organization_id=organization_id,
        mission=mission, charter_clause_id=clause, authority_tag=authority,
        first_review_tick=state.current_tick + first_review_days * state.calendar.day_seconds,
        review_interval_ticks=review_days * state.calendar.day_seconds,
        allow_current_leader=allow_current_leader,
        goals=[
            goal("operations", "维持日常事务储备", 90, 4, 2, 1),
            goal("development", "在有余力时积累发展储备", 50, 6, 6, 2),
        ],
    ))


def mission_reserve_strategy(
    state: WorldState,
    organization_id: UUID,
    source_id: UUID,
    *,
    mission: str,
    role: str = "",
    focus_account_id: UUID | None = None,
    review_days: int = 30,
    scale: int = 1,
    officer_id: UUID | None = None,
    first_review_days: int = 2,
    allow_current_leader: bool = False,
) -> WorldState:
    """Install a role-sensitive, resource-backed strategy for a new world.

    The profile is interpreted from the authored role, charter and held
    resource. Its actions remain bounded transfers between accounts the
    organization already owns. Legacy packs continue to use ``reserve_strategy``
    so their generated snapshots and replay inputs remain stable.
    """

    from world_engine.domain.organization_strategy import (
        OrganizationalStrategy, OrganizationalStrategyGoal, StrategyCondition,
        StrategyTransferAction, install_organizational_strategy,
    )

    if type(scale) is not int or scale < 1:
        raise ValueError("mission reserve strategy scale must be a positive integer")
    if type(review_days) is not int or review_days < 1:
        raise ValueError("mission reserve strategy review interval must be a positive integer")

    organization = state.entities[organization_id]
    governance = organization.components["governance"]
    officer_id_text = str(officer_id) if officer_id is not None else governance.get("leader_id")
    if not officer_id_text or officer_id_text not in governance.get("members", ()):
        if not allow_current_leader:
            return state
        officer_id_text = None

    source = state.resources[source_id]
    focus_id = focus_account_id or source_id
    focus = state.resources.get(focus_id)
    if (
        focus is None
        or focus.owner_id != organization_id
        or focus.account_type != "holder"
    ):
        raise ValueError("mission reserve focus conditions require an organization-owned holder account")

    intent = _reserve_intent(
        role or organization.components.get("public_role", ""),
        mission,
        f"{source.resource_id} {focus.resource_id}",
    )
    authority = f"authority.reserve.{intent.intent_id}"
    clause = f"charter.reserve.{intent.intent_id}"
    target_resources = {
        intent.intent_id: focus.resource_id,
        "continuity": source.resource_id,
    }
    targets = {
        key: uuid5(organization_id, f"mission-reserve:{key}:{resource_id}")
        for key, resource_id in target_resources.items()
    }
    resources = state.resources | {
        account_id: ResourceAccount(
            resource_id=target_resources[key],
            owner_id=organization_id,
            balance=0,
        )
        for key, account_id in targets.items()
    }
    offices = [dict(office) for office in governance.get("offices", ())]
    if officer_id_text is not None:
        for office in offices:
            if office.get("holder_id") == officer_id_text:
                office["authority"] = list(dict.fromkeys([*office.get("authority", []), authority]))
                break
        else:
            offices.append({
                "office_id": f"office.reserve.{intent.intent_id}",
                "title": f"{intent.title} steward",
                "holder_id": officer_id_text,
                "authority": [authority],
            })
    organization = organization.model_copy(update={"components": organization.components | {
        "governance": governance | {
            "offices": offices,
            "authority_tags": list(dict.fromkeys([*governance.get("authority_tags", []), authority])),
            "charter_clause_ids": list(dict.fromkeys([*governance.get("charter_clause_ids", []), clause])),
        },
    }})
    state = state.model_copy(update={
        "entities": state.entities | {organization_id: organization},
        "resources": resources,
    })

    def goal(
        goal_id: str,
        target_key: str,
        title: str,
        description: str,
        priority: int,
        target_floor_units: int,
        active_members: int,
        resource_account_id: UUID,
        resource_floor_units: int,
        quantity_units: int,
        source_floor_units: int,
        action_source_id: UUID,
        action_resource_id: str,
    ) -> OrganizationalStrategyGoal:
        quantity = Decimal(scale * quantity_units)
        source_floor = Decimal(scale * source_floor_units)
        return OrganizationalStrategyGoal(
            goal_id=goal_id,
            title=title,
            description=description,
            priority=priority,
            conditions=[
                StrategyCondition(
                    condition_id="reserve_below_target",
                    kind="account_balance_below",
                    account_id=targets[target_key],
                    threshold=Decimal(scale * target_floor_units),
                ),
                StrategyCondition(
                    condition_id="staffing_available",
                    kind="active_member_count_at_least",
                    threshold=Decimal(active_members),
                ),
                StrategyCondition(
                    condition_id="mission_resource_ready",
                    kind="account_balance_at_least",
                    account_id=resource_account_id,
                    threshold=Decimal(scale * resource_floor_units),
                ),
                StrategyCondition(
                    condition_id="transfer_is_fundable",
                    kind="account_balance_at_least",
                    account_id=action_source_id,
                    threshold=quantity + source_floor,
                ),
            ],
            action=StrategyTransferAction(
                from_account_id=action_source_id,
                to_account_id=targets[target_key],
                resource_id=action_resource_id,
                quantity=quantity,
                source_reserve_floor=source_floor,
            ),
        )

    role_label = role or organization.components.get("public_role", organization.kind)
    resource_label = source.resource_id
    focus_resource_label = focus.resource_id
    goals = (
        goal(
            goal_id=f"reserve.{intent.intent_id}",
            target_key=intent.intent_id,
            title=f"{intent.title} reserve",
            description=(
                f"Apply the stated role ({role_label}) to the organization's charter ({mission}). "
                f"Move existing {focus_resource_label} into this reserve only when its balance and active staffing "
                "meet the recorded thresholds."
            ),
            priority=80,
            target_floor_units=intent.reserve_ceiling_units,
            active_members=intent.minimum_members,
            resource_account_id=focus_id,
            resource_floor_units=intent.focus_floor_units,
            quantity_units=intent.action_units,
            source_floor_units=intent.source_floor_units,
            action_source_id=focus_id,
            action_resource_id=focus.resource_id,
        ),
        goal(
            goal_id="reserve.continuity",
            target_key="continuity",
            title="Basic operating continuity",
            description=(
                f"Keep a modest internal {resource_label} balance available when the primary role-specific "
                "reserve is not currently eligible and at least one active member can administer it."
            ),
            priority=45,
            target_floor_units=4,
            active_members=1,
            resource_account_id=source_id,
            resource_floor_units=2,
            quantity_units=1,
            source_floor_units=1,
            action_source_id=source_id,
            action_resource_id=source.resource_id,
        ),
    )

    return install_organizational_strategy(state, OrganizationalStrategy(
        strategy_id="mission_reserves",
        organization_id=organization_id,
        mission=mission,
        charter_clause_id=clause,
        authority_tag=authority,
        first_review_tick=state.current_tick + first_review_days * state.calendar.day_seconds,
        review_interval_ticks=review_days * state.calendar.day_seconds,
        allow_current_leader=allow_current_leader,
        goals=goals,
    ))
