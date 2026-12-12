"""Decisions."""

from __future__ import annotations

from uuid import UUID, uuid5
from world_engine.domain import WorldState
from world_engine.domain.ambient_events import (
    AMBIENT_EVENT_HANDLER,
    AmbientEventPolicy,
    AmbientEventResolvedEvent,
    ambient_agenda_author_ids,
    ambient_event_id,
    ambient_participants,
    ambient_policy_result,
    ambient_roll,
    validate_ambient_follow_up,
    validate_ambient_proposal,
)
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER
from world_engine.domain.world_constraints import (
    LIVING_WORLD_TIER_PROMOTION_METADATA_KEY,
    LIVING_WORLD_TIER_PROMOTION_POLICY,
    plan_persisted_supporting_tier_promotions,
)
from world_engine.domain.components import PlaceComponent
from world_engine.domain.models import TimeAdvancedEvent
from world_engine.domain.npc_plan_review import (
    NPC_GOAL_CHOICE_IGNITION_POLICY,
    NPC_REVIEW_NO_ACTIONABLE_OPPORTUNITY_REASON,
    npc_review_dispatch_settings,
)
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from ..contracts import DecisionRequest, Interruption, SimulationPlan, SimulationContext, SimulationResolution
from .shared import StaleDecisionResponse
from .parallel import living_npc_prefetch_requests

