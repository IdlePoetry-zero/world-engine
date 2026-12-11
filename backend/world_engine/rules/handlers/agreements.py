"""Agreements."""

from __future__ import annotations

from uuid import uuid5
from world_engine.domain.leadership_ballot_events import (
    LeadershipBallotChangedEvent,
    leadership_ballot_event_id,
)
from world_engine.domain.leadership_ballots import (
    LeadershipBallotError,
    cast_leadership_ballot_vote,
    close_leadership_ballot,
    open_leadership_ballot,
    open_vacant_leadership_ballot,
)
from world_engine.domain.safe_conduct import (
    propose_safe_conduct,
    registered_safe_conduct_route,
    transition_safe_conduct,
)
from world_engine.domain.safe_conduct_events import SafeConductChangedEvent, safe_conduct_event_id
from world_engine.domain.components import CombatCoverComponent, GovernanceComponent, is_leadership_office
from world_engine.domain.errors import DomainError
from world_engine.domain.received_supply_goal_receipts import build_received_supply_goal_receipts
from world_engine.domain.gameplay_events import (
    CombatCoverResolvedEvent,
    GovernanceLeadershipHandedOverEvent,
    OrganizationMemberResignedEvent,
    ProvenanceReference,
)
from world_engine.domain.models import WorldEntity, WorldState
from world_engine.domain.combat import COMBAT_COVER_DURATION, COMBAT_COVER_WINDOW, active_combat_opponent
from world_engine.domain.combat_truce import CombatTruceChangedEvent, plan_combat_truce
from world_engine.domain.private_gifts import plan_private_gift_offer, plan_private_gift_resolution
from ..contracts import (
    OfferPrivateGiftIntent,
    ResolvePrivateGiftIntent,
    CoverAllyIntent,
    HandoverLeadershipIntent,
    OpenLeadershipBallotIntent,
    OpenVacantLeadershipBallotIntent,
    CastLeadershipBallotVoteIntent,
    CloseLeadershipBallotIntent,
    ProposeSafeConductIntent,
    OfferCombatTruceIntent,
    ResolveCombatTruceIntent,
    ResolveSafeConductIntent,
    LeaveOrganizationIntent,
    RuleContext,
    RuleResolution,
)
from .shared import _observed_entities

