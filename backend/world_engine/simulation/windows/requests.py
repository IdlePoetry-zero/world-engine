"""Requests."""

from __future__ import annotations

from uuid import UUID
from world_engine.domain import GovernanceSuccessionEvent, WorldState
from world_engine.domain.ambient_events import AMBIENT_EVENT_HANDLER, AMBIENT_EVENT_VERSION
from world_engine.domain.macro_evolution import MACRO_EVOLUTION_BEAT_HANDLER, MACRO_EVOLUTION_BEAT_VERSION
from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER, LIVING_NPC_BEAT_VERSION
from world_engine.domain.components import (
    GovernanceComponent,
    InventoryComponent,
    leadership_office_ids_held_by,
)
from world_engine.domain.reducers import apply_event
from world_engine.rules.contracts import RuleOutcome, RuleResolution
from ..contracts import (
    DecisionOption,
    DecisionRequest,
    DecisionResponse,
    Interruption,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
)
from .shared import StaleDecisionResponse

class RequestsHandlers:
    def _resolve_succession_decision(
        self,
        state: WorldState,
        context: SimulationContext,
        request: DecisionRequest,
        response: DecisionResponse,
        continuation: SimulationPlan | None,
    ) -> SimulationResolution:
        target = request.resolution_target
        if target is None or request.causal_subject_id != target.predecessor_id:
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason="succession_target_unavailable",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code="succession_target_unavailable", reference_id=request.request_id,
                ),
            )
        source_death_event_id = context.causal_death_event_ids.get(target.predecessor_id)
        if source_death_event_id is None:
            return self._empty(
                state,
                context,
                outcome="rule_required",
                reason="succession_cause_event_unavailable",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code="succession_cause_event_unavailable", reference_id=request.request_id,
                ),
            )

        successor_id: UUID | None
        if response.option_id == "leave_vacant":
            successor_id = None
            event_option_id = "leave_vacant"
        else:
            prefix = "leader_candidate_" if target.slot == "leader" else f"office_{target.office_id}_candidate_"
            if not response.option_id.startswith(prefix):
                raise StaleDecisionResponse("Succession option does not belong to the recorded slot.")
            try:
                candidate_index = int(response.option_id[len(prefix):]) - 1
            except ValueError as exc:
                raise StaleDecisionResponse("Succession option has an invalid candidate index.") from exc
            if not 0 <= candidate_index < len(target.candidate_ids):
                raise StaleDecisionResponse("Succession option candidate is no longer eligible.")
            successor_id = target.candidate_ids[candidate_index]
            successor = state.entities.get(successor_id)
            if successor is None or successor.status in {"dead", "retired"}:
                raise StaleDecisionResponse("Succession candidate is no longer active.")
            event_option_id = (
                f"leader_holder_{successor_id.hex}"
                if target.slot == "leader"
                else f"office_{target.office_id}_holder_{successor_id.hex}"
            )

        linked_offices = None
        if target.slot == "leader":
            governance = GovernanceComponent.model_validate(state.entities[target.organization_id].components["governance"])
            linked_offices = leadership_office_ids_held_by(governance.offices, target.predecessor_id)
        event = GovernanceSuccessionEvent(
            event_id=self._event_id(
                context, state.current_tick,
                f"governance-succession:{request.request_id}:{response.option_id}",
            ),
            organization_id=target.organization_id,
            slot=target.slot,
            office_id=target.office_id,
            predecessor_id=target.predecessor_id,
            successor_id=successor_id,
            expected_governance_revision=target.expected_governance_revision,
            decision_basis=target.decision_basis,
            decision_request_id=request.request_id,
            decision_option_id=event_option_id,
            source_death_event_id=source_death_event_id,
            evidence_refs=[
                source_death_event_id,
                request.request_id,
                target.organization_id,
                target.predecessor_id,
            ],
            rationale=response.explanation,
            linked_leadership_office_ids=linked_offices,
        )
        resolution = RuleResolution(
            events=[event],
            outcome=RuleOutcome(
                status="succeeded",
                code="succession_resolved",
                message="The policy-bound leadership choice was recorded.",
                details={"organization_id": str(target.organization_id), "slot": target.slot},
            ),
            elapsed_ticks=0,
            ruleset_version=context.ruleset_version,
        )
        # This decision event is built here rather than by RuleEngine, so apply
        # it once before returning the proposal. Storage validates it on commit.
        apply_event(state, event)
        return self._resolved(
            state,
            context,
            resolution,
            outcome="advanced" if continuation is not None else "completed",
            boundary="succession_resolved",
            interruption=None,
            continuation=self._continuation(continuation, state.current_tick) if continuation is not None else None,
            accepted_decisions=(response,),
        )

    @staticmethod
    def _matching_response(context: SimulationContext, request: DecisionRequest) -> DecisionResponse | None:
        if not context.decision_responses:
            return None
        if len(context.decision_responses) != 1:
            raise StaleDecisionResponse("Only one fresh response may resolve a simulation decision boundary.")
        response = context.decision_responses[0]
        if response.state_version != context.state_version or response.at_tick != request.at_tick or response.request_id != request.request_id:
            raise StaleDecisionResponse("Decision response was generated for a different request, state version, or tick.")
        return response

    def _reject_unconsumed_decisions(self, context: SimulationContext) -> None:
        if context.decision_responses:
            raise StaleDecisionResponse("No pending decision request matches the supplied response.")

    def _goal_conflict_request(self, state, context, actor_id, goal_ids):
        goals = {goal.id: goal for goal in state.goals}
        return DecisionRequest(
            request_id=self._event_id(context, state.current_tick, f"goal-conflict:{actor_id}"),
            kind="npc.goal_conflict",
            actor_id=actor_id,
            at_tick=state.current_tick,
            state_version=context.state_version,
            title="Choose which equally important goal to pursue",
            reason_code="equal_top_priority_goals",
            options=tuple(
                DecisionOption(option_id=f"goal_{goal_id.hex}", label=goals[goal_id].title)
                for goal_id in goal_ids if goal_id in goals
            ),
            evidence_ids=goal_ids,
        )

    def _scheduled_decision_request(self, state, context, scheduled):
        if (scheduled.handler_id, scheduled.handler_version) == (AMBIENT_EVENT_HANDLER, AMBIENT_EVENT_VERSION):
            request_id = self._event_id(context, state.current_tick, f"ambient-proposal:{scheduled.id}")
            return DecisionRequest(
                request_id=request_id, kind=AMBIENT_EVENT_HANDLER, causal_subject_id=scheduled.id,
                at_tick=state.current_tick, state_version=context.state_version,
                title="Review a regional event opportunity", reason_code="ambient_event_due",
                options=(DecisionOption(option_id="ambient", label="Propose a compatible world situation"),),
                evidence_ids=(scheduled.id,),
            )
        if (scheduled.handler_id, scheduled.handler_version) == (LIVING_NPC_BEAT_HANDLER, LIVING_NPC_BEAT_VERSION):
            actor_id = UUID(str(scheduled.payload["actor_id"]))
            request_id = self._event_id(context, state.current_tick, f"living-npc-beat:{scheduled.id}")
            return DecisionRequest(
                request_id=request_id, kind=LIVING_NPC_BEAT_HANDLER, actor_id=actor_id,
                causal_subject_id=scheduled.id, at_tick=state.current_tick, state_version=context.state_version,
                title="Spotlight key NPC autonomous living beat", reason_code="living_npc_beat_due",
                options=(DecisionOption(option_id="living_npc", label="Propose a freeform NPC or group action"),),
                evidence_ids=(scheduled.id, actor_id),
            )
        if (scheduled.handler_id, scheduled.handler_version) == (MACRO_EVOLUTION_BEAT_HANDLER, MACRO_EVOLUTION_BEAT_VERSION):
            region_id = UUID(str(scheduled.payload["region_id"]))
            request_id = self._event_id(context, state.current_tick, f"macro-evolution-beat:{scheduled.id}")
            return DecisionRequest(
                request_id=request_id, kind=MACRO_EVOLUTION_BEAT_HANDLER,
                causal_subject_id=scheduled.id, at_tick=state.current_tick, state_version=context.state_version,
                title="Monthly regional macro evolution assessment", reason_code="macro_evolution_beat_due",
                options=(DecisionOption(option_id="macro_evolution", label="Evaluate regional clocks and scars"),),
                evidence_ids=(scheduled.id, region_id),
            )
        if scheduled.handler_id == "npc.goal_review":
            from world_engine.domain.npc_plan_review import (
                npc_plan_review_request_id, validate_npc_plan_review_schedule,
            )
            actor_id = validate_npc_plan_review_schedule(state, scheduled, context.world_id, require_eligible=False)
            return DecisionRequest(
                request_id=npc_plan_review_request_id(context.command_id, context.ruleset_version, scheduled),
                kind="npc.plan_review", actor_id=actor_id, causal_subject_id=scheduled.id,
                at_tick=state.current_tick, state_version=context.state_version,
                title="Review an NPC's next plan", reason_code="npc_plan_review_due",
                options=(DecisionOption(option_id="plan", label="Propose the NPC's next plan"),),
                evidence_ids=(scheduled.id,),
            )
        payload = scheduled.payload
        raw_options = payload.get("decision_options", []) if isinstance(payload, dict) else []
        options: list[DecisionOption] = []
        if isinstance(raw_options, list):
            for item in raw_options[:64]:
                if not isinstance(item, dict):
                    continue
                try:
                    options.append(DecisionOption.model_validate(item))
                except Exception:
                    continue
        actor_raw = payload.get("actor_id") if isinstance(payload, dict) else None
        try:
            actor_id = UUID(str(actor_raw)) if actor_raw is not None else None
        except ValueError:
            actor_id = None
        title = payload.get("title") if isinstance(payload, dict) else None
        return DecisionRequest(
            request_id=self._event_id(context, state.current_tick, f"scheduled-decision:{scheduled.id}"),
            kind="scheduled." + scheduled.handler_id.replace("_", "."),
            actor_id=actor_id,
            at_tick=state.current_tick,
            state_version=context.state_version,
            title=title if isinstance(title, str) and title.strip() else f"Resolve scheduled decision: {scheduled.handler_id}",
            reason_code="scheduled_decision_due",
            options=tuple(options),
            evidence_ids=(scheduled.id,),
        )

    def _food_shortage_request(self, state, context, actor_id):
        return DecisionRequest(
            request_id=self._event_id(context, state.current_tick, f"food-shortage:{actor_id}"),
            kind="npc.survival.food_shortage",
            actor_id=actor_id,
            at_tick=state.current_tick,
            state_version=context.state_version,
            title="Food need is critical and no owned food stock is available",
            reason_code="critical_food_need_without_inventory",
            options=(
                DecisionOption(option_id="seek_food", label="Seek a lawful food source"),
                DecisionOption(option_id="request_help", label="Ask a known contact for help"),
                DecisionOption(option_id="reduce_activity", label="Stop and conserve energy"),
            ),
        )

    def _food_resource(self, state: WorldState) -> str | None:
        roles = state.metadata.get("resource_roles")
        return str(roles.get("food_resource_id")) if isinstance(roles, dict) and roles.get("food_resource_id") else None

    @staticmethod
    def _water_resource(state: WorldState) -> str | None:
        roles = state.metadata.get("resource_roles")
        return str(roles.get("water_resource_id")) if isinstance(roles, dict) and roles.get("water_resource_id") else None

    @staticmethod
    def _food_stock_accounts(state: WorldState, actor_id: UUID, resource_id: str | None) -> tuple[UUID, ...]:
        if resource_id is None:
            return ()
        actor = state.entities[actor_id]
        raw_inventory = actor.components.get("inventory")
        if not isinstance(raw_inventory, dict):
            return ()
        from world_engine.domain.components import InventoryComponent

        inventory = InventoryComponent.model_validate(raw_inventory)
        account_ids: list[UUID] = []
        for lot in inventory.lots:
            account = state.resources.get(lot.account_id)
            if (
                lot.resource_id == resource_id
                and account is not None
                and account.owner_id == actor_id
                and account.resource_id == resource_id
                and account.balance > 0
                and (lot.expiry_tick is None or lot.expiry_tick > state.current_tick)
            ):
                account_ids.append(lot.account_id)
        return tuple(sorted(set(account_ids), key=str))
