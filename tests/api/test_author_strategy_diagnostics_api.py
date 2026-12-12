from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from world_engine.api.app import create_app
from world_engine.api.security import LocalSession
from world_engine.application.worlds import WorldApplication
from world_engine.domain.components import GovernanceComponent, OfficeRecord
from world_engine.domain.models import AccessScope, NewWorld, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.organization_strategy import (
    OrganizationalStrategy,
    OrganizationalStrategyGoal,
    StrategyCondition,
    StrategyTransferAction,
    install_organizational_strategy,
)
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_author_world_view_exposes_root_diagnostics_and_player_view_stays_compatible(tmp_path):
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    player_id, place_id, organization_id, steward_id, source_id, reserve_id, projects_id = (
        uuid4() for _ in range(7)
    )
    authority, clause = "authority.strategy_execute", "charter.strategy_review"
    governance = GovernanceComponent(
        members=[steward_id], authority_tags=[authority], charter_clause_ids=[clause],
        offices=[OfficeRecord(office_id="office.steward", title="Steward", holder_id=steward_id,
                              authority=[authority])],
    )
    state = WorldState(
        player_id=player_id,
        entities={
            player_id: WorldEntity(id=player_id, kind="character", name="Player", location_id=place_id),
            place_id: WorldEntity(id=place_id, kind="place", name="Library"),
            organization_id: WorldEntity(
                id=organization_id, kind="company", name="Example organization",
                components={"governance": governance.model_dump(mode="json")},
            ),
            steward_id: WorldEntity(id=steward_id, kind="person", name="Steward"),
        },
        resources={
            source_id: ResourceAccount(resource_id="core.credit", balance="20", owner_id=organization_id),
            reserve_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
            projects_id: ResourceAccount(resource_id="core.credit", balance="0", owner_id=organization_id),
        },
    )
    strategy = OrganizationalStrategy(
        strategy_id="internal_reserves", organization_id=organization_id,
        mission="Keep essential organizational reserves available.", charter_clause_id=clause,
        authority_tag=authority, first_review_tick=0, review_interval_ticks=10, max_reviews=3,
        goals=[
            OrganizationalStrategyGoal(
                goal_id="reserve.operations", title="Maintain the operations reserve", priority=90,
                conditions=[StrategyCondition(condition_id="reserve_low", kind="account_balance_below",
                                              account_id=reserve_id, threshold="5")],
                action=StrategyTransferAction(from_account_id=source_id, to_account_id=reserve_id,
                                              resource_id="core.credit", quantity="5", source_reserve_floor="2"),
            ),
            OrganizationalStrategyGoal(
                goal_id="reserve.projects", title="Maintain project funds", priority=40,
                conditions=[StrategyCondition(condition_id="projects_low", kind="account_balance_below",
                                              account_id=projects_id, threshold="2")],
                action=StrategyTransferAction(from_account_id=source_id, to_account_id=projects_id,
                                              resource_id="core.credit", quantity="2"),
            ),
        ],
    )
    state = install_organizational_strategy(state, strategy)

    database = Database(f"sqlite:///{(tmp_path / 'world.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    created = repository.create_world(scope, NewWorld(title="Author diagnostics", state=state))
    session = LocalSession(str(scope.user_id), str(scope.tenant_id), frozenset({"http://testserver"}))
    app = create_app(
        WorldApplication(repository, SimpleNamespace(list_packs=lambda: [])), session,
    )
    endpoint = f"/api/v1/worlds/{created.world.world_id}/view"
    try:
        with TestClient(app) as client:
            client.get("/api/v1/session").raise_for_status()
            author = client.get(endpoint, params={"branch_id": str(created.branch.branch_id), "mode": "author"})
            author.raise_for_status()
            author_json = author.json()
            assert "organization_strategy_diagnostics" in author_json
            assert str(organization_id) in author_json["organization_strategy_diagnostics"]
            diagnostic = author_json["organization_strategy_diagnostics"][str(organization_id)]
            assert any(
                row["code"] == "currently_feasible"
                for row in diagnostic["current_assessment"]["findings"]
            )
            assert "organization_strategy_diagnostics" not in author_json["state"]

            player = client.get(endpoint, params={"branch_id": str(created.branch.branch_id), "mode": "player"})
            player.raise_for_status()
            player_json = player.json()
            assert "organization_strategy_diagnostics" not in player_json
            assert "organization_strategy_diagnostics" not in player_json["state"]
            assert author_json["state_hash"] == player_json["state_hash"]
    finally:
        database.dispose()