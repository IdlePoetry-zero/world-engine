"""Macro and tiers."""

from __future__ import annotations

from uuid import uuid5
from ..errors import InvalidEvent
from ..challenges import ChallengeResolvedEvent, challenge_note, settle_challenge
from ..contests import ContestChangedEvent, plan_contest
from ..story_nodes import (
    StoryMilestoneResolvedEvent,
    ready_story_reaction,
    settle_story_milestone,
    settle_story_reaction,
)
from ..gameplay_events import (
    BackgroundDeprivationResolvedEvent,
    BackgroundNeedsAdvancedEvent,
    BackgroundRoutineAdvancedEvent,
    CohortMemberPromotedEvent,
    PopulationYearAdvancedEvent,
    OrganizationMembershipReviewedEvent,
    GovernanceSuccessionEvent,
    GovernanceLeadershipHandedOverEvent,
    OrganizationMemberResignedEvent,
    ProductionQuotaRenewedEvent,
    RenewableResourceHarvestedEvent,
    ScheduledEventCompletedEvent,
    LivingNpcActionRejectedEvent,
)
from ..npc_simulation_tier_events import NpcSimulationTierPromotedEvent, apply_npc_simulation_tier_promotion
from ..models import DomainEvent, ResourceTransferredEvent, WorldState
from ._background import (
    _apply_background_deprivation,
    _apply_background_needs_advanced,
    _apply_background_routine_advanced,
)
from ._population import (
    _apply_cohort_member_promotion,
    _apply_organization_membership_review,
    _apply_population_year_advance,
)
from ._governance import (
    _apply_governance_leadership_handover,
    _apply_governance_succession,
    _apply_organization_member_resignation,
)
from ._production import _apply_production_quota_renewal, _apply_renewable_resource_harvest
from ._schedule import _apply_scheduled_event_completion, _story_resolution_updates
from . import _validated_state, apply_event

def reduce_macro_and_tiers(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, CohortMemberPromotedEvent):
        return _apply_cohort_member_promotion(state, event)

    if isinstance(event, PopulationYearAdvancedEvent):
        return _apply_population_year_advance(state, event)

    if isinstance(event, OrganizationMembershipReviewedEvent):
        return _apply_organization_membership_review(state, event)

    if isinstance(event, BackgroundNeedsAdvancedEvent):
        return _apply_background_needs_advanced(state, event)

    if isinstance(event, BackgroundRoutineAdvancedEvent):
        return _apply_background_routine_advanced(state, event)

    if isinstance(event, BackgroundDeprivationResolvedEvent):
        return _apply_background_deprivation(state, event)

    if isinstance(event, GovernanceSuccessionEvent):
        return _apply_governance_succession(state, event)

    if isinstance(event, OrganizationMemberResignedEvent):
        return _apply_organization_member_resignation(state, event)

    if isinstance(event, GovernanceLeadershipHandedOverEvent):
        return _apply_governance_leadership_handover(state, event)

    if isinstance(event, ProductionQuotaRenewedEvent):
        return _apply_production_quota_renewal(state, event)

    if isinstance(event, RenewableResourceHarvestedEvent):
        return _apply_renewable_resource_harvest(state, event)

    if isinstance(event, ScheduledEventCompletedEvent):
        return _apply_scheduled_event_completion(state, event)

    if isinstance(event, LivingNpcActionRejectedEvent):
        expected_event_id = uuid5(
            event.command_id,
            f"{event.ruleset_version}:living_npc_action_rejected:{event.scheduled_event_id}",
        )
        if event.event_id != expected_event_id:
            raise InvalidEvent("Living NPC rejection receipt id must be bound to its command and scheduled beat.")
        return state

    if isinstance(event, NpcSimulationTierPromotedEvent):
        return _validated_state(state, apply_npc_simulation_tier_promotion(state, event))

    if isinstance(event, ChallengeResolvedEvent):
        attempt = event.attempt
        if event != settle_challenge(state, attempt.challenge_id, attempt.actor_id, event.event_id):
            raise InvalidEvent("The challenge attempt does not match its registered terms.")
        if event.fee is not None:
            state = apply_event(state, ResourceTransferredEvent(event_id=event.event_id, **event.fee.model_dump()))
        note = challenge_note(state, event)
        updates = {"challenge_attempts": [*state.challenge_attempts, attempt]}
        if note is not None:
            updates["knowledge"] = [*state.knowledge, note]
        return _validated_state(state, updates)

    if isinstance(event, ContestChangedEvent):
        if event != plan_contest(state, event.actor_id, event.action, event.event_id):
            raise InvalidEvent("The contest result does not match its participants, terms, and current state.")
        if event.action.operation == "invite":
            contests = [*state.contests, event.contest]
        else:
            contests = [event.contest if item.contest_id == event.contest.contest_id else item for item in state.contests]
        return _validated_state(state, {"contests": contests})

    if isinstance(event, StoryMilestoneResolvedEvent):
        ident = event.milestone.schedule_id
        schedule = next((item for item in state.scheduled_events if item.id == ident), None)
        if schedule is not None:
            expected = settle_story_milestone(state, schedule, event.event_id, world_id=event.arrival_world_id)
        else:
            reaction = ready_story_reaction(state)
            expected = (settle_story_reaction(state, reaction, event.event_id, world_id=event.arrival_world_id)
                        if reaction is not None and reaction.reaction_id == ident else None)
        if expected != event:
            raise InvalidEvent("The story outcome does not match the registered world-state conditions.")
        if event.transfer is not None:
            state = apply_event(state, ResourceTransferredEvent(event_id=event.event_id, **event.transfer.model_dump()))
        if schedule is None:
            return _validated_state(state, _story_resolution_updates(state, event, state.scheduled_events))
        completion = ScheduledEventCompletedEvent(
            event_id=event.event_id, scheduled_event_id=schedule.id, expected_revision=schedule.revision,
        )
        return _apply_scheduled_event_completion(state, completion, story_event=event)
    raise InvalidEvent(f"Unexpected event {event.type!r} in macro_and_tiers reducer.")