class DecisionGates:
    def _decision_gate(
        self,
        state: WorldState,
        context: SimulationContext,
        request: DecisionRequest,
        *,
        continuation: SimulationPlan | None = None,
    ) -> SimulationResolution:
        if request.kind == AMBIENT_EVENT_HANDLER:
            return self._ambient_decision_gate(state, context, request, continuation)
        if request.kind == LIVING_NPC_BEAT_HANDLER:
            return self._living_npc_beat_gate(state, context, request, continuation)
        if request.kind == MACRO_EVOLUTION_BEAT_HANDLER:
            return self._macro_evolution_beat_gate(state, context, request, continuation)
        response = self._matching_response(context, request)
        if request.kind == "npc.plan_review" and response is None:
            actor = state.entities.get(request.actor_id)
            review_schedule = next(
                (row for row in state.scheduled_events if row.id == request.causal_subject_id), None,
            )
            allow_goal_less = bool(
                review_schedule is not None
                and review_schedule.payload.get("actor_id") == str(request.actor_id)
                and review_schedule.payload.get("allow_goal_less") is True
                and state.metadata.get(NPC_GOAL_CHOICE_IGNITION_POLICY) is True
            )
            social_response_review = bool(
                review_schedule is not None
                and review_schedule.payload.get("actor_id") == str(request.actor_id)
                and "social_request_id" in review_schedule.payload
            )
            skip_reason = None
            opportunity_candidate_count = None
            if actor is None or actor.status != "active":
                skip_reason = "npc_review_actor_unavailable"
            elif request.actor_id == state.player_id:
                # A live role handed to the player keeps its private question.
                # Historical policies still replay their original disposition.
                skip_reason = (
                    "npc_review_actor_user_controlled"
                    if social_response_review and npc_review_dispatch_settings(state) is not None
                    else "npc_review_actor_unavailable"
                )
            elif request.actor_id in context.externally_controlled_actor_ids:
                skip_reason = "npc_review_actor_user_controlled"
            elif social_response_review and review_schedule.payload.get("retry_exhausted") is True:
                from world_engine.domain.npc_plan_review import NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON

                skip_reason = NPC_SOCIAL_RESPONSE_RETRY_EXHAUSTED_REASON
            elif social_response_review:
                from world_engine.domain.npc_social_response import (
                    NPC_SINGLE_ACTIVE_RESPONSE_POLICY,
                    npc_social_response_plan_block_reason,
                )

                if state.metadata.get(NPC_SINGLE_ACTIVE_RESPONSE_POLICY) is True:
                    try:
                        social_request_id = UUID(str(review_schedule.payload["social_request_id"]))
                        social_request_revision = review_schedule.payload["social_request_revision"]
                        skip_reason = npc_social_response_plan_block_reason(
                            state, request.actor_id, social_request_id, social_request_revision,
                        )
                    except (TypeError, ValueError):
                        skip_reason = "npc_social_response_schedule_invalid"
            elif not any(goal.owner_id == request.actor_id and goal.status == "active"
                         and goal.created_tick <= state.current_tick
                         and (goal.deadline is None or goal.deadline >= state.current_tick)
                         for goal in state.goals) and not allow_goal_less and not social_response_review:
                skip_reason = "npc_review_no_pursuable_goal"
            elif any(plan.actor_id == request.actor_id and plan.status in {"ready", "running"}
                     for plan in state.npc_plans) and not social_response_review:
                skip_reason = "npc_review_existing_plan_in_progress"
            elif allow_goal_less and not social_response_review:
                dispatch = npc_review_dispatch_settings(state)
                if dispatch is not None:
                    active_goals = any(
                        goal.owner_id == request.actor_id and goal.status == "active"
                        and goal.created_tick <= state.current_tick
                        and (goal.deadline is None or goal.deadline >= state.current_tick)
                        for goal in state.goals
                    )
                    due_blocked_plan = any(
                        plan.actor_id == request.actor_id and plan.status == "blocked"
                        and plan.next_review_tick is not None and plan.next_review_tick <= state.current_tick
                        for plan in state.npc_plans
                    )
                    from world_engine.domain.npc_personal_initiative import npc_need_supply_review_interval

                    shortage_review = npc_need_supply_review_interval(state, request.actor_id) is not None
                    if not active_goals and not due_blocked_plan and not shortage_review:
                        from world_engine.domain.npc_goal_completion import build_npc_goal_ignition_candidates

                        actionable = build_npc_goal_ignition_candidates(
                            state, request.actor_id, allow_goal_less=True,
                        )
                        opportunity_candidate_count = len(actionable)
                        fallback_every = dispatch[3]
                        occurrence = review_schedule.completed_runs + 1 if review_schedule is not None else 1
                        if not actionable and occurrence % fallback_every:
                            skip_reason = NPC_REVIEW_NO_ACTIONABLE_OPPORTUNITY_REASON
            if skip_reason is not None:
                return self._resolve_npc_plan_review(
                    state, context, request, None, continuation, policy_reason=skip_reason,
                    opportunity_candidate_count=opportunity_candidate_count,
                )
        if response is None:
            return self._empty(
                state,
                context,
                outcome="decision_required",
                reason=request.reason_code,
                interruption=Interruption(kind="decision_required", tick=request.at_tick, reason_code=request.reason_code, subject_id=request.actor_id, reference_id=request.request_id),
                decision_requests=(request,),
            )
        valid_options = {option.option_id for option in request.options}
        if response.option_id not in valid_options:
            raise StaleDecisionResponse("Decision response option does not belong to its bound request.")
        policy_planning = request.kind == "npc.plan_review" and response.source == "policy"
        if response.source != request.decision_owner and not policy_planning:
            raise StaleDecisionResponse("Decision response source does not match the request's decision owner.")
        if request.kind == "npc.plan_review":
            return self._resolve_npc_plan_review(state, context, request, response, continuation)
        if request.kind == "organization.succession":
            return self._resolve_succession_decision(state, context, request, response, continuation)
        return self._empty(
            state,
            context,
            outcome="rule_required",
            reason="accepted_model_decision_requires_rule_resolution",
            interruption=Interruption(kind="rule_required", tick=request.at_tick, reason_code="accepted_model_decision_requires_rule_resolution", subject_id=request.actor_id, reference_id=request.request_id),
            accepted_decisions=(response,),
        )

    def _ambient_decision_gate(self, state, context, request, continuation):
        schedule = next(item for item in state.scheduled_events if item.id == request.causal_subject_id)
        policy = AmbientEventPolicy.model_validate(schedule.payload)
        roll = ambient_roll(context.world_seed, context.branch_id, schedule)
        outcome = ambient_policy_result(state, schedule, policy, roll)
        response = self._matching_response(context, request)
        if outcome is None and response is None:
            if context.allow_npc_routine_mobility and ambient_participants(
                state, policy, controlled=context.externally_controlled_actor_ids,
            ):
                return self._empty(
                    state, context, outcome="decision_required", reason=request.reason_code,
                    decision_requests=(request,),
                )
            outcome = "deferred"
        proposal = None
        model_call_id = None
        deferral_reason = None
        if response is not None:
            deferral_reason = response.ambient_deferral_reason
            if outcome is not None or response.ambient_outcome is None or response.ambient_state_hash != state_hash(state):
                raise StaleDecisionResponse("The ambient proposal does not match its current opportunity.")
            outcome, proposal, model_call_id = response.ambient_outcome, response.ambient_proposal, response.ambient_model_call_id
            if proposal is not None:
                try:
                    eligible = ambient_participants(state, policy, controlled=context.externally_controlled_actor_ids)
                    validate_ambient_proposal(
                        proposal, eligible,
                        agenda_authors=ambient_agenda_author_ids(state, policy),
                    )
                    validate_ambient_follow_up(proposal, state, eligible)
                except ValueError:
                    outcome, proposal = "deferred", None
                    deferral_reason = "live_eligibility_changed"
        event = AmbientEventResolvedEvent(
            event_id=ambient_event_id(schedule.id, context.branch_id, schedule.completed_runs),
            world_id=context.world_id, branch_id=context.branch_id, schedule_id=schedule.id,
            occurrence=schedule.completed_runs, checked_tick=state.current_tick, roll=roll, outcome=outcome,
            model_call_id=model_call_id, proposal=proposal, deferral_reason=deferral_reason,
        )
        resolution = RuleResolution(
            events=[event], elapsed_ticks=0, ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(status="succeeded", code="ambient_event_resolved", message="An ambient event opportunity was settled."),
        )
        return self._resolved(
            state, context, resolution, outcome="advanced" if continuation is not None else "completed",
            boundary="ambient_event_resolved", interruption=None, continuation=continuation,
            accepted_decisions=(response,) if response is not None else (),
        )

    def _living_npc_beat_gate(self, state, context, request, continuation):
        from world_engine.domain.gameplay_events import (
            LivingNpcActionRejectedEvent,
            ScheduledEventCompletedEvent,
            living_npc_decision_digest,
            living_npc_rejection_event_id,
        )
        from world_engine.domain.models import TimeAdvancedEvent
        from world_engine.rules.contracts import OpenActionIntent, RuleContext

        schedule = next(item for item in state.scheduled_events if item.id == request.causal_subject_id)
        actor_id = UUID(str(schedule.payload["actor_id"]))
        response = self._matching_response(context, request)
        if response is None:
            actor = state.entities.get(actor_id)
            if (
                actor is not None
                and actor.status == "active"
                and actor_id != state.player_id
                and actor_id not in context.externally_controlled_actor_ids
            ):
                decision_required = self._empty(
                    state, context, outcome="decision_required", reason=request.reason_code,
                    decision_requests=(request,),
                )
                prefetched = living_npc_prefetch_requests(
                    state, context, request, self._scheduled_decision_request,
                )
                if prefetched:
                    return decision_required.model_copy(update={"prefetch_requests": prefetched})
                return decision_required
        events = []
        rejection_receipt = None

        def rejected_receipt(rule_code, decision):
            return LivingNpcActionRejectedEvent(
                event_id=living_npc_rejection_event_id(
                    context.command_id, context.ruleset_version, schedule.id,
                ),
                world_id=context.world_id,
                branch_id=context.branch_id,
                command_id=context.command_id,
                ruleset_version=context.ruleset_version,
                scheduled_event_id=schedule.id,
                expected_revision=schedule.revision,
                actor_id=actor_id,
                request_id=response.request_id,
                decision=decision,
                decision_state_hash=response.living_npc_state_hash,
                decision_digest=living_npc_decision_digest(response),
                rule_code=rule_code,
            )

        if response is not None:
            if response.living_npc_state_hash != state_hash(state):
                raise StaleDecisionResponse("The living NPC beat response does not match the current state.")
            if response.living_npc_decision == "execute":
                if response.living_npc_intent is None:
                    raise StaleDecisionResponse("An execute decision must include its validated open-action intent.")
                try:
                    intent = OpenActionIntent.model_validate(response.living_npc_intent)
                    rule_ctx = RuleContext(
                        world_id=context.world_id,
                        branch_id=context.branch_id,
                        command_id=context.command_id,
                        actor_id=actor_id,
                        ruleset_version=context.ruleset_version,
                    )
                    actor_entity = state.entities.get(actor_id)
                    if self._native_rule_engine and actor_entity is not None:
                        res = self.rule_engine._open_action(
                            state, actor_entity, intent, rule_ctx, advance_clock=False,
                        )
                    else:
                        res = self.rule_engine.evaluate(state, intent, rule_ctx)
                except Exception as exc:
                    raise StaleDecisionResponse("The living NPC action could not be validated or evaluated.") from exc
                if res.outcome.status == "rejected":
                    rejection_receipt = rejected_receipt(res.outcome.code, "execute")
                else:
                    events.extend(e for e in res.events if not isinstance(e, TimeAdvancedEvent))
            elif response.living_npc_decision == "travel":
                from world_engine.domain.macro_evolution import MacroStateComponent

                if response.living_npc_travel_destination_id is None:
                    raise StaleDecisionResponse("A travel decision must include its validated destination id.")
                actor = state.entities.get(actor_id)
                origin = state.entities.get(actor.location_id) if actor is not None else None
                try:
                    place = PlaceComponent.model_validate(origin.components.get("place")) if origin is not None else None
                except (TypeError, ValueError):
                    place = None
                routes = [
                    route for route in (place.routes if place is not None else ())
                    if route.to_place_id == response.living_npc_travel_destination_id
                ]
                if not routes:
                    rejection_receipt = rejected_receipt("travel_route_unavailable", "travel")
                else:
                    route = min(routes, key=lambda item: (item.travel_ticks, str(item.route_id)))
                    carried_rumor = None
                    carried_rumor_source_id = None
                    if (response.living_npc_carried_rumor is not None
                        and response.living_npc_carried_rumor_source_id is not None
                        and origin is not None):
                        try:
                            macro_state = MacroStateComponent.model_validate(origin.components.get("macro_state", {}))
                        except (TypeError, ValueError):
                            macro_state = None
                        source = next((item for item in (macro_state.local_rumors if macro_state else ())
                                       if item.rumor_id == response.living_npc_carried_rumor_source_id
                                       and item.rumor_id in macro_state.public_rumor_ids
                                       and item.updated_tick <= state.current_tick), None)
                        if source is not None and source.text == response.living_npc_carried_rumor:
                            carried_rumor = source.text
                            carried_rumor_source_id = source.rumor_id
                    try:
                        rule_ctx = RuleContext(
                            world_id=context.world_id,
                            branch_id=context.branch_id,
                            command_id=context.command_id,
                            actor_id=actor_id,
                            ruleset_version=context.ruleset_version,
                        )
                        journey_id = uuid5(
                            schedule.id,
                            f"living-npc-travel.v1:{schedule.completed_runs}:{actor_id}",
                        )
                        res = self.rule_engine.evaluate_travel_departure(
                            state,
                            route.route_id,
                            rule_ctx,
                            itinerary_journey_id=journey_id,
                            carried_rumor=carried_rumor,
                            carried_rumor_source_id=carried_rumor_source_id,
                        )
                    except Exception as exc:
                        raise StaleDecisionResponse("The living NPC travel outing could not be evaluated.") from exc
                    if res.outcome.status == "rejected":
                        rejection_receipt = rejected_receipt(res.outcome.code, "travel")
                    else:
                        events.extend(e for e in res.events if not isinstance(e, TimeAdvancedEvent))
        if rejection_receipt is not None:
            events.append(rejection_receipt)
        events.append(
            ScheduledEventCompletedEvent(
                event_id=self._event_id(context, state.current_tick, f"scheduled.completed:{schedule.id}"),
                scheduled_event_id=schedule.id,
                expected_revision=schedule.revision,
            )
        )
        if (
            rejection_receipt is None
            and state.metadata.get(LIVING_WORLD_TIER_PROMOTION_METADATA_KEY) == LIVING_WORLD_TIER_PROMOTION_POLICY
        ):
            projected = state
            try:
                for event in events:
                    projected = apply_event(projected, event)
                promotions = plan_persisted_supporting_tier_promotions(
                    projected,
                    world_id=context.world_id,
                    branch_id=context.branch_id,
                    command_id=context.command_id,
                    ruleset_version=context.ruleset_version,
                )
                for promotion in promotions:
                    projected = apply_event(projected, promotion)
                    events.append(promotion)
            except Exception as exc:
                raise StaleDecisionResponse("Living-world tier promotion no longer matches its committed beat.") from exc
        resolution = RuleResolution(
            events=events,
            elapsed_ticks=0,
            ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(
                status="succeeded",
                code="living_npc_beat_resolved",
                message="A spotlight NPC autonomous beat was settled.",
            ),
        )
        return self._resolved(
            state, context, resolution, outcome="advanced" if continuation is not None else "completed",
            boundary="living_npc_beat_resolved", interruption=None, continuation=continuation,
            accepted_decisions=(response,) if response is not None else (),
        )

    def _macro_evolution_beat_gate(self, state, context, request, continuation):
        from world_engine.domain.gameplay_events import ScheduledEventCompletedEvent

        schedule = next(item for item in state.scheduled_events if item.id == request.causal_subject_id)
        region_id = UUID(str(schedule.payload["region_id"]))
        response = self._matching_response(context, request)
        if response is None:
            region = state.entities.get(region_id)
            if region is not None and region.status == "active":
                return self._empty(
                    state, context, outcome="decision_required", reason=request.reason_code,
                    decision_requests=(request,),
                )
        events = []
        if response is not None:
            if response.macro_evolution_state_hash != state_hash(state):
                raise StaleDecisionResponse("The macro evolution response does not match the current state.")
            if (
                response.macro_evolution_decision == "record"
                and response.macro_evolution_event is not None
                and response.macro_evolution_event.region_id == region_id
                and response.macro_evolution_event.recorded_tick == state.current_tick
            ):
                events.append(response.macro_evolution_event)
        events.append(
            ScheduledEventCompletedEvent(
                event_id=self._event_id(context, state.current_tick, f"scheduled.completed:{schedule.id}"),
                scheduled_event_id=schedule.id,
                expected_revision=schedule.revision,
            )
        )
        resolution = RuleResolution(
            events=events,
            elapsed_ticks=0,
            ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(
                status="succeeded",
                code="macro_evolution_beat_resolved",
                message="A regional macro evolution beat was settled.",
            ),
        )
        return self._resolved(
            state, context, resolution, outcome="advanced" if continuation is not None else "completed",
            boundary="macro_evolution_beat_resolved", interruption=None, continuation=continuation,
            accepted_decisions=(response,) if response is not None else (),
        )
