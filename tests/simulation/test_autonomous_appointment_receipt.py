from __future__ import annotations

import asyncio
import json
from io import BytesIO
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from world_engine.adapters.models import RoleTask
from world_engine.application.backups import BackupApplication
from world_engine.application.model_decisions import invoke_npc_planning
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.components import (
    DailyRoutineComponent,
    DailyRoutineWindow,
    GoalCondition,
    SkillsComponent,
    SkillValue,
    TreasuryComponent,
)
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import AccessScope, NewWorld, ResourceAccount, WorldEntity, WorldState
from world_engine.domain.npc_goal_completion import NPC_GOAL_CHOICE_IGNITION_POLICY
from world_engine.domain.npc_plan_review import build_npc_plan_review_schedule
from world_engine.domain.npc_personal_initiative import NPC_PERSONAL_INITIATIVE_POLICY
from world_engine.domain.npc_attendance_events import NpcAttendanceSettledEvent, NpcAttendanceStartedEvent
from world_engine.domain.occupation_events import OccupationAppointedEvent
from world_engine.domain.occupations import OccupationSkillRequirement, WorkPosting
from world_engine.domain.reducers import state_hash
from world_engine.domain.work_shift import WorkShiftTerms
from world_engine.simulation import WorldAdvancePlan
from world_engine.simulation.npc_plan_validation import _action_command
from world_engine.storage.backup_import import WorldBackupImporter
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository
from world_engine.runtime import _invoke_worker_model_decision


def _employment_world():
    world_id = uuid4()
    place_id, actor_id, employer_id, posting_id = (uuid4() for _ in range(4))
    actor_account_id, employer_account_id = uuid4(), uuid4()
    place = WorldEntity(id=place_id, kind="place", name="Workshop")
    routine = DailyRoutineComponent(windows=[DailyRoutineWindow(
        window_id=uuid4(),
        start_second=8 * 3600,
        duration_seconds=4 * 3600,
        activity="work",
        place_id=place_id,
    )]).model_dump(mode="json")
    skills = SkillsComponent(skills={"skill.craft": SkillValue(level=5)}).model_dump(mode="json")
    actor = WorldEntity(
        id=actor_id,
        kind="character",
        name="Rin",
        location_id=place_id,
        components={"daily_routine": routine, "skills": skills},
    )
    employer = WorldEntity(
        id=employer_id,
        kind="organization",
        name="Local Workshop",
        location_id=place_id,
        components={"treasury": TreasuryComponent(
            accounts={"currency.coin": employer_account_id},
        ).model_dump(mode="json")},
    )
    posting = WorkPosting(
        posting_id=posting_id,
        employer_id=employer_id,
        location_id=place_id,
        title="Workshop assistant",
        required_skill=OccupationSkillRequirement(skill_id="skill.craft", minimum_level=5),
        slots=1,
        valid_from_tick=100,
    )
    terms = WorkShiftTerms(
        posting_id=posting_id,
        duration_seconds=3600,
        resource_id="currency.coin",
        wage="10",
    )
    state = WorldState(
        current_tick=100,
        entities={place_id: place, actor_id: actor, employer_id: employer},
        resources={
            actor_account_id: ResourceAccount(
                resource_id="currency.coin", owner_id=actor_id, account_type="holder", balance="1",
            ),
            employer_account_id: ResourceAccount(
                resource_id="currency.coin", owner_id=employer_id, account_type="holder", balance="100",
            ),
        },
        work_postings=[posting],
        metadata={
            NPC_PERSONAL_INITIATIVE_POLICY: True,
            NPC_GOAL_CHOICE_IGNITION_POLICY: True,
            "work_shift_terms": [terms.model_dump(mode="json")],
        },
    )
    schedule = build_npc_plan_review_schedule(
        state, world_id, actor_id, state.current_tick, allow_goal_less=True,
    )
    state = state.model_copy(update={"scheduled_events": [schedule]})
    return world_id, actor_id, employer_id, posting_id, actor_account_id, employer_account_id, state


