from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from world_engine.agents.knowledge import build_agent_knowledge
from world_engine.api.app import create_app
from world_engine.api.security import LocalSession
from world_engine.application.actions import RulesActionDispatcher
from world_engine.application.backups import BackupApplication
from world_engine.application.conversation import ConversationApplication, ConversationStore
from world_engine.application.operations import OperationsStore
from world_engine.application.world_packs import WorldPackManifest, load_world_pack, write_world_pack
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.application.visibility import project_player_state
from world_engine.content.distant_station_story import _id as station_id
from world_engine.content.distant_station_story import build_archive as build_station_archive
from world_engine.content.gensokyo_reference import build_archive
from world_engine.domain.components import ScheduledEventRecord
from world_engine.domain.challenges import ChallengeDefinition, settle_challenge
from world_engine.domain.contests import ReplyContest
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.gameplay_events import ScheduledEventCompletedEvent
from world_engine.domain.models import (
    AccessScope, JobStatus, MembershipRole, StoryArrival, TimeAdvancedEvent, WorldEntity, WorldState,
)
from world_engine.domain.npc_plans import NpcPlan, NpcPlanStep
from world_engine.domain.reducers import apply_event, ledger_postings
from world_engine.simulation.contracts import DecisionResponse
from world_engine.domain.story_nodes import (
    MAX_STORY_DEPTH, MAX_STORY_FANOUT, MAX_TRACED_STORY_NODES, STORY_NODE_HANDLER, STORY_NODE_VERSION,
    StoryNode, StoryMilestoneResolvedEvent,
    settle_story_milestone, story_dispatch_knowledge_id,
)
from world_engine.runtime import build_application, local_identity
from world_engine.rules import RuleContext, RuleEngine
from world_engine.rules.contracts import ACTION_INTENT_ADAPTER
from world_engine.rules.versions import LEGACY_RULESET_VERSION
from world_engine.storage.backup_import import WorldBackupImporter
from world_engine.storage.database import Database
from world_engine.storage.repository import WorldRepository


def _run_http_job(client, repository, jobs, scope, world_id, branch, endpoint, duration, **params):
    version = repository.read_world(scope, world_id, branch).branch.state_version
    response = client.post(f"/api/v1/worlds/{world_id}/{endpoint}", headers={"Idempotency-Key": str(uuid4())}, json={
        "branch_id": str(branch), "expected_state_version": str(version),
        "duration_seconds": duration, **params,
    }).raise_for_status().json()
    job_id = UUID(response["job_id"])
    lease = repository.claim_job("story-worker")
    assert lease and lease.job_id == job_id
    for _ in range(12):
        jobs.advance(scope, lease)
        if repository.read_job(scope, job_id).status == JobStatus.SUCCEEDED:
            return
    pytest.fail("Simulation did not settle the story boundaries")


def _contest_http(client, repository, scope, world_id, branch, action, *, expected=200):
    view = repository.read_world(scope, world_id, branch)
    headers = {"Idempotency-Key": str(uuid4())}
    payload = {"branch_id": str(branch), "actor_id": str(view.state.player_id),
               "expected_state_version": str(view.branch.state_version), "action": action}
    url = f"/api/v1/worlds/{world_id}/contests"
    response = client.post(url, json=payload, headers=headers)
    assert response.status_code == expected, response.text
    if expected == 200:
        assert client.post(url, json=payload, headers=headers).raise_for_status().json() == response.json()
    return response.json()


