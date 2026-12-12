"""Exploration."""

from __future__ import annotations

from decimal import Decimal
from world_engine.domain.components import HistoricalEvidenceArtifact, SkillsComponent
from world_engine.domain.adjudication import (
    IMPROVISED_EXAMINE_DURATION,
    IMPROVISED_EXAMINE_POLICY,
    IMPROVISED_EXAMINE_ROLL_LABEL,
    HISTORICAL_EVIDENCE_OBSERVATION_SUMMARY,
    improvised_examine_chance,
    historical_evidence_digest,
    source_text_digest,
)
from world_engine.domain.investigation import entity_visible_to_actor
from world_engine.domain.gameplay_events import (
    EntityDiscoveredEvent,
    ImprovisedCheckResolvedEvent,
    KnowledgeAcquiredEvent,
)
from world_engine.domain.models import DomainEvent, WorldEntity, WorldState
from world_engine.domain.npc_plans import NPC_EXPLORATION_TICKS
from ..contracts import (
    ExploreIntent,
    ImprovisedCheckIntent,
    RuleContext,
    RuleOutcome,
    RuleResolution,
    RuleRoll,
)
from .shared import _observed_entities

class ExplorationHandlers:
    def _explore(
        self, state: WorldState, actor: WorldEntity, intent: ExploreIntent, context: RuleContext
    ) -> RuleResolution:
        duration = NPC_EXPLORATION_TICKS
        observation_tick = state.current_tick + duration
        issue = self._exploration_site_issue(state, actor, intent, observation_tick=observation_tick)
        if issue is not None:
            return self._rejected(context, *issue)
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        if any(event.status == "queued" and event.due_tick == observation_tick for event in state.scheduled_events):
            return self._rejected(context, "scheduled_boundary_required",
                                  "A world event is due at the search observation boundary.")
        outcome, events, rolls = self._exploration_with_topic_receipt(
            state, actor, intent, context, observed_tick=observation_tick,
        )
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        events.extend(item for item in (needs_event, deprivation) if item is not None)
        life_event = self._lifespan_event(state, actor, duration, context, events)
        if life_event is not None:
            events.append(life_event)
        return self._resolution(
            state, context,
            status="partial" if deprivation is not None or life_event is not None else outcome.status,
            code="lifespan_expired" if life_event is not None else "survival_pressure" if deprivation else outcome.code,
            message=outcome.message, details=outcome.details, elapsed_ticks=duration, events=events, rolls=rolls,
        )

    @staticmethod
    def _exploration_site_issue(
        state: WorldState, actor: WorldEntity, intent: ExploreIntent,
        *, observation_tick: int | None = None,
    ) -> tuple[str, str] | None:
        if actor.location_id != intent.place_id:
            return "not_at_place", "The character must be present to explore this place."
        place = state.entities.get(intent.place_id)
        observed_target_ids = _observed_entities(state, actor.id)
        if place is None or place.kind not in {"place", "location"} or place.status != "active" or (
            place.components.get("hidden") is True and place.id not in observed_target_ids
        ):
            return "place_unavailable", "The place is not visible to this character."
        topic_id = intent.topic_record_id
        if topic_id is not None:
            from world_engine.domain.npc_goal_completion import known_inspection_topic

            if not known_inspection_topic(
                state, actor_id=actor.id, place_id=place.id, topic_id=topic_id,
                observation_tick=state.current_tick if observation_tick is None else observation_tick,
            ):
                return "exploration_topic_unavailable", "The actor has no active inspection goal for that known topic."
        return None

    def settle_exploration(self, state: WorldState, intent: ExploreIntent, context: RuleContext) -> RuleResolution:
        """Use the shared search rules at the boundary of an authorized timed action."""
        actor = state.entities.get(context.actor_id)
        if actor is None or actor.status != "active":
            return self._rejected(context, "explorer_unavailable", "The explorer cannot complete the search.")
        issue = self._exploration_site_issue(state, actor, intent)
        if issue is not None:
            return self._rejected(context, *issue)
        outcome, events, rolls = self._exploration_with_topic_receipt(
            state, actor, intent, context, observed_tick=state.current_tick,
        )
        return RuleResolution(outcome=outcome, events=events, rolls=rolls, ruleset_version=context.ruleset_version)

    def _exploration_with_topic_receipt(self, state, actor, intent, context, *, observed_tick):
        outcome, events, rolls = self._exploration_search(state, actor, intent, context, observed_tick=observed_tick)
        if intent.topic_record_id is not None:
            audience = {"policy": "subject_ids", "subject_ids": [str(actor.id)]}
            events.append(KnowledgeAcquiredEvent(
                event_id=self._event_id(context, "explore.topic_observation"),
                visibility=audience,
                record={
                    "id": str(self._event_id(context, "explore.topic_observation_record")),
                    "owner_id": str(actor.id), "subject_id": str(intent.place_id), "kind": "observation",
                    "claim": outcome.message, "received_tick": observed_tick,
                    "source_refs": [str(intent.topic_record_id)], "topic_inspection": outcome.code,
                    "visibility": audience,
                },
            ))
        return outcome, events, rolls

    def _exploration_search(
        self, state: WorldState, actor: WorldEntity, intent: ExploreIntent, context: RuleContext, *, observed_tick: int,
    ) -> tuple[RuleOutcome, list[DomainEvent], list[RuleRoll]]:
        """Evaluate the search at its observation boundary without settling elapsed time."""
        place = state.entities[intent.place_id]
        observed_target_ids = _observed_entities(state, actor.id)
        hidden_targets = [
            entity
            for entity in state.entities.values()
            if entity.status == "active"
            and entity.components.get("hidden") is True
            and entity.id not in observed_target_ids
            and self._is_local_to(entity, intent.place_id)
            and (intent.focus == "general" or self._focus_matches(entity, intent.focus))
        ]
        if not hidden_targets:
            return RuleOutcome(
                status="succeeded",
                code="nothing_hidden_found",
                message="The character examined the area but found no hidden target in that focus.",
                details={"place_id": str(intent.place_id), "focus": intent.focus},
            ), [], []
        from world_engine.domain.search_practice import choose_search_target, search_chance

        target, difficulty, attempts = choose_search_target(
            state, actor.id, place, hidden_targets, intent.focus,
        )
        skill = max(self._skill_level(actor, "skill.investigation"), self._skill_level(actor, "skill.local_knowledge"))
        chance = search_chance(skill, difficulty, attempts, focused=intent.focus != "general",
                               has_lead=intent.topic_record_id is not None)
        roll = self._roll(context, "explore.hidden_target", 100)
        if roll.value > chance:
            roll = roll.model_copy(update={"outcome": "missed"})
            # Record searched scope, never the existence, name or ID of the concealed target.
            audience = {"policy": "subject_ids", "subject_ids": [str(actor.id)]}
            attempt = KnowledgeAcquiredEvent(
                event_id=self._event_id(context, "explore.attempt"), visibility=audience,
                record={
                    "id": str(self._event_id(context, "explore.attempt.record")),
                    "owner_id": str(actor.id), "subject_id": str(place.id),
                    "kind": "observation", "received_tick": observed_tick, "visibility": audience,
                    "claim": "这次搜寻没有确认新的线索，尚不能断定此处一无所有。",
                    "search_focus": intent.focus,
                    "provenance": [{"kind": "observation", "reference_id": str(context.command_id)}],
                },
            )
            return RuleOutcome(
                status="failed",
                code="search_failed",
                message="The character searched carefully but did not find the hidden target.",
                details={"place_id": str(intent.place_id), "focus": intent.focus},
            ), [attempt], [roll]
        roll = roll.model_copy(update={"outcome": "found"})
        discovery = EntityDiscoveredEvent(
            event_id=self._event_id(context, "explore.discovered"),
            discoverer_id=actor.id,
            entity_id=target.id,
            place_id=intent.place_id,
            difficulty=difficulty,
            roll=roll.value,
            chance_percent=chance,
            reveal_scope="discoverer",
        )
        description = target.components.get("public_description")
        claim = f"你发现了{target.name or '一条新线索'}。"
        if isinstance(description, str) and description.strip():
            claim += description.strip()
        knowledge = KnowledgeAcquiredEvent(
            event_id=self._event_id(context, "explore.knowledge"),
            record={
                "id": str(self._event_id(context, "explore.knowledge_record")),
                "owner_id": str(actor.id),
                "subject_id": str(target.id),
                "claim": claim,
                "summary": f"Exploration at {place.name or 'the current place'}.",
                "confidence": "0.95",
                "source_event_id": str(discovery.event_id),
                "received_tick": observed_tick,
                "fact": {
                    "predicate": "entity_location",
                    "value": str(intent.place_id),
                    "effective_tick": observed_tick,
                },
                "kind": "observation",
                "visibility": {"policy": "private", "subject_ids": [str(actor.id)]},
            },
        )
        return RuleOutcome(
            status="succeeded",
            code="discovered",
            message="The character found something hidden and recorded the observation.",
            details={"entity_id": str(target.id), "place_id": str(intent.place_id), "claim": claim},
        ), [discovery, knowledge], [roll]

    def _improvised_check(
        self,
        state: WorldState,
        actor: WorldEntity,
        intent: ImprovisedCheckIntent,
        context: RuleContext,
    ) -> RuleResolution:
        """Resolve one fixed, low-risk check that records only authored truth."""
        location_id = actor.location_id
        location = state.entities.get(location_id) if location_id is not None else None
        if location is None or location.kind not in {"place", "location"} or location.status != "active":
            return self._rejected(context, "improvised_check_location_missing", "The actor must be at an active registered place.")

        target = state.entities.get(intent.target_id)
        if (
            target is None
            or target.kind not in {"place", "location", "item"}
            or target.status != "active"
            or not (target.id == location_id or self._is_local_to(target, location_id))
        ):
            return self._rejected(context, "improvised_check_target_unavailable", "The examination target must be an active local place or item.")
        if target.components.get("hidden") is True and target.id not in _observed_entities(state, actor.id):
            return self._rejected(context, "improvised_check_target_unseen", "The examination target is not visible to this character.")
        description = target.components.get("public_description")
        if not isinstance(description, str) or not description.strip():
            return self._rejected(context, "improvised_check_no_authored_detail", "This check only examines an existing authored public description.")
        raw_historical_evidence = target.components.get("historical_evidence")
        try:
            historical_evidence = (
                HistoricalEvidenceArtifact.model_validate(raw_historical_evidence)
                if raw_historical_evidence is not None else None
            )
        except Exception:
            return self._rejected(context, "historical_evidence_invalid", "The registered historical source is invalid.")
        if historical_evidence is not None:
            historical_subject = state.entities.get(historical_evidence.subject_id)
            if (
                historical_subject is None
                or historical_evidence.fact.effective_tick > state.current_tick
                or not entity_visible_to_actor(state, actor.id, historical_subject.id)
            ):
                return self._rejected(context, "historical_evidence_unavailable", "The historical source is not available for this examination.")
            already_observed = any(
                actor.id in {record.owner_id, record.holder_id}
                and record.kind == "observation"
                and historical_evidence.evidence_id in record.source_refs
                for record in state.knowledge
            )
        else:
            already_observed = any(
                actor.id in {record.owner_id, record.holder_id}
                and record.subject_id == target.id
                and record.kind == "observation"
                for record in state.knowledge
            )
        if already_observed:
            return self._rejected(context, "improvised_check_already_observed", "This character has already recorded an observation of that target.")

        try:
            skills = SkillsComponent.model_validate(actor.components.get("skills", {}))
        except Exception:
            return self._rejected(context, "improvised_check_skills_invalid", "The character's registered skills are invalid.")
        skill = skills.skills.get(intent.skill_id)
        if skill is None:
            return self._rejected(context, "improvised_check_skill_unavailable", "The character does not have that registered examination competency.")

        duration = IMPROVISED_EXAMINE_DURATION
        issue = self._duration_issue(state, actor, duration)
        if issue is not None:
            return self._rejected(context, *issue)
        roll = self._roll(context, IMPROVISED_EXAMINE_ROLL_LABEL, 100)
        chance = improvised_examine_chance(skill.level)
        passed = roll.value <= chance
        audit_id = self._event_id(context, "improvised_check.audit")
        observation_id = self._event_id(context, "improvised_check.observation_record") if passed else None
        end_tick = state.current_tick + duration
        audit = ImprovisedCheckResolvedEvent(
            event_id=audit_id,
            world_id=context.world_id,
            branch_id=context.branch_id,
            command_id=context.command_id,
            ruleset_version=context.ruleset_version,
            actor_id=actor.id,
            target_id=target.id,
            location_id=location_id,
            skill_id=intent.skill_id,
            expected_skills_revision=skills.revision,
            skill_level=skill.level,
            policy_version=IMPROVISED_EXAMINE_POLICY,
            chance_percent=chance,
            roll=roll.value,
            roll_digest=roll.digest,
            passed=passed,
            source_description_hash=source_text_digest(description),
            historical_evidence_id=(
                historical_evidence.evidence_id
                if passed and historical_evidence is not None else None
            ),
            historical_evidence_hash=(
                historical_evidence_digest(historical_evidence)
                if passed and historical_evidence is not None else None
            ),
            started_tick=state.current_tick,
            resolved_tick=end_tick,
            observation_record_id=observation_id,
        )
        events: list[DomainEvent] = [audit]
        if passed and observation_id is not None:
            claim = historical_evidence.claim if historical_evidence is not None else description
            fact = (
                historical_evidence.fact.model_dump(mode="json")
                if historical_evidence is not None
                else (
                    {
                        "predicate": "entity_location",
                        "value": str(location_id),
                        "effective_tick": end_tick,
                    }
                    if target.id != location_id and target.location_id == location_id
                    else {
                        "predicate": "entity_status",
                        "value": target.status,
                        "effective_tick": end_tick,
                    }
                )
            )
            events.append(
                KnowledgeAcquiredEvent(
                    event_id=self._event_id(context, "improvised_check.observation"),
                    record={
                        "id": str(observation_id),
                        "owner_id": str(actor.id),
                        "subject_id": str(
                            historical_evidence.subject_id if historical_evidence is not None else target.id
                        ),
                        "kind": "observation",
                        "claim": claim,
                        "summary": (
                            HISTORICAL_EVIDENCE_OBSERVATION_SUMMARY
                            if historical_evidence is not None
                            else "A focused examination confirmed an existing authored description."
                        ),
                        "confidence": "1",
                        "source_event_id": str(audit.event_id),
                        "source_refs": (
                            [str(historical_evidence.evidence_id)]
                            if historical_evidence is not None else []
                        ),
                        "provenance": (
                            [item.model_dump(mode="json") for item in historical_evidence.provenance]
                            if historical_evidence is not None else []
                        ),
                        "received_tick": end_tick,
                        "fact": fact,
                        "visibility": {"policy": "private"},
                    },
                )
            )
        needs_event, deprivation = self._time_need_effects(state, actor, duration, context)
        followup: list[DomainEvent] = [*events]
        if needs_event is not None:
            followup.append(needs_event)
        if deprivation is not None:
            followup.append(deprivation)
        life_event = self._lifespan_event(state, actor, duration, context, followup)
        if life_event is not None:
            followup.append(life_event)

        status = "succeeded" if passed else "failed"
        code = "improvised_check_succeeded" if passed else "improvised_check_failed"
        message = (
            "The examination recorded the target's existing authored description."
            if passed else "The examination did not produce a confirmed observation."
        )
        if life_event is not None:
            status, code, message = "partial", "lifespan_expired", "The examination resolved as a character reached the end of their lifespan."
        elif deprivation is not None:
            status, code, message = "partial", "survival_pressure", "The examination resolved, but hunger or thirst caused an injury."
        return self._resolution(
            state,
            context,
            status=status,
            code=code,
            message=(
                "The examination recorded one authored historical source at its stated effective time."
                if passed and historical_evidence is not None else message
            ),
            details={
                "target_id": str(target.id), "skill_id": intent.skill_id, "passed": passed,
                **({"historical_evidence_id": str(historical_evidence.evidence_id)}
                   if historical_evidence is not None else {}),
            },
            elapsed_ticks=duration,
            events=followup,
            rolls=[roll.model_copy(update={"outcome": "success" if passed else "miss"})],
        )
