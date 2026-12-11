"""Boundaries."""

from __future__ import annotations

from uuid import UUID
from world_engine.domain import WorldState
from world_engine.domain.world_constraints import collect_upcoming_commitments
from world_engine.domain.components import NeedPressureComponent, NeedsComponent
from world_engine.domain.needs import need_rates_per_day, next_need_threshold_tick
from world_engine.domain.npc_goal_completion import npc_goal_fulfillment_allows_continuation
from world_engine.domain.npc_plans import NpcTimedExecution
from world_engine.domain.npc_plan_review import NPC_NO_SAME_PLAN_RETRY_POLICY
from ..contracts import (
    DecisionOption,
    DecisionRequest,
    Interruption,
    LongActionPlan,
    SimulationPlan,
    SimulationContext,
)
from ..npc_meeting_attendance import next_npc_meeting_attendance_boundary
from .shared import StaleDecisionResponse, _PHASE_ORDER

class BoundariesHandlers:
    def _next_external_boundary(
        self,
        state: WorldState,
        horizon: int,
        *,
        actor_id: UUID | None = None,
        externally_controlled_actor_ids: frozenset[UUID] = frozenset(),
        deferred_travel_schedule_id: UUID | None = None,
        include_meeting_start: bool = False,
        include_player_commitments: bool = False,
        include_current_commitments: bool = False,
    ):
        # (tick, phase rank, negative priority, type rank, stable id, schedule id, subject id)
        candidates: list[tuple[int, int, int, int, str, UUID | None, UUID | None]] = []
        if include_meeting_start:
            meeting_start = next_npc_meeting_attendance_boundary(
                state, horizon, externally_controlled_actor_ids=externally_controlled_actor_ids,
            )
            if meeting_start is not None:
                candidates.append((meeting_start, 2 * max(_PHASE_ORDER.values()) + 3,
                                   0, 5, "npc-meeting-start", None, None))
        if include_player_commitments and actor_id is not None and actor_id == state.player_id:
            for commitment in collect_upcoming_commitments(
                state, actor_id, limit=64, include_current=include_current_commitments,
            ):
                due_tick = int(commitment["due_tick"])
                if due_tick <= horizon:
                    commitment_id = UUID(str(commitment["commitment_id"]))
                    candidates.append((
                        due_tick, -1, 0, 6, str(commitment_id), commitment_id, actor_id,
                    ))
        for npc_plan in state.npc_plans:
            if npc_plan.status not in {"ready", "running", "blocked"} or npc_plan.next_review_tick is None:
                continue
            if npc_plan.status == "blocked" and state.metadata.get(NPC_NO_SAME_PLAN_RETRY_POLICY) is True:
                # A failed plan is evidence for the next review, not an
                # instruction to rerun the same step at a later tick.
                continue
            due_tick = npc_plan.next_review_tick
            actor = state.entities.get(npc_plan.actor_id)
            if actor is None or actor.status != "active":
                due_tick = state.current_tick
            if (
                isinstance(npc_plan.active_execution, NpcTimedExecution)
                and npc_plan.actor_id in externally_controlled_actor_ids
            ):
                due_tick = state.current_tick
            for goal in state.goals:
                if goal.id not in npc_plan.goal_ids:
                    continue
                if npc_goal_fulfillment_allows_continuation(state, goal):
                    continue
                if goal.status not in {"active", "succeeded"}:
                    due_tick = state.current_tick
                elif goal.deadline is not None and goal.deadline < 2**63 - 1:
                    due_tick = min(due_tick, goal.deadline + 1)
            boundary_tick = max(state.current_tick, due_tick)
            if boundary_tick <= horizon:
                # Registered NPC planning/execution runs after the existing
                # world-boundary phases, so a due maintenance barrier cannot
                # be mistaken for a failed NPC action. No clock is advanced.
                candidates.append((boundary_tick, 2 * max(_PHASE_ORDER.values()) + 2, 0, 4, str(npc_plan.plan_id), npc_plan.plan_id, npc_plan.actor_id))
        for event in state.scheduled_events:
            if event.id == deferred_travel_schedule_id and event.due_tick > state.current_tick:
                continue
            boundary_tick = max(state.current_tick, event.due_tick)
            if event.status == "queued" and boundary_tick <= horizon:
                reason = "scheduled_decision_requires_resolution" if event.phase == "decision" else "scheduled_event_requires_registered_handler"
                phase_rank = (2 * max(_PHASE_ORDER.values()) + 1
                              if event.handler_id == "npc.goal_review" else 2 * _PHASE_ORDER[event.phase])
                candidates.append(
                    (boundary_tick, phase_rank, -event.priority, 0, str(event.id), event.id, None)
                )
        for entity in state.entities.values():
            if entity.kind not in {"character", "person"} or entity.status in {"dead", "retired"}:
                continue
            life = entity.components.get("life")
            if not isinstance(life, dict) or life.get("lifespan_ticks") is None:
                continue
            expiry_tick = int(life["birth_tick"]) + int(life["lifespan_ticks"])
            boundary_tick = max(state.current_tick, expiry_tick)
            if boundary_tick <= horizon:
                # Lifespan closure is a resolution-phase event. Scheduled
                # environment, delivery, decision, and higher/equal-priority
                # resolution phases get their deterministic turn first.
                candidates.append((boundary_tick, 2 * _PHASE_ORDER["resolution"], 0, 1, str(entity.id), None, entity.id))
        if actor_id is not None:
            care_tick = self.agent_policy.next_background_self_care_boundary(
                state,
                exclude_actor_ids=frozenset({actor_id}),
            )
            if care_tick is not None and state.current_tick < care_tick <= horizon:
                candidates.append(
                    (care_tick, 2 * _PHASE_ORDER["resolution"], 0, 2, "background-self-care", None, None)
                )
        background_boundary_method = getattr(self.rule_engine, "next_background_boundary", None)
        if callable(background_boundary_method):
            background_tick = background_boundary_method(
                state, actor_id=actor_id, include_actor=actor_id is None,
            )
            # Long actions stop at future NPC deprivation ticks. World advance
            # lets the closed-form routine event detect interior stock failure
            # and retains only already-due damage cleanup as an external gate.
            should_include_background = (
                background_tick is not None
                and (
                    background_tick <= state.current_tick
                    or actor_id is not None and background_tick <= horizon
                )
            )
            if should_include_background:
                candidates.append(
                    (
                        background_tick,
                        2 * _PHASE_ORDER["resolution"],
                        0,
                        3,
                        "background-deprivation",
                        None,
                        None,
                    )
                )
        if not candidates:
            return None
        tick, _phase, _priority, kind_order, _stable, reference, subject = min(candidates)
        if kind_order == 4:
            reason = "npc_plan_due"
        elif kind_order == 5:
            reason = "npc_meeting_start"
        elif kind_order == 6:
            reason = "player_commitment_boundary"
        elif kind_order == 2:
            reason = "background_self_care_boundary"
        elif kind_order == 3:
            reason = "background_deprivation_pending" if tick <= state.current_tick else "background_deprivation_boundary"
        elif kind_order == 1:
            reason = "life_expiry_requires_death_and_succession_rules"
        else:
            reason = (
            "scheduled_decision_requires_resolution"
            if next(event for event in state.scheduled_events if event.id == reference).phase == "decision"
            else "scheduled_event_requires_registered_handler"
            )
        return tick, reason, reference, subject

    def _player_commitment_conflict_gate(self, state, plan: LongActionPlan, context: SimulationContext):
        actor_id = plan.actor_id
        due_items = [
            item for item in collect_upcoming_commitments(
                state, actor_id, limit=64, include_current=True,
            )
            if int(item["due_tick"]) == state.current_tick
        ]
        if not due_items:
            return self._empty(
                state, context, outcome="rule_required", reason="commitment_boundary_unavailable",
                interruption=Interruption(
                    kind="rule_required", tick=state.current_tick,
                    reason_code="commitment_boundary_unavailable", subject_id=actor_id,
                ),
            )
        request_id = self._event_id(
            context, state.current_tick,
            "player-commitment-conflict:" + ":".join(
                sorted(str(item["commitment_id"]) for item in due_items)
            ),
        )
        commitment_lines = "; ".join(
            f"{item['kind']}，{item['counterparty_name']}：{item['summary']}"
            for item in due_items
        )
        commitment_details = commitment_lines[:650]
        action_label = {"wait": "等待", "rest": "休息", "study": "学习"}.get(plan.activity, plan.activity)
        started_tick = plan.started_tick if plan.started_tick is not None else state.current_tick
        authorized_days = round((plan.target_tick - started_tick) / max(1, state.calendar.day_seconds), 1)
        remaining_days = round((plan.target_tick - state.current_tick) / max(1, state.calendar.day_seconds), 1)
        preference = plan.commitment_conflict_preference
        preference_context = (
            "玩家明确授权遇到约定后继续原行动；模型建议不能改为暂停。"
            if preference == "allow_miss"
            else "玩家已选择在约定边界提醒并暂停；模型建议不能放行。"
            if preference == "remind"
            else "玩家没有授权错过约定；默认保护玩家选择权，在边界提醒并暂停。"
        )
        request = DecisionRequest(
            request_id=request_id,
            kind="player.commitment_conflict",
            actor_id=actor_id,
            at_tick=state.current_tick,
            state_version=context.state_version,
            title=(
                f"{preference_context} 玩家此前授权{action_label}约 {authorized_days} 天（边界后还剩约 {remaining_days} 天）；"
                f"当前世界时刻 {state.current_tick} 遇到已登记约定："
                f"{due_items[0]['summary']}"
            )[:240],
            reason_code="player_commitment_due",
            options=(
                DecisionOption(
                    option_id="settle_commitment_interrupt",
                    label="在此停下，先处理约定",
                    effect_summary=(
                        "在当前精确世界时刻暂停原长行动；不推进到约定之后，也不替玩家履约。"
                    ),
                ),
                DecisionOption(
                    option_id="settle_commitment_proceed",
                    label="继续原计划",
                    effect_summary=(
                        "允许原长行动越过此节点；之后只按已记录事件和实际发生的出席、交付或逾期事实结算。"
                        f"当前约定：{commitment_details}"
                        "不预先捏造违约、关系变化或回响后果。"
                    ),
                ),
            ),
            evidence_ids=tuple(UUID(str(item["commitment_id"])) for item in due_items),
        )
        response = self._matching_response(context, request)
        if response is None:
            return self._empty(
                state, context, outcome="decision_required", reason=request.reason_code,
                interruption=Interruption(
                    kind="decision_required", tick=state.current_tick,
                    reason_code=request.reason_code, subject_id=actor_id,
                    reference_id=request.request_id,
                ),
                decision_requests=(request,),
            )
        if response.source != "model":
            raise StaleDecisionResponse("A player commitment boundary requires its model-owned decision.")
        if response.option_id not in {"settle_commitment_interrupt", "settle_commitment_proceed"}:
            raise StaleDecisionResponse("The commitment response does not match its model-owned options.")
        if plan.commitment_conflict_preference != "allow_miss":
            return self._empty(
                state, context, outcome="stopped", reason="known_commitment_interrupt",
                interruption=Interruption(
                    kind="boundary", tick=state.current_tick,
                    reason_code="known_commitment_interrupt", subject_id=actor_id,
                ),
                accepted_decisions=(response,),
            )
        resumed_context = context.model_copy(update={
            "decision_responses": (),
            "handled_commitment_ticks": context.handled_commitment_ticks | {state.current_tick},
        })
        resumed = self.plan_window(state, plan, resumed_context)
        return resumed.model_copy(update={
            "accepted_decisions": (*resumed.accepted_decisions, response),
        })

    @staticmethod
    def _player_commitment_guard_enabled(state, plan: LongActionPlan, context: SimulationContext) -> bool:
        started_tick = plan.started_tick if plan.started_tick is not None else state.current_tick
        if not (
            plan.actor_id == state.player_id
            and context.allow_autonomous_meeting_attendance
            and plan.activity in {"wait", "rest", "travel", "study", "work"}
            and plan.target_tick - started_tick > max(1, state.calendar.day_seconds)
        ):
            return False
        # Older travel/work plans did not ask for commitment handling. Only
        # explicit preferences opt those activities into the boundary gate;
        # passive actions keep the protect-the-player default.
        if plan.activity in {"travel", "work"} and plan.commitment_conflict_preference is None:
            return False
        # A recurring work shift is atomic while it is being performed. A
        # commitment can interrupt at its start or end, but never split an
        # active shift in the middle.
        if plan.activity == "work" and any(
            row.actor_id == plan.actor_id
            and row.starts_at_tick < state.current_tick < row.ends_at_tick
            for row in state.npc_attendance
        ):
            return False
        return True

    def _next_actor_self_care_boundary(
        self,
        state: WorldState,
        actor_id: UUID,
        *,
        food_available: bool,
        water_available: bool,
    ) -> int | None:
        """Find when the focal actor's stocked food or water becomes policy-critical."""

        actor = state.entities.get(actor_id)
        if actor is None:
            return None
        raw_needs = actor.components.get("needs")
        if raw_needs is None:
            return None
        needs = NeedsComponent.model_validate(raw_needs)
        raw_pressure = actor.components.get("need_pressure")
        pressure = NeedPressureComponent.model_validate(raw_pressure) if raw_pressure is not None else None
        rates = need_rates_per_day(pressure)
        eat_threshold = int(getattr(self.agent_policy, "eat_when_below", 25))
        candidates: list[int] = []
        if needs.food is not None and food_available:
            food_tick = next_need_threshold_tick(
                needs.food,
                threshold=min(eat_threshold, needs.food.critical_below),
                rate_per_day=rates["food"],
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
            )
            if food_tick > state.current_tick:
                candidates.append(food_tick)
        if needs.water is not None and water_available:
            water_tick = next_need_threshold_tick(
                needs.water,
                threshold=min(eat_threshold, needs.water.critical_below),
                rate_per_day=rates["water"],
                from_tick=state.current_tick,
                day_seconds=state.calendar.day_seconds,
            )
            if water_tick > state.current_tick:
                candidates.append(water_tick)
        return min(candidates) if candidates else None

    @staticmethod
    def _expiring_actors(state: WorldState, tick: int) -> tuple[UUID, ...]:
        matches: list[UUID] = []
        for entity in state.entities.values():
            if entity.kind not in {"character", "person"} or entity.status in {"dead", "retired"}:
                continue
            life = entity.components.get("life")
            if not isinstance(life, dict) or life.get("lifespan_ticks") is None:
                continue
            if int(life["birth_tick"]) + int(life["lifespan_ticks"]) <= tick:
                matches.append(entity.id)
        return tuple(sorted(matches, key=str))

    @staticmethod
    def _population_revision(state: WorldState, actor) -> int | None:
        life = actor.components.get("life")
        if not isinstance(life, dict) or life.get("population_group_id") is None:
            return None
        group_id = UUID(str(life["population_group_id"]))
        group = state.entities.get(group_id)
        if group is None:
            return None
        population = group.components.get("population")
        return int(population["revision"]) if isinstance(population, dict) else None

    @staticmethod
    def _continuation(plan: SimulationPlan, current_tick: int) -> SimulationPlan:
        return plan.model_copy(
            update={"started_tick": current_tick if plan.started_tick is None else plan.started_tick}
        )
