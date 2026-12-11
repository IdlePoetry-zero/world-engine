"""Population."""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, localcontext
from uuid import UUID
from ..errors import InvalidEvent
from ..gameplay_events import (
    CohortMemberPromotedEvent,
    PopulationYearAdvancedEvent,
    OrganizationMembershipReviewedEvent,
)
from ..components import (
    LifeComponent,
    PopulationComponent,
    PopulationAgeCohort,
    LifeComponent,
    GovernanceComponent,
    PopulationOrigin,
)
from ..organization_recruitment import build_membership_recruitment_review, plan_membership_recruitment
from ..models import WorldEntity, WorldState
from ._background import _place_is_within_group
from . import _validated_state

def _apply_population_departure(
    state: WorldState,
    previous: WorldEntity,
    terminal: WorldEntity,
    *,
    expected_population_revision: int | None,
) -> dict[UUID, WorldEntity]:
    """Remove one linked living person from a cohort's total exactly once."""
    raw_life = previous.components.get("life")
    if raw_life is None:
        return {**state.entities, terminal.id: terminal}
    try:
        life = LifeComponent.model_validate(raw_life)
    except Exception as exc:
        raise InvalidEvent("Population departure target has an invalid life component.") from exc
    cohort_id = life.population_group_id
    entities = {**state.entities, terminal.id: terminal}
    if cohort_id is None:
        return entities
    cohort = state.entities.get(cohort_id)
    if cohort is None or cohort.kind not in {"group", "population", "population_group", "cohort"}:
        raise InvalidEvent("Population departure cohort does not exist.")
    try:
        population = PopulationComponent.model_validate(cohort.components.get("population"))
    except Exception as exc:
        raise InvalidEvent("Population departure cohort has no valid population component.") from exc
    if population.revision != expected_population_revision:
        raise InvalidEvent("Population departure expected_population_revision does not match the cohort.")
    if population.headcount <= 0:
        raise InvalidEvent("A cohort with no living population cannot record a member departure.")
    updated_population = population.model_copy(
        update={"headcount": population.headcount - 1, "revision": population.revision + 1}
    )
    entities[cohort.id] = cohort.model_copy(
        update={"components": {**cohort.components, "population": updated_population.model_dump(mode="json")}}
    )
    return entities


def _apply_cohort_member_promotion(state: WorldState, event: CohortMemberPromotedEvent) -> WorldState:
    if event.cohort_id in {event.character.id} or event.character.id in state.entities:
        raise InvalidEvent("A promoted cohort member must have a new, unique entity id.")
    cohort = state.entities.get(event.cohort_id)
    if cohort is None or cohort.kind not in {"group", "population", "population_group", "cohort"}:
        raise InvalidEvent("Promotion cohort must be a registered population group.")
    if cohort.status in {"dead", "retired"}:
        raise InvalidEvent("A terminal population group cannot provide cohort members.")
    try:
        population = PopulationComponent.model_validate(cohort.components.get("population"))
        life = LifeComponent.model_validate(event.character.components.get("life"))
    except Exception as exc:
        raise InvalidEvent("Promotion requires valid population and life components.") from exc
    if population.revision != event.expected_population_revision:
        raise InvalidEvent("Promotion expected_population_revision does not match the cohort.")
    if population.unmodeled_headcount is None:
        raise InvalidEvent("Legacy cohort has no explicit unmodeled member pool to promote from.")
    if population.unmodeled_headcount < 1:
        raise InvalidEvent("The population cohort has no unmodeled members available for promotion.")
    age_cohorts = list(population.age_cohorts)
    if population.age_cohorts:
        if event.age_years is None:
            raise InvalidEvent("Age-structured cohort promotion requires the selected age_years bucket.")
        age_index = next((i for i, item in enumerate(age_cohorts) if item.age_years == event.age_years), None)
        if age_index is None or age_cohorts[age_index].headcount < 1:
            raise InvalidEvent("The selected age cohort has no anonymous member to promote.")
        year_seconds = state.calendar.day_seconds * state.calendar.year_days
        expected_birth_tick = state.current_tick - event.age_years * year_seconds
        expected_stage = "child" if event.age_years < 18 else "adult" if event.age_years < 65 else "elder"
        if life.birth_tick != expected_birth_tick or life.life_stage != expected_stage:
            raise InvalidEvent("Promoted character age and life stage must match the selected cohort and calendar.")
        age_cohorts[age_index] = age_cohorts[age_index].model_copy(
            update={"headcount": age_cohorts[age_index].headcount - 1, "revision": age_cohorts[age_index].revision + 1}
        )
    elif event.age_years is not None:
        raise InvalidEvent("A legacy population group has no age-structured cohort bucket.")
    if (
        life.population_group_id != event.cohort_id
        or life.species_id != population.species_id
        or life.birth_tick != state.current_tick - (event.age_years or 0) * state.calendar.day_seconds * state.calendar.year_days
        or life.revision != 1
        or life.population_origin is not None
    ):
        raise InvalidEvent("Promoted character life data must match the cohort and selected age.")
    if cohort.location_id is None or not _place_is_within_group(state, event.character.location_id, cohort.location_id):
        raise InvalidEvent("Promoted character must begin within its cohort's registered region.")
    updated_population = population.model_copy(
        update={
            "unmodeled_headcount": population.unmodeled_headcount - 1,
            "age_cohorts": age_cohorts,
            "revision": population.revision + 1,
        }
    )
    promoted_character = event.character
    if _membership_recruitment_enabled(state):
        components = dict(event.character.components)
        components["life"] = life.model_copy(
            update={
                "population_origin": PopulationOrigin(
                    source_event_id=event.event_id,
                    source_event_type=event.type,
                    population_group_id=event.cohort_id,
                )
            }
        ).model_dump(mode="json")
        promoted_character = event.character.model_copy(update={"components": components})
    entities = {
        **state.entities,
        cohort.id: cohort.model_copy(
            update={"components": {**cohort.components, "population": updated_population.model_dump(mode="json")}}
        ),
        event.character.id: promoted_character,
    }
    return _validated_state(state, {"entities": entities})