class AgreementsHandlers:
    def _leave_organization(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: LeaveOrganizationIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if actor.status != "active":
            return self._rejected(context, "actor_terminal", "An inactive character cannot act.")
        organization = state.entities.get(intent.organization_id)
        organization_kinds = {"organization", "polity", "faction", "company", "government"}
        if (
            organization is None
            or organization.kind not in organization_kinds
            or organization.status != "active"
        ):
            return self._rejected(
                context,
                "membership_unavailable",
                "The requested organization membership cannot be changed from this state.",
            )
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
        except Exception:
            return self._rejected(
                context,
                "membership_unavailable",
                "The requested organization membership cannot be changed from this state.",
            )
        if actor.id not in governance.members:
            return self._rejected(
                context,
                "membership_unavailable",
                "The requested organization membership cannot be changed from this state.",
            )
        if governance.leader_id == actor.id:
            return self._rejected(
                context,
                "leader_handover_required",
                "The active leader must complete handover before leaving the organization.",
            )

        cleared_office_ids = sorted(
            office.office_id for office in governance.offices if office.holder_id == actor.id
        )
        event = OrganizationMemberResignedEvent(
            event_id=self._event_id(context, "organization.member_resigned"),
            organization_id=organization.id,
            actor_id=actor.id,
            expected_governance_revision=governance.revision,
            cleared_office_ids=cleared_office_ids,
            provenance=[ProvenanceReference(
                kind="rule", reference_id="organization.membership_resignation.v1",
            )],
            visibility={"policy": "public"},
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="organization_member_resigned",
            message="You left the organization; the offices you held are now vacant.",
            events=[event],
        )

    def _safe_conduct_change(
        self, state: WorldState, intent: ProposeSafeConductIntent | ResolveSafeConductIntent, context: RuleContext,
    ) -> RuleResolution:
        try:
            if isinstance(intent, ProposeSafeConductIntent):
                route = registered_safe_conduct_route(state, intent.from_place_id, intent.route_id)
                if route is None:
                    raise ValueError("The requested route has no registered safe conduct terms.")
                operation = "propose"
                expected_revision = 0
                treaty = propose_safe_conduct(
                    state, treaty_id=uuid5(context.command_id, "safe-conduct-treaty"),
                    proposer_organization_id=intent.proposer_organization_id,
                    recipient_organization_id=intent.recipient_organization_id, proposer_actor_id=context.actor_id,
                    route=route, expires_at_tick=intent.expires_at_tick, existing_treaties=state.safe_conduct_treaties,
                )
            else:
                prior = next((item for item in state.safe_conduct_treaties if item.treaty_id == intent.treaty_id), None)
                if prior is None:
                    raise ValueError("The treaty is missing from this branch.")
                operation = intent.operation
                expected_revision = intent.expected_revision
                treaty = transition_safe_conduct(
                    state, prior, actor_id=context.actor_id, operation=operation, expected_revision=expected_revision,
                    **({"counter_expires_at_tick": intent.counter_expires_at_tick} if operation == "counter" else {}),
                )
        except ValueError:
            return self._rejected(context, "safe_conduct_unavailable", "This treaty action is unavailable in the current state.")

        event = SafeConductChangedEvent(
            event_id=safe_conduct_event_id(context.command_id, context.ruleset_version, operation, treaty.treaty_id),
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=context.actor_id, ruleset_version=context.ruleset_version, operation=operation,
            expected_revision=expected_revision, resulting_treaty=treaty,
        )
        return self._resolution(
            state, context, status="succeeded", code=intent.kind,
            message="The safe conduct treaty action was recorded.", events=[event],
        )

    def _combat_truce_change(
        self,
        state: WorldState,
        intent: OfferCombatTruceIntent | ResolveCombatTruceIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if isinstance(intent, OfferCombatTruceIntent):
            actor = state.entities.get(context.actor_id)
            pair = active_combat_opponent(state, actor) if actor is not None else None
            if pair is None:
                return self._rejected(
                    context,
                    "combat_truce_unavailable",
                    "A truce can only be offered during your current active combat encounter.",
                )
            encounter, _opponent = pair
            if intent.expected_last_event_id != encounter.last_event_id:
                return self._rejected(
                    context,
                    "combat_truce_encounter_changed",
                    "The combat exchange changed before this truce offer could be recorded.",
                )
            operation = "offer"
            offer_id = None
        else:
            operation = intent.operation
            offer_id = intent.offer_id

        event: CombatTruceChangedEvent
        try:
            event = plan_combat_truce(
                state,
                operation=operation,
                actor_id=context.actor_id,
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                existing_offers=state.combat_truce_offers,
                offer_id=offer_id,
            )
        except DomainError:
            return self._rejected(
                context,
                "combat_truce_unavailable",
                "This truce offer or response is unavailable in the current encounter.",
            )

        code, message = {
            "offer": (
                "combat_truce_offered",
                "A voluntary truce offer was recorded for the other combatant.",
            ),
            "accept": (
                "combat_truce_accepted",
                "You accepted the voluntary truce offer.",
            ),
            "decline": (
                "combat_truce_declined",
                "You declined the voluntary truce offer.",
            ),
        }[operation]
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=code,
            message=message,
            events=[event],
        )

    def _cover_ally(
        self, state: WorldState, actor: WorldEntity, intent: CoverAllyIntent, context: RuleContext,
    ) -> RuleResolution:
        duration = COMBAT_COVER_DURATION
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        protected = state.entities.get(intent.protected_id)
        if (
            protected is None
            or protected.kind not in {"character", "person"}
            or protected.status != "active"
            or actor.id == protected.id
            or actor.location_id is None
            or protected.location_id != actor.location_id
        ):
            return self._rejected(
                context, "combat_cover_target_unavailable",
                "Cover must name another active character at your current location.",
            )
        if active_combat_opponent(state, actor) is not None:
            return self._rejected(
                context, "combat_cover_actor_engaged",
                "A character already engaged in combat cannot cover another participant.",
            )
        if protected.components.get("hidden") is True and protected.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "combat_cover_target_unseen", "The character has not been discovered.")
        pair = active_combat_opponent(state, protected)
        if pair is None:
            return self._rejected(
                context, "combat_cover_encounter_unavailable",
                "Cover requires a character already in an active co-located encounter.",
            )
        encounter, opponent = pair
        if opponent.id == actor.id or opponent.id == protected.id:
            return self._rejected(
                context, "combat_cover_actor_participant",
                "A combat participant cannot protect themself or the opposing combatant this way.",
            )
        if opponent.components.get("hidden") is True and opponent.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "combat_cover_threat_unseen", "The encounter's opponent has not been discovered.")

        resolved_tick = state.current_tick + duration
        previous_cover: CombatCoverComponent | None = None
        raw_cover = protected.components.get("combat_cover")
        if raw_cover is not None:
            try:
                previous_cover = CombatCoverComponent.model_validate(raw_cover)
            except (TypeError, ValueError):
                return self._rejected(context, "combat_cover_state_invalid", "The character's cover record is invalid.")
            if (
                previous_cover.active
                and previous_cover.encounter_id == encounter.encounter_id
                and previous_cover.opponent_id == opponent.id
                and previous_cover.expires_tick >= resolved_tick
            ):
                return self._rejected(
                    context, "combat_cover_already_active",
                    "This participant already has cover in the current encounter.",
                )

        for candidate in state.entities.values():
            if candidate.id == protected.id:
                continue
            raw_candidate_cover = candidate.components.get("combat_cover")
            if raw_candidate_cover is None:
                continue
            try:
                candidate_cover = CombatCoverComponent.model_validate(raw_candidate_cover)
            except (TypeError, ValueError):
                continue
            if (
                not candidate_cover.active
                or candidate_cover.protector_id != actor.id
                or candidate_cover.expires_tick < resolved_tick
            ):
                continue
            candidate_pair = active_combat_opponent(state, candidate)
            if (
                candidate_pair is not None
                and candidate_pair[0].encounter_id == candidate_cover.encounter_id
                and candidate_pair[1].id == candidate_cover.opponent_id
                and candidate.location_id == actor.location_id
            ):
                return self._rejected(
                    context, "combat_cover_actor_busy",
                    "A character can cover only one active encounter participant at a time.",
                )

        event = CombatCoverResolvedEvent(
            event_id=self._event_id(context, "combat.cover"),
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            protected_id=protected.id,
            opponent_id=opponent.id,
            encounter_id=encounter.encounter_id,
            location_id=actor.location_id,
            expected_cover_revision=previous_cover.revision if previous_cover is not None else None,
            started_tick=state.current_tick,
            resolved_tick=resolved_tick,
            expires_tick=resolved_tick + COMBAT_COVER_WINDOW,
            visibility={
                "policy": "subject_ids",
                "subject_ids": sorted((str(actor.id), str(protected.id), str(opponent.id))),
            },
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="combat_cover_registered",
            message="You take cover beside the participant. Their opponent is less likely to hit them once for the next five minutes.",
            details={
                "protected_id": str(protected.id),
                "opponent_id": str(opponent.id),
                "encounter_id": str(encounter.encounter_id),
                "hit_chance_penalty_percent": 25,
                "expires_tick": event.expires_tick,
            },
            elapsed_ticks=duration,
            events=[event],
        )

    def _private_gift_change(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: OfferPrivateGiftIntent | ResolvePrivateGiftIntent,
        context: RuleContext,
    ) -> RuleResolution:
        """Plan one private gift transition and expose only its safe receipt fields."""
        operation = "offer" if isinstance(intent, OfferPrivateGiftIntent) else intent.operation
        try:
            if isinstance(intent, OfferPrivateGiftIntent):
                event = plan_private_gift_offer(
                    state,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    actor_id=actor.id,
                    ruleset_version=context.ruleset_version,
                    recipient_id=intent.recipient_id,
                    resource_id=intent.resource_id,
                    quantity=intent.quantity,
                    expires_at_tick=intent.expires_at_tick,
                )
            else:
                event = plan_private_gift_resolution(
                    state,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    actor_id=actor.id,
                    ruleset_version=context.ruleset_version,
                    gift_id=intent.gift_id,
                    expected_revision=intent.expected_revision,
                    operation=intent.operation,
                )
        except DomainError:
            return self._rejected(
                context,
                "private_gift_unavailable",
                "This private gift offer cannot be changed by this character in the current state.",
            )

        offer = event.offer
        receipt_updates = (
            build_received_supply_goal_receipts(
                state, receiver_id=offer.recipient_id, resource_id=event.transfer.resource_id,
                quantity=event.transfer.quantity, receipt_event_id=event.event_id,
            )
            if operation == "accept" and event.transfer is not None else ()
        )
        code, message = {
            "offer": (
                "private_gift_offered",
                "A private gift offer was recorded for the other character.",
            ),
            "accept": (
                "private_gift_accepted",
                "You accepted the private gift offer.",
            ),
            "decline": (
                "private_gift_declined",
                "You declined the private gift offer.",
            ),
            "withdraw": (
                "private_gift_withdrawn",
                "You withdrew the private gift offer.",
            ),
        }[operation]
        return self._resolution(
            state,
            context,
            status="succeeded",
            code=code,
            message=message,
            details={
                "gift_id": str(offer.gift_id),
                "status": offer.status,
                "resource_id": offer.resource_id,
                "quantity": format(offer.quantity, "f"),
            },
            events=[event, *receipt_updates],
        )

    def _leadership_ballot_change(
        self, state: WorldState,
        intent: OpenLeadershipBallotIntent | OpenVacantLeadershipBallotIntent
        | CastLeadershipBallotVoteIntent | CloseLeadershipBallotIntent,
        context: RuleContext,
    ) -> RuleResolution:
        try:
            if isinstance(intent, (OpenLeadershipBallotIntent, OpenVacantLeadershipBallotIntent)):
                operation = "open"
                expected_revision = 0
                open_ballot = open_leadership_ballot
                if isinstance(intent, OpenVacantLeadershipBallotIntent):
                    operation = "open_vacant"
                    open_ballot = open_vacant_leadership_ballot
                ballot = open_ballot(
                    state, ballot_id=uuid5(context.command_id, "leadership-ballot"),
                    organization_id=intent.organization_id, nominee_id=intent.nominee_id,
                    actor_id=context.actor_id, existing_ballots=state.leadership_ballots,
                )
            else:
                prior = next((item for item in state.leadership_ballots if item.ballot_id == intent.ballot_id), None)
                if prior is None:
                    raise LeadershipBallotError("No ballot with that ID on this branch.")
                expected_revision = intent.expected_ballot_revision
                if isinstance(intent, CastLeadershipBallotVoteIntent):
                    operation = "cast"
                    ballot = cast_leadership_ballot_vote(
                        state, prior, voter_id=context.actor_id, choice=intent.choice,
                        expected_ballot_revision=expected_revision,
                    )
                else:
                    operation = "close"
                    ballot = close_leadership_ballot(
                        state, prior, actor_id=context.actor_id, expected_ballot_revision=expected_revision,
                    )
        except LeadershipBallotError:
            return self._rejected(context, "leadership_ballot_unavailable", "The nomination, vote or tally is unavailable in this state.")

        event = LeadershipBallotChangedEvent(
            event_id=leadership_ballot_event_id(context.command_id, context.ruleset_version, operation, ballot.ballot_id),
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            actor_id=context.actor_id, ruleset_version=context.ruleset_version, operation=operation,
            expected_revision=expected_revision, resulting_ballot=ballot,
        )
        return self._resolution(
            state, context, status="succeeded", code=intent.kind,
            message="The leadership ballot action was recorded.", events=[event],
        )

    def _handover_leadership(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: HandoverLeadershipIntent,
        context: RuleContext,
    ) -> RuleResolution:
        if actor.status != "active":
            return self._rejected(context, "actor_terminal", "An inactive character cannot act.")
        organization = state.entities.get(intent.organization_id)
        organization_kinds = {"organization", "polity", "faction", "company", "government"}
        if (
            organization is None
            or organization.kind not in organization_kinds
            or organization.status != "active"
        ):
            return self._rejected(
                context,
                "leadership_handover_unavailable",
                "Leadership handover cannot be completed from this state.",
            )
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
        except Exception:
            return self._rejected(
                context,
                "leadership_handover_unavailable",
                "Leadership handover cannot be completed from this state.",
            )
        if governance.leader_id != actor.id or actor.id not in governance.members:
            return self._rejected(
                context,
                "leadership_handover_incumbent_required",
                "Only the current organization leader may initiate a handover.",
            )
        if governance.succession_policy != "appointment":
            return self._rejected(
                context,
                "leadership_handover_requires_appointment",
                "This organization requires its registered succession process.",
            )
        successor = state.entities.get(intent.successor_id)
        if (
            successor is None
            or successor.kind not in {"character", "person"}
            or successor.status != "active"
            or successor.id not in governance.members
            or successor.id == actor.id
        ):
            return self._rejected(
                context,
                "leadership_handover_target_unavailable",
                "Choose a distinct active member eligible for this handover.",
            )

        transferred_office_ids = sorted(
            office.office_id for office in governance.offices
            if office.holder_id == actor.id and is_leadership_office(office)
        )
        event = GovernanceLeadershipHandedOverEvent(
            event_id=self._event_id(context, "organization.leadership_handed_over"),
            organization_id=organization.id,
            predecessor_id=actor.id,
            successor_id=successor.id,
            expected_governance_revision=governance.revision,
            transferred_office_ids=transferred_office_ids,
            provenance=[ProvenanceReference(
                kind="rule", reference_id="organization.leadership_handover.v1",
            )],
            visibility={"policy": "public"},
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="leadership_handed_over",
            message="Leadership was handed over to the selected active member.",
            events=[event],
        )
