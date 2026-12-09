from uuid import uuid4

from world_engine.application.life_arrangements import arrangement_report_receipt
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.domain.async_letters import AsyncLetterRecord, metadata_with_async_letters
from world_engine.domain.models import (
    AccessScope, CalendarConfig, JobStatus, NewWorld, WorldEntity, WorldState,
)
from world_engine.simulation import LongActionPlan
from world_engine.simulation.contracts import LongActionArrangement, StopCondition
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def test_inbound_letter_interrupt_receipt_survives_resume_and_job_completion(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'life-arrangement.db').as_posix()}")
    database.create_schema()
    repository = WorldRepository(database)
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    actor_id, contact_id, place_id = uuid4(), uuid4(), uuid4()
    letter_id = uuid4()
    actor = WorldEntity(id=actor_id, kind="character", name="Player", status="active", location_id=place_id)
    contact = WorldEntity(id=contact_id, kind="character", name="Beatriz Davis", status="active", location_id=place_id)
    place = WorldEntity(id=place_id, kind="place", name="Quiet House")
    letter = AsyncLetterRecord(
        letter_id=letter_id, sender_id=contact_id, sender_name="Beatriz Davis", recipient_id=actor_id,
        origin_place_id=place_id, delivery_method="registered_contact", delivery_channel="sect_mail",
        text="A private letter body must not appear in the report.", sent_tick=0, delivered_tick=0,
        last_event_id=uuid4(),
    )
    state = WorldState(
        current_tick=0, player_id=actor_id,
        entities={actor_id: actor, contact_id: contact, place_id: place},
        calendar=CalendarConfig(day_seconds=86400),
        metadata=metadata_with_async_letters({}, [letter]),
    )
    created = repository.create_world(scope, NewWorld(title="Life arrangement", state=state))
    plan = LongActionPlan(
        actor_id=actor_id, started_tick=0, target_tick=100, activity="rest",
        arrangement=LongActionArrangement(report_topics=("Beatriz Davis的来信",)),
        stop_conditions=(StopCondition(
            kind="message_received", subject_id=actor_id, contact_id=contact_id,
            contact_name="Beatriz Davis", after_tick=-1,
        ),),
    )
    jobs = SimulationJobs(repository)
    queued = jobs.enqueue(
        scope, created.world.world_id, created.branch.branch_id, plan,
        idempotency_key="life-letter-pause", speed="fast", depth="standard", expected_state_version=0,
    )
    first_lease = repository.claim_job("life-arrangement-first")
    assert first_lease is not None and first_lease.job_id == queued.job_id
    paused = jobs.advance(scope, first_lease)
    assert paused.status is JobStatus.PAUSED
    assert paused.payload["arrangement_interrupt_receipts"] == [{
        "kind": "message_received", "tick": 0, "contact_id": str(contact_id),
        "contact_name": "Beatriz Davis",
    }]
    saved_plan = LongActionPlan.model_validate(paused.payload["plan"])
    condition, = saved_plan.stop_conditions
    assert condition.after_tick == 0 and condition.known_message_ids == (letter_id,)

    repository.control_job(scope, queued.job_id, "resume")
    resumed_lease = repository.claim_job("life-arrangement-resume")
    assert resumed_lease is not None and resumed_lease.job_id == queued.job_id
    resolution = jobs.advance(scope, resumed_lease)
    assert resolution.outcome == "completed"
    completed = repository.read_job(scope, queued.job_id)
    assert completed.status is JobStatus.SUCCEEDED
    assert completed.result != paused.result

    report = arrangement_report_receipt(LongActionPlan.model_validate(completed.payload["plan"]), completed)
    assert report is not None
    match, = report["entries"][0]["matches"]
    assert match["kind"] == "message_received"
    assert match["contact_name"] == "Beatriz Davis"
    assert match["tick"] == "0"
    assert "private letter body" not in str(report)
    database.dispose()
