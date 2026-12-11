"""Scheduled."""

from __future__ import annotations

from uuid import UUID
from world_engine.domain.market_pricing import PRICE_REVIEW_HANDLER_ID, MarketPriceInputError
from world_engine.domain.institutional_credit import InstitutionalCreditError
from world_engine.domain.institutional_credit_state import (
    CREDIT_MATURITY_HANDLER,
    plan_institutional_credit_maturity_event,
)
from world_engine.domain.promise_trust_settlement import build_trusted_promise_settlement
from world_engine.domain.story_nodes import STORY_NODE_HANDLER, settle_story_milestone
from world_engine.domain.organization_strategy import (
    ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID,
    ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION,
    evaluate_organizational_strategy_review,
    organization_strategy_review_event_id,
)
from world_engine.domain.organization_strategy_events import OrganizationStrategyReviewResolvedEvent
from world_engine.domain.npc_commitments import MEETING_COMMITMENT_HANDLER, MEETING_COMMITMENT_VERSION
from world_engine.domain.components import (
    InventoryComponent,
    NeedPressureComponent,
    PlaceComponent,
    PopulationComponent,
    ProductionComponent,
    RenewableHarvestPolicy,
    ScheduledEventRecord,
)
from world_engine.domain.population_seats import plan_population_seat_promotions
from world_engine.domain.organization_recruitment import (
    build_membership_recruitment_review,
    plan_membership_recruitment,
)
from world_engine.domain.errors import DomainError
from world_engine.domain.gameplay_events import (
    BackgroundDeprivationResolvedEvent,
    BackgroundDeprivationSubject,
    ProductionQuotaRenewedEvent,
    RenewableHarvestExpectation,
    RenewableHarvestRecipientExpectation,
    RenewableResourceHarvestedEvent,
    PopulationRevisionExpectation,
    PopulationYearAdvancedEvent,
    OrganizationMembershipReviewedEvent,
    ScheduledEventCompletedEvent,
    ProvenanceReference,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.needs import next_deprivation_damage_tick
from world_engine.domain.deprivation import resolve_due_deprivation
from ..contracts import RuleContext, RuleResolution
from ..promise_actions import build_scheduled_promise_breach_event
from ..market_pricing import resolve_market_price_review
from .shared import RuleInvariantError

class ScheduledHandlers:
    def resolve_scheduled(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: RuleContext,
    ) -> RuleResolution:
        """Resolve one registered due-time handler as a replayable event batch."""
        current = next((item for item in state.scheduled_events if item.id == scheduled.id), None)
        if current != scheduled or scheduled.status != "queued":
            return self._rejected(context, "scheduled_event_stale", "The scheduled event is no longer queued in this state.")
        if scheduled.due_tick != state.current_tick:
            return self._rejected(context, "scheduled_event_not_due", "Scheduled handlers resolve at their exact world-time boundary.")
        by_id = {item.id: item for item in state.scheduled_events}
        if any(by_id[dependency].status != "completed" for dependency in scheduled.dependencies):
            return self._rejected(context, "scheduled_dependencies_pending", "The scheduled event has unfinished dependencies.")
        if scheduled.handler_id == STORY_NODE_HANDLER:
            event = settle_story_milestone(
                state, scheduled, self._event_id(context, f"story.milestone:{scheduled.id}"), world_id=context.world_id,
            )
            return self._resolution(
                state, context, status="succeeded", code="story_milestone_resolved",
                message="A story milestone reached its scheduled boundary.", events=[event],
            )
        if scheduled.handler_id == ORGANIZATION_STRATEGY_REVIEW_HANDLER_ID:
            if scheduled.handler_version != ORGANIZATION_STRATEGY_REVIEW_HANDLER_VERSION:
                return self._rejected(
                    context,
                    "organization_strategy_handler_unregistered",
                    "No registered rule handler matches this organization strategy review version.",
                )
            strategy_id = scheduled.payload.get("strategy_id")
            organization_id_value = scheduled.payload.get("organization_id")
            try:
                organization_id = UUID(str(organization_id_value))
            except (TypeError, ValueError):
                organization_id = None
            strategy = state.organizational_strategies.get(organization_id) if organization_id is not None else None
            if strategy is None or strategy.strategy_id != strategy_id:
                return self._rejected(
                    context,
                    "organization_strategy_missing",
                    "The strategy review schedule does not reference a registered organization strategy.",
                )
            try:
                review = evaluate_organizational_strategy_review(
                    state,
                    strategy,
                    scheduled.completed_runs + 1,
                )
                event = OrganizationStrategyReviewResolvedEvent(
                    event_id=organization_strategy_review_event_id(scheduled.id, review.review_index),
                    schedule_id=scheduled.id,
                    world_id=(
                        context.world_id
                        if review.skill_development_offer is not None or review.work_application_offer is not None
                        else None
                    ),
                    expected_schedule_revision=scheduled.revision,
                    review=review,
                )
            except (TypeError, ValueError):
                return self._rejected(
                    context,
                    "organization_strategy_review_invalid",
                    "The organization strategy review cannot be recomputed from the current scheduled state.",
                )
            executed = review.reason == "action_executed"
            return self._resolution(
                state,
                context,
                status="succeeded",
                code="organization_strategy_action_committed" if executed else "organization_strategy_review_abstained",
                message=(
                    "The organization strategy review committed its authorized action."
                    if executed else "The organization strategy review recorded current conditions and abstained."
                ),
                details={
                    "strategy_id": strategy.strategy_id,
                    "organization_id": str(strategy.organization_id),
                    "review_index": review.review_index,
                    "review_reason": review.reason,
                    "authorized_actor_id": str(review.authorized_actor_id) if review.authorized_actor_id else None,
                    "selected_goal_id": review.selected_goal_id,
                    "transfer_quantity": str(review.transfer.quantity) if review.transfer is not None else None,
                    "office_id": review.office_appointment.office_id if review.office_appointment is not None else None,
                    "work_posting_id": (
                        str(review.work_posting_change.posting_id)
                        if review.work_posting_change is not None else None
                    ),
                    "work_posting_status": (
                        review.work_posting_change.resulting_status
                        if review.work_posting_change is not None else None
                    ),
                    "service_resource_id": (
                        review.service_provision.resource_id
                        if review.service_provision is not None else None
                    ),
                    "service_quantity": (
                        str(review.service_provision.quantity)
                        if review.service_provision is not None else None
                    ),
                    "delivered_goal_id": (
                        str(review.skill_development_offer.offered_goal.id)
                        if review.skill_development_offer is not None else
                        str(review.work_application_offer.offered_goal.id)
                        if review.work_application_offer is not None else None
                    ),
                    "skill_offer_recipient_id": (
                        str(review.skill_development_offer.recipient_id)
                        if review.skill_development_offer is not None else None
                    ),
                    "skill_offer_skill_id": (
                        review.skill_development_offer.skill_id
                        if review.skill_development_offer is not None else None
                    ),
                    "work_application_offer_posting_id": (
                        str(review.work_application_offer.posting_id)
                        if review.work_application_offer is not None else None
                    ),
                    "work_application_offer_recipient_id": (
                        str(review.work_application_offer.recipient_id)
                        if review.work_application_offer is not None else None
                    ),
                },
                events=[event],
            )
        if (scheduled.handler_id, scheduled.handler_version) == (MEETING_COMMITMENT_HANDLER, MEETING_COMMITMENT_VERSION):
            event = ScheduledEventCompletedEvent(
                event_id=self._event_id(context, f"scheduled.completed:{scheduled.id}"),
                scheduled_event_id=scheduled.id, expected_revision=scheduled.revision,
            )
            return self._resolution(
                state, context, status="succeeded", code="meeting_commitment_window_closed",
                message="The agreed meeting window ended.", events=[event],
            )
        if scheduled.handler_id == "population.year_advance":
            return self._resolve_population_year(state, scheduled, context)
        if scheduled.handler_id == "environmental.harvest":
            return self._resolve_renewable_harvest(state, scheduled, context)
        if scheduled.handler_id == "shipment.arrival":
            return self._resolve_shipment_arrival(state, scheduled, context)
        if scheduled.handler_id == "shipment.spoilage":
            return self._resolve_shipment_spoilage(state, scheduled, context)
        if scheduled.handler_id == CREDIT_MATURITY_HANDLER:
            try:
                event = plan_institutional_credit_maturity_event(
                    state, scheduled, world_id=context.world_id, branch_id=context.branch_id,
                    command_id=context.command_id, actor_id=context.actor_id, ruleset_version=context.ruleset_version,
                )
            except (DomainError, InstitutionalCreditError):
                return self._rejected(context, "credit_maturity_stale", "The exact credit maturity cannot be settled.")
            return self._resolution(
                state, context, status="succeeded", code="institutional_credit_overdue",
                message="An outstanding institutional credit reached its overdue boundary.", events=[event],
            )
        if scheduled.handler_id == PRICE_REVIEW_HANDLER_ID:
            try:
                event = resolve_market_price_review(
                    state, scheduled, world_id=context.world_id, branch_id=context.branch_id,
                    command_id=context.command_id, ruleset_version=context.ruleset_version,
                )
            except MarketPriceInputError:
                return self._rejected(context, "market_price_review_invalid", "The exact market price review cannot be resolved.")
            return self._resolution(state, context, status="succeeded", code="market_prices_reviewed",
                                    message="Market quotes were reviewed against current stock.", events=[event])
        if scheduled.handler_id == "relationship_promise.deadline":
            try:
                event = build_trusted_promise_settlement(state, build_scheduled_promise_breach_event(state, context, scheduled))
            except DomainError:
                return self._rejected(context, "promise_deadline_invalid", "The exact promise deadline cannot be resolved.")
            return self._resolution(state, context, status="succeeded", code="promise_breached",
                                    message="The unfulfilled promise reached its deadline.", events=[event])
        if scheduled.handler_id != "production.quota_renewal" or scheduled.handler_version != "1.0.0":
            return self._rejected(context, "scheduled_handler_unregistered", "No versioned rule handler is registered for this schedule.")
        if set(scheduled.payload) != {"producer_id", "quota_id"}:
            return self._rejected(context, "scheduled_payload_invalid", "Quota renewal payload must contain only producer_id and quota_id.")
        try:
            producer_id = UUID(str(scheduled.payload["producer_id"]))
            quota_id = str(scheduled.payload["quota_id"])
        except (TypeError, ValueError):
            return self._rejected(context, "scheduled_payload_invalid", "Quota renewal schedule identifiers are invalid.")
        producer = state.entities.get(producer_id)
        if producer is None:
            return self._rejected(context, "quota_producer_missing", "The scheduled quota producer does not exist.")
        try:
            production = ProductionComponent.model_validate(producer.components.get("production"))
        except Exception:
            return self._rejected(context, "quota_policy_missing", "The scheduled producer has no valid quota policy.")
        quota = next((item for item in production.quotas if item.quota_id == quota_id), None)
        if quota is None:
            return self._rejected(context, "quota_policy_missing", "The scheduled quota policy is not registered.")
        if scheduled.repeat_ticks is not None and scheduled.repeat_ticks != quota.period_ticks:
            return self._rejected(context, "quota_schedule_mismatch", "Recurring quota schedule interval must match its typed policy.")
        completion = ScheduledEventCompletedEvent(
            event_id=self._event_id(context, f"scheduled.completed:{scheduled.id}"),
            scheduled_event_id=scheduled.id,
            expected_revision=scheduled.revision,
        )
        if quota.issued_total >= quota.maximum_renewal:
            return self._resolution(
                state,
                context,
                status="succeeded",
                code="production_quota_exhausted",
                message="The finite renewal allowance is exhausted; the due schedule occurrence was recorded without issuing quota.",
                events=[completion],
            )
        period_index = state.current_tick // quota.period_ticks
        if period_index != quota.last_issued_period + 1:
            return self._rejected(context, "quota_period_sequence", "Quota periods must be renewed once, in sequence.")
        renewal = ProductionQuotaRenewedEvent(
            event_id=self._event_id(context, f"quota.renewed:{scheduled.id}"),
            producer_id=producer_id,
            quota_id=quota.quota_id,
            expected_production_revision=production.revision,
            period_index=period_index,
            scheduled_event_id=scheduled.id,
            provenance=[ProvenanceReference(kind="rule", reference_id="production.quota_renewal.v1")],
        )
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="production_quota_renewed",
            message="One finite quota slice was issued from the producer's registered policy.",
            events=[renewal, completion],
        )

    def resolve_background_deprivation(
        self,
        state: WorldState,
        context: RuleContext,
        *,
        include_actor: bool = False,
    ) -> RuleResolution:
        """Apply all exact, already-due nonacting NPC deprivation consequences."""
        subjects: list[BackgroundDeprivationSubject] = []
        for entity in sorted(state.entities.values(), key=lambda item: str(item.id)):
            if (
                not include_actor and entity.id == context.actor_id
                or entity.kind not in {"character", "person"}
                or entity.status in {"dead", "retired"}
                or entity.components.get("needs") is None
            ):
                continue
            try:
                needs = self._needs(entity)
                if needs is None:
                    continue
            except Exception as exc:
                raise RuleInvariantError("An active character has an invalid registered needs component.") from exc
            boundary = next_deprivation_damage_tick(
                needs,
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
                pressure=(NeedPressureComponent.model_validate(entity.components["need_pressure"])
                          if entity.components.get("need_pressure") is not None else None),
            )
            if boundary is None or boundary > state.current_tick:
                continue
            consequence = resolve_due_deprivation(
                needs,
                at_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
            )
            if consequence.damage <= 0:
                continue
            health = self._health(entity)
            terminal = health is not None and consequence.damage >= health.current
            population_revision = None
            if terminal:
                population_revision = self._population_revision(state, entity)
            pressure = (NeedPressureComponent.model_validate(entity.components["need_pressure"])
                        if entity.components.get("need_pressure") is not None else None)
            subjects.append(
                BackgroundDeprivationSubject(
                    entity_id=entity.id,
                    boundary_tick=boundary,
                    expected_needs_revision=needs.revision,
                    expected_need_pressure_version=pressure.version if pressure is not None else None,
                    expected_need_pressure_revision=pressure.revision if pressure is not None else None,
                    expected_health_revision=health.revision if health is not None else None,
                    expected_population_revision=population_revision,
                    expected_damage=consequence.damage,
                    terminal_status="dead" if terminal else "active",
                )
            )
        if not subjects:
            return self._rejected(
                context,
                "background_deprivation_not_due",
                "No nonacting character has an unresolved deprivation boundary at this tick.",
            )
        event = BackgroundDeprivationResolvedEvent(
            event_id=self._event_id(context, f"background.deprivation:{state.current_tick}"),
            actor_id=context.actor_id,
            include_actor=include_actor,
            resolved_tick=state.current_tick,
            subjects=subjects,
            provenance=[ProvenanceReference(kind="rule", reference_id="needs.deprivation.v1")],
        )
        dead_ids = [str(subject.entity_id) for subject in subjects if subject.terminal_status == "dead"]
        return self._resolution(
            state,
            context,
            status="partial" if dead_ids else "succeeded",
            code="background_deprivation_death" if dead_ids else "background_deprivation_resolved",
            message=(
                "Deprivation consequences ended one or more nonacting characters."
                if dead_ids else "Accumulated nonacting character deprivation consequences were applied."
            ),
            details={
                "subject_ids": [str(subject.entity_id) for subject in subjects],
                "dead_subject_ids": dead_ids,
            },
            events=[event],
        )

    def _resolve_population_year(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: RuleContext,
    ) -> RuleResolution:
        """Advance all registered anonymous age cohorts in one replayable batch."""
        year_seconds = state.calendar.day_seconds * state.calendar.year_days
        if (
            scheduled.handler_version != "1.0.0"
            or scheduled.payload
            or scheduled.repeat_ticks != year_seconds
            or scheduled.due_tick <= 0
            or scheduled.due_tick % year_seconds != 0
            or scheduled.completed_runs + 1 != state.current_tick // year_seconds
        ):
            return self._rejected(
                context,
                "population_schedule_mismatch",
                "Population-year schedule must be an empty-payload finite recurrence at each world-year boundary.",
            )
        age_groups: list[tuple[WorldEntity, PopulationComponent]] = []
        for entity in state.entities.values():
            if entity.kind not in {"group", "population", "population_group", "cohort"}:
                continue
            raw = entity.components.get("population")
            if not isinstance(raw, dict) or not raw.get("age_cohorts"):
                continue
            try:
                population = PopulationComponent.model_validate(raw)
            except Exception:
                return self._rejected(
                    context,
                    "population_component_invalid",
                    "A scheduled population group has an invalid registered age-cohort component.",
                )
            age_groups.append((entity, population))
        age_groups.sort(key=lambda pair: str(pair[0].id))
        if not age_groups:
            return self._rejected(
                context,
                "population_cohorts_missing",
                "No age-structured population cohorts are registered for this yearly schedule.",
            )
        year_index = state.current_tick // year_seconds
        progression = PopulationYearAdvancedEvent(
            event_id=self._event_id(context, f"population.year_advanced:{year_index}"),
            year_index=year_index,
            scheduled_event_id=scheduled.id,
            expected_populations=[
                PopulationRevisionExpectation(cohort_id=entity.id, expected_revision=population.revision)
                for entity, population in age_groups
            ],
            provenance=[ProvenanceReference(kind="rule", reference_id="population.year_advance.v1")],
        )
        events: list[DomainEvent] = [progression]
        membership_summary: dict[str, object] | None = None
        if any(
            isinstance(entity.components.get("governance"), dict)
            and bool(entity.components["governance"].get("membership_recruitment"))
            for entity in state.entities.values()
        ):
            try:
                recruitment_input = build_membership_recruitment_review(
                    state,
                    census_population_revision_increment=1,
                )
                recruitment_plan = plan_membership_recruitment(recruitment_input)
            except Exception as exc:
                return self._rejected(
                    context,
                    "membership_review_input_invalid",
                    f"The annual membership review could not validate its registered policy and resident sources: {exc}",
                )
            if recruitment_plan.expected_organizations:
                membership_review = OrganizationMembershipReviewedEvent(
                    event_id=self._event_id(context, f"organization.membership_reviewed:{year_index}"),
                    year_index=year_index,
                    scheduled_event_id=scheduled.id,
                    census_event_id=progression.event_id,
                    review=recruitment_plan,
                    provenance=[
                        ProvenanceReference(kind="rule", reference_id="organization.membership_recruitment.v1")
                    ],
                )
                events.append(membership_review)
                membership_summary = {
                    "organization_count": len(recruitment_plan.expected_organizations),
                    "enrollment_count": len(recruitment_plan.enrollments),
                    "original_key_people_seeded": recruitment_plan.original_key_people.original_key_people_seeded,
                    "original_key_people_alive": recruitment_plan.original_key_people.original_key_people_alive,
                }
        completion = ScheduledEventCompletedEvent(
            event_id=self._event_id(context, f"scheduled.completed:{scheduled.id}"),
            scheduled_event_id=scheduled.id,
            expected_revision=scheduled.revision,
        )
        events.append(completion)
        details: dict[str, object] = {"year_index": year_index, "cohort_count": len(age_groups)}
        if membership_summary is not None:
            details["membership_review"] = membership_summary
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="population_year_advanced",
            message=(
                "Age-structured populations advanced and opted-in organizations reviewed eligible resident membership."
                if membership_summary is not None
                else "All registered anonymous age cohorts advanced one deterministic world-year."
            ),
            details=details,
            events=events,
        )

    def _resolve_renewable_harvest(
        self,
        state: WorldState,
        scheduled: ScheduledEventRecord,
        context: RuleContext,
    ) -> RuleResolution:
        """Build one atomic 30-day finite ration distribution for named people."""
        period_ticks = state.calendar.day_seconds * 30
        period_index = state.current_tick // period_ticks
        if (
            scheduled.handler_version != "1.0.0"
            or scheduled.payload
            or scheduled.repeat_ticks != period_ticks
            or scheduled.due_tick <= 0
            or scheduled.due_tick % period_ticks != 0
            or scheduled.completed_runs + 1 != period_index
        ):
            return self._rejected(
                context,
                "harvest_schedule_mismatch",
                "Environmental harvest must be an empty-payload finite recurrence every 30 world days.",
            )

        seat_plan = plan_population_seat_promotions(state, period_index)
        harvest_state = seat_plan.state
        policies: list[tuple[WorldEntity, PlaceComponent, RenewableHarvestPolicy]] = []
        for region in harvest_state.entities.values():
            raw_place = region.components.get("place")
            if not isinstance(raw_place, dict):
                continue
            try:
                place = PlaceComponent.model_validate(raw_place)
            except Exception:
                return self._rejected(
                    context,
                    "harvest_policy_invalid",
                    "A region has an invalid registered place component.",
                )
            for policy in place.renewable_harvests:
                if policy.period_ticks != period_ticks:
                    return self._rejected(
                        context,
                        "harvest_period_mismatch",
                        "Each environmental policy must use a 30 world day period.",
                    )
                if policy.issued_total < policy.maximum_total:
                    if policy.last_issued_period != period_index - 1:
                        return self._rejected(
                            context,
                            "harvest_period_sequence",
                            "Finite harvest policy must be advanced once for every due period.",
                        )
                    policies.append((region, place, policy))
        policies.sort(key=lambda item: (str(item[0].id), item[2].policy_id))

        expectations: list[RenewableHarvestExpectation] = []
        for region, place, policy in policies:
            source = harvest_state.resources.get(policy.source_account_id)
            if (
                source is None
                or source.account_type != "environmental_source"
                or source.owner_id != region.id
                or source.resource_id != policy.resource_id
                or source.credit_limit is None
                or source.credit_limit != policy.issued_total
                or source.balance.copy_negate() != policy.issued_total
            ):
                return self._rejected(
                    context,
                    "harvest_source_invalid",
                    "The finite environmental source no longer matches its registered region policy.",
                )
            active = [
                recipient for recipient in policy.recipients
                if (target := harvest_state.entities.get(recipient.entity_id)) is not None
                and target.kind in {"character", "person"}
                and target.status not in {"dead", "retired"}
            ]
            active.sort(key=lambda item: str(item.entity_id))
            remaining = policy.maximum_total - policy.issued_total
            recipient_expectations: list[RenewableHarvestRecipientExpectation] = []
            for recipient in active:
                quantity = min(recipient.per_period, remaining)
                remaining -= quantity
                if quantity <= 0:
                    continue
                target = harvest_state.entities[recipient.entity_id]
                account = harvest_state.resources.get(recipient.account_id)
                if (
                    account is None
                    or account.account_type != "holder"
                    or account.owner_id != target.id
                    or account.resource_id != policy.resource_id
                ):
                    return self._rejected(
                        context,
                        "harvest_recipient_account_invalid",
                        "A named recipient is missing its matching owned holder account.",
                    )
                try:
                    inventory = InventoryComponent.model_validate(target.components.get("inventory"))
                except Exception:
                    return self._rejected(
                        context,
                        "harvest_recipient_inventory_invalid",
                        "A named recipient is missing a valid registered inventory.",
                    )
                recipient_expectations.append(
                    RenewableHarvestRecipientExpectation(
                        entity_id=target.id,
                        account_id=recipient.account_id,
                        expected_balance=account.balance,
                        expected_inventory_revision=inventory.revision,
                        quantity=quantity,
                    )
                )
            expectations.append(
                RenewableHarvestExpectation(
                    region_id=region.id,
                    policy_id=policy.policy_id,
                    resource_id=policy.resource_id,
                    source_account_id=policy.source_account_id,
                    expected_place_revision=place.revision,
                    expected_policy_revision=policy.revision,
                    source_expected_balance=source.balance,
                    source_expected_credit_limit=source.credit_limit,
                    recipients=recipient_expectations,
                )
            )

        events: list[DomainEvent] = []
        if expectations:
            event = RenewableResourceHarvestedEvent(
                event_id=self._event_id(context, f"environmental.harvest:{scheduled.id}:{period_index}"),
                period_index=period_index,
                scheduled_event_id=scheduled.id,
                items=expectations,
                promotions=list(seat_plan.promotions),
                provenance=[ProvenanceReference(kind="rule", reference_id="environmental.harvest.v1")],
            )
            events.append(event)
        completion = ScheduledEventCompletedEvent(
            event_id=self._event_id(context, f"scheduled.completed:{scheduled.id}"),
            scheduled_event_id=scheduled.id,
            expected_revision=scheduled.revision,
        )
        events.append(completion)
        return self._resolution(
            state,
            context,
            status="succeeded",
            code="environmental_harvest_distributed" if expectations else "environmental_harvest_exhausted",
            message=(
                "One finite 30-day ration was distributed to each active named recipient."
                if expectations else "All registered finite harvest policies are exhausted."
            ),
            details={
                "period_index": period_index,
                "policy_count": len(expectations),
                "promoted_member_ids": [str(item.character.id) for item in seat_plan.promotions],
            },
            events=events,
        )