def test_gensokyo_milestones_follow_committed_player_travel_across_forks_and_restore(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    scope = local_identity(tmp_path)
    repository = app.state.worlds.repository
    jobs = SimulationJobs(repository)

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.get("/api/v1/session").raise_for_status()
        source = build_archive()
        headers = {"Content-Type": "application/zip", "Origin": "http://127.0.0.1:8000"}
        preview = client.post("/api/v1/packs/import/preview", content=source, headers=headers).raise_for_status().json()
        created = client.post("/api/v1/packs/import", content=source, headers=headers | {
            "Idempotency-Key": "gensokyo-story",
            "X-World-Pack-Sha256": preview["archive_sha256"], "X-Story-Opening": "scarlet-mist",
        }).raise_for_status().json()
        world_id = UUID(created["world_id"])
        main = UUID(created["active_branch_id"])
        path = f"/api/v1/worlds/{world_id}"
        fork = client.post(f"{path}/branches", headers={"Idempotency-Key": "the-fork"}, json={
            "branch_id": str(main), "sequence": "0", "label": "Go to the observation post",
        }).raise_for_status().json()
        other = UUID(fork["branch_id"])

        def state(branch):
            return client.get(f"{path}/view", params={"branch_id": str(branch)}).raise_for_status().json()["state"]

        def perform(branch, endpoint, duration, **params):
            _run_http_job(client, repository, jobs, scope, world_id, branch, endpoint, duration, **params)

        assert "story_milestones" not in state(main)
        assert "local_challenges" not in state(main)
        route = next(row for row in state(other)["travel_options"] if row["destination_name"] == "里外观测棚")
        perform(other, "long-actions", 60, activity="travel", route_id=route["route_id"])
        local = state(other)
        exercises = {row["title"]: row for row in local["local_challenges"]}
        contest, = local["local_contests"]
        assert not contest["can_invite"]
        assert "符卡登记演练" not in exercises
        assert exercises["灯符术法演练"]["fee"]["label"] == "试灯砂"

        def attempt(option, title):
            view = repository.read_world(scope, world_id, other)
            body = {"branch_id": str(other), "actor_id": str(view.state.player_id),
                    "expected_state_version": str(view.branch.state_version)}
            url = f"{path}/challenges/{option['challenge_id']}/attempt"
            headers = {"Idempotency-Key": title}
            result = client.post(url, json=body, headers=headers).raise_for_status().json()
            assert client.post(url, json=body, headers=headers).raise_for_status().json() == result
            return result["passed"]

        assert attempt(exercises["灯符术法演练"], "arcana")
        notes = state(other)["knowledge"]
        assert any("登记技艺名称" in row["claim"] for row in notes)
        assert not any("登记技艺名称" in row["claim"] for row in state(main)["knowledge"])
        assert attempt(exercises["妖力辨识"], "aura")
        assert not attempt(exercises["外界仪具辨用"], "tools")
        unlocked = next(row for row in state(other)["local_challenges"] if row["title"] == "符卡登记演练")
        assert attempt(unlocked, "declare")
        after_practice = repository.read_world(scope, world_id, other)
        assert after_practice.state.current_tick == 60
        assert len(after_practice.state.challenge_attempts) == 4
        assert [row.balance for row in after_practice.state.resources.values() if row.owner_id == after_practice.state.player_id] == [0]
        assert any(row["title"] == "符卡演练登记" for row in state(other)["story_milestones"])
        contest, = state(other)["local_contests"]
        assert contest["can_invite"]
        opponents = {row["name"]: row["id"] for row in contest["opponents"]}

        def invite(name):
            return _contest_http(client, repository, scope, world_id, other, {
                "operation": "invite", "definition_id": contest["definition_id"], "recipient_id": opponents[name], "routine": "lamp.step",
            })["contest_id"]

        def change(ident, operation, expected=200, **extras):
            return _contest_http(client, repository, scope, world_id, other,
                                 {"operation": operation, "contest_id": ident, **extras}, expected=expected)

        declined = invite("绘牌学徒秦澄")
        assert change(declined, "ask_npc")["status"] == "declined"
        assigned = invite("绘牌学徒秦澄")
        second_user = uuid4()
        controlled = UUID(opponents["绘牌学徒秦澄"])
        repository.grant_membership(scope, world_id, second_user, MembershipRole.PLAYER, controlled_actor_ids=[controlled])
        change(assigned, "ask_npc", expected=403)
        waiting = next(row for row in state(other)["local_contests"][0]["recent"] if row["contest_id"] == assigned)
        assert not waiting["can_ask_npc"]
        version = repository.read_world(scope, world_id, other).branch.state_version
        reply = app.state.worlds.change_contest(AccessScope(tenant_id=scope.tenant_id, user_id=second_user), world_id, other,
            controlled, ReplyContest(operation="reply", contest_id=UUID(assigned)), version, "own-decline")
        assert reply["status"] == "declined"

        practice = invite("守簿人笠秋")
        change(practice, "settle", expected=409)
        change(practice, "reply", expected=409, routine="lamp.control")
        assert change(practice, "ask_npc")["status"] == "accepted"
        result = change(practice, "settle")
        assert (result["proposer_wins"], result["recipient_wins"], result["rounds"]) == (2, 1, 3)
        assert result["winner_id"] == str(after_practice.state.player_id)
        assert any(row["title"] == "观测棚切磋纪事" for row in state(other)["story_milestones"])
        perform(other, "long-actions", 120, activity="wait")
        perform(main, "world-advance", 180)
        main_records = state(main)["story_milestones"]
        other_records = state(other)["story_milestones"][-2:]
        assert [row["resolved_tick"] for row in other_records] == ["120", "180"]
        assert "独立留下一份" in main_records[0]["summary"]
        assert "两名" in other_records[0]["summary"]
        assert "有待复核" in main_records[1]["summary"] and "两人独立核验" in other_records[1]["summary"]
        live = {branch: repository.read_world(scope, world_id, branch).state_hash for branch in (main, other)}
        for branch, digest in live.items():
            assert repository.replay(scope, world_id, branch, from_genesis=True).state_hash == digest

    backups = BackupApplication(repository)
    archive = backups.export_world(scope, world_id, format_version="2.0")
    database = Database(f"sqlite:///{(tmp_path / 'isolated-restore.db').as_posix()}")
    database.create_schema()
    try:
        restored = WorldRepository(database)
        with backups.validate_archive(archive) as checked:
            WorldBackupImporter(restored).import_verified_backup(scope, checked)
        for branch, digest in live.items():
            assert restored.replay(scope, world_id, branch, from_genesis=True).state_hash == digest
    finally:
        database.dispose()


def test_station_arrival_cascades_at_the_action_tick_and_moves_real_stock(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    scope = local_identity(tmp_path)
    repository = app.state.worlds.repository
    jobs = SimulationJobs(repository)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.get("/api/v1/session").raise_for_status()
        archive = build_station_archive()
        upload = {"Content-Type": "application/zip", "Origin": "http://127.0.0.1:8000"}
        preview = client.post("/api/v1/packs/import/preview", content=archive, headers=upload).raise_for_status().json()
        assert preview["can_import"]
        world = client.post("/api/v1/packs/import", content=archive, headers=upload | {
            "Idempotency-Key": "distant-station", "X-World-Pack-Sha256": preview["archive_sha256"], "X-Story-Opening": "arrival",
        }).raise_for_status().json()
        world_id, main = UUID(world["world_id"]), UUID(world["active_branch_id"])
        path = f"/api/v1/worlds/{world_id}"
        fork = client.post(f"{path}/branches", headers={"Idempotency-Key": "unprepared"}, json={
            "branch_id": str(main), "sequence": "0", "label": "Stay at the landing pad",
        }).raise_for_status().json()
        other = UUID(fork["branch_id"])

        def state(branch):
            return client.get(f"{path}/view", params={"branch_id": str(branch)}).raise_for_status().json()["state"]

        original = repository.read_world(scope, world_id, main)
        delayed = UUID(client.post(f"{path}/branches", headers={"Idempotency-Key": "delayed"}, json={
            "branch_id": str(main), "sequence": "0", "label": "Arrive after waiting",
        }).raise_for_status().json()["branch_id"])
        assert "story_milestones" not in state(main) and "story_reactions" not in state(main)
        route, = state(main)["travel_options"]
        assert repository.read_world(scope, world_id, main).state_hash == original.state_hash
        _run_http_job(client, repository, jobs, scope, world_id, main, "long-actions", 60,
                      activity="travel", route_id=route["route_id"])
        arrived = repository.read_world(scope, world_id, main)
        assert [(row.outcome, row.resolved_tick) for row in arrived.state.story_milestones] == [("supplied", 60), ("ready", 60)]
        assert [row["resolved_tick"] for row in state(main)["story_milestones"]] == ["60", "60"]
        events = repository.list_events(scope, world_id, main).events
        supplied, reported = events[-2:]
        assert supplied.command_id == reported.command_id == events[-3].command_id
        assert not supplied.commit_boundary and reported.commit_boundary
        transfer = supplied.payload["transfer"]
        assert arrived.state.resources[UUID(transfer["from_account_id"])].balance == 0
        assert arrived.state.resources[UUID(transfer["to_account_id"])].balance == 3
        typed = StoryMilestoneResolvedEvent.model_validate(supplied.payload | {"event_id": supplied.event_id})
        assert [posting.delta for posting in ledger_postings(typed)] == [-3, 3]
        assert "transfer" not in str(state(main))
        check, = state(main)["local_challenges"]
        assessed = client.post(f"{path}/challenges/{check['challenge_id']}/attempt",
            headers={"Idempotency-Key": "instrument-readout"}, json={
                "branch_id": str(main), "actor_id": str(arrived.state.player_id),
                "expected_state_version": str(arrived.branch.state_version),
            }).raise_for_status().json()
        assert assessed["passed"] is True
        contest, = state(main)["local_contests"]
        notice = _contest_http(client, repository, scope, world_id, main, {"operation": "invite", "definition_id": contest["definition_id"],
            "recipient_id": str(station_id("operator")), "routine": "station.readout"})
        _contest_http(client, repository, scope, world_id, main, {"operation": "ask_npc", "contest_id": notice["contest_id"]})
        result = _contest_http(client, repository, scope, world_id, main, {"operation": "settle", "contest_id": notice["contest_id"]})
        assert result["status"] == "settled" and result["winner_id"] == str(arrived.state.player_id)
        pending_audit, = [row for row in arrived.state.scheduled_events if row.id == station_id("check-reserve")]
        assert (pending_audit.due_tick, pending_audit.status) == (90, "queued")
        relief_id, liaison_id = station_id("actor:roving-technician"), station_id("actor:reserve-liaison")
        assert liaison_id in arrived.state.entities and relief_id not in arrived.state.entities
        assert not arrived.state.relations
        assert str(liaison_id) in state(main)["entities"] and str(relief_id) not in state(main)["entities"]
        assert "story_arrivals" not in state(main)
        assert "应急电路复查" not in str(state(main))

        _run_http_job(client, repository, jobs, scope, world_id, main, "world-advance", 120)
        _run_http_job(client, repository, jobs, scope, world_id, other, "world-advance", 180)
        _run_http_job(client, repository, jobs, scope, world_id, delayed, "world-advance", 30)
        _run_http_job(client, repository, jobs, scope, world_id, delayed, "long-actions", 60,
                      activity="travel", route_id=route["route_id"])
        _run_http_job(client, repository, jobs, scope, world_id, delayed, "world-advance", 90)
        settled = repository.read_world(scope, world_id, main)
        unprepared = repository.read_world(scope, world_id, other)
        delayed_state = repository.read_world(scope, world_id, delayed)
        assert [(row.outcome, row.resolved_tick) for row in settled.state.story_milestones][-1] == ("sheltered", 180)
        assert [(row.outcome, row.resolved_tick) for row in unprepared.state.story_milestones] == [
            ("shift-ready", 90), ("pulse", 180),
        ]
        assert relief_id in unprepared.state.entities and liaison_id not in unprepared.state.entities
        assert not unprepared.state.relations
        assert ("reserve-tested", 90) in [(row.outcome, row.resolved_tick) for row in settled.state.story_milestones]
        bond, = settled.state.relations
        assert (bond.from_id, bond.to_id, bond.updated_tick) == (relief_id, liaison_id, 90)
        assert len(bond.evidence_refs) == 1
        assert [(row.outcome, row.resolved_tick) for row in delayed_state.state.story_milestones][-2] == ("reserve-tested", 120)
        assert repository.replay(scope, world_id, main, from_genesis=True).state_hash == settled.state_hash
        backups = BackupApplication(repository)
        with backups.validate_archive(backups.export_world(scope, world_id, format_version="2.0")) as backup:
            db = Database(f"sqlite:///{(tmp_path / 'station-restore.db').as_posix()}")
            db.create_schema()
            try:
                restored = WorldRepository(db)
                WorldBackupImporter(restored).import_verified_backup(scope, backup)
                assert restored.replay(scope, world_id, main, from_genesis=True).state_hash == settled.state_hash
                assert restored.replay(scope, world_id, delayed, from_genesis=True).state_hash == delayed_state.state_hash
            finally:
                db.dispose()


def test_later_opening_has_a_traversable_mountain_and_private_estate_entrance(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    scope = local_identity(tmp_path)
    repository = app.state.worlds.repository
    jobs = SimulationJobs(repository)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.get("/api/v1/session").raise_for_status()
        source = build_archive()
        headers = {"Content-Type": "application/zip", "Origin": "http://127.0.0.1:8000"}
        preview = client.post("/api/v1/packs/import/preview", content=source, headers=headers).raise_for_status().json()
        assert [row["opening_id"] for row in preview["story_openings"]] == ["scarlet-mist", "false-moon", "mountain-shrine"]
        world = client.post("/api/v1/packs/import", content=source, headers=headers | {
            "Idempotency-Key": "mountain-opening", "X-World-Pack-Sha256": preview["archive_sha256"], "X-Story-Opening": "mountain-shrine",
        }).raise_for_status().json()
        world_id, main = UUID(world["world_id"]), UUID(world["active_branch_id"])
        path = f"/api/v1/worlds/{world_id}"
        shore_branch = UUID(client.post(f"{path}/branches", headers={"Idempotency-Key": "lakeshore"}, json={
            "branch_id": str(main), "sequence": "0", "label": "Visit the lakeshore",
        }).raise_for_status().json()["branch_id"])

        def view(branch):
            return client.get(f"{path}/view", params={"branch_id": str(branch)}).raise_for_status().json()["state"]

        def travel(branch, title):
            route = next(item for item in view(branch)["travel_options"] if item["destination_name"] == title)
            _run_http_job(client, repository, jobs, scope, world_id, branch, "long-actions",
                          int(route["travel_ticks"]), activity="travel", route_id=route["route_id"])

        travel(shore_branch, "红魔馆外湖岸")
        assert "红魔馆" not in {item["destination_name"] for item in view(shore_branch)["travel_options"]}
        for name in ("博丽神社", "魔法森林", "妖怪之山"):
            travel(main, name)
        state = view(main)
        assert all(row["name"] != "山径水尺员蒲一径" for row in state["entities"].values())
        assert any(row["destination_name"] == "守矢神社" for row in state["travel_options"])
        clock = repository.read_world(scope, world_id, main).state.current_tick
        _run_http_job(client, repository, jobs, scope, world_id, main, "world-advance", 900 - clock)
        assert any(row["name"] == "山径水尺员蒲一径" for row in view(main)["entities"].values())
        _run_http_job(client, repository, jobs, scope, world_id, main, "world-advance", 120)
        assert "你见证的水位" in view(main)["story_milestones"][-1]["summary"]
        travel(main, "守矢神社")
        arrived = repository.read_world(scope, world_id, main)
        player = arrived.state.entities[arrived.state.player_id]
        assert arrived.state.entities[player.location_id].name == "守矢神社"
        assert repository.replay(scope, world_id, main, from_genesis=True).state_hash == arrived.state_hash


def test_milestone_reducer_enforces_conditions_and_immutable_event_scope():
    observer = uuid4()
    definition = {
        "title": "Distant stellar pulse", "visibility": "public",
        "fallback": {"key": "pulse", "effect": "occurred", "summary": "The pulse reached the outer station."},
        "variants": [{"outcome": {"key": "sheltered", "effect": "mitigated", "summary": "A shelter stayed powered."},
                      "when": [{"kind": "capability", "actor_id": str(observer), "capability": "station.power"},
                               {"kind": "skill", "actor_id": str(observer), "skill": "engineering", "minimum": 10}]}],
    }
    node = StoryNode.model_validate(definition)
    with pytest.raises(ValueError, match="immutable"):
        StoryNode.model_validate(definition | {"variants": [{
            **definition["variants"][0], "outcome": {"key": "blocked", "effect": "prevented", "summary": "It stopped."},
        }]})
    schedule = ScheduledEventRecord(id=uuid4(), due_tick=60, phase="observation", handler_id=STORY_NODE_HANDLER,
                                    handler_version=STORY_NODE_VERSION, payload=node.model_dump(mode="json"))
    resident = WorldEntity(id=observer, kind="character", components={"skills": {"skills": {"engineering": {"level": "20"}}}})
    state = WorldState(player_id=observer, entities={observer: resident}, scheduled_events=[schedule])
    with pytest.raises(InvalidEvent, match="cannot skip"):
        apply_event(state, TimeAdvancedEvent(to_tick=61))
    state = apply_event(state, TimeAdvancedEvent(to_tick=60))
    with pytest.raises(InvalidEvent, match="typed"):
        apply_event(state, ScheduledEventCompletedEvent(scheduled_event_id=schedule.id, expected_revision=schedule.revision))
    event = settle_story_milestone(state, schedule, uuid4())
    correct = event.milestone
    assert correct.outcome == "pulse"
    forged = StoryMilestoneResolvedEvent(milestone=correct.model_copy(update={"outcome": "sheltered"}))
    with pytest.raises(InvalidEvent, match="conditions"):
        apply_event(state, forged)
    assert apply_event(state, event).story_milestones == [correct]

    specialist = resident.model_copy(update={"components": resident.components | {
        "capabilities": {"grants": ["station.power"], "restrictions": []},
    }})
    qualified = WorldState(current_tick=60, player_id=observer, entities={observer: specialist}, scheduled_events=[schedule])
    mitigated = settle_story_milestone(qualified, schedule, uuid4())
    assert mitigated.milestone.outcome == "sheltered"
    assert apply_event(qualified, mitigated).story_milestones == [mitigated.milestone]

    emergency_outcome = StoryNode.model_validate(definition | {"prevention_possible": True, "variants": [{
        **definition["variants"][0], "outcome": {"key": "blocked", "effect": "prevented", "summary": "A local outage was avoided."},
    }]})
    local_schedule = schedule.model_copy(update={"payload": emergency_outcome.model_dump(mode="json")})
    local_state = WorldState(current_tick=60, player_id=observer, entities={observer: specialist}, scheduled_events=[local_schedule])
    assert settle_story_milestone(local_state, local_schedule, uuid4()).milestone.outcome == "blocked"


@pytest.mark.parametrize("discipline", ["cultivation", "physical", "examination", "technology", "battle_qi", "soul", "economics"])
def test_each_discipline_uses_the_same_growth_and_challenge_contract(discipline):
    actor, place, challenge = uuid4(), uuid4(), uuid4()
    skill_id = f"test.{discipline}"
    state = WorldState(player_id=actor, entities={
        place: WorldEntity(id=place, kind="place", name="Exam hall"),
        actor: WorldEntity(id=actor, kind="character", location_id=place, components={
            "skills": {"skills": {skill_id: {"level": "9.99"}}},
        }),
    }, challenges=[ChallengeDefinition(challenge_id=challenge, venue_id=place, title=discipline,
        description="Use the same authored checkpoint with a different competency.", skill_id=skill_id, pass_level="10")])
    initial_failure = settle_challenge(state, challenge, actor, uuid4())
    assert not initial_failure.attempt.passed
    failed_state = apply_event(state, initial_failure)
    with pytest.raises(InvalidEvent, match="已结算"):
        settle_challenge(failed_state, challenge, actor, uuid4())
    context = RuleContext(world_id=uuid4(), branch_id=uuid4(), command_id=uuid4(), actor_id=actor,
                          ruleset_version=LEGACY_RULESET_VERSION)
    training = RuleEngine().evaluate(state, {"kind": "train", "skill_id": skill_id, "duration_ticks": 60}, context)
    assert training.outcome.status == "succeeded"
    for event in training.events:
        state = apply_event(state, event)
    qualified = settle_challenge(state, challenge, actor, uuid4())
    assert qualified.attempt.completed_tick == 60 and qualified.attempt.passed


def test_imported_challenge_rules_change_outcomes_without_engine_changes(tmp_path):
    original = build_station_archive()
    station = load_world_pack(original)
    for opening in station.template["story_openings"]:
        challenge, = opening["scenario"]["challenges"]
        challenge["pass_level"] = "19"
    stricter = write_world_pack(
        manifest=station.manifest.model_copy(update={"version": "1.3.1"}), template=station.template,
    )

    actor, grove, challenge_id = uuid4(), uuid4(), uuid4()
    grove_state = WorldState(player_id=actor, entities={
        actor: WorldEntity(id=actor, name="阿桑", kind="character", location_id=grove,
                           components={"skills": {"skills": {"grove.breathing": {"level": "18"}}}}),
        grove: WorldEntity(id=grove, kind="place", name="听风林"),
    }, challenges=[ChallengeDefinition(
        challenge_id=challenge_id, venue_id=grove, title="辨息", description="闭目辨认林中气流的来向。",
        skill_id="grove.breathing", pass_level="16",
    )])
    forest = write_world_pack(
        manifest=WorldPackManifest(pack_id="test.whispering-grove", version="1.0.0", title="听风林"),
        template={"scenario": grove_state.model_dump(mode="json")},
    )

    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    scope = local_identity(tmp_path)
    repository = app.state.worlds.repository
    origin = "http://127.0.0.1:8000"
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        for archive, opening_id, passed in (
            (original, "shelter-shift", True), (stricter, "shelter-shift", False), (forest, None, True),
        ):
            upload = {"Content-Type": "application/zip", "Origin": origin}
            preview = client.post("/api/v1/packs/import/preview", content=archive, headers=upload).raise_for_status().json()
            headers = upload | {"Idempotency-Key": str(uuid4()), "X-World-Pack-Sha256": preview["archive_sha256"]}
            if opening_id is not None:
                headers["X-Story-Opening"] = opening_id
            world = client.post("/api/v1/packs/import", content=archive, headers=headers).raise_for_status().json()
            world_id, branch = map(UUID, (world["world_id"], world["active_branch_id"]))
            start = repository.read_world(scope, world_id, branch)
            assert all(entity.kind in {"character", "person", "place"} for entity in start.state.entities.values())
            assert {account.resource_id for account in start.state.resources.values()} <= {"station.power_cells"}
            definition, = start.state.challenges
            assert definition.version == "1.0.0" and definition.fee is None
            attempt = client.post(f"/api/v1/worlds/{world_id}/challenges/{definition.challenge_id}/attempt", json={
                "branch_id": str(branch), "actor_id": str(start.state.player_id),
                "expected_state_version": str(start.branch.state_version),
            }, headers={"Idempotency-Key": str(uuid4())}).raise_for_status().json()
            assert attempt["passed"] is passed
            final = repository.read_world(scope, world_id, branch)
            assert final.state.current_tick == start.state.current_tick
            assert sum(row.balance for row in final.state.resources.values()) == sum(
                row.balance for row in start.state.resources.values()
            )
            events = repository.list_events(scope, world_id, branch).events
            receipt, = [event for event in events if event.type == "core.challenge_resolved.v1"]
            assert receipt.payload.get("fee") is None
            assert repository.replay(scope, world_id, branch, from_genesis=True).state_hash == final.state_hash


def _station_dispatch_template():
    template = load_world_pack(build_station_archive()).template
    opening = next(row for row in template["story_openings"] if row["opening_id"] == "arrival")
    scenario = opening["scenario"]
    landing, shelter, operator = map(station_id, ("landing", "shelter", "operator"))
    recipient, outsider, dispatch_id = map(station_id, ("dispatcher", "visitor", "dispatch:reserve-ready"))
    scenario["entities"].update({str(actor_id): WorldEntity(
        id=actor_id, name=name, kind="character", status="active", location_id=landing,
    ).model_dump(mode="json") for actor_id, name in ((recipient, "接驳台调度员"), (outsider, "临时候车人"))})
    private_nodes = {str(station_id("shelter-supply")), str(station_id("supply-report"))}
    for reaction in scenario["story_reactions"]:
        if reaction["reaction_id"] in private_nodes:
            reaction["node"]["visibility"] = "author_only"
    scenario["story_followups"].append({
        "followup_id": str(dispatch_id), "after_id": str(station_id("supply-report")), "after_outcome": "ready",
        "delay_ticks": 40, "dispatch": {
            "from_place_id": str(shelter), "to_place_id": str(landing),
            "recipient_ids": [str(recipient), str(operator)], "message": "调度回执：避护区已收到三块备用电池。",
        },
        "node": {"title": "受限的备件回执", "visibility": "author_only",
                 "fallback": {"key": "delivery-window", "effect": "occurred", "summary": "接驳台收件窗口结束。"}},
    })
    scenario["story_reactions"].append({
        "reaction_id": str(station_id("dispatch:acknowledged")),
        "when": [{"kind": "knowledge", "actor_id": str(recipient),
                  "record_id": str(story_dispatch_knowledge_id(dispatch_id, recipient))}],
        "node": {"title": "调度员登记回执", "visibility": "author_only",
                 "fallback": {"key": "acknowledged", "effect": "occurred", "summary": "接驳台完成签收登记。"}},
    })
    return {"story_openings": [opening]}


def test_private_cross_place_dispatch_uses_committed_source_and_recipient_location(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    repo = app.state.worlds.repository
    scope = local_identity(tmp_path)
    jobs = SimulationJobs(repo)
    recipient, outsider, operator = map(station_id, ("dispatcher", "visitor", "operator"))
    supply_id, report_id, dispatch_id, ack_id = map(station_id, (
        "shelter-supply", "supply-report", "dispatch:reserve-ready", "dispatch:acknowledged",
    ))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.get("/api/v1/session").raise_for_status()
        for deliver in (True, False):
            template = _station_dispatch_template()
            if not deliver:
                scenario = template["story_openings"][0]["scenario"]
                report = next(row for row in scenario["story_reactions"] if row["reaction_id"] == str(report_id))
                report["node"]["variants"] = [{
                    "when": report["when"],
                    "outcome": {"key": "held", "effect": "occurred", "summary": "值守员继续核对，暂缓发报。"},
                }]
            zip_data = write_world_pack(manifest=WorldPackManifest(
                pack_id="test.station-dispatch", title="远岬站调度演练", version="1.0.0" if deliver else "1.1.0",
            ), template=template)
            upload = {"Content-Type": "application/zip", "Origin": "http://127.0.0.1:8000"}
            preview = client.post("/api/v1/packs/import/preview", content=zip_data, headers=upload).raise_for_status().json()
            imported = client.post("/api/v1/packs/import", content=zip_data, headers=upload | {
                "Idempotency-Key": str(uuid4()), "X-World-Pack-Sha256": preview["archive_sha256"],
                "X-Story-Opening": "arrival",
            }).raise_for_status().json()
            world, branch = map(UUID, (imported["world_id"], imported["active_branch_id"]))
            route = station_id(f"route:{station_id('landing')}")
            _run_http_job(client, repo, jobs, scope, world, branch, "long-actions", 60, activity="travel", route_id=str(route))
            source = repo.read_world(scope, world, branch)
            supply, report = source.state.story_milestones[:2]
            assert (supply.schedule_id, report.schedule_id) == (supply_id, report_id)
            assert (supply.resolved_tick, report.resolved_tick) == (60, 60)
            assert source.state.resources[station_id("main-stock")].balance == 0
            assert source.state.resources[station_id("shelter-reserve")].balance == 3
            assert not build_agent_knowledge(source.state, recipient).known_records
            assert not project_player_state(source.state.model_dump(mode="json"), str(recipient)).get("story_milestones")
            _run_http_job(client, repo, jobs, scope, world, branch, "world-advance", 39)
            before = repo.read_world(scope, world, branch)
            assert before.state.current_tick == 99 and not build_agent_knowledge(before.state, recipient).known_records
            undelivered = repo.fork(scope, world, branch, before.last_seq, "调度回执尚未抵达") if deliver else None
            _run_http_job(client, repo, jobs, scope, world, branch, "world-advance", 1)
            final = repo.read_world(scope, world, branch)
            events = {row.event_id: row for row in repo.list_events(scope, world, branch).events}
            assert events[report.settlement_event_id].payload["trigger_event_ids"] == [str(supply.settlement_event_id)]
            if deliver:
                by_node = {row.schedule_id: row for row in final.state.story_milestones}
                delivery, ack = by_node[dispatch_id], by_node[ack_id]
                assert delivery.resolved_tick == ack.resolved_tick == 100
                knowledge, = build_agent_knowledge(final.state, recipient).known_records
                assert knowledge.received_tick == 100 and knowledge.source_event_id == report.settlement_event_id
                assert knowledge.source_refs == [report.settlement_event_id, delivery.settlement_event_id]
                assert events[delivery.settlement_event_id].payload["trigger_event_ids"] == [str(report.settlement_event_id)]
                assert events[ack.settlement_event_id].payload["trigger_event_ids"] == [str(delivery.settlement_event_id)]
                held, = project_player_state(final.state.model_dump(mode="json"), str(recipient))["knowledge"]
                assert str(knowledge.id) == held["id"]
                assert undelivered is not None
                alternate = repo.read_world(scope, world, undelivered.branch_id)
                assert not build_agent_knowledge(alternate.state, recipient).known_records
                backups = BackupApplication(repo)
                restored_db = Database(f"sqlite:///{(tmp_path / 'dispatch-restored.db').as_posix()}")
                restored_db.create_schema()
                try:
                    restored = WorldRepository(restored_db)
                    with backups.validate_archive(backups.export_world(scope, world)) as backup:
                        WorldBackupImporter(restored).import_verified_backup(scope, backup)
                    assert restored.replay(scope, world, branch, from_genesis=True).state_hash == final.state_hash
                    assert restored.replay(scope, world, undelivered.branch_id, from_genesis=True).state_hash == alternate.state_hash
                finally:
                    restored_db.dispose()
            else:
                assert not any(row.schedule_id in {dispatch_id, ack_id} for row in final.state.story_milestones)
                assert not build_agent_knowledge(final.state, recipient).known_records
            for other in (outsider, operator):
                assert not build_agent_knowledge(final.state, other).known_records
                assert not project_player_state(final.state.model_dump(mode="json"), str(other))["knowledge"]
            assert repo.replay(scope, world, branch, from_genesis=True).state_hash == final.state_hash



@pytest.mark.parametrize("limit", ["fan-out", "depth", "node", "cycle"])
def test_story_dispatch_graph_rejects_unbounded_or_circular_dependencies(limit):
    scenario = _station_dispatch_template()["story_openings"][0]["scenario"]
    report, ack = map(station_id, ("supply-report", "dispatch:acknowledged"))
    if limit == "cycle":
        producer = next(row for row in scenario["story_reactions"] if row["reaction_id"] == str(report))
        producer["when"].append({"kind": "prior_outcome", "schedule_id": str(ack), "outcome": "acknowledged"})
    else:
        previous, outcome = report, "ready"
        count = {"fan-out": MAX_STORY_FANOUT, "depth": MAX_STORY_DEPTH, "node": MAX_TRACED_STORY_NODES - 5}[limit]
        for _ in range(count):
            reaction_id = uuid4()
            when = (scenario["story_reactions"][0]["when"] if limit == "node" else [
                {"kind": "prior_outcome", "schedule_id": str(previous), "outcome": outcome},
            ])
            scenario["story_reactions"].append({
                "reaction_id": str(reaction_id), "when": when,
                "node": {"title": "Dependency boundary", "visibility": "author_only",
                         "fallback": {"key": "receipt", "effect": "occurred", "summary": "Dependency verified."}},
            })
            if limit == "depth":
                previous, outcome = reaction_id, "receipt"
    with pytest.raises(ValueError, match=limit):
        WorldState.model_validate(scenario)


def test_staged_npc_is_targetable_only_after_arrival_and_dialogue_branches_the_story(tmp_path):
    world_app = build_application(data_directory=tmp_path, run_simulation_worker=False).state.worlds
    scope = local_identity(tmp_path)
    repository = world_app.repository
    jobs = SimulationJobs(repository)
    liaison, relief = station_id("actor:reserve-liaison"), station_id("actor:roving-technician")

    class DialogueModel:
        calls = []

        async def generate(self, scope, request):
            role = request.role_task.value
            context = request.messages[-1].content
            self.calls.append((role, context))
            responses = {
                "intent": {"target_id": str(liaison), "navigation_intent": "none", "clarification": ""},
                "social_adjudication": {
                    "utterance": "我负责核对备件领用，请先告诉我需要哪种件。",
                    "navigation": {
                        "kind": "none", "route_id": None, "to_place_id": None,
                        "person_id": None, "rumor_record_id": None,
                    },
                },
                "gm_answer": {"answer": "当前见闻以在场人员为准。", "references": []},
            }
            return SimpleNamespace(normalized_output=responses[role])

    model = DialogueModel()
    conversation = ConversationApplication(world_app, model, ConversationStore(OperationsStore(tmp_path / "stage-chat.db")))
    conversation.actions = RulesActionDispatcher(repository, model, RuleEngine(), ACTION_INTENT_ADAPTER, RuleContext)
    origin = "http://127.0.0.1:8000"
    app = create_app(world_app, LocalSession(str(scope.user_id), str(scope.tenant_id), frozenset({origin})),
                     conversations=conversation)
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        source = build_station_archive()
        upload = {"Origin": origin, "Content-Type": "application/zip"}
        preview = client.post("/api/v1/packs/import/preview", headers=upload, content=source).raise_for_status().json()

        def import_opening(opening):
            return client.post("/api/v1/packs/import", headers=upload | {
                "Idempotency-Key": opening, "X-World-Pack-Sha256": preview["archive_sha256"], "X-Story-Opening": opening,
            }, content=source).raise_for_status().json()

        late = import_opening("shelter-shift")
        late_path = f"/api/v1/worlds/{late['world_id']}"
        late_scene = client.get(f"{late_path}/view").raise_for_status().json()["state"]
        assert str(relief) in late_scene["entities"] and str(liaison) not in late_scene["entities"]
        assert "story_milestones" not in late_scene

        world = import_opening("arrival")
        world_id, branch = map(UUID, (world["world_id"], world["active_branch_id"]))
        path = f"/api/v1/worlds/{world_id}"

        def message(mode, words, branch_id=branch):
            view = repository.read_world(scope, world_id, branch_id)
            payload = {
                "world_id": str(world_id), "branch_id": str(branch_id), "request_id": str(uuid4()),
                "session_id": str(uuid4()), "actor_id": str(view.state.player_id),
                "expected_state_version": str(view.branch.state_version), "mode": mode, "text": words,
            }
            return client.post(f"{path}/messages", headers={"Origin": origin}, json=payload).raise_for_status().json()

        before = repository.read_world(scope, world_id, branch)
        gm = message("ask_gm", "眼下有哪些人在接驳台可以交谈？")
        assert gm["kind"] == "query" and gm["world_effect"] is False
        assert all(str(liaison) not in context and "备件员段禾" not in context for _, context in model.calls)
        blocked = message("roleplay", "我向段禾打招呼。")
        assert blocked["kind"] == "clarification" and blocked["world_effect"] is False
        assert all(role != "social_adjudication" for role, _ in model.calls)
        assert repository.read_world(scope, world_id, branch).state_hash == before.state_hash

        route, = client.get(f"{path}/view").raise_for_status().json()["state"]["travel_options"]
        _run_http_job(client, repository, jobs, scope, world_id, branch, "long-actions", 60,
                      activity="travel", route_id=route["route_id"])
        arrived = repository.read_world(scope, world_id, branch)
        fork_id = UUID(client.post(f"{path}/branches", headers={"Idempotency-Key": "no-first-contact"}, json={
            "branch_id": str(branch), "sequence": str(arrived.last_seq), "label": "No contact",
        }).raise_for_status().json()["branch_id"])
        reply = message("roleplay", "段禾你好，我是外勤员，请和我核对本次备件领用。")
        assert reply["kind"] == "dialogue" and reply["world_effect"] is True
        assert reply["references"] == [str(liaison)]
        social, = [context for role, context in model.calls if role == "social_adjudication"]
        assert "谨慎核对" in social and str(relief) not in social
        after = repository.read_world(scope, world_id, branch)
        assert after.state.current_tick == 60
        assert after.state.story_milestones[-1].outcome == "contact-made"
        assert {record.holder_id for record in after.state.knowledge} >= {arrived.state.player_id, liaison}
        assert repository.read_world(scope, world_id, fork_id).state_hash == arrived.state_hash
        assert repository.replay(scope, world_id, branch, from_genesis=True).state_hash == after.state_hash

        liaison_goal, = after.state.goals
        queued = next(row for row in after.state.scheduled_events if row.handler_id == "npc.goal_review")
        assert queued.due_tick == 300 and queued.payload["actor_id"] == str(liaison)
        job = client.post(f"{path}/world-advance", headers={"Idempotency-Key": "npc-alone"}, json={
            "branch_id": str(branch), "expected_state_version": str(after.branch.state_version), "duration_seconds": 310,
        }).raise_for_status().json()
        job_id = UUID(job["job_id"])
        lease = repository.claim_job("arrival-planner")
        assert lease and lease.job_id == job_id
        for _ in range(20):
            window = jobs.advance(scope, lease)
            if window.decision_requests:
                break
        request, = window.decision_requests
        assert request.actor_id == liaison and request.at_tick == 300
        snapshot = repository.read_world(scope, world_id, branch)
        landing, shelter = station_id("landing"), station_id("shelter")
        route_back = snapshot.state.entities[shelter].components["place"]["routes"][0]["route_id"]
        plan = NpcPlan(
            plan_id=uuid5(request.request_id, f"npc.plan.v1:{liaison}:{request.state_version}"),
            actor_id=liaison, goal_ids=[liaison_goal.id], revision=1, status="ready",
            created_tick=300, updated_tick=300, next_review_tick=300, current_step=0,
            steps=[NpcPlanStep(capability_id="world.action.move.v1",
                               arguments={"destination_id": str(landing), "route_id": str(route_back)})],
            reason="Return to the landing pad for the registered stock check.",
        )
        jobs.advance(scope, lease, model_decision=DecisionResponse(
            request_id=request.request_id, state_version=request.state_version, at_tick=300, source="policy",
            option_id="plan", npc_planning_status="ready", npc_plan=plan, npc_plan_state_hash=snapshot.state_hash,
        ))
        for _ in range(16):
            window = jobs.advance(scope, lease)
            if repository.read_job(scope, job_id).status == JobStatus.SUCCEEDED:
                break
            if window.decision_requests:
                reflection, = window.decision_requests
                assert reflection.kind == "npc.reflection"
                repository.persist_npc_reflection_result(
                    scope, lease, request_id=reflection.request_id, source_event_id=reflection.causal_subject_id,
                    outcome="unavailable", outlook=None, model_call_id=None,
                )
        final = repository.read_world(scope, world_id, branch)
        assert repository.read_job(scope, job_id).status == JobStatus.SUCCEEDED
        assert final.state.entities[liaison].location_id == landing
        assert final.state.entities[final.state.player_id].location_id == shelter
        assert final.state.goals[0].status == "succeeded"
        assert final.state.story_milestones[-1].outcome == "liaison-returned"
        assert final.state.story_milestones[-1].resolved_tick == 360
        assert repository.replay(scope, world_id, branch, from_genesis=True).state_hash == final.state_hash


def test_stage_cannot_be_bypassed_when_entry_place_is_closed():
    place, trigger, entrant = uuid4(), uuid4(), uuid4()
    actor = WorldEntity(id=entrant, kind="character", name="Surveyor", location_id=place)
    schedule = ScheduledEventRecord(
        id=trigger, due_tick=0, phase="observation", handler_id=STORY_NODE_HANDLER, handler_version=STORY_NODE_VERSION,
        payload=StoryNode.model_validate({
            "title": "Survey handover", "visibility": "author_only",
            "fallback": {"key": "handover", "effect": "occurred", "summary": "The scheduled handover came due."},
        }).model_dump(mode="json"),
    )
    state = WorldState(
        entities={place: WorldEntity(id=place, kind="place", status="closed")},
        scheduled_events=[schedule], story_arrivals=[StoryArrival(trigger_id=trigger, actor=actor)],
    )
    with pytest.raises(ValueError, match="only becomes a world entity"):
        WorldState.model_validate(state.model_dump(mode="python") | {"entities": state.entities | {entrant: actor}})
    legitimate = settle_story_milestone(state, schedule, uuid4())
    assert not legitimate.milestone.arrival_actor_ids
    assert entrant not in apply_event(state, legitimate).entities
    forged = legitimate.model_copy(update={
        "milestone": legitimate.milestone.model_copy(update={"arrival_actor_ids": (entrant,)}),
    })
    with pytest.raises(InvalidEvent, match="world-state conditions"):
        apply_event(state, forged)


def test_staged_population_appears_in_measured_waves_and_can_enter_npc_context(tmp_path):
    world_app = build_application(data_directory=tmp_path, run_simulation_worker=False).state.worlds
    scope = local_identity(tmp_path)
    repository = world_app.repository
    jobs = SimulationJobs(repository)
    player, hall = uuid4(), uuid4()
    arrivals, schedules = [], []
    for wave in range(3):
        trigger = uuid4()
        actors = [
            WorldEntity(id=uuid4(), kind="character", name=f"Researcher {wave + 1}-{number + 1}", location_id=hall,
                        components={"public_role": "visiting researcher"})
            for number in range(40)
        ]
        arrivals.extend(StoryArrival(trigger_id=trigger, actor=actor, living_interval_days=5) for actor in actors)
        schedules.append(ScheduledEventRecord(
            id=trigger, due_tick=(wave + 1) * 60, phase="observation", handler_id=STORY_NODE_HANDLER,
            handler_version=STORY_NODE_VERSION, payload=StoryNode.model_validate({
                "title": f"Research cohort {wave + 1}", "visibility": "public",
                "fallback": {"key": "landed", "effect": "occurred", "summary": "The shuttle arrived."},
            }).model_dump(mode="json"),
        ))
    draft = WorldState(
        player_id=player, entities={
            player: WorldEntity(id=player, kind="character", name="Coordinator", location_id=hall),
            hall: WorldEntity(id=hall, kind="place", name="Research hall"),
        },
        story_arrivals=arrivals, scheduled_events=schedules,
    )
    source = write_world_pack(manifest=WorldPackManifest(pack_id="author.staged-ensemble", version="1.0.0", title="Research hall"),
                              template={"scenario": draft.model_dump(mode="json")})
    origin = "http://127.0.0.1:8000"
    app = create_app(world_app, LocalSession(str(scope.user_id), str(scope.tenant_id), frozenset({origin})))
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        upload = {"Origin": origin, "Content-Type": "application/zip"}
        preview = client.post("/api/v1/packs/import/preview", headers=upload, content=source).raise_for_status().json()
        imported = client.post("/api/v1/packs/import", headers=upload | {
            "Idempotency-Key": "researchers", "X-World-Pack-Sha256": preview["archive_sha256"],
        }, content=source).raise_for_status().json()
        world, branch = map(UUID, (imported["world_id"], imported["active_branch_id"]))
        path = f"/api/v1/worlds/{world}/view"
        for expected in (0, 40, 80, 120):
            if expected:
                _run_http_job(client, repository, jobs, scope, world, branch, "world-advance", 60)
            projection = client.get(path).raise_for_status().json()["state"]
            researchers = {UUID(ident) for ident, entity in projection["entities"].items()
                           if entity["components"].get("public_role") == "visiting researcher" and entity.get("status") == "active"}
            assert researchers == {entry.actor.id for entry in arrivals[:expected]}
            from world_engine.domain.open_actions import LIVING_NPC_BEAT_HANDLER

            beats = [s for s in repository.read_world(scope, world, branch).state.scheduled_events
                     if s.handler_id == LIVING_NPC_BEAT_HANDLER]
            assert len(beats) == expected
            assert {UUID(s.payload["actor_id"]) for s in beats} == researchers
            assert "story_arrivals" not in projection
        view = repository.read_world(scope, world, branch)
        assert [len(receipt.arrival_actor_ids) for receipt in view.state.story_milestones] == [40, 40, 40]
        for researcher in researchers:
            knowledge = build_agent_knowledge(view.state, researcher)
            assert player in {record.id for record in knowledge.visible_entities}
        assert repository.replay(scope, world, branch, from_genesis=True).state_hash == view.state_hash
