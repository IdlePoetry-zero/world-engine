from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from world_engine.domain.components import InventoryComponent, InventoryLot
from world_engine.domain.models import ResourceAccount, WorldEntity, WorldState
from world_engine.domain.private_gifts import PrivateGiftChangedEvent
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.domain.npc_plans import NpcPlanStep
from world_engine.rules import RuleContext
from world_engine.simulation.npc_capabilities import (
    build_default_npc_capability_registry,
    capability_id_for_action,
    preflight_npc_plan_step,
)
from world_engine.simulation.npc_plan_validation import _action_command


WORLD_ID = UUID(int=970)
BRANCH_ID = UUID(int=971)
PLACE_ID = UUID(int=972)
GIVER_ID = UUID(int=973)
RECIPIENT_ID = UUID(int=974)
PLAYER_ID = UUID(int=975)
OTHER_PLACE_ID = UUID(int=976)
SOURCE_ACCOUNT_ID = UUID(int=977)
SOURCE_LOT_ID = UUID(int=978)
RESOURCE_ID = "core.grain"
RULESET = "npc-private-gifts.v1"


def _context(actor_id: UUID, command_id: int) -> RuleContext:
    return RuleContext(
        world_id=WORLD_ID,
        branch_id=BRANCH_ID,
        command_id=UUID(int=command_id),
        actor_id=actor_id,
        ruleset_version=RULESET,
    )


def _state() -> WorldState:
    lot = InventoryLot(
        lot_id=SOURCE_LOT_ID,
        account_id=SOURCE_ACCOUNT_ID,
        resource_id=RESOURCE_ID,
        quantity="2",
        expiry_tick=500,
    )
    return WorldState(
        current_tick=100,
        player_id=PLAYER_ID,
        entities={
            PLACE_ID: WorldEntity(id=PLACE_ID, kind="place", name="Mill"),
            OTHER_PLACE_ID: WorldEntity(id=OTHER_PLACE_ID, kind="place", name="Other place"),
            GIVER_ID: WorldEntity(
                id=GIVER_ID,
                kind="character",
                name="Ari",
                location_id=PLACE_ID,
                components={"inventory": InventoryComponent(lots=[lot]).model_dump(mode="json")},
            ),
            RECIPIENT_ID: WorldEntity(
                id=RECIPIENT_ID,
                kind="character",
                name="Bea",
                location_id=PLACE_ID,
            ),
            PLAYER_ID: WorldEntity(
                id=PLAYER_ID,
                kind="character",
                name="Player",
                location_id=PLACE_ID,
            ),
        },
        resources={SOURCE_ACCOUNT_ID: ResourceAccount(
            resource_id=RESOURCE_ID,
            balance="2",
            owner_id=GIVER_ID,
            account_type="holder",
        )},
    )


def _preflight(state: WorldState, actor_id: UUID, step: NpcPlanStep, command_id: int):
    return preflight_npc_plan_step(
        state,
        actor_id,
        step,
        _context(actor_id, command_id),
        registry=build_default_npc_capability_registry(),
    )