def test_leased_autonomous_work_application_appointment_replays_and_restores(tmp_path):
    world_id, actor_id, employer_id, posting_id, actor_account_id, employer_account_id, initial = (
        _employment_world()
    )
    branch_id = uuid4()
    source_db = Database(f"sqlite:///{(tmp_path / 'appointment.db').as_posix()}")
    restored_db = Database(f"sqlite:///{(tmp_path / 'appointment-restored.db').as_posix()}")
    streamed_db = Database(f"sqlite:///{(tmp_path / 'appointment-streamed.db').as_posix()}")
    source_db.create_schema()
    restored_db.create_schema()
    streamed_db.create_schema()
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    try:
        repository = WorldRepository(source_db)
        repository.create_world(scope, NewWorld(
            world_id=world_id,
            branch_id=branch_id,
            title="Autonomous appointment",
            ruleset_version="1.0.0",
            state=initial,
        ))
        jobs = SimulationJobs(repository)
        job = jobs.enqueue_world_advance(
            scope,
            world_id,
            branch_id,
            WorldAdvancePlan(started_tick=initial.current_tick, target_tick=12 * 3600),
            idempotency_key="autonomous-appointment",
            speed="balanced",
            depth="standard",
        )
        lease = repository.claim_job("autonomous-appointment", job_type=job.job_type, lease_seconds=180)
        assert lease is not None

        class FixedAppointmentPlanner:
            async def generate(self, _scope, model_request):
                if model_request.role_task is RoleTask.NPC_PLAN_REVIEW:
                    return SimpleNamespace(normalized_output={"verdict": "approve"})
                assert model_request.role_task is RoleTask.NPC_DECISION
                context = json.loads(model_request.messages[1].content)
                application_goal = next(
                    goal for goal in context["active_goals"]
                    if any(
                        condition.get("kind") == "npc_action_completed"
                        and condition.get("capability_id") == "world.action.take_job.v1"
                        for condition in goal.get("conditions", [])
                    )
                )
                condition = next(
                    condition for condition in application_goal["conditions"]
                    if condition.get("capability_id") == "world.action.take_job.v1"
                )
                assert condition["argument_value"] == str(posting_id)
                assert any(
                    row.get("posting_id") == str(posting_id)
                    for row in context["known_view"]["local_work_postings"]
                )
                return SimpleNamespace(normalized_output={
                    "kind": "plan",
                    "goal_ids": [application_goal["id"]],
                    "steps": [{
                        "capability_id": "world.action.take_job.v1",
                        "arguments": {"posting_id": str(posting_id)},
                    }],
                    "reason": "Apply for the visible local workshop role.",
                })

        events = []
        for _ in range(64):
            if repository.read_job(scope, job.job_id).status.value != "running":
                break
            result = jobs.advance(scope, lease)
            events.extend(result.events)
            if not result.decision_requests:
                continue
            request, = result.decision_requests
            if request.kind == "npc.reflection":
                class DeferredReflectionModel:
                    async def generate(self, _scope, model_request):
                        assert model_request.role_task is RoleTask.MEMORY_SUMMARY
                        return SimpleNamespace(normalized_output={"outlook": "defer"})

                reflection = asyncio.run(_invoke_worker_model_decision(
                    DeferredReflectionModel(),
                    repository,
                    scope,
                    lease,
                    repository.read_job(scope, job.job_id),
                    request,
                ))
                assert reflection is None
                continue
            assert request.kind == "npc.plan_review"
            assert request.actor_id == actor_id
            response = asyncio.run(invoke_npc_planning(
                FixedAppointmentPlanner(),
                repository,
                scope,
                lease,
                repository.read_job(scope, job.job_id),
                request,
            ))
            result = jobs.advance(scope, lease, model_decision=response)
            events.extend(result.events)

        assert repository.read_job(scope, job.job_id).status.value == "succeeded"
        head = repository.read_world(scope, world_id, branch_id)
        assert head.state.current_tick == 12 * 3600

        appointments = [event for event in events if isinstance(event, OccupationAppointedEvent)]
        appointment, = appointments
        assert appointment.actor_id == actor_id
        assert appointment.posting_id == posting_id
        assignment, = head.state.work_assignments
        assert assignment.actor_id == actor_id and assignment.posting_id == posting_id
        application_goal, = [
            goal for goal in head.state.goals
            if goal.owner_id == actor_id
            and any(
                condition.kind == "npc_action_completed"
                and condition.capability_id == "world.action.take_job.v1"
                and condition.argument_value == str(posting_id)
                for condition in goal.conditions
            )
        ]
        assert application_goal.status == "succeeded"

        starts = [event for event in events if isinstance(event, NpcAttendanceStartedEvent)]
        settlements = [event for event in events if isinstance(event, NpcAttendanceSettledEvent)]
        start, = starts
        settlement, = settlements
        assert start.attendance.actor_id == actor_id
        assert settlement.attendance.actor_id == actor_id
        assert settlement.payment is not None
        assert settlement.payment.actor_id == actor_id
        assert start.attendance.starts_at_tick == 11 * 3600
        assert start.attendance.ends_at_tick == 12 * 3600
        assert settlement.effective_tick == 12 * 3600
        assert head.state.npc_attendance == []
        assert head.state.resources[actor_account_id].balance == Decimal("11")
        assert head.state.resources[employer_account_id].balance == Decimal("90")

        with pytest.raises(InvalidEvent, match="planned actor"):
            _action_command((appointment,), employer_id)

        replayed = repository.replay(scope, world_id, branch_id, from_genesis=True)
        assert replayed.state_hash == head.state_hash
        assert replayed.state.work_assignments == head.state.work_assignments
        assert replayed.state.resources[actor_account_id].balance == Decimal("11")

        restored_repository = WorldRepository(restored_db)
        streamed_repository = WorldRepository(streamed_db)
        backups = BackupApplication(repository)
        archive_bytes = backups.export_world(scope, world_id)
        with backups.validate_archive(archive_bytes) as verified:
            WorldBackupImporter(restored_repository).import_verified_backup(scope, verified)
        with backups.validate_archive_file_streaming(BytesIO(archive_bytes)) as verified_stream:
            assert verified_stream.load_head_state(branch_id) == head.state
            WorldBackupImporter(streamed_repository).import_verified_backup(scope, verified_stream)
        streamed_head = streamed_repository.read_world(scope, world_id, branch_id)
        assert streamed_head.state_hash == head.state_hash
        streamed_replay = streamed_repository.replay(scope, world_id, branch_id, from_genesis=True)
        assert streamed_replay.state_hash == head.state_hash
        restored_head = restored_repository.read_world(scope, world_id, branch_id)
        assert restored_head.state_hash == head.state_hash
        restored_replay = restored_repository.replay(scope, world_id, branch_id, from_genesis=True)
        assert restored_replay.state_hash == head.state_hash
        assert restored_replay.state.work_assignments == head.state.work_assignments
        assert restored_replay.state.resources[employer_account_id].balance == Decimal("90")
    finally:
        streamed_db.dispose()
        restored_db.dispose()
        source_db.dispose()
