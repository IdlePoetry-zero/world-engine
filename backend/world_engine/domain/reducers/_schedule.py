"""Schedule."""

from __future__ import annotations

from ..errors import InvalidEvent
from ..story_nodes import STORY_NODE_HANDLER, StoryMilestoneResolvedEvent, story_followup_schedules
from ..npc_commitments import MEETING_COMMITMENT_HANDLER, expire_npc_meeting_commitment
from ..market_pricing import PRICE_REVIEW_HANDLER_ID
from ..gameplay_events import ScheduledEventCompletedEvent
from ..components import CapabilitiesComponent, ScheduledEventRecord, GovernanceComponent
from ..models import WorldState

def _story_resolution_updates(
    state: WorldState, event: StoryMilestoneResolvedEvent, scheduled_events: list[ScheduledEventRecord],
) -> dict[str, object]:
    milestone = event.milestone
    schedules = [*scheduled_events, *story_followup_schedules(state, milestone)]
    updates: dict[str, object] = {
        "story_milestones": [*state.story_milestones, milestone], "scheduled_events": schedules,
    }
    if event.delivered_knowledge:
        updates["knowledge"] = [*state.knowledge, *event.delivered_knowledge]
    entities = state.entities
    opened_entities = (*milestone.opened_place_ids, *milestone.opened_organization_ids)
    if opened_entities:
        entities = dict(entities)
        for entity_id in opened_entities:
            entity = entities[entity_id]
            components = {key: value for key, value in entity.components.items() if key != "hidden"}
            entities[entity_id] = entity.model_copy(update={"status": "active", "components": components})
        updates["entities"] = entities
    if event.capability_awards:
        entities = dict(entities)
        for award in event.capability_awards:
            actor = entities[award.actor_id]
            capabilities = CapabilitiesComponent.model_validate(actor.components.get("capabilities", {}))
            updated = capabilities.model_copy(update={"grants": [*capabilities.grants, award.capability]})
            entities[actor.id] = actor.model_copy(update={
                "components": actor.components | {"capabilities": updated.model_dump(mode="json")},
            })
        updates["entities"] = entities
    if event.organization_enrollments:
        entities = dict(entities)
        for enrollment in event.organization_enrollments:
            organization = entities[enrollment.organization_id]
            governance = GovernanceComponent.model_validate(organization.components["governance"])
            members = list(dict.fromkeys([*governance.members, enrollment.actor_id]))
            leader = governance.leader_id or (enrollment.actor_id if enrollment.leader else None)
            governance = governance.model_copy(update={"members": members, "leader_id": leader})
            entities[organization.id] = organization.model_copy(update={
                "components": organization.components | {"governance": governance.model_dump(mode="json")},
            })
        updates["entities"] = entities
    if milestone.revealed_entry_ids:
        revealed = set(milestone.revealed_entry_ids)
        updates["world_book_entries"] = [
            entry.model_copy(update={"visibility": "public"}) if entry.entry_id in revealed else entry
            for entry in state.world_book_entries
        ]
    if not milestone.arrival_actor_ids:
        return updates
    new_ids = set(milestone.arrival_actor_ids)
    arrivals = [arrival for arrival in state.story_arrivals if arrival.actor.id in new_ids]
    entities = entities | {arrival.actor.id: arrival.actor for arrival in arrivals}
    relation_ids = {relation.id for relation in state.relations}
    seeded_relations = [
        relation.model_copy(update={"updated_tick": state.current_tick, "evidence_refs": [event.event_id]})
        for arrival in state.story_arrivals
        if arrival.actor.id in entities
        for relation in arrival.relations
        if relation.id not in relation_ids and relation.from_id in entities and relation.to_id in entities
        and (relation.from_id in new_ids or relation.to_id in new_ids)
    ]
    goals = [
        goal.model_copy(update={
            "created_tick": state.current_tick, "updated_tick": state.current_tick,
            "status": "abandoned" if goal.deadline is not None and goal.deadline < state.current_tick else "active",
        })
        for arrival in arrivals for goal in arrival.goals
    ]
    updates.update(entities=entities, relations=[*state.relations, *seeded_relations], goals=[*state.goals, *goals])
    arrival_knowledge = [
        record.model_copy(update={
            "received_tick": state.current_tick, "source_event_id": event.event_id,
        })
        for arrival in arrivals for record in arrival.knowledge
    ]
    if arrival_knowledge:
        updates["knowledge"] = [*state.knowledge, *event.delivered_knowledge, *arrival_knowledge]
    if any(arrival.living_interval_days for arrival in arrivals):
        from ..open_actions import build_living_npc_beat_schedule

        staged = state.model_copy(update=updates)
        active_ids = {row.id for row in schedules}
        for arrival in arrivals:
            days = arrival.living_interval_days
            if days is None:
                continue
            # Stable distribution avoids having the entire cast wake on one tick.
            due = state.current_tick + (1 + arrival.actor.id.int % days) * state.calendar.day_seconds
            if due > 2**63 - 1:
                continue
            beat = build_living_npc_beat_schedule(staged, arrival.actor.id, first_tick=due, check_every_days=days)
            if beat.id not in active_ids:
                schedules.append(beat)
                active_ids.add(beat.id)
    if event.arrival_world_id is not None:
        from ..npc_plan_review import (
            build_npc_recurrent_arrival_review_schedule,
            first_standing_review_tick,
            npc_decision_window_tick,
            npc_review_dispatch_settings,
            standing_arrival_reviews_enabled,
        )

        staged = state.model_copy(update=updates)
        dispatch = npc_review_dispatch_settings(state)
        include_unplanned = standing_arrival_reviews_enabled(state)
        for arrival in arrivals:
            if arrival.review_delay_ticks is not None:
                due_tick = state.current_tick + arrival.review_delay_ticks
                if dispatch is not None:
                    due_tick = npc_decision_window_tick(staged, arrival.actor.id, due_tick)
            elif include_unplanned and dispatch is not None:
                due_tick = first_standing_review_tick(staged, arrival.actor.id, dispatch[0])
            else:
                continue
            if due_tick <= 2**63 - 1 and (include_unplanned or any(
                goal.owner_id == arrival.actor.id and goal.status == "active"
                and (goal.deadline is None or goal.deadline >= due_tick) for goal in goals
            )):
                schedules.append(build_npc_recurrent_arrival_review_schedule(
                    staged, event.arrival_world_id, arrival.actor.id, due_tick,
                ))
    return updates


