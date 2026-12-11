"""Governance."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid5
from ..errors import InvalidEvent
from ..autonomous_vacancy_events import (
    LeadershipVacancyReviewRecord,
    LeadershipVacancyReviewRecordedEvent,
    leadership_vacancy_review_ballot_id,
)
from ..autonomous_vacancy import vacancy_opportunity
from ..leadership_ballots import open_vacant_leadership_ballot
from ..organization_strategy import (
    ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID,
    ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION,
    StrategyWorkApplicationOfferAction,
    evaluate_organizational_strategy_review,
    organization_strategy_schedule_id,
    _find_work_application_candidate,
)
from ..organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from ..gameplay_events import (
    GovernanceSuccessionEvent,
    GovernanceLeadershipHandedOverEvent,
    OrganizationMemberResignedEvent,
)
from ..components import (
    InventoryComponent,
    InventoryLot,
    ScheduledEventRecord,
    NeedsComponent,
    SkillsComponent,
    GovernanceComponent,
    is_leadership_office,
    leadership_office_ids_held_by,
)
from ..inventory import allocate_fifo_lots, reduce_fifo_inventory
from ..models import WorldState
from . import _validated_state

def _apply_governance_succession(state: WorldState, event: GovernanceSuccessionEvent) -> WorldState:
    organization = state.entities.get(event.organization_id)
    organization_kinds = {"organization", "polity", "faction", "company", "government"}
    if organization is None or organization.kind not in organization_kinds or organization.status in {"dead", "retired"}:
        raise InvalidEvent("Succession organization must be an active governance entity.")
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance"))
    except Exception as exc:
        raise InvalidEvent("Succession organization has no valid governance component.") from exc
    if governance.revision != event.expected_governance_revision:
        raise InvalidEvent("Succession expected_governance_revision does not match stored governance.")
    if governance.succession_policy != event.decision_basis:
        raise InvalidEvent("Succession decision basis does not match the registered policy.")
    if event.decision_basis == "none" and (
        event.successor_id is not None or event.decision_option_id != "leave_vacant"
    ):
        raise InvalidEvent("A policy-none organization may only clear a terminal holder and leave the slot vacant.")
    predecessor = state.entities.get(event.predecessor_id)
    if predecessor is None or predecessor.status not in {"dead", "retired"}:
        raise InvalidEvent("Succession predecessor must be a terminal character.")
    offices = list(governance.offices)
    if event.slot == "leader":
        if governance.leader_id != event.predecessor_id:
            raise InvalidEvent("Succession predecessor is not the current organization leader.")
        target_office_index = None
    else:
        target_office_index = next(
            (index for index, office in enumerate(offices) if office.office_id == event.office_id), None
        )
        if target_office_index is None or offices[target_office_index].holder_id != event.predecessor_id:
            raise InvalidEvent("Succession predecessor does not hold the stated office.")
    if event.successor_id is not None:
        successor = state.entities.get(event.successor_id)
        if (
            successor is None
            or successor.kind not in {"character", "person"}
            or successor.status in {"dead", "retired"}
            or successor.id == event.predecessor_id
            or successor.id not in governance.members
        ):
            raise InvalidEvent("Succession successor must be an active organization member.")
        expected_option = (
            f"leader_holder_{successor.id.hex}"
            if event.slot == "leader"
            else f"office_{event.office_id}_holder_{successor.id.hex}"
        )
        if event.decision_option_id != expected_option:
            raise InvalidEvent("Succession option id does not match the recorded successor.")
    linked = event.linked_leadership_office_ids
    if linked is not None:
        expected_linked = leadership_office_ids_held_by(offices, event.predecessor_id)
        if event.slot != "leader" or linked != expected_linked:
            raise InvalidEvent("Succession must list exactly the predecessor's registered leadership offices.")
        linked_ids = set(linked)
        offices = [
            office.model_copy(update={"holder_id": event.successor_id, "revision": office.revision + 1})
            if office.office_id in linked_ids else office
            for office in offices
        ]
    new_governance = governance.model_copy(
        update={
            "leader_id": event.successor_id if event.slot == "leader" else governance.leader_id,
            "offices": offices,
            "revision": governance.revision + 1,
        }
    )
    if target_office_index is not None:
        office = offices[target_office_index]
        offices[target_office_index] = office.model_copy(
            update={"holder_id": event.successor_id, "revision": office.revision + 1}
        )
        new_governance = new_governance.model_copy(update={"offices": offices})
    return _validated_state(
        state,
        {"entities": {**state.entities, organization.id: organization.model_copy(
            update={"components": {**organization.components, "governance": new_governance.model_dump(mode="json")}}
        )}},
    )


def _apply_leadership_vacancy_review(
    state: WorldState,
    event: LeadershipVacancyReviewRecordedEvent,
) -> WorldState:
    year_ticks = state.calendar.year_days * state.calendar.day_seconds
    current_period = state.current_tick // year_ticks
    if current_period < 1 or event.period_index != current_period:
        raise InvalidEvent("Leadership vacancy review period must match the current positive calendar year.")

    prior = state.leadership_vacancy_reviews.get(event.organization_id)
    if prior is not None and prior.period_index >= event.period_index:
        raise InvalidEvent("An organization may record at most one monotonic leadership vacancy review per period.")

    expected_ballot_id = leadership_vacancy_review_ballot_id(event.decision_request_id)
    if event.ballot_id is None:
        if any(ballot.ballot_id == expected_ballot_id for ballot in state.leadership_ballots):
            raise InvalidEvent("A deferred vacancy review cannot have opened its request-bound ballot.")
        opportunity_state = state
        ballot = None
    else:
        if event.ballot_id != expected_ballot_id:
            raise InvalidEvent("A vacancy ballot ID must be bound to its decision request.")
        ballot = next((row for row in state.leadership_ballots if row.ballot_id == event.ballot_id), None)
        if (
            ballot is None
            or ballot.organization_id != event.organization_id
            or ballot.incumbent_id is not None
            or ballot.vacancy_proposer_id != event.proposer_id
            or ballot.opened_tick != state.current_tick
            or ballot.updated_tick != state.current_tick
            or ballot.governance_revision != event.expected_governance_revision
            or ballot.status != "open"
            or ballot.votes
            or ballot.revision != 1
        ):
            raise InvalidEvent("A vacancy review must reference its same-tick, newly opened ballot with no votes.")
        opportunity_state = state.model_copy(update={
            "leadership_ballots": [row for row in state.leadership_ballots if row.ballot_id != event.ballot_id],
        })

    opportunity = vacancy_opportunity(opportunity_state, event.organization_id)
    if opportunity is None or (
        opportunity.period_index != event.period_index
        or opportunity.governance_revision != event.expected_governance_revision
        or opportunity.proposer_id != event.proposer_id
    ):
        raise InvalidEvent("Leadership vacancy review does not match an independently eligible opportunity.")

    if ballot is not None:
        if ballot.nominee_id not in opportunity.candidate_ids:
            raise InvalidEvent("The vacancy ballot nominee is outside the eligible opportunity candidates.")
        try:
            expected_ballot = open_vacant_leadership_ballot(
                opportunity_state,
                ballot_id=expected_ballot_id,
                organization_id=event.organization_id,
                nominee_id=ballot.nominee_id,
                actor_id=event.proposer_id,
                existing_ballots=opportunity_state.leadership_ballots,
            )
        except (ValueError, TypeError) as exc:
            raise InvalidEvent("The vacancy ballot is incompatible with its independently eligible opportunity.") from exc
        if expected_ballot != ballot:
            raise InvalidEvent("The vacancy ballot must exactly match the registered opportunity snapshot.")

    reviews = dict(state.leadership_vacancy_reviews)
    reviews[event.organization_id] = LeadershipVacancyReviewRecord(
        organization_id=event.organization_id,
        period_index=event.period_index,
        expected_governance_revision=event.expected_governance_revision,
        proposer_id=event.proposer_id,
        decision_request_id=event.decision_request_id,
        ballot_id=event.ballot_id,
        reviewed_tick=state.current_tick,
    )
    return _validated_state(state, {"leadership_vacancy_reviews": reviews})


def _apply_organization_strategy_review(
    state: WorldState,
    event: OrganizationStrategyReviewResolvedEvent,
) -> WorldState:
    """Validate and commit one exact recurring strategy decision and its single action."""

    strategy = state.organizational_strategies.get(event.review.organization_id)
    if strategy is None:
        raise InvalidEvent("Organization strategy review requires a registered strategy profile.")
    expected_schedule_id = organization_strategy_schedule_id(strategy)
    schedule = next((row for row in state.scheduled_events if row.id == expected_schedule_id), None)
    if (
        schedule is None
        or event.schedule_id != expected_schedule_id
        or schedule.handler_id != ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID
        or schedule.handler_version != ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION
        or schedule.status != "queued"
        or schedule.due_tick != state.current_tick
        or schedule.revision != event.expected_schedule_revision
        or event.review.review_index != schedule.completed_runs + 1
    ):
        raise InvalidEvent("Organization strategy review must settle its exact queued schedule occurrence.")
    try:
        expected_review = evaluate_organizational_strategy_review(
            state,
            strategy,
            schedule.completed_runs + 1,
        )
    except (TypeError, ValueError) as exc:
        raise InvalidEvent("Organization strategy review could not be recomputed from current state.") from exc
    if expected_review != event.review:
        raise InvalidEvent("Organization strategy review evidence or action does not match current state.")

    updates: dict[str, object] = {}
    receipt = event.review.transfer
    if receipt is not None:
        source = state.resources.get(receipt.from_account_id)
        target = state.resources.get(receipt.to_account_id)
        if (
            source is None
            or target is None
            or source.owner_id != strategy.organization_id
            or target.owner_id != strategy.organization_id
            or source.account_type != "holder"
            or target.account_type != "holder"
            or source.resource_id != receipt.resource_id
            or target.resource_id != receipt.resource_id
            or source.balance != receipt.source_balance_before
            or target.balance != receipt.target_balance_before
        ):
            raise InvalidEvent("Organization strategy transfer accounts or balances changed after review.")
        resources = dict(state.resources)
        resources[receipt.from_account_id] = source.model_copy(update={"balance": receipt.source_balance_after})
        resources[receipt.to_account_id] = target.model_copy(update={"balance": receipt.target_balance_after})
        updates["resources"] = resources

        # If this held resource is represented by inventory lots, move those
        # lots with the account balance so an internal reserve transfer does
        # not leave the source overstocked in the physical inventory view.
        owner = state.entities.get(strategy.organization_id)
        if owner is not None:
            inventory = InventoryComponent.model_validate(owner.components.get("inventory", {}))
            source_lots = [
                lot for lot in inventory.lots
                if lot.account_id == receipt.from_account_id and lot.resource_id == receipt.resource_id
            ]
            if source_lots:
                try:
                    allocations = allocate_fifo_lots(
                        inventory,
                        resource_id=receipt.resource_id,
                        quantity=receipt.quantity,
                        at_tick=state.current_tick,
                        account_id=receipt.from_account_id,
                    )
                    reduced = reduce_fifo_inventory(inventory, allocations)
                except ValueError as exc:
                    raise InvalidEvent("Organization reserve transfer lacks unexpired source inventory lots.") from exc
                transfer_lot_id = uuid5(
                    event.schedule_id,
                    f"reserve-transfer-lot.v1:{event.review.review_index}:{receipt.to_account_id}",
                )
                if any(lot.lot_id == transfer_lot_id for lot in reduced.lots):
                    raise InvalidEvent("Organization reserve transfer inventory lot ID is already in use.")
                moved_lot = InventoryLot(
                    lot_id=transfer_lot_id,
                    account_id=receipt.to_account_id,
                    resource_id=receipt.resource_id,
                    quantity=receipt.quantity,
                    origin_event_id=event.event_id,
                )
                updated_inventory = reduced.model_copy(update={"lots": [*reduced.lots, moved_lot]})
                entities = dict(state.entities)
                entities[owner.id] = owner.model_copy(update={
                    "components": {**owner.components, "inventory": updated_inventory.model_dump(mode="json")},
                })
                updates["entities"] = entities

    service_receipt = event.review.service_provision
    if service_receipt is not None:
        organization = state.entities.get(strategy.organization_id)
        recipient = state.entities.get(service_receipt.recipient_id)
        source = state.resources.get(service_receipt.from_account_id)
        target = state.resources.get(service_receipt.to_account_id)
        if (
            organization is None
            or recipient is None
            or recipient.kind not in {"character", "person"}
            or recipient.status != "active"
            or source is None
            or target is None
            or source.owner_id != organization.id
            or target.owner_id != recipient.id
            or source.account_type != "holder"
            or target.account_type != "holder"
            or source.resource_id != service_receipt.resource_id
            or target.resource_id != service_receipt.resource_id
            or source.balance != service_receipt.source_balance_before
            or target.balance != service_receipt.recipient_balance_before
            or service_receipt.recipient_need_value >= service_receipt.recipient_need_critical_below
        ):
            raise InvalidEvent("Organization service provision accounts or live need no longer match its receipt.")
        try:
            organization_inventory = InventoryComponent.model_validate(organization.components.get("inventory", {}))
            recipient_inventory = InventoryComponent.model_validate(recipient.components.get("inventory"))
            needs = NeedsComponent.model_validate(recipient.components.get("needs"))
        except Exception as exc:
            raise InvalidEvent("Organization service provision requires current typed stock, inventory and needs.") from exc
        need = getattr(needs, service_receipt.need_name)
        if need is None or need.value != service_receipt.recipient_need_value or need.critical_below != service_receipt.recipient_need_critical_below:
            raise InvalidEvent("Organization service provision no longer matches the recipient's registered need.")
        source_inventory_quantity = sum(
            (lot.quantity for lot in organization_inventory.lots
             if lot.account_id == service_receipt.from_account_id
             and lot.resource_id == service_receipt.resource_id
             and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)),
            Decimal("0"),
        )
        recipient_inventory_quantity = sum(
            (lot.quantity for lot in recipient_inventory.lots
             if lot.account_id == service_receipt.to_account_id
             and lot.resource_id == service_receipt.resource_id
             and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)),
            Decimal("0"),
        )
        if (
            source_inventory_quantity != service_receipt.source_inventory_quantity_before
            or source_inventory_quantity < service_receipt.quantity
            or recipient_inventory_quantity != service_receipt.recipient_inventory_quantity_before
            or service_receipt.recipient_inventory_lot_id in {lot.lot_id for lot in recipient_inventory.lots}
        ):
            raise InvalidEvent("Organization service provision stock changed or its deterministic lot is unavailable.")
        try:
            source_allocations = allocate_fifo_lots(
                organization_inventory,
                resource_id=service_receipt.resource_id,
                quantity=service_receipt.quantity,
                at_tick=state.current_tick,
                account_id=service_receipt.from_account_id,
            )
            reduced_organization_inventory = reduce_fifo_inventory(organization_inventory, source_allocations)
        except ValueError as exc:
            raise InvalidEvent("Organization service provision lacks unexpired source stock lots.") from exc
        delivered_lot = InventoryLot(
            lot_id=service_receipt.recipient_inventory_lot_id,
            account_id=service_receipt.to_account_id,
            resource_id=service_receipt.resource_id,
            quantity=service_receipt.quantity,
            origin_event_id=event.event_id,
        )
        updated_recipient_inventory = recipient_inventory.model_copy(update={
            "lots": [*recipient_inventory.lots, delivered_lot],
            "revision": recipient_inventory.revision + 1,
        })
        entities = dict(state.entities)
        entities[organization.id] = organization.model_copy(update={
            "components": {
                **organization.components,
                "inventory": reduced_organization_inventory.model_dump(mode="json"),
            },
        })
        entities[recipient.id] = recipient.model_copy(update={
            "components": {
                **recipient.components,
                "inventory": updated_recipient_inventory.model_dump(mode="json"),
            },
        })
        resources = dict(state.resources)
        resources[service_receipt.from_account_id] = source.model_copy(update={
            "balance": service_receipt.source_balance_after,
        })
        resources[service_receipt.to_account_id] = target.model_copy(update={
            "balance": service_receipt.recipient_balance_after,
        })
        updates["entities"] = entities
        updates["resources"] = resources

    office_receipt = event.review.office_appointment
    if office_receipt is not None:
        organization = state.entities.get(strategy.organization_id)
        if organization is None:
            raise InvalidEvent("Organization office appointment requires its current organization record.")
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("Organization office appointment requires valid current governance.") from exc
        if (
            event.review.governance_revision != governance.revision
            or strategy.charter_clause_id not in governance.charter_clause_ids
            or strategy.authority_tag not in governance.authority_tags
        ):
            raise InvalidEvent("Organization office appointment lost its charter or governance revision.")
        office_index = next(
            (index for index, row in enumerate(governance.offices) if row.office_id == office_receipt.office_id),
            None,
        )
        if office_index is None:
            raise InvalidEvent("Organization office appointment target no longer exists.")
        office = governance.offices[office_index]
        member = state.entities.get(office_receipt.member_id)
        if (
            office.holder_id is not None
            or office_receipt.previous_holder_id is not None
            or office_receipt.required_office_authority_tag not in office.authority
            or office_receipt.required_office_authority_tag not in governance.authority_tags
            or office_receipt.member_id not in governance.members
            or member is None
            or member.kind not in {"character", "person"}
            or member.status != "active"
        ):
            raise InvalidEvent("Organization office appointment no longer matches the authorized vacancy or member.")
        if governance.revision >= 2**63 - 1 or office.revision >= 2**63 - 1:
            raise InvalidEvent("Organization office appointment cannot advance an exhausted governance revision.")
        offices = list(governance.offices)
        offices[office_index] = office.model_copy(update={
            "holder_id": office_receipt.member_id,
            "revision": office.revision + 1,
        })
        revised_governance = governance.model_copy(update={
            "offices": offices,
            "revision": governance.revision + 1,
        })
        entities = dict(state.entities)
        entities[organization.id] = organization.model_copy(update={
            "components": {
                **organization.components,
                "governance": revised_governance.model_dump(mode="json"),
            },
        })
        updates["entities"] = entities

    posting_receipt = event.review.work_posting_change
    if posting_receipt is not None:
        posting_index = next(
            (index for index, row in enumerate(state.work_postings)
             if row.posting_id == posting_receipt.posting_id),
            None,
        )
        if posting_index is None:
            raise InvalidEvent("Organization work posting action requires its current registered posting.")
        posting = state.work_postings[posting_index]
        if (
            posting.employer_id != strategy.organization_id
            or posting.status != posting_receipt.previous_status
            or posting.revision != posting_receipt.previous_revision
            or posting_receipt.resulting_status == posting_receipt.previous_status
            or posting_receipt.resulting_revision != posting.revision + 1
            or state.current_tick < posting.valid_from_tick
            or (posting.valid_until_tick is not None and state.current_tick >= posting.valid_until_tick)
            or posting.revision >= 2**63 - 1
        ):
            raise InvalidEvent("Organization work posting action no longer matches its employer, status, or revision.")
        postings = list(state.work_postings)
        postings[posting_index] = posting.model_copy(update={
            "status": posting_receipt.resulting_status,
            "revision": posting_receipt.resulting_revision,
        })
        updates["work_postings"] = postings

    skill_offer = event.review.skill_development_offer
    if skill_offer is not None:
        if event.world_id is None:
            raise InvalidEvent("Organization skill-development offers require their world namespace.")
        organization = state.entities.get(strategy.organization_id)
        recipient = state.entities.get(skill_offer.recipient_id)
        if (
            organization is None
            or recipient is None
            or recipient.kind not in {"character", "person"}
            or recipient.status != "active"
            or skill_offer.recipient_id == state.player_id
            or skill_offer.offered_goal.owner_id != skill_offer.recipient_id
            or skill_offer.offered_goal.counterpart_id != strategy.organization_id
            or any(goal.id == skill_offer.offered_goal.id for goal in state.goals)
        ):
            raise InvalidEvent("Organization skill-development offer no longer has a unique active recipient.")
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
            skills = SkillsComponent.model_validate(recipient.components.get("skills", {}))
        except (TypeError, ValueError) as exc:
            raise InvalidEvent("Organization skill-development offer requires current governance and skills.") from exc
        skill = skills.skills.get(skill_offer.skill_id)
        if (
            skill_offer.recipient_id not in governance.members
            or skill is None
            or skill.level != skill_offer.skill_level_before
            or skill.trained_ticks != skill_offer.trained_ticks_before
            or skills.revision != skill_offer.skill_revision_before
        ):
            raise InvalidEvent("Organization skill-development offer no longer matches its active member's skill gap.")
        if any(goal.id == skill_offer.offered_goal.id for goal in state.goals):
            raise InvalidEvent("Organization skill-development offer goal ID is already in use.")
        updates["goals"] = [*state.goals, skill_offer.offered_goal]

    application_offer = event.review.work_application_offer
    if application_offer is not None:
        if event.world_id is None:
            raise InvalidEvent("Organization work-application offers require their world namespace.")
        candidate = _find_work_application_candidate(
            state,
            StrategyWorkApplicationOfferAction(posting_id=application_offer.posting_id),
        )
        if (
            candidate is None
            or candidate[0] != application_offer.recipient_id
            or candidate[1] != application_offer.offered_goal
            or application_offer.offered_goal.counterpart_id is not None
            or any(goal.id == application_offer.offered_goal.id for goal in state.goals)
        ):
            raise InvalidEvent("Organization work-application offer no longer matches a unique eligible local applicant.")
        updates["goals"] = [*state.goals, application_offer.offered_goal]

    repeat_ticks = schedule.repeat_ticks
    if repeat_ticks is None:
        raise InvalidEvent("Organization strategy review requires a recurring schedule.")
    next_due_tick = schedule.due_tick + repeat_ticks
    if next_due_tick > 2**63 - 1:
        raise InvalidEvent("Organization strategy review schedule exceeds the signed world-clock range.")
    completed_runs = schedule.completed_runs + 1
    repeats = completed_runs < schedule.max_runs
    replacement_data = schedule.model_dump(mode="python") | {
        "status": "queued" if repeats else "completed",
        "due_tick": next_due_tick,
        "completed_runs": completed_runs,
        "revision": schedule.revision + 1,
    }
    try:
        replacement = ScheduledEventRecord.model_validate(replacement_data)
    except Exception as exc:
        raise InvalidEvent("Organization strategy review could not advance its recurring schedule.") from exc
    schedules = [replacement if row.id == schedule.id else row for row in state.scheduled_events]
    if skill_offer is not None or application_offer is not None:
        from ..npc_plan_review import schedule_npc_commitment_review

        delivered_offer = skill_offer or application_offer
        assert delivered_offer is not None
        scheduling_state = state.model_copy(update={
            **updates,
            "scheduled_events": schedules,
        })
        wake = schedule_npc_commitment_review(
            scheduling_state,
            event.world_id,
            delivered_offer.recipient_id,
            delivered_offer.offered_goal.deadline or state.current_tick,
        )
        if wake is not None:
            wake_index = next((index for index, row in enumerate(schedules) if row.id == wake.id), None)
            if wake_index is None:
                schedules.append(wake)
            else:
                schedules[wake_index] = wake
    reviews = {
        **state.organizational_strategy_reviews,
        strategy.organization_id: event.review,
    }
    updates["scheduled_events"] = schedules
    updates["organizational_strategy_reviews"] = reviews
    return _validated_state(state, updates)


def _apply_organization_member_resignation(
    state: WorldState,
    event: OrganizationMemberResignedEvent,
) -> WorldState:
    organization = state.entities.get(event.organization_id)
    organization_kinds = {"organization", "polity", "faction", "company", "government"}
    if (
        organization is None
        or organization.kind not in organization_kinds
        or organization.status != "active"
    ):
        raise InvalidEvent("Resignation organization must be an active governance entity.")
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance"))
    except Exception as exc:
        raise InvalidEvent("Resignation organization has no valid governance component.") from exc
    if governance.revision != event.expected_governance_revision:
        raise InvalidEvent("Resignation expected_governance_revision does not match stored governance.")

    actor = state.entities.get(event.actor_id)
    if (
        actor is None
        or actor.kind not in {"character", "person"}
        or actor.status != "active"
    ):
        raise InvalidEvent("Resignation actor must be an active character.")
    if actor.id not in governance.members:
        raise InvalidEvent("Resignation actor is not an organization member.")
    if governance.leader_id == actor.id:
        raise InvalidEvent("An active organization leader must complete handover before resigning.")

    expected_offices = sorted(
        office.office_id for office in governance.offices if office.holder_id == actor.id
    )
    if event.cleared_office_ids != expected_offices:
        raise InvalidEvent("Resignation must clear exactly the actor's current subordinate offices.")
    offices = [
        office.model_copy(update={"holder_id": None, "revision": office.revision + 1})
        if office.holder_id == actor.id else office
        for office in governance.offices
    ]
    updated_governance = governance.model_copy(update={
        "members": [member_id for member_id in governance.members if member_id != actor.id],
        "offices": offices,
        "revision": governance.revision + 1,
    })
    updated_organization = organization.model_copy(update={
        "components": {
            **organization.components,
            "governance": updated_governance.model_dump(mode="json"),
        }
    })
    return _validated_state(state, {"entities": {**state.entities, organization.id: updated_organization}})


def _apply_governance_leadership_handover(
    state: WorldState,
    event: GovernanceLeadershipHandedOverEvent,
) -> WorldState:
    organization = state.entities.get(event.organization_id)
    organization_kinds = {"organization", "polity", "faction", "company", "government"}
    if (
        organization is None
        or organization.kind not in organization_kinds
        or organization.status != "active"
    ):
        raise InvalidEvent("Leadership handover organization must be active.")
    try:
        governance = GovernanceComponent.model_validate(organization.components.get("governance"))
    except Exception as exc:
        raise InvalidEvent("Leadership handover organization has no valid governance component.") from exc
    if governance.revision != event.expected_governance_revision:
        raise InvalidEvent("Handover expected_governance_revision does not match stored governance.")
    if governance.succession_policy != "appointment":
        raise InvalidEvent("Leadership handover requires the appointment policy.")
    if governance.leader_id != event.predecessor_id:
        raise InvalidEvent("Handover predecessor is not the current organization leader.")

    predecessor = state.entities.get(event.predecessor_id)
    successor = state.entities.get(event.successor_id)
    if (
        predecessor is None
        or predecessor.kind not in {"character", "person"}
        or predecessor.status != "active"
        or predecessor.id not in governance.members
    ):
        raise InvalidEvent("Handover predecessor must be the active incumbent member.")
    if (
        successor is None
        or successor.kind not in {"character", "person"}
        or successor.status != "active"
        or successor.id not in governance.members
        or successor.id == predecessor.id
    ):
        raise InvalidEvent("Handover successor must be a distinct active organization member.")

    expected_office_ids = sorted(
        office.office_id for office in governance.offices
        if office.holder_id == predecessor.id and is_leadership_office(office)
    )
    if event.transferred_office_ids != expected_office_ids:
        raise InvalidEvent("Handover must transfer exactly the incumbent's registered leadership offices.")
    offices = [
        office.model_copy(update={"holder_id": successor.id, "revision": office.revision + 1})
        if office.office_id in event.transferred_office_ids else office
        for office in governance.offices
    ]
    updated_governance = governance.model_copy(update={
        "leader_id": successor.id,
        "offices": offices,
        "revision": governance.revision + 1,
    })
    updated_organization = organization.model_copy(update={
        "components": {
            **organization.components,
            "governance": updated_governance.model_dump(mode="json"),
        }
    })
    return _validated_state(state, {"entities": {**state.entities, organization.id: updated_organization}})