def _apply_population_year_advance(state: WorldState, event: PopulationYearAdvancedEvent) -> WorldState:
    year_seconds = state.calendar.day_seconds * state.calendar.year_days
    if state.current_tick % year_seconds != 0 or event.year_index != state.current_tick // year_seconds:
        raise InvalidEvent("Population progression must occur at its exact registered world-year boundary.")
    scheduled = next((item for item in state.scheduled_events if item.id == event.scheduled_event_id), None)
    if (
        scheduled is None
        or scheduled.status != "queued"
        or scheduled.due_tick != state.current_tick
        or scheduled.handler_id != "population.year_advance"
        or scheduled.handler_version != "1.0.0"
        or scheduled.payload
        or scheduled.repeat_ticks != year_seconds
        or scheduled.completed_runs + 1 != event.year_index
        or any(
            next(item for item in state.scheduled_events if item.id == dependency).status != "completed"
            for dependency in scheduled.dependencies
        )
    ):
        raise InvalidEvent("Population-year event must match the due finite world-level schedule.")
    expected_revisions = {item.cohort_id: item.expected_revision for item in event.expected_populations}
    age_groups = [
        entity for entity in state.entities.values()
        if entity.kind in {"group", "population", "population_group", "cohort"}
        and isinstance(entity.components.get("population"), dict)
        and entity.components["population"].get("age_cohorts")
    ]
    age_groups.sort(key=lambda entity: str(entity.id))
    if set(expected_revisions) != {entity.id for entity in age_groups}:
        raise InvalidEvent("Population-year event must include every age-structured cohort exactly once.")
    entities = dict(state.entities)
    for group in age_groups:
        try:
            population = PopulationComponent.model_validate(group.components.get("population"))
        except Exception as exc:
            raise InvalidEvent("Population-year cohort has an invalid registered population component.") from exc
        if population.revision != expected_revisions[group.id]:
            raise InvalidEvent("Population-year expected revision does not match every cohort.")
        if population.last_advanced_year != event.year_index - 1:
            raise InvalidEvent("Population-year progression must advance exactly one period at a time.")

        births_by_age = [0] * 201
        deaths_by_age = [0] * 201
        birth_remainders = [Decimal("0")] * 201
        death_remainders = [Decimal("0")] * 201
        with localcontext() as context:
            context.prec = 80
            for cohort, rates in zip(population.age_cohorts, population.age_rates, strict=True):
                expected_births = Decimal(cohort.headcount) * rates.annual_birth_rate + cohort.birth_remainder
                births = int(expected_births.to_integral_value(rounding=ROUND_FLOOR))
                birth_remainder = expected_births - Decimal(births)
                expected_deaths = Decimal(cohort.headcount) * rates.annual_death_rate + cohort.death_remainder
                deaths = min(cohort.headcount, int(expected_deaths.to_integral_value(rounding=ROUND_FLOOR)))
                death_remainder = (
                    Decimal("0") if deaths >= cohort.headcount
                    else expected_deaths - Decimal(int(expected_deaths.to_integral_value(rounding=ROUND_FLOOR)))
                )
                destination_age = min(200, cohort.age_years + 1)
                births_by_age[cohort.age_years] += births
                deaths_by_age[cohort.age_years] += deaths
                birth_remainders[destination_age] += birth_remainder
                death_remainders[destination_age] += death_remainder

            births_total = sum(births_by_age)
            deaths_total = sum(deaths_by_age)
            next_cohorts: list[PopulationAgeCohort] = [
                PopulationAgeCohort(
                    age_years=0,
                    headcount=births_total,
                    revision=population.age_cohorts[0].revision + 1,
                )
            ]
            for age_years in range(1, 201):
                source_age = age_years - 1
                survivor_count = population.age_cohorts[source_age].headcount - deaths_by_age[source_age]
                if age_years == 200:
                    survivor_count += population.age_cohorts[200].headcount - deaths_by_age[200]
                if survivor_count > 2**63 - 1:
                    raise InvalidEvent("Age-cohort count exceeds the signed 64-bit population bound.")
                next_cohorts.append(
                    PopulationAgeCohort(
                        age_years=age_years,
                        headcount=survivor_count,
                        birth_remainder=birth_remainders[age_years],
                        death_remainder=death_remainders[age_years],
                        revision=population.age_cohorts[age_years].revision + 1,
                    )
                )
            next_headcount = population.headcount + births_total - deaths_total
            next_unmodeled = population.unmodeled_headcount + births_total - deaths_total
            if next_headcount < 0 or next_headcount > 2**63 - 1:
                raise InvalidEvent("Population total is outside the signed 64-bit count range.")
            if next_unmodeled < 0 or next_unmodeled > 2**63 - 1:
                raise InvalidEvent("Population anonymous count is outside the signed 64-bit count range.")
        updated_population = population.model_copy(
            update={
                "headcount": next_headcount,
                "unmodeled_headcount": next_unmodeled,
                "age_cohorts": next_cohorts,
                "last_advanced_year": event.year_index,
                "revision": population.revision + 1,
            }
        )
        entities[group.id] = group.model_copy(
            update={"components": {**group.components, "population": updated_population.model_dump(mode="json")}}
        )
    result = _validated_state(state, {"entities": entities})
    return result


