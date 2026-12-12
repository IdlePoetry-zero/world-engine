"""Personal training prerequisites. Reading the inventory never reserves a tool."""

from __future__ import annotations

from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

from .components import InventoryComponent

if TYPE_CHECKING:
    from .models import WorldEntity, WorldState


def training_tool_deadlines(
    state: WorldState,
    actor: WorldEntity,
    tools: set[str],
) -> dict[str, int]:
    """Latest inclusive end tick covered by one whole unit, per held tool.

    An account balance alone is not a physical item. Validated world inventories
    cannot exceed their account balances. Count only the actor's own holder lots,
    starting with the longest lived. Never borrow someone else's stock.
    """
    if not tools:
        return {}
    try:
        inventory = InventoryComponent.model_validate(actor.components.get("inventory"))
    except (TypeError, ValueError):
        return {}
    lots: dict[str, list[tuple[int, Decimal]]] = {}
    for lot in inventory.lots:
        if lot.resource_id not in tools:
            continue
        through = lot.expiry_tick - 1 if lot.expiry_tick is not None else 2**63 - 1
        if through < state.current_tick:
            continue
        account = state.resources.get(lot.account_id)
        if (
            account is None
            or account.account_type != "holder"
            or account.owner_id != actor.id
            or account.resource_id != lot.resource_id
        ):
            continue
        lots.setdefault(lot.resource_id, []).append((through, lot.quantity))

    deadlines = {}
    with localcontext() as ctx:
        ctx.prec = 50
        for resource, rows in lots.items():
            total = Decimal(0)
            for through, quantity in sorted(rows, reverse=True):
                total += quantity
                if total >= 1:
                    deadlines[resource] = through
                    break
    return deadlines
