"""Governance."""

from __future__ import annotations

from uuid import UUID
from world_engine.domain import WorldState
from world_engine.domain.components import GovernanceComponent
from world_engine.rules.contracts import RuleOutcome, RuleResolution
from ..contracts import (
    DecisionOption,
    DecisionRequest,
    GovernanceDecisionTarget,
    SimulationPlan,
    SimulationContext,
    SimulationResolution,
)
from .shared import StaleDecisionResponse

class GovernanceHandlers:
    def resolve_autonomous_vacancy(
        self, state: WorldState, plan: SimulationPlan, context: SimulationContext,
    ) -> SimulationResolution | None:
        if not context.allow_autonomous_vacancy:
            return None
        from ..autonomous_vacancy import VacancyNomination, VacancyVote, next_autonomous_vacancy_step, resolve_autonomous_vacancy_step

        step = next_autonomous_vacancy_step(state, context)
        if step is None:
            return None
        response = None
        if isinstance(step, (VacancyNomination, VacancyVote)):
            request = step.request
            response = self._matching_response(context, request)
            if response is None:
                return self._decision_gate(state, context, request, continuation=plan)
            if response.source != "model" or response.option_id not in {option.option_id for option in request.options}:
                raise StaleDecisionResponse("Autonomous vacancy response must match its offered NPC options.")
            events = resolve_autonomous_vacancy_step(state, context, step, response.option_id)
        else:
            self._reject_unconsumed_decisions(context)
            events = (step,)
        resolution = RuleResolution(
            events=list(events), elapsed_ticks=0, ruleset_version=context.ruleset_version,
            outcome=RuleOutcome(status="succeeded", code="autonomous_vacancy_processed",
                                message="The registered vacancy proceeding advanced."),
        )
        self._validate_rule_batch(state, resolution)
        return self._resolved(
            state, context, resolution, outcome="advanced", boundary="autonomous_vacancy_processed",
            interruption=None, continuation=plan, accepted_decisions=(response,) if response is not None else (),
        )

    def _pending_succession_request(self, state: WorldState, context: SimulationContext) -> DecisionRequest | None:
        for organization in sorted(state.entities.values(), key=lambda entity: str(entity.id)):
            raw = organization.components.get("governance")
            if raw is None:
                continue
            governance = GovernanceComponent.model_validate(raw)
            dead_leader = governance.leader_id is not None and self._is_terminal(state, governance.leader_id)
            dead_office = next(
                (
                    office for office in sorted(governance.offices, key=lambda item: item.office_id)
                    if office.holder_id is not None and self._is_terminal(state, office.holder_id)
                ),
                None,
            )
            if not dead_leader and dead_office is None:
                continue
            slot = "leader" if dead_leader else f"office_{dead_office.office_id}"
            dead_holder = governance.leader_id if dead_leader else dead_office.holder_id
            active_members = [
                member_id for member_id in governance.members
                if member_id != dead_holder and not self._is_terminal(state, member_id)
            ]
            user_owned = self._player_has_succession_authority(state, governance, active_members)
            from world_engine.domain.autonomous_vacancy import AUTONOMOUS_VACANCY_BALLOT_AUTHORITY

            charter_requires_ballot = (
                dead_leader and governance.succession_policy in {"election", "council"}
                and AUTONOMOUS_VACANCY_BALLOT_AUTHORITY in governance.authority_tags
            )
            if charter_requires_ballot:
                # The administrative clearance creates a vacancy. The election
                # is a separate proceeding with its own electorate and votes.
                user_owned = False
                active_members = []
            if user_owned or governance.succession_policy == "none":
                # Player choices must not reveal unknown hidden members. Keep
                # the legacy candidate snapshot for the leave-only `none`
                # policy until that case receives a separate contract change.
                known_member_ids = self._known_member_ids(state, state.player_id)
                active_members = [
                    member_id for member_id in active_members
                    if state.entities[member_id].components.get("hidden") is not True
                    or member_id in known_member_ids
                ]
            active_members.sort(key=lambda value: (state.entities[value].name or "", str(value)))
            request_id = self._event_id(context, state.current_tick, f"succession:{organization.id}:{slot}:{dead_holder}")
            decision_target = GovernanceDecisionTarget(
                organization_id=organization.id,
                slot="leader" if dead_leader else "office",
                office_id=None if dead_leader else dead_office.office_id,
                predecessor_id=dead_holder,
                decision_basis=governance.succession_policy,
                expected_governance_revision=governance.revision,
                candidate_ids=tuple(active_members[:63]),
            )
            options: list[DecisionOption] = []
            if governance.succession_policy != "none":
                for index, member_id in enumerate(decision_target.candidate_ids, start=1):
                    name = state.entities[member_id].name or f"member {index}"
                    options.append(
                        DecisionOption(
                            option_id=f"{slot}_candidate_{index}",
                            label=f"Appoint {name}",
                        )
                    )
            options.append(DecisionOption(option_id="leave_vacant", label="Leave the leadership slot vacant"))
            slot_title = "leadership" if dead_leader else dead_office.title
            return DecisionRequest(
                request_id=request_id,
                kind="organization.succession",
                decision_owner="user" if user_owned else "model",
                causal_subject_id=dead_holder,
                resolution_target=decision_target,
                actor_id=None,
                at_tick=state.current_tick,
                state_version=context.state_version,
                title=(
                    "Choose an eligible leader for your organization"
                    if user_owned
                    else f"Resolve {slot_title} succession for {organization.name or organization.kind}"
                ),
                reason_code="dead_office_holder_requires_succession",
                options=tuple(options),
                evidence_ids=() if user_owned else tuple(value for value in (organization.id, dead_holder) if value is not None),
            )
        return None

    @staticmethod
    def _player_has_succession_authority(state, governance, active_members: list[UUID]) -> bool:
        player_id = state.player_id
        if player_id is None or player_id not in active_members:
            return False
        if governance.succession_policy in {"election", "council"}:
            return True
        decision_authorities = {
            "authority.appoint",
            "authority.succession.decide",
            "governance.succession.decide",
        }
        return any(
            office.holder_id == player_id
            and bool(decision_authorities.intersection(office.authority))
            for office in governance.offices
        )

    @staticmethod
    def _known_member_ids(state, player_id: UUID | None) -> set[UUID]:
        if player_id is None:
            return set()
        from world_engine.agents.knowledge import build_agent_knowledge

        knowledge = build_agent_knowledge(state, player_id)
        return {
            record.subject_id
            for record in knowledge.known_records
            if record.subject_id is not None
        }

    @staticmethod
    def _is_terminal(state: WorldState, entity_id: UUID) -> bool:
        entity = state.entities.get(entity_id)
        return entity is None or entity.status in {"dead", "retired"}