def _apply_organization_membership_review(
    state: WorldState, event: OrganizationMembershipReviewedEvent
) -> WorldState:
    year_seconds = state.calendar.day_seconds * state.calendar.year_days
    if state.current_tick % year_seconds or event.year_index != state.current_tick // year_seconds:
        raise InvalidEvent("Organization membership review must occur at its exact world-year boundary.")
    scheduled = next((item for item in state.scheduled_events if item.id == event.scheduled_event_id), None)
    if (
        scheduled is None
        or scheduled.status != "queued"
        or scheduled.due_tick != state.current_tick
        or scheduled.handler_id != "population.year_advance"
        or scheduled.handler_version != "1.0.0"
        or scheduled.payload
        or scheduled.repeat_ticks != year_seconds
        or scheduled.completed_runs + 1 != event.year_index
    ):
        raise InvalidEvent("Organization membership review must use the due annual census schedule.")

    age_groups: list[WorldEntity] = []
    for entity in state.entities.values():
        raw = entity.components.get("population")
        if (
            entity.kind not in {"group", "population", "population_group", "cohort"}
            or not isinstance(raw, dict)
            or not raw.get("age_cohorts")
        ):
            continue
        try:
            population = PopulationComponent.model_validate(raw)
        except Exception as exc:
            raise InvalidEvent("Membership review found an invalid age-structured population.") from exc
        if population.last_advanced_year != event.year_index:
            raise InvalidEvent("Membership review must follow the completed census for this year.")
        age_groups.append(entity)
    if not age_groups:
        raise InvalidEvent("Membership review requires the annual age-structured population census.")

    try:
        review_input = build_membership_recruitment_review(state)
        expected_review = plan_membership_recruitment(review_input)
    except Exception as exc:
        raise InvalidEvent(f"Membership review input is invalid: {exc}") from exc
    if not expected_review.expected_organizations:
        raise InvalidEvent("Membership review event cannot be emitted without an opted-in organization.")
    if event.review != expected_review:
        raise InvalidEvent("Membership review must match the deterministic policy, roster, life and lineage plan.")

    enrollments_by_org: dict[UUID, list[UUID]] = {}
    for item in event.review.enrollments:
        enrollments_by_org.setdefault(item.organization_id, []).append(item.member_id)

    entities = dict(state.entities)
    for organization_id, member_ids in enrollments_by_org.items():
        organization = state.entities.get(organization_id)
        if organization is None or organization.status != "active":
            raise InvalidEvent("Membership enrollment requires an active registered organization.")
        try:
            governance = GovernanceComponent.model_validate(organization.components.get("governance"))
        except Exception as exc:
            raise InvalidEvent("Membership enrollment organization has no valid governance component.") from exc
        if not governance.membership_recruitment:
            raise InvalidEvent("Membership enrollment policy is no longer active.")
        if any(member_id in governance.members for member_id in member_ids):
            raise InvalidEvent("Membership enrollment cannot append an existing organization member.")
        updated_governance = governance.model_copy(
            update={
                "members": [*governance.members, *member_ids],
                "revision": governance.revision + 1,
            }
        )
        entities[organization_id] = organization.model_copy(
            update={
                "components": {
                    **organization.components,
                    "governance": updated_governance.model_dump(mode="json"),
                }
            }
        )
    return _validated_state(state, {"entities": entities})


def _membership_recruitment_enabled(state: WorldState) -> bool:
    for entity in state.entities.values():
        raw = entity.components.get("governance")
        if not isinstance(raw, dict):
            continue
        try:
            governance = GovernanceComponent.model_validate(raw)
        except Exception as exc:
            raise InvalidEvent("World contains an invalid governance component.") from exc
        if governance.membership_recruitment:
            return True
    return False