def test_npc_private_gift_offer_and_accept_use_rule_receipts_and_real_fifo_transfer() -> None:
    state = _state()
    before = state_hash(state)
    offer = _preflight(
        state,
        GIVER_ID,
        NpcPlanStep(
            capability_id=capability_id_for_action("offer_private_gift"),
            arguments={
                "recipient_id": str(RECIPIENT_ID),
                "resource_id": RESOURCE_ID,
                "quantity": "1.25",
                "expires_at_tick": 200,
            },
        ),
        980,
    )

    assert offer.status == "instant"
    assert offer.resolution.outcome.code == "private_gift_offered"
    offer_event, = offer.proposed_events
    assert isinstance(offer_event, PrivateGiftChangedEvent)
    assert offer_event.operation == "offer"
    assert offer_event.transfer is None
    assert offer_event.offer.status == "pending"
    assert offer_event.offer.quantity == Decimal("1.25")
    assert _action_command((offer_event,), GIVER_ID) == (
        "action.offer_private_gift",
        {
            "kind": "offer_private_gift",
            "recipient_id": str(RECIPIENT_ID),
            "resource_id": RESOURCE_ID,
            "quantity": "1.25",
            "expires_at_tick": offer_event.offer.expires_at_tick,
        },
    )
    assert offer.resolution.outcome.details == {
        "gift_id": str(offer_event.offer.gift_id),
        "status": "pending",
        "resource_id": RESOURCE_ID,
        "quantity": "1.25",
    }
    assert offer.state_hash_before == offer.state_hash_after == before
    offered_state = apply_event(state, offer_event)
    assert offered_state.resources[SOURCE_ACCOUNT_ID].balance == Decimal("2")

    acceptance = _preflight(
        offered_state,
        RECIPIENT_ID,
        NpcPlanStep(
            capability_id=capability_id_for_action("resolve_private_gift"),
            arguments={
                "gift_id": str(offer_event.offer.gift_id),
                "expected_revision": 1,
                "operation": "accept",
            },
        ),
        981,
    )

    assert acceptance.status == "instant"
    assert acceptance.resolution.outcome.code == "private_gift_accepted"
    accepted_event, = acceptance.proposed_events
    assert isinstance(accepted_event, PrivateGiftChangedEvent)
    assert accepted_event.operation == "accept"
    assert accepted_event.transfer is not None
    assert accepted_event.transfer.quantity == Decimal("1.25")
    assert accepted_event.transfer.from_account_id == SOURCE_ACCOUNT_ID
    assert _action_command((accepted_event,), RECIPIENT_ID) == (
        "action.resolve_private_gift",
        {
            "kind": "resolve_private_gift",
            "gift_id": str(offer_event.offer.gift_id),
            "expected_revision": 1,
            "operation": "accept",
        },
    )
    assert acceptance.state_hash_before == acceptance.state_hash_after == state_hash(offered_state)
    settled = apply_event(offered_state, accepted_event)
    assert settled.resources[SOURCE_ACCOUNT_ID].balance == Decimal("0.75")
    received_account = settled.resources[accepted_event.transfer.to_account_id]
    assert received_account.owner_id == RECIPIENT_ID
    assert received_account.balance == Decimal("1.25")
    assert settled.private_gifts[0].status == "accepted"


def test_npc_private_gift_decline_preserves_inventory_and_acceptance_respects_distance() -> None:
    state = _state()
    offer = _preflight(
        state,
        GIVER_ID,
        NpcPlanStep(
            capability_id=capability_id_for_action("offer_private_gift"),
            arguments={
                "recipient_id": str(RECIPIENT_ID),
                "resource_id": RESOURCE_ID,
                "quantity": "1",
            },
        ),
        982,
    )
    offered_state = apply_event(state, offer.proposed_events[0])
    gift = offered_state.private_gifts[0]

    refusal = _preflight(
        offered_state,
        RECIPIENT_ID,
        NpcPlanStep(
            capability_id=capability_id_for_action("resolve_private_gift"),
            arguments={
                "gift_id": str(gift.gift_id),
                "expected_revision": gift.revision,
                "operation": "decline",
            },
        ),
        983,
    )
    refused_event, = refusal.proposed_events
    assert isinstance(refused_event, PrivateGiftChangedEvent)
    assert refused_event.operation == "decline"
    assert refused_event.transfer is None
    refused_state = apply_event(offered_state, refused_event)
    assert refused_state.resources[SOURCE_ACCOUNT_ID].balance == Decimal("2")
    assert refused_state.private_gifts[0].status == "declined"

    moved_recipient = offered_state.entities[RECIPIENT_ID].model_copy(update={"location_id": OTHER_PLACE_ID})
    remote_state = offered_state.model_copy(update={
        "entities": {**offered_state.entities, RECIPIENT_ID: moved_recipient},
    })
    remote_acceptance = _preflight(
        remote_state,
        RECIPIENT_ID,
        NpcPlanStep(
            capability_id=capability_id_for_action("resolve_private_gift"),
            arguments={
                "gift_id": str(gift.gift_id),
                "expected_revision": gift.revision,
                "operation": "accept",
            },
        ),
        984,
    )
    assert remote_acceptance.status == "rejected"
    assert remote_acceptance.resolution.outcome.code == "private_gift_unavailable"
    assert remote_acceptance.proposed_events == ()

