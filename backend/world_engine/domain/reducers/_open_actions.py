"""Open actions."""

from __future__ import annotations

from uuid import uuid5
from ..errors import InvalidEvent
from ..gameplay_events import ImprovisedCheckResolvedEvent
from ..artifacts import ARTIFACT_TRACKING_VERSION, effective_artifact_location_id
from ..components import (
    AsyncNoteRecord,
    PendingEchoRecord,
    NpcInnerStateComponent,
    HistoricalEvidenceArtifact,
    NarrativeArtifactComponent,
    SkillsComponent,
)
from ..adjudication import historical_evidence_digest, improvised_examine_chance, source_text_digest
from ..macro_evolution import RumorNote, append_local_rumor_to_macro_component
from ..open_actions import (
    OPEN_ACTION_POLICIES,
    OpenActionResolvedEvent,
    append_inbox_note_to_inner_state,
    append_pending_echo_to_inner_state,
    apply_inner_state_update,
    apply_tag_change_to_component,
    open_action_chance,
)
from ..investigation import entity_visible_to_actor
from ..models import DomainEvent, WorldEntity, WorldState
from . import _validated_state

def reduce_open_actions(state: WorldState, event: DomainEvent) -> WorldState:
    if isinstance(event, ImprovisedCheckResolvedEvent):
        try:
            event = ImprovisedCheckResolvedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Improvised check audit failed registered-policy validation: {exc}") from exc
        actor = state.entities.get(event.actor_id)
        target = state.entities.get(event.target_id)
        if actor is None or actor.kind not in {"character", "person"} or actor.status in {"dead", "retired"}:
            raise InvalidEvent("Improvised check actor must be an active character.")
        if state.current_tick != event.resolved_tick:
            raise InvalidEvent("Improvised check must resolve at its recorded current world tick.")
        if actor.location_id != event.location_id:
            raise InvalidEvent("Improvised check actor must remain at its recorded local place.")
        place = state.entities.get(event.location_id)
        if place is None or place.kind not in {"place", "location"} or place.status in {"dead", "retired"}:
            raise InvalidEvent("Improvised check location must be an active registered place.")
        if target is None or target.kind not in {"place", "location", "item"} or target.status in {"dead", "retired"}:
            raise InvalidEvent("Improvised examination target must be an active local place or item.")
        target_parent = target.components.get("parent_id")
        target_place = target.components.get("place")
        nested_parent = target_place.get("parent_id") if isinstance(target_place, dict) else None
        if (
            target.id != event.location_id
            and target.location_id != event.location_id
            and str(target_parent or nested_parent) != str(event.location_id)
        ):
            raise InvalidEvent("Improvised examination target is not local to the actor's current place.")
        if target.components.get("hidden") is True and not any(
            actor.id in {record.owner_id, record.holder_id}
            and record.subject_id == target.id
            and record.kind == "observation"
            and record.received_tick <= state.current_tick
            and (record.valid_from_tick is None or record.valid_from_tick <= state.current_tick)
            for record in state.knowledge
        ):
            raise InvalidEvent("Improvised examination target is not visible to this actor.")
        description = target.components.get("public_description")
        if not isinstance(description, str) or not description.strip():
            raise InvalidEvent("Improvised examination requires an existing public description.")
        if source_text_digest(description) != event.source_description_hash:
            raise InvalidEvent("Improvised examination description hash no longer matches the authored source.")
        if event.historical_evidence_id is not None:
            try:
                artifact = HistoricalEvidenceArtifact.model_validate(target.components.get("historical_evidence"))
            except Exception as exc:
                raise InvalidEvent("Historical evidence audit does not identify a registered item artifact.") from exc
            subject = state.entities.get(artifact.subject_id)
            if (
                artifact.evidence_id != event.historical_evidence_id
                or historical_evidence_digest(artifact) != event.historical_evidence_hash
                or artifact.fact.effective_tick > event.started_tick
                or subject is None
                or not entity_visible_to_actor(state, actor.id, subject.id)
            ):
                raise InvalidEvent("Historical evidence audit is stale or its subject is unavailable.")
        try:
            skills = SkillsComponent.model_validate(actor.components.get("skills", {}))
        except Exception as exc:
            raise InvalidEvent("Improvised check actor has invalid registered skills.") from exc
        if event.skill_id not in {"skill.investigation", "skill.local_knowledge"}:
            raise InvalidEvent("Improvised check competency is outside the registered examination policy.")
        skill = skills.skills.get(event.skill_id)
        if skill is None:
            raise InvalidEvent("Improvised check competency is not registered for the actor.")
        if skills.revision != event.expected_skills_revision or skill.level != event.skill_level:
            raise InvalidEvent("Improvised check skill compare-and-swap data is stale.")
        if event.chance_percent != improvised_examine_chance(skill.level):
            raise InvalidEvent("Improvised check chance does not match the current skill and policy.")
        # This event is an audit record only. Success observations are appended
        # separately and must be bound to this event by storage batch validation.
        return state

    if isinstance(event, OpenActionResolvedEvent):
        try:
            event = OpenActionResolvedEvent.model_validate(event.model_dump(mode="python"))
        except Exception as exc:
            raise InvalidEvent(f"Open action failed registered-policy validation: {exc}") from exc
        if event.event_id != uuid5(event.command_id, f"{event.ruleset_version}:open_action.resolved"):
            raise InvalidEvent("Open action event id must be bound to its command.")
        if event.policy_version not in OPEN_ACTION_POLICIES:
            raise InvalidEvent("Open action policy version is not registered.")
        if state.current_tick != event.resolved_tick:
            raise InvalidEvent("Open action must resolve at its recorded resolution boundary.")
        actor = state.entities.get(event.actor_id)
        location = state.entities.get(event.location_id)
        if (
            actor is None or actor.kind not in {"character", "person"} or actor.status != "active"
            or location is None or location.kind not in {"place", "location"} or location.status != "active"
            or actor.location_id != location.id
        ):
            raise InvalidEvent("Open action requires an active character at an active registered place.")
        for participant_id in event.participant_ids:
            participant = state.entities.get(participant_id)
            if (
                participant is None
                or participant.kind not in {"character", "person"}
                or participant.status != "active"
                or participant.location_id != location.id
            ):
                raise InvalidEvent("Open action participants must be active co-located characters.")
        expected_chance = open_action_chance(
            actor, difficulty=event.difficulty, skill_id=event.skill_id, attribute_id=event.attribute_id,
        )
        if event.chance_percent != expected_chance:
            raise InvalidEvent("Open action chance does not match the actor's registered state and difficulty.")
        if event.settled_echo_id is not None:
            try:
                inner_state = NpcInnerStateComponent.model_validate(actor.components.get("inner_state"))
            except Exception as exc:
                raise InvalidEvent("Open action echo settlement requires the actor's current inner state.") from exc
            echo = next(
                (item for item in inner_state.pending_echoes if item.echo_id == event.settled_echo_id),
                None,
            )
            if echo is None or echo.target_id != actor.id:
                raise InvalidEvent("Open action may settle only an echo attached to the acting character.")
            if not (
                echo.trigger_after_tick <= event.started_tick
                and event.resolved_tick < echo.expires_tick
            ):
                raise InvalidEvent("Open action echo settlement falls outside that echo's due window.")
        entities = dict(state.entities)
        for change in event.applied_tag_changes:
            target = entities.get(change.target_id)
            if (
                target is None
                or target.status != "active"
                or (target.id != location.id and target.location_id != location.id)
            ):
                raise InvalidEvent("Open action state tag targets must be active and co-located.")
            components = dict(target.components)
            components["open_state_tags"] = apply_tag_change_to_component(
                components.get("open_state_tags"), change, event.event_id,
                witnesses=tuple(
                    witness for witness in (event.actor_id, *event.participant_ids)
                    if event.visibility.get("policy") == "public" or (
                        event.visibility.get("policy") in {"participants", "subject_ids"}
                        and str(witness) in event.visibility.get("subject_ids", ())
                    )
                ) if event.track_tag_witnesses else (),
            )
            entities[target.id] = target.model_copy(update={"components": components})

        if event.relationship_settlements:
            from ..relationship_policy import settle_relationship_change

            edges = {r.from_id: r for r in state.relations if r.to_id == actor.id}
            for outcome in event.relationship_settlements:
                edge = edges.get(outcome.target_id)
                if edge is None or outcome.target_id not in event.participant_ids:
                    raise InvalidEvent("Open relationship settlement requires a participating directed edge.")
                ordinal = outcome.routine_occurrence
                if ordinal is not None:
                    key = f"{event.category}.{outcome.dimension}"
                    if event.category not in {"daily_life", "social_gathering"} or edge.open_routine_counts.get(key, 0) + 1 != ordinal:
                        raise InvalidEvent("Open relationship routine count differs from preceding receipts.")
                verified = settle_relationship_change(edge.dimensions.get(outcome.dimension, 0), outcome.proposed_delta,
                                                       routine_occurrence=ordinal)
                if (outcome.before, outcome.after, outcome.reason) != (verified.current_score, verified.resulting_score, verified.outcome):
                    raise InvalidEvent("Open relationship settlement differs from its bounded curve.")

        echo_record: PendingEchoRecord | None = None
        if event.echo_seed is not None:
            echo_target_id = event.echo_seed.target_id or actor.id
            if echo_target_id != actor.id and echo_target_id not in event.participant_ids:
                raise InvalidEvent("Open action echo target must be the actor or an active participant.")
            day_seconds = state.calendar.day_seconds
            trigger_after = event.resolved_tick + event.echo_seed.delay_days * day_seconds
            expires_at = trigger_after + event.echo_seed.window_days * day_seconds
            echo_record = PendingEchoRecord(
                echo_id=uuid5(event.event_id, "open_action.echo"),
                initiator_id=actor.id,
                target_id=echo_target_id,
                trigger_after_tick=trigger_after,
                expires_tick=expires_at,
                seed_note=event.echo_seed.seed_note,
                source_event_id=event.event_id,
            )

        # Update actor's lightweight inner state (mood, whim, chapter/core memories, pursuit, reputation, echoes).
        actor_latest = entities[actor.id]
        actor_components = dict(actor_latest.components)
        actor_components["inner_state"] = apply_inner_state_update(
            actor_components.get("inner_state"),
            action_tag=f"{event.category}:{event.action_summary}",
            resulting_mood=event.resulting_mood,
            resulting_whim=event.resulting_whim,
            event_id=event.event_id,
            inscribe_chapter_memory=event.inscribe_chapter_memory,
            inscribe_core_memory=event.inscribe_core_memory,
            evolved_life_pursuit=event.evolved_life_pursuit,
            reputation_tag=event.reputation_tag,
            add_echo=echo_record if echo_record is not None and echo_record.target_id == actor.id else None,
            remove_echo_id=event.settled_echo_id,
            current_tick=event.resolved_tick,
        )
        entities[actor.id] = actor_latest.model_copy(update={"components": actor_components})

        if echo_record is not None and echo_record.target_id != actor.id:
            target_latest = entities[echo_record.target_id]
            target_components = dict(target_latest.components)
            target_components["inner_state"] = append_pending_echo_to_inner_state(
                target_components.get("inner_state"),
                echo_record,
                current_tick=event.resolved_tick,
                event_id=event.event_id,
            )
            entities[target_latest.id] = target_latest.model_copy(update={"components": target_components})

        if event.create_artifact is not None:
            holder_id = event.create_artifact.holder_id or actor.id
            if holder_id == location.id:
                holder_location_id = location.id
            else:
                holder = entities.get(holder_id)
                if (
                    holder is None
                    or holder.kind not in {"character", "person"}
                    or holder.status != "active"
                    or holder.location_id != location.id
                    or (holder.id != actor.id and holder.id not in event.participant_ids)
                ):
                    raise InvalidEvent("Created narrative artifact holder must be an active co-located character or place.")
                holder_location_id = holder.location_id
            artifact_component = NarrativeArtifactComponent(
                holder_id=holder_id,
                origin_event_id=event.event_id,
                created_tick=event.resolved_tick,
                tracking_version=(
                    ARTIFACT_TRACKING_VERSION if event.artifact_tracking_version is not None else None
                ),
            )
            artifact_id = uuid5(event.event_id, "open_action.artifact")
            entities[artifact_id] = WorldEntity(
                id=artifact_id,
                kind="item",
                name=event.create_artifact.name,
                location_id=holder_location_id if event.artifact_tracking_version is not None else location.id,
                components={
                    "public_description": event.create_artifact.description,
                    "narrative_artifact": artifact_component.model_dump(mode="json"),
                },
            )

        if event.transfer_artifact is not None:
            artifact = entities.get(event.transfer_artifact.artifact_id)
            new_holder_id = event.transfer_artifact.new_holder_id
            if (
                artifact is None
                or artifact.status != "active"
                or artifact.kind != "item"
                or effective_artifact_location_id(entities, artifact) != location.id
            ):
                raise InvalidEvent("Transferred narrative artifact must be an active co-located item.")
            try:
                artifact_state = NarrativeArtifactComponent.model_validate(
                    artifact.components.get("narrative_artifact"),
                )
            except Exception as exc:
                raise InvalidEvent("Transferred item has no valid current holder.") from exc
            current_holder = entities.get(artifact_state.holder_id)
            if (
                current_holder is None
                or current_holder.kind not in {"character", "person", "place", "location"}
                or (current_holder.kind in {"character", "person"} and current_holder.id != actor.id)
                or (current_holder.kind in {"place", "location"} and current_holder.id != location.id)
            ):
                raise InvalidEvent("Only the current item holder can authorize a transfer.")
            if new_holder_id == location.id:
                new_holder_location_id = location.id
            else:
                new_holder = entities.get(new_holder_id)
                if (
                    new_holder is None
                    or new_holder.kind not in {"character", "person"}
                    or new_holder.status != "active"
                    or new_holder.location_id != location.id
                    or (new_holder.id != actor.id and new_holder.id not in event.participant_ids)
                ):
                    raise InvalidEvent("Transferred narrative artifact target holder must be active and co-located.")
                new_holder_location_id = new_holder.location_id
            updated_artifact_state = artifact_state.model_copy(update={
                "holder_id": new_holder_id,
                "last_transfer_event_id": event.event_id,
                "updated_tick": event.resolved_tick,
                "tracking_version": (
                    ARTIFACT_TRACKING_VERSION
                    if event.artifact_tracking_version is not None or artifact_state.tracking_version is not None
                    else None
                ),
            })
            artifact_components = dict(artifact.components)
            artifact_components["narrative_artifact"] = updated_artifact_state.model_dump(mode="json")
            entities[artifact.id] = artifact.model_copy(update={
                "location_id": (
                    new_holder_location_id
                    if updated_artifact_state.tracking_version is not None
                    else artifact.location_id
                ),
                "components": artifact_components,
            })

        if event.leave_note is not None:
            recipient = entities.get(event.leave_note.recipient_id)
            if (
                recipient is None
                or recipient.status != "active"
                or recipient.kind not in {"character", "person"}
                or recipient.id == actor.id
                or recipient.components.get("hidden") is True
            ):
                raise InvalidEvent("Async note recipient must be an active, non-hidden character.")
            note_record = AsyncNoteRecord(
                note_id=uuid5(event.event_id, "open_action.note"),
                sender_id=actor.id,
                sender_name=(actor.name or str(actor.id))[:120],
                recipient_id=recipient.id,
                left_at_place_id=location.id,
                text=event.leave_note.text,
                sent_tick=event.resolved_tick,
            )
            recipient_components = dict(recipient.components)
            recipient_components["inner_state"] = append_inbox_note_to_inner_state(
                recipient_components.get("inner_state"),
                note_record,
                event_id=event.event_id,
            )
            entities[recipient.id] = recipient.model_copy(update={"components": recipient_components})

        if event.rumor_seed is not None:
            loc_latest = entities[location.id]
            loc_components = dict(loc_latest.components)
            rumor = RumorNote(
                rumor_id=uuid5(event.event_id, "open_action.rumor"),
                text=event.rumor_seed,
                subject_ids=tuple((actor.id, *event.participant_ids)[:4]),
                source_event_id=event.event_id,
                updated_tick=event.resolved_tick,
            )
            loc_components["macro_state"] = append_local_rumor_to_macro_component(
                loc_components.get("macro_state"),
                rumor,
                is_public=True,
            )
            entities[loc_latest.id] = loc_latest.model_copy(update={"components": loc_components})

        updates: dict[str, object] = {"entities": entities}
        if event.applied_relation_labels:
            relations = list(state.relations)
            rel_changed = False
            for label_shift in event.applied_relation_labels:
                for idx, rel in enumerate(relations):
                    if rel.from_id == label_shift.target_id and rel.to_id == actor.id:
                        evidence = list(rel.evidence_refs)
                        if event.event_id not in evidence:
                            evidence.append(event.event_id)
                        relations[idx] = rel.model_copy(
                            update={
                                "label": label_shift.new_label,
                                "evidence_refs": evidence,
                                "updated_tick": event.resolved_tick,
                            }
                        )
                        rel_changed = True
                        break
            if rel_changed:
                updates["relations"] = relations
        return _validated_state(state, updates)
    raise InvalidEvent(f"Unexpected event {event.type!r} in open_actions reducer.")