def _apply_scheduled_event_completion(
    state: WorldState, event: ScheduledEventCompletedEvent, *, npc_review_validated=False,
    story_event: StoryMilestoneResolvedEvent | None = None,
) -> WorldState:
    from . import _validated_state
    scheduled_events = list(state.scheduled_events)
    index = next((i for i, item in enumerate(scheduled_events) if item.id == event.scheduled_event_id), None)
    if index is None:
        raise InvalidEvent("Completed scheduled event does not exist.")
    scheduled = scheduled_events[index]
    if scheduled.handler_id == "npc.goal_review" and not npc_review_validated:
        raise InvalidEvent("NPC plan reviews require their typed, validated review result.")
    if scheduled.handler_id == PRICE_REVIEW_HANDLER_ID:
        raise InvalidEvent("Market price reviews require the typed atomic review event.")
    if scheduled.handler_id == STORY_NODE_HANDLER and story_event is None:
        raise InvalidEvent("Story milestones require their typed, validated outcome receipt.")
    if scheduled.revision != event.expected_revision:
        raise InvalidEvent("Scheduled completion expected_revision does not match stored state.")
    if scheduled.status != "queued" or scheduled.due_tick != state.current_tick:
        raise InvalidEvent("Only a scheduled event at its exact due tick can be completed.")
    by_id = {item.id: item for item in scheduled_events}
    if any(
        dependency not in by_id or by_id[dependency].status != "completed"
        for dependency in scheduled.dependencies
    ):
        raise InvalidEvent("A scheduled event cannot complete before its dependencies.")
    completed_runs = scheduled.completed_runs + 1
    repeats = scheduled.repeat_ticks is not None and completed_runs < scheduled.max_runs
    next_due_tick = scheduled.due_tick + scheduled.repeat_ticks if repeats else scheduled.due_tick
    if next_due_tick > 2**63 - 1:
        raise InvalidEvent("Recurring schedule exceeds the signed world-clock range.")
    replacement_data = scheduled.model_dump(mode="python") | {
        "status": "queued" if repeats else "completed",
        "due_tick": next_due_tick,
        "completed_runs": completed_runs,
        "revision": scheduled.revision + 1,
    }
    try:
        replacement = ScheduledEventRecord.model_validate(replacement_data)
    except Exception as exc:
        raise InvalidEvent(f"Scheduled completion produced an invalid schedule: {exc}") from exc

    # Completion changes only run state. These fields anchor schedule identity,
    # dependencies, handler policy, and the cross-record promise/shipment
    # references validated by WorldState; they must remain byte-for-byte equal.
    immutable_fields = (
        "id", "phase", "priority", "dependencies", "handler_id", "handler_version",
        "repeat_ticks", "max_runs", "payload",
    )
    if any(getattr(replacement, field) != getattr(scheduled, field) for field in immutable_fields):
        raise InvalidEvent("Scheduled completion changed immutable schedule policy.")
    if (
        replacement.status != ("queued" if repeats else "completed")
        or replacement.due_tick != next_due_tick
        or replacement.completed_runs != completed_runs
        or replacement.revision != scheduled.revision + 1
    ):
        raise InvalidEvent("Scheduled completion did not produce its expected run state.")

    # Promise deadline and shipment arrival/spoilage links require their own
    # registered handler IDs in WorldState validation. The two handlers below
    # cannot be referenced by those records, and their linked policy/component
    # data is untouched. Since the ID and dependencies above are also fixed,
    # a typed state copy is equivalent to a full WorldState reconstruction.
    if (scheduled.handler_id, scheduled.handler_version) in {
        ("population.year_advance", "1.0.0"),
        ("environmental.harvest", "1.0.0"),
    }:
        scheduled_events[index] = replacement
        return state.model_copy(update={"scheduled_events": scheduled_events})

    scheduled_events[index] = replacement
    if story_event is not None:
        return _validated_state(state, _story_resolution_updates(state, story_event, scheduled_events))
    if scheduled.handler_id == MEETING_COMMITMENT_HANDLER:
        goals = expire_npc_meeting_commitment(state, scheduled, event.event_id)
        return _validated_state(state, {"scheduled_events": scheduled_events, "goals": goals})
    return _validated_state(state, {"scheduled_events": scheduled_events})
