"""Local pickup accrues an entitlement. Only a handover changes inventory."""
from decimal import Decimal, localcontext


def allocate_harvest(state, region_id, policy):
    local = state.metadata.get("harvest_delivery_policy") == "local_pickup_v1"
    travelling = {j.actor_id for j in state.travel_journeys if j.status == "in_transit"} if local else set()
    valid = {
        ticket.entity_id for ticket in policy.recipients
        if (person := state.entities.get(ticket.entity_id)) is not None
        and person.kind in {"person", "character"} and person.status not in {"dead", "retired"}
    }
    delivery, recipients = [], []
    with localcontext() as ctx:
        ctx.prec = 80
        remaining = policy.maximum_total - policy.issued_total
        if local:
            # Allocate only the new period from the unreserved remainder. A
            # later recipient's accrued entitlement survives UUID ordering.
            remaining -= sum((t.awaiting_pickup for t in policy.recipients if t.entity_id in valid), Decimal(0))
        for ticket in policy.recipients:
            person = state.entities.get(ticket.entity_id)
            reserved = Decimal(0)
            if ticket.entity_id in valid:
                place = state.entities.get(person.location_id)
                present = person.id not in travelling and (
                    person.location_id == region_id or (place is not None and
                    str(place.components.get("place", {}).get("region_id")) == str(region_id))
                )
                grant = min(ticket.per_period, remaining)
                remaining -= grant
                quantity = grant + ticket.awaiting_pickup if local else grant
                if local and not present:
                    reserved = quantity
                elif quantity > 0:
                    delivery.append((ticket, quantity))
            recipients.append(ticket if reserved == ticket.awaiting_pickup else
                              ticket.model_copy(update={"awaiting_pickup": reserved}))
    return delivery, recipients
