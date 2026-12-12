"""Plan review."""

from __future__ import annotations

from uuid import UUID, uuid5
from world_engine.domain.npc_plan_review import NPC_RECORD_PREFLIGHT_FAILURE_POLICY
from world_engine.domain.reducers import apply_event, state_hash
from world_engine.rules.contracts import RuleContext, RuleOutcome, RuleResolution
from .shared import StaleDecisionResponse

class PlanReviewHandlers:
    def _resolve_npc_plan_review(
        self, state, context, request, response, continuation, *, policy_reason=None, opportunity_candidate_count=None,
    ):
        from world_engine.domain.npc_plan_events import NpcPlanCreatedEvent, NpcPlanRevisedEvent, npc_plan_event_id
        from world_engine.domain.gameplay_events import GoalCreatedEvent
        from world_engine.domain.npc_goal_candidates import merge_generated_goal_candidates
        from world_engine.domain.npc_goal_completion import build_npc_goal_ignition_candidates
        from world_engine.domain.npc_plan_review import npc_plan_review_request_id, npc_review_dispatch_enabled
        from world_engine.domain.npc_social_response import (
            build_npc_social_response_goals,
            npc_social_response_plan_matches,
        )
        from world_engine.domain.npc_plan_review_events import NpcPlanReviewResolvedEvent, npc_plan_review_event_id
        from world_engine.domain.reducers import apply_event, state_hash

        scheduled = next((item for item in state.scheduled_events if item.id == request.causal_subject_id), None)
        if scheduled is None or request.request_id != npc_plan_review_request_id(context.command_id, context.ruleset_version, scheduled):
            raise StaleDecisionResponse("The NPC review occurrence no longer matches its request.")
        events = []
        generated_goals = list(build_npc_goal_ignition_candidates(
            state, request.actor_id, allow_goal_less=scheduled.payload.get("allow_goal_less") is True,
        ))
        social_request_id = scheduled.payload.get("social_request_id")
        social_request_revision = scheduled.payload.get("social_request_revision")
        retryable_social_failure = bool(
            response is not None and response.npc_retryable_failure and social_request_id is not None
        )
        if social_request_id is not None:
            try:
                generated_goals.extend(build_npc_social_response_goals(
                    state, request.actor_id, UUID(str(social_request_id)), social_request_revision,
                ))
            except (TypeError, ValueError):
                raise StaleDecisionResponse("The scheduled private response no longer has a valid goal candidate.")
        try:
            generated_goals, new_generated_goals = merge_generated_goal_candidates(state, generated_goals)
        except ValueError as exc:
            raise StaleDecisionResponse("A generated NPC goal no longer matches its persisted candidate record.") from exc
        new_generated_goal_ids = {goal.id for goal in new_generated_goals}
        objective_goals = tuple(
            goal for goal in generated_goals
            if any(condition.kind == "injury_resolved" for condition in goal.conditions)
        )
        for generated_goal in objective_goals:
            if generated_goal.id not in new_generated_goal_ids or retryable_social_failure:
                continue
            events.append(GoalCreatedEvent(
                event_id=uuid5(request.request_id, f"npc.condition_goal.created:{generated_goal.id}"),
                goal=generated_goal,
            ))
        if response is None:
            from world_engine.domain.npc_social_response import NPC_SOCIAL_RESPONSE_PLAN_DEFER_REASONS

            outcome = "defer" if (
                policy_reason == "npc_review_existing_plan_in_progress"
                or policy_reason in NPC_SOCIAL_RESPONSE_PLAN_DEFER_REASONS
            ) else "skipped"
            source, call_id, proposed = "policy", None, None
            reason = policy_reason or "npc_review_skipped"
            declined_goal_id, decline_reason = None, None
        else:
            if response.npc_planning_status is None or response.npc_plan_state_hash != state_hash(state):
                raise StaleDecisionResponse("NPC plan proposal does not match the reviewed world snapshot.")
            outcome, source, call_id = response.npc_planning_status, response.source, response.npc_model_call_id
            proposed = response.npc_plan
            declined_goal_id = response.npc_declined_goal_id
            decline_reason = response.npc_decline_reason
            reason = (
                response.npc_planning_policy_reason
                or response.npc_planning_rejection
                or f"npc_planning_{outcome}"
            )
            if outcome == "declined":
                from world_engine.domain.npc_personal_initiative import work_application_posting_id

                if social_request_id is not None or declined_goal_id is None:
                    raise StaleDecisionResponse("An explicit work refusal cannot answer a private-message review.")
                declined_goal = next(
                    (goal for goal in state.goals if goal.id == declined_goal_id),
                    next((goal for goal in generated_goals if goal.id == declined_goal_id), None),
                )
                if (
                    declined_goal is None or declined_goal.owner_id != request.actor_id
                    or declined_goal.status != "active"
                    or work_application_posting_id(declined_goal) is None
                ):
                    raise StaleDecisionResponse("An explicit work refusal must name this actor's current application goal.")
                if not any(goal.id == declined_goal.id for goal in state.goals):
                    events.append(GoalCreatedEvent(
                        event_id=uuid5(request.request_id, f"npc.condition_goal.created:{declined_goal.id}"),
                        goal=declined_goal,
                    ))
            if proposed is not None:
                if proposed.actor_id != request.actor_id or proposed.created_tick != state.current_tick:
                    raise StaleDecisionResponse("NPC plan proposal names a different actor or starting tick.")
                if social_request_id is not None and not npc_social_response_plan_matches(
                    state, request.actor_id, UUID(str(social_request_id)), social_request_revision,
                    set(proposed.goal_ids), proposed.steps,
                ):
                    raise StaleDecisionResponse("The plan does not answer the exact current private message.")
                from world_engine.domain.npc_social_response import (
                    NPC_SINGLE_ACTIVE_RESPONSE_POLICY,
                    npc_social_response_goal_ids,
                    npc_social_response_plan_matches,
                )

                response_binding = None
                if state.metadata.get(NPC_SINGLE_ACTIVE_RESPONSE_POLICY) is True:
                    if social_request_id is not None:
                        response_binding = (UUID(str(social_request_id)), social_request_revision)
                    else:
                        matches = [
                            (row.request_id, row.revision)
                            for row in state.social_requests
                            if row.response_owner_id == request.actor_id
                            and npc_social_response_goal_ids(
                                state, request.actor_id, row.request_id, row.revision,
                            ).intersection(proposed.goal_ids)
                        ]
                        if len(matches) > 1:
                            raise StaleDecisionResponse("The plan ambiguously targets more than one private response.")
                        if matches:
                            response_binding = matches[0]
                            if not npc_social_response_plan_matches(
                                state, request.actor_id, response_binding[0], response_binding[1],
                                set(proposed.goal_ids), proposed.steps,
                            ):
                                raise StaleDecisionResponse("The plan does not match the live private response target.")
                if response_binding is not None:
                    proposed = proposed.model_copy(update={
                        "social_response_request_id": response_binding[0],
                        "social_response_revision": response_binding[1],
                    })
                selected_ids = set(proposed.goal_ids)
                selected_candidate_goals = tuple(
                    goal for goal in generated_goals
                    if goal not in objective_goals and goal.id in selected_ids
                )
                for generated_goal in selected_candidate_goals:
                    if generated_goal.id not in new_generated_goal_ids:
                        continue
                    events.append(GoalCreatedEvent(
                        event_id=uuid5(request.request_id, f"npc.condition_goal.created:{generated_goal.id}"),
                        goal=generated_goal,
                    ))
                preflight_goals = [
                    goal for goal in (*objective_goals, *selected_candidate_goals)
                    if goal.id in new_generated_goal_ids
                ]
                preflight_state = (
                    state.model_copy(update={"goals": [*state.goals, *preflight_goals]})
                    if preflight_goals else state
                )
                from ..npc_capabilities import build_default_npc_capability_registry, preflight_npc_plan_step
                from world_engine.domain.npc_plan_review import npc_planning_preflight_state
                registry = self.npc_capability_registry or build_default_npc_capability_registry()
                for step in proposed.steps:
                    capability = registry.get(step.capability_id)
                    if capability is None:
                        raise StaleDecisionResponse("NPC plan refers to an unregistered capability.")
                    capability.intent_model.model_validate(step.arguments)
                preflight = preflight_npc_plan_step(
                    npc_planning_preflight_state(preflight_state, context.world_id),
                    proposed.actor_id, proposed.steps[0], RuleContext(
                        world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                        actor_id=proposed.actor_id, ruleset_version=context.ruleset_version,
                    ), registry=registry, rule_engine=self.rule_engine,
                    externally_controlled_actor_ids=context.externally_controlled_actor_ids,
                )
                if response_binding is not None and preflight.status == "rejected":
                    from world_engine.domain.npc_social_response import (
                        NPC_REMOTE_SOCIAL_RESPONSE_POLICY,
                        NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON,
                        npc_social_response_same_tick_cancelled_plan,
                    )

                    if state.metadata.get(NPC_REMOTE_SOCIAL_RESPONSE_POLICY) is True and npc_social_response_same_tick_cancelled_plan(
                        state, request.actor_id, response_binding[0], response_binding[1],
                        goal_ids=set(proposed.goal_ids), steps=proposed.steps,
                    ) is not None:
                        review = NpcPlanReviewResolvedEvent(
                            event_id=npc_plan_review_event_id(
                                context.command_id, context.ruleset_version, scheduled.id, scheduled.revision,
                            ),
                            world_id=context.world_id, branch_id=context.branch_id,
                            command_id=context.command_id, ruleset_version=context.ruleset_version,
                            scheduled_event_id=scheduled.id,
                            expected_schedule_revision=scheduled.revision,
                            actor_id=request.actor_id, at_tick=state.current_tick,
                            decision_request_id=request.request_id,
                            based_on_state_version=context.state_version,
                            source=source, outcome="defer", plan_id=None,
                            social_response_request_id=response_binding[0],
                            social_response_revision=response_binding[1],
                            model_call_id=str(call_id) if call_id is not None else None,
                            reason=NPC_SOCIAL_RESPONSE_SAME_TICK_RETRY_REASON,
                            decision_note=(
                                "The same response step was cancelled for an unavailable counterpart at this tick. "
                                "Retry is scheduled at a known recovery point or with bounded calendar backoff."
                            ),
                        )
                        apply_event(state, review)
                        resolution = RuleResolution(
                            events=[review], elapsed_ticks=0, ruleset_version=context.ruleset_version,
                            outcome=RuleOutcome(
                                status="succeeded", code="npc_plan_review_resolved",
                                message="An NPC planning review was postponed after the same response step failed this tick.",
                            ),
                        )
                        return self._resolved(
                            state, context, resolution,
                            outcome="advanced" if continuation is not None else "completed",
                            boundary="npc_plan_review_resolved", interruption=None,
                            continuation=continuation, accepted_decisions=(response,),
                        )
                if (preflight.status == "rejected"
                        and state.metadata.get(NPC_RECORD_PREFLIGHT_FAILURE_POLICY) is not True):
                    raise StaleDecisionResponse("The proposed NPC plan's first step is no longer feasible.")
                social_response_review = (
                    "social_request_id" in scheduled.payload
                    or proposed.social_response_request_id is not None
                )
                response_goal_ids = set()
                if proposed.social_response_request_id is not None:
                    response_goal_ids = set(npc_social_response_goal_ids(
                        state, request.actor_id,
                        proposed.social_response_request_id,
                        proposed.social_response_revision,
                    ))
                for old in state.npc_plans:
                    replace_due_response_retry = (
                        social_response_review
                        and bool(response_goal_ids.intersection(old.goal_ids))
                        and old.status == "blocked"
                        and old.next_review_tick is not None
                        and old.next_review_tick <= state.current_tick
                    )
                    if (old.actor_id == request.actor_id and old.status == "blocked"
                            and (not social_response_review or replace_due_response_retry)):
                        cancelled = old.model_copy(update={
                            "revision": old.revision + 1, "status": "cancelled", "updated_tick": state.current_tick,
                            "next_review_tick": None, "active_execution": None,
                            "reason": "Replaced by a newly reviewed NPC plan.",
                        })
                        events.append(NpcPlanRevisedEvent(
                            event_id=npc_plan_event_id(context.command_id, context.ruleset_version, "revised", old.plan_id, cancelled.revision),
                            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                            actor_id=old.actor_id, ruleset_version=context.ruleset_version,
                            expected_revision=old.revision, plan=cancelled,
                        ))
                events.append(NpcPlanCreatedEvent(
                    event_id=npc_plan_event_id(context.command_id, context.ruleset_version, "created", proposed.plan_id, 1),
                    world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
                    actor_id=proposed.actor_id, ruleset_version=context.ruleset_version, plan=proposed,
                ))
        events.append(NpcPlanReviewResolvedEvent(
            event_id=npc_plan_review_event_id(context.command_id, context.ruleset_version, scheduled.id, scheduled.revision),
            world_id=context.world_id, branch_id=context.branch_id, command_id=context.command_id,
            ruleset_version=context.ruleset_version, scheduled_event_id=scheduled.id,
            expected_schedule_revision=scheduled.revision, actor_id=request.actor_id,
            at_tick=state.current_tick, decision_request_id=request.request_id,
            based_on_state_version=context.state_version, source=source, outcome=outcome,
            plan_id=proposed.plan_id if proposed is not None else None,
            promise_choice=response.promise_choice if response is not None else None,
            declined_goal_id=declined_goal_id,
            decline_reason=decline_reason,
            model_call_id=str(call_id) if call_id is not None else None,
            reason=reason,
            decision_note=(response.npc_planning_defer_reason if response is not None else None),
            opportunity_candidate_count=(
                opportunity_candidate_count if opportunity_candidate_count is not None
                else len(generated_goals) if npc_review_dispatch_enabled(state) else None
            ),
            retryable_failure=retryable_social_failure,
        ))
        scratch = state
        for event in events:
            scratch = apply_event(scratch, event)
        resolution = RuleResolution(
            events=events, elapsed_ticks=0, ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(status="succeeded", code="npc_plan_review_resolved", message="An NPC planning review was recorded."),
        )
        return self._resolved(
            state, context, resolution, outcome="advanced" if continuation is not None else "completed",
            boundary="npc_plan_review_resolved", interruption=None, continuation=continuation,
            accepted_decisions=(response,) if response is not None else (),
        )
