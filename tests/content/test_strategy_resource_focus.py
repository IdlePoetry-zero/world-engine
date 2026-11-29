from uuid import uuid4

from world_engine.content.strategy_examples import select_mission_focus_account
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState


def _world_with_accounts(accounts):
    organization_id = uuid4()
    rows = accounts(organization_id)
    owners = {owner_id for _, owner_id, _, _, _ in rows} - {organization_id}
    state = WorldState(entities={
        organization_id: WorldEntity(
            id=organization_id,
            kind="organization",
            name="Civic Records Watch",
        ),
        **{
            owner_id: WorldEntity(id=owner_id, kind="organization", name="Other organization")
            for owner_id in owners
        },
    }, resources={
        account_id: ResourceAccount(
            owner_id=owner_id,
            resource_id=resource_id,
            balance=balance,
            account_type=account_type,
        )
        for account_id, owner_id, resource_id, balance, account_type in rows
    })
    return state, organization_id


def test_records_mission_uses_records_material_instead_of_water():
    data_id, water_id, cash_id = uuid4(), uuid4(), uuid4()
    state, organization_id = _world_with_accounts(lambda owner: [
        (water_id, owner, "modern.water", "500", "holder"),
        (cash_id, owner, "modern.credit", "1000", "holder"),
        (data_id, owner, "modern.data_bandwidth", "80", "holder"),
    ])

    focus_id = select_mission_focus_account(
        state,
        organization_id,
        role="research cooperative",
        mission="Test local water and publish reproducible findings.",
        currency_resource_id="modern.credit",
    )

    assert focus_id == data_id


def test_records_mission_falls_back_to_currency_when_no_records_material_exists():
    water_id, cash_id = uuid4(), uuid4()
    state, organization_id = _world_with_accounts(lambda owner: [
        (water_id, owner, "modern.water", "500", "holder"),
        (cash_id, owner, "modern.credit", "1000", "holder"),
    ])

    focus_id = select_mission_focus_account(
        state,
        organization_id,
        role="research cooperative",
        mission="Test local water and publish reproducible findings.",
        currency_resource_id="modern.credit",
    )

    assert focus_id == cash_id


def test_supply_mission_selects_owned_food_and_ignores_empty_or_external_accounts():
    food_id, empty_id, external_id, cash_id = (uuid4() for _ in range(4))
    outside_owner = uuid4()
    state, organization_id = _world_with_accounts(lambda owner: [
        (empty_id, owner, "modern.food", "0", "holder"),
        (external_id, outside_owner, "modern.food", "900", "holder"),
        (cash_id, owner, "modern.credit", "1000", "holder"),
        (food_id, owner, "modern.food", "70", "holder"),
    ])

    focus_id = select_mission_focus_account(
        state,
        organization_id,
        role="food cooperative",
        mission="Coordinate neighborhood food deliveries and refrigeration.",
        currency_resource_id="modern.credit",
    )

    assert focus_id == food_id


def test_resource_focus_returns_none_when_neither_fit_material_nor_cash_exists():
    water_id = uuid4()
    state, organization_id = _world_with_accounts(lambda owner: [
        (water_id, owner, "modern.water", "500", "holder"),
    ])

    assert select_mission_focus_account(
        state,
        organization_id,
        role="research cooperative",
        mission="Keep reproducible public records.",
        currency_resource_id="modern.credit",
    ) is None
