"""Open actions."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid5
from world_engine.domain.action_evidence import physical_outcomes, verified_motives
from world_engine.domain.artifacts import ARTIFACT_TRACKING_VERSION, effective_artifact_location_id
from world_engine.domain.components import (
    NeedsComponent,
    NpcInnerStateComponent,
    NarrativeArtifactComponent,
    RelationRecord,
    SkillsComponent,
)
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.gameplay_events import (
    ComponentReplacedEvent,
    ConsumedResourceFlow,
    KnowledgeAcquiredEvent,
    RelationDimensionChangedEvent,
    RelationEstablishedEvent,
    ResourceConsumedEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.relationship_policy import settle_relationship_change
from world_engine.domain.async_letters import (
    AsyncLetterChangedEvent,
    plan_async_letter_followup_opportunity,
    async_letter_event_id,
    async_letter_visibility,
    create_async_letter,
    known_letter_recipient_ids,
)
from world_engine.domain.open_actions import (
    OPEN_ACTION_POLICY,
    OPEN_ACTION_ROLL_LABEL,
    OpenActionResolvedEvent,
    OpenRelationshipSettlement,
    open_action_chance,
    open_action_outcome,
)
from ..contracts import OpenActionIntent, RuleContext, RuleResolution
from .shared import _CONSUMPTION_SINK_TYPES, _observed_entities

class OpenActionsHandlers:
    def _open_action(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: OpenActionIntent,
        context: RuleContext,
        *,
        advance_clock: bool = True,
    ) -> RuleResolution:
        duration = intent.duration_seconds
        if advance_clock:
            issue = self._duration_issue(state, actor, duration)
            if issue is not None:
                return self._rejected(context, *issue)
        elif state.current_tick + duration > 2**63 - 1:
            return self._rejected(context, "tick_overflow", "The action duration exceeds the world clock range.")
        location_id = actor.location_id
        location = state.entities.get(location_id) if location_id is not None else None
        if location is None or location.kind not in {"place", "location"} or location.status != "active":
            return self._rejected(context, "open_action_location_missing", "The actor must be at an active registered place.")

        observed = _observed_entities(state, actor.id)
        for participant_id in intent.participant_ids:
            if participant_id == actor.id:
                return self._rejected(context, "open_action_invalid_participant", "The actor cannot be listed in participant_ids.")
            participant = state.entities.get(participant_id)
            if (
                participant is None
                or participant.kind not in {"character", "person"}
                or participant.status != "active"
                or participant.location_id != location.id
            ):
                return self._rejected(context, "open_action_participant_unavailable", "All participants must be active and co-located.")
            if participant.components.get("hidden") is True and participant.id not in observed:
                return self._rejected(context, "open_action_participant_unseen", "A hidden participant is not visible to this character.")

        def _validate_outcome_targets(branch) -> RuleResolution | None:
            for change in branch.tag_changes:
                target = state.entities.get(change.target_id)
                if target is None or target.status != "active" or (target.id != location.id and target.location_id != location.id):
                    return self._rejected(context, "open_action_target_unavailable", "State tag targets must be active and co-located.")
                if target.components.get("hidden") is True and target.id not in observed:
                    return self._rejected(context, "open_action_target_unseen", "State tag target is not visible to this character.")
            pair_dimensions = [(s.target_id, s.dimension) for s in branch.relation_shifts]
            if len(set(pair_dimensions)) != len(pair_dimensions):
                return self._rejected(context, "open_action_duplicate_relation", "Each participant dimension can be assessed once per outcome.")
            if any(change.target_id not in intent.participant_ids for change in (*branch.relation_shifts, *branch.relation_labels)):
                return self._rejected(context, "open_action_relation_nonparticipant", "Only an actual participant can have a personal response.")
            for shift in branch.relation_shifts:
                target = state.entities.get(shift.target_id)
                if (
                    target is None
                    or target.kind not in {"character", "person"}
                    or target.status != "active"
                    or target.location_id != location.id
                    or target.id == actor.id
                ):
                    return self._rejected(context, "open_action_relation_target_unavailable", "Relation targets must be active co-located characters.")
                if target.components.get("hidden") is True and target.id not in observed:
                    return self._rejected(context, "open_action_relation_target_unseen", "Relation target is not visible to this character.")
            for label_shift in branch.relation_labels:
                target = state.entities.get(label_shift.target_id)
                if (
                    target is None
                    or target.kind not in {"character", "person"}
                    or target.status != "active"
                    or target.location_id != location.id
                    or target.id == actor.id
                ):
                    return self._rejected(context, "open_action_relation_target_unavailable", "Relation label targets must be active co-located characters.")
                if target.components.get("hidden") is True and target.id not in observed:
                    return self._rejected(context, "open_action_relation_target_unseen", "Relation label target is not visible to this character.")
                if target.id == state.player_id:
                    return self._rejected(context, "open_action_player_relation_choice", "Only the player may choose their own relationship label.")
                if label_shift.new_label in {"romantic_interest", "partner"}:
                    from world_engine.domain.world_constraints import actor_has_hard_guard

                    if actor_has_hard_guard(state, actor.id, "no_romance") or actor_has_hard_guard(
                        state, target.id, "no_romance"
                    ):
                        return self._rejected(
                            context,
                            "open_action_constraint_no_romance",
                            "这段关系已经有明确的界限，无法推进为恋爱关系。",
                        )
                if label_shift.new_label == "partner" and not any(
                    partnership.status == "active" and {partnership.proposer_id, partnership.partner_id} == {actor.id, target.id}
                    for partnership in state.relationship_partnerships
                ):
                    return self._rejected(context, "open_action_partnership_unconfirmed", "A partner label requires a mutually accepted partnership.")
            if branch.echo_seed is not None and branch.echo_seed.target_id is not None:
                echo_target_id = branch.echo_seed.target_id
                if echo_target_id != actor.id and echo_target_id not in intent.participant_ids:
                    return self._rejected(
                        context,
                        "open_action_echo_nonparticipant",
                        "An echo seed target must be the actor or a co-located participant.",
                    )
            if branch.settled_echo_id is not None:
                try:
                    inner_state = NpcInnerStateComponent.model_validate(actor.components.get("inner_state"))
                except Exception:
                    inner_state = None
                echo = next(
                    (item for item in inner_state.pending_echoes if item.echo_id == branch.settled_echo_id),
                    None,
                ) if inner_state is not None else None
                if echo is None or echo.target_id != actor.id:
                    return self._rejected(
                        context,
                        "open_action_echo_unavailable",
                        "The actor can settle only an echo attached to their own inner state.",
                    )
                resolution_tick = state.current_tick + duration if advance_clock else state.current_tick
                if not (
                    echo.trigger_after_tick <= state.current_tick
                    and resolution_tick < echo.expires_tick
                ):
                    return self._rejected(
                        context,
                        "open_action_echo_not_due",
                        "The referenced echo must be due and still within its resolution window.",
                    )
            if branch.create_artifact is not None and branch.create_artifact.holder_id is not None:
                holder_id = branch.create_artifact.holder_id
                if holder_id not in {actor.id, location.id} and holder_id not in intent.participant_ids:
                    return self._rejected(
                        context,
                        "open_action_artifact_holder_unavailable",
                        "A newly created narrative artifact must be held by the actor, a co-located participant, or placed here.",
                    )
            if branch.transfer_artifact is not None:
                artifact = state.entities.get(branch.transfer_artifact.artifact_id)
                if (
                    artifact is None
                    or artifact.status != "active"
                    or artifact.kind != "item"
                    or effective_artifact_location_id(state.entities, artifact) != location.id
                ):
                    return self._rejected(
                        context,
                        "open_action_artifact_unavailable",
                        "Only an active co-located item entity can be transferred.",
                    )
                try:
                    artifact_state = NarrativeArtifactComponent.model_validate(
                        artifact.components.get("narrative_artifact"),
                    )
                except Exception:
                    return self._rejected(
                        context,
                        "open_action_artifact_unavailable",
                        "The item has no valid current holder.",
                    )
                current_holder = state.entities.get(artifact_state.holder_id)
                if current_holder is None or current_holder.kind not in {
                    "character", "person", "place", "location",
                }:
                    return self._rejected(
                        context,
                        "open_action_artifact_unavailable",
                        "The item has no valid current holder.",
                    )
                if current_holder.kind in {"character", "person"} and current_holder.id != actor.id:
                    return self._rejected(
                        context,
                        "open_action_artifact_not_holder",
                        "Only the current holder can transfer a carried item.",
                    )
                if current_holder.kind in {"place", "location"} and current_holder.id != location.id:
                    return self._rejected(
                        context,
                        "open_action_artifact_unavailable",
                        "The item is not held at this place.",
                    )
                if not entity_visible_to_actor(state, actor.id, artifact.id):
                    return self._rejected(
                        context,
                        "open_action_artifact_unseen",
                        "The item is not visible to this character.",
                    )
                new_holder = branch.transfer_artifact.new_holder_id
                if new_holder not in {actor.id, location.id} and new_holder not in intent.participant_ids:
                    return self._rejected(
                        context,
                        "open_action_artifact_holder_unavailable",
                        "An artifact can only be transferred to the actor, a co-located participant, or left at this place.",
                    )
            if branch.leave_note is not None:
                recipient = state.entities.get(branch.leave_note.recipient_id)
                if (
                    recipient is None
                    or recipient.status != "active"
                    or recipient.kind not in {"character", "person"}
                    or recipient.id == actor.id
                    or recipient.components.get("hidden") is True
                ):
                    return self._rejected(
                        context,
                        "open_action_note_recipient_unavailable",
                        "An asynchronous note requires an active, non-hidden character recipient.",
                    )
                if recipient.id not in known_letter_recipient_ids(state, actor.id):
                    return self._rejected(
                        context,
                        "open_action_note_recipient_unknown",
                        "A private letter can only be addressed to a person this character already knows.",
                    )
            if branch.letter_action is not None:
                letter = next(
                    (item for item in state.async_letters if item.letter_id == branch.letter_action.letter_id), None,
                )
                if (
                    letter is None or letter.recipient_id != actor.id
                    or branch.letter_action.operation == "pickup" and (
                        letter.delivery_method != "local_pickup" or letter.delivered_tick is not None
                        or letter.delivery_place_id != actor.location_id
                    )
                    or branch.letter_action.operation != "pickup" and letter.delivered_tick is None
                    or branch.letter_action.operation == "read" and letter.read_tick is not None
                    or branch.letter_action.operation == "reply" and letter.reply_letter_id is not None
                ):
                    return self._rejected(
                        context,
                        "open_action_letter_unavailable",
                        "Only an unread or unanswered letter already delivered to this character can be used here.",
                    )
            return None

        for branch in (intent.on_success, intent.on_partial, intent.on_failure):
            rejection = _validate_outcome_targets(branch)
            if rejection is not None:
                return rejection

        # Strictly verify and prepare conserved resource costs before any state mutation.
        inventory_event: ComponentReplacedEvent | None = None
        consumed_event: ResourceConsumedEvent | None = None
        if intent.resource_costs:
            flows: list[ConsumedResourceFlow] = []
            reductions: list[tuple[UUID, str, Decimal]] = []
            for cost in intent.resource_costs:
                holder = self._holder_account(state, actor.id, cost.resource_id)
                sink = self._system_account(state, cost.resource_id, _CONSUMPTION_SINK_TYPES)
                if holder is None or sink is None or holder.balance < cost.quantity:
                    return self._rejected(
                        context,
                        "open_action_resource_unavailable",
                        f"Insufficient balance for required resource {cost.resource_id}.",
                    )
                holder_id = self._account_id(state, holder)
                sink_id = self._account_id(state, sink)
                reductions.append((holder_id, cost.resource_id, cost.quantity))
                flows.append(
                    ConsumedResourceFlow(
                        holder_account_id=holder_id,
                        sink_account_id=sink_id,
                        resource_id=cost.resource_id,
                        quantity=cost.quantity,
                    )
                )
            try:
                inventory_event, _ = self._inventory_reduction(
                    state, actor, reductions, context, "open_action.inventory",
                )
            except ValueError as exc:
                return self._rejected(context, "open_action_resource_unavailable", str(exc))
            consumed_event = ResourceConsumedEvent(
                event_id=self._event_id(context, "open_action.resource_cost"),
                consumer_id=actor.id,
                purpose=f"open_action.{intent.category}",
                flows=flows,
            )

        chance = open_action_chance(
            actor, difficulty=intent.difficulty, skill_id=intent.skill_id, attribute_id=intent.attribute_id,
        )
        roll = self._roll(context, OPEN_ACTION_ROLL_LABEL, 100)
        outcome = open_action_outcome(roll.value, chance)
        roll = roll.model_copy(update={"outcome": outcome})
        chosen = (
            intent.on_success if outcome == "succeeded"
            else intent.on_partial if outcome == "partial"
            else intent.on_failure
        )
        private_letter_branches = (intent.on_success, intent.on_partial, intent.on_failure)
        has_private_letter_action = any(
            branch.leave_note is not None or branch.letter_action is not None
            for branch in private_letter_branches
        )
        selected_letter_action = chosen.letter_action
        selected_letter_send = chosen.leave_note is not None
        private_letter_action = has_private_letter_action
        safe_action_summary = intent.action_summary
        if private_letter_action:
            if selected_letter_send:
                safe_action_summary = "把一封封好的信留在当前地点"
            elif selected_letter_action is not None and selected_letter_action.operation == "pickup":
                safe_action_summary = "在当前位置领取一封私人信件"
            elif selected_letter_action is not None and selected_letter_action.operation == "read":
                safe_action_summary = "在当前位置阅读一封已递达的信"
            elif selected_letter_action is not None and selected_letter_action.operation == "reply":
                safe_action_summary = "在当前位置写下回信并留待递送"
            else:
                safe_action_summary = "在当前位置处理一封信件"
            # A letter intent can carry arbitrary narrative side effects even on its
            # failed branch. Keep the physical action and its material cost while
            # preventing those freeform effects from reaching witnesses or context.
            chosen = chosen.model_copy(update={
                "tag_changes": (),
                "need_shifts": (),
                "relation_shifts": (),
                "relation_labels": (),
                "skill_xp": (),
                "witness_memory": None,
                "resulting_mood": None,
                "resulting_whim": None,
                "inscribe_chapter_memory": None,
                "inscribe_core_memory": None,
                "evolved_life_pursuit": None,
                "reputation_tag": None,
                "rumor_seed": None,
                "echo_seed": None,
                "settled_echo_id": None,
                "echo_settlement": None,
                "create_artifact": None,
                "transfer_artifact": None,
            })

        end_tick = state.current_tick + duration if advance_clock else state.current_tick
        record_tick = end_tick
        resolved_event_id = self._event_id(context, "open_action.resolved")
        visible_subjects = sorted({str(actor.id), *(str(pid) for pid in intent.participant_ids)})
        resolved_event = OpenActionResolvedEvent(
            event_id=resolved_event_id,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            policy_version=OPEN_ACTION_POLICY,
            actor_id=actor.id,
            location_id=location.id,
            participant_ids=intent.participant_ids,
            category=intent.category,
            action_summary=safe_action_summary,
            difficulty=intent.difficulty,
            skill_id=intent.skill_id,
            attribute_id=intent.attribute_id,
            started_tick=state.current_tick,
            resolved_tick=record_tick,
            logical_duration_seconds=None if advance_clock else duration,
            chance_percent=chance,
            roll=roll.value,
            roll_digest=roll.digest,
            outcome=outcome,
            applied_tag_changes=chosen.tag_changes,
            track_tag_witnesses=True if chosen.tag_changes else None,
            applied_need_shifts=chosen.need_shifts,
            applied_relation_shifts=chosen.relation_shifts,
            applied_relation_labels=chosen.relation_labels,
            applied_skill_xp=chosen.skill_xp,
            resulting_mood=None if private_letter_action else chosen.resulting_mood,
            resulting_whim=None if private_letter_action else chosen.resulting_whim,
            inscribe_chapter_memory=None if private_letter_action else chosen.inscribe_chapter_memory,
            inscribe_core_memory=None if private_letter_action else chosen.inscribe_core_memory,
            evolved_life_pursuit=None if private_letter_action else chosen.evolved_life_pursuit,
            reputation_tag=None if private_letter_action else chosen.reputation_tag,
            rumor_seed=(
                chosen.rumor_seed
                if not private_letter_action
                and chosen.rumor_seed is not None
                and intent.participant_ids
                and chosen.rumor_seed == intent.action_summary
                else None
            ),
            echo_seed=None if private_letter_action else chosen.echo_seed,
            settled_echo_id=None if private_letter_action else chosen.settled_echo_id,
            echo_settlement=None if private_letter_action else chosen.echo_settlement,
            create_artifact=None if private_letter_action else chosen.create_artifact,
            transfer_artifact=None if private_letter_action else chosen.transfer_artifact,
            artifact_tracking_version=(
                ARTIFACT_TRACKING_VERSION
                if not private_letter_action
                and (chosen.create_artifact is not None or chosen.transfer_artifact is not None)
                else None
            ),
            # New letter bodies are committed through a separate pair-private event.
            # v1/v2 events retain their historical inbox semantics in the reducer.
            leave_note=None,
            visibility={"policy": "subject_ids", "subject_ids": visible_subjects},
        )

        # Ensure any co-located stranger referenced in relation_shifts or relation_labels
        # has a deterministic RelationRecord established BEFORE OpenActionResolvedEvent runs.
        established_events: list[DomainEvent] = []
        known_rel_by_target: dict[UUID, RelationRecord] = {
            rel.from_id: rel for rel in state.relations if rel.to_id == actor.id
        }
        desired_label_by_target = {ls.target_id: ls.new_label for ls in chosen.relation_labels}
        referenced_rel_targets: list[UUID] = []
        for item in (*chosen.relation_shifts, *chosen.relation_labels):
            if item.target_id not in referenced_rel_targets:
                referenced_rel_targets.append(item.target_id)
        for idx, target_id in enumerate(referenced_rel_targets):
            if target_id not in known_rel_by_target:
                new_rel = RelationRecord(
                    id=uuid5(context.command_id, f"{context.ruleset_version}:open_action.relation_record.{target_id}"),
                    from_id=target_id,
                    to_id=actor.id,
                    dimensions={},
                    label=desired_label_by_target.get(target_id, "acquaintance"),
                    evidence_refs=[resolved_event_id],
                    updated_tick=record_tick,
                )
                known_rel_by_target[target_id] = new_rel
                established_events.append(
                    RelationEstablishedEvent(
                        event_id=self._event_id(context, f"open_action.relation_established.{idx}"),
                        relation=new_rel,
                        visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor.id), str(target_id)))},
                    )
                )

        events: list[DomainEvent] = [
            item for item in (inventory_event, consumed_event, *established_events, resolved_event) if item is not None
        ]

        if chosen.letter_action is not None:
            try:
                letter_event = self._letter_action_event(
                    state,
                    actor,
                    chosen.letter_action.letter_id,
                    chosen.letter_action.operation,
                    reply_text=chosen.letter_action.reply_text,
                    context=context,
                    sent_tick=record_tick,
                )
            except ValueError:
                return self._rejected(
                    context, "open_action_letter_unavailable",
                    "Only a delivered letter addressed to this character can be read or answered.",
                )
            events.append(letter_event)
            if (
                chosen.letter_action.operation in {"pickup", "reply"}
                and letter_event.resulting_letter.delivered_tick is not None
            ):
                opportunity = plan_async_letter_followup_opportunity(
                    state,
                    letter_event.resulting_letter,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    ruleset_version=context.ruleset_version,
                    delivery_event_id=letter_event.event_id,
                )
                if opportunity is not None:
                    events.append(opportunity)
        elif chosen.leave_note is not None:
            try:
                letter_id = uuid5(
                    context.command_id,
                    f"{context.ruleset_version}:async_letter.open_action:{resolved_event_id}",
                )
                send_event_id = async_letter_event_id(
                    context.command_id, context.ruleset_version, "send", letter_id, 0,
                )
                record = create_async_letter(
                    state,
                    letter_id=letter_id,
                    event_id=send_event_id,
                    sender_id=actor.id,
                    recipient_id=chosen.leave_note.recipient_id,
                    origin_place_id=location.id,
                    text=chosen.leave_note.text,
                    sent_tick=record_tick,
                    source_event_id=resolved_event_id,
                )
                letter_event = AsyncLetterChangedEvent(
                    event_id=send_event_id,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    ruleset_version=context.ruleset_version,
                    actor_id=actor.id,
                    operation="send",
                    expected_revision=0,
                    resulting_letter=record,
                    visibility=async_letter_visibility(actor.id, chosen.leave_note.recipient_id),
                )
            except (KeyError, ValueError):
                return self._rejected(
                    context, "open_action_note_recipient_unknown",
                    "The private letter could not be resolved under this world's delivery rules.",
                )
            events.append(letter_event)
            if record.delivered_tick is not None:
                opportunity = plan_async_letter_followup_opportunity(
                    state,
                    record,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    ruleset_version=context.ruleset_version,
                    delivery_event_id=letter_event.event_id,
                )
                if opportunity is not None:
                    events.append(opportunity)

        # Apply bounded skill XP gains to existing registered skills.
        if chosen.skill_xp and actor.components.get("skills") is not None:
            try:
                skills = SkillsComponent.model_validate(actor.components["skills"])
            except Exception:
                skills = None
            if skills is not None:
                updated_skills = dict(skills.skills)
                changed_any = False
                for gain in chosen.skill_xp:
                    entry = updated_skills.get(gain.skill_id)
                    if entry is None:
                        continue
                    next_xp = entry.experience + gain.xp
                    next_level = min(Decimal("100"), entry.level + (Decimal(gain.xp) / Decimal("100")))
                    updated_skills[gain.skill_id] = entry.model_copy(
                        update={
                            "experience": next_xp,
                            "level": next_level,
                            "last_practiced_tick": record_tick,
                        }
                    )
                    changed_any = True
                if changed_any:
                    replacement_skills = skills.model_copy(
                        update={"skills": updated_skills, "revision": skills.revision + 1},
                    )
                    events.append(
                        ComponentReplacedEvent(
                            event_id=self._event_id(context, "open_action.skills"),
                            entity_id=actor.id,
                            component_name="skills",
                            expected_revision=skills.revision,
                            replacement=replacement_skills.model_dump(mode="json"),
                            visibility={"policy": "subject_ids", "subject_ids": [str(actor.id)]},
                        )
                    )

        # Apply bounded relation dimension shifts on directed relations involving co-located targets.
        settlements = []
        applied_shifts = []
        for idx, shift in enumerate(chosen.relation_shifts):
            relation = known_rel_by_target.get(shift.target_id)
            if relation is None:
                continue
            prev_val = relation.dimensions.get(shift.dimension)
            # A model label or asserted difficulty does not certify a key relationship event.
            # Material outcomes keep their own registered receipt and policy.
            # An incidental skill gain or small expenditure doesn't turn the same
            # daily contact into a new class of relationship evidence.
            routine = intent.category if intent.category in {"daily_life", "social_gathering"} else None
            ordinal = relation.open_routine_counts.get(f"{routine}.{shift.dimension}", 0) + 1 if routine else None
            settlement = settle_relationship_change(
                prev_val if prev_val is not None else 0, shift.delta, routine_occurrence=ordinal,
            )
            settlements.append(OpenRelationshipSettlement(
                target_id=shift.target_id, dimension=shift.dimension, proposed_delta=shift.delta,
                before=settlement.current_score, after=settlement.resulting_score, reason=settlement.outcome, routine_occurrence=ordinal,
            ))
            if not settlement.applied_delta:
                continue
            applied_shifts.append(shift)
            next_val = settlement.resulting_score
            events.append(
                RelationDimensionChangedEvent(
                    event_id=self._event_id(context, f"open_action.relation.{idx}"),
                    relation_id=relation.id,
                    dimension=shift.dimension,
                    expected_previous=prev_val,
                    value=next_val,
                    open_routine_key=routine,
                    evidence_refs=[resolved_event_id],
                    visibility={"policy": "subject_ids", "subject_ids": sorted((str(actor.id), str(shift.target_id)))},
                )
            )

        if settlements:
            index = events.index(resolved_event)
            events[index] = resolved_event.model_copy(update={
                "relationship_settlements": tuple(settlements), "applied_relation_shifts": tuple(applied_shifts),
            })

        # Record scoped witness memories for actor + co-located participants only.
        receipts, physical_text = physical_outcomes(state, resolved_event)
        basis = verified_motives(state, actor.id, intent.basis_memory_ids)
        # The claimant may be wrong about the world. Persist only the selected
        # outcome as experience and keep the actor's motivation private.
        realized = (physical_text + (chosen.witness_memory or ""))[:4000]
        if (realized or basis) and not private_letter_action:
            witness_ids = (actor.id, *intent.participant_ids) if realized else (actor.id,)
            if not realized:
                realized = "我考虑过之前的经历并作了选择，具体后果尚无目击记录。"
            for idx, witness_id in enumerate(witness_ids):
                events.append(
                    KnowledgeAcquiredEvent(
                        event_id=self._event_id(context, f"open_action.memory.{idx}"),
                        record={
                            "id": str(self._event_id(context, f"open_action.memory_record.{idx}")),
                            "owner_id": str(witness_id),
                            "subject_id": str(actor.id),
                            "kind": "observation",
                            "claim": realized,
                            "summary": realized[:240],
                            "material_receipts": receipts,
                            "decision_basis_ids": [str(ref) for ref in basis] if witness_id == actor.id else [],
                            "action_outcome": outcome,
                            "confidence": "1",
                            "source_event_id": str(resolved_event_id),
                            "source_refs": [str(resolved_event_id)],
                            "received_tick": record_tick,
                            "visibility": {"policy": "private"},
                        },
                        visibility={"policy": "subject_ids", "subject_ids": [str(witness_id)]},
                    )
                )

        if resolved_event.settled_echo_id and resolved_event.echo_settlement:
            # The closed reminder leaves the active queue. Keep its conclusion with its owner
            # even when this outcome contains no public witness memory.
            events.append(KnowledgeAcquiredEvent(
                event_id=self._event_id(context, "open_action.echo_closed"),
                record={
                    "id": str(self._event_id(context, "open_action.echo_closed.record")),
                    "owner_id": str(actor.id), "subject_id": str(actor.id), "kind": "observation",
                    "summary": "已办结：" + resolved_event.echo_settlement, "claim": resolved_event.echo_settlement,
                    "action_outcome": outcome, "confidence": "1", "received_tick": record_tick,
                    "source_event_id": str(resolved_event_id), "source_refs": [str(resolved_event_id)],
                    "visibility": {"policy": "private"},
                },
                visibility={"policy": "subject_ids", "subject_ids": [str(actor.id)]},
            ))

        # A no-clock NPC beat carries only logical duration; passive time costs are settled by the world clock.
        needs_event, deprivation = (
            self._time_need_effects(state, actor, duration, context)
            if advance_clock else (None, None)
        )
        if chosen.need_shifts and actor.components.get("needs") is not None:
            try:
                base_needs = (
                    NeedsComponent.model_validate(needs_event.replacement)
                    if needs_event is not None
                    else NeedsComponent.model_validate(actor.components["needs"])
                )
                expected_rev = (
                    needs_event.expected_revision
                    if needs_event is not None
                    else base_needs.revision
                )
                next_rev = (
                    base_needs.revision
                    if needs_event is not None
                    else base_needs.revision + 1
                )
                updates: dict[str, object] = {}
                for shift in chosen.need_shifts:
                    current_need = getattr(base_needs, shift.need_key, None)
                    if current_need is None:
                        continue
                    clamped = max(0, min(100, current_need.value + shift.delta))
                    updates[shift.need_key] = current_need.model_copy(
                        update={
                            "value": clamped,
                            **({"last_satisfied_tick": record_tick} if shift.delta > 0 else {}),
                        }
                    )
                if updates:
                    merged_needs = base_needs.model_copy(update={**updates, "revision": next_rev})
                    needs_event = ComponentReplacedEvent(
                        event_id=(
                            needs_event.event_id
                            if needs_event is not None
                            else self._event_id(context, "open_action.needs")
                        ),
                        entity_id=actor.id,
                        component_name="needs",
                        expected_revision=expected_rev,
                        replacement=merged_needs.model_dump(mode="json"),
                        visibility={"policy": "subject_ids", "subject_ids": [str(actor.id)]},
                    )
            except Exception:
                pass

        if needs_event is not None:
            events.append(needs_event)
        if deprivation is not None:
            events.append(deprivation)
        life_event = (
            self._lifespan_event(state, actor, duration, context, events)
            if advance_clock else None
        )
        if life_event is not None:
            events.append(life_event)

        code = f"open_action_{outcome}"
        message = f"{safe_action_summary} ({outcome})."
        return self._resolution(
            state,
            context,
            status=outcome,
            code=code,
            message=message,
            details={
                "category": intent.category,
                "outcome": outcome,
                "chance_percent": chance,
                "roll": roll.value,
                "participant_ids": [str(pid) for pid in intent.participant_ids],
            },
            elapsed_ticks=duration if advance_clock else 0,
            events=events,
            rolls=[roll],
        )
