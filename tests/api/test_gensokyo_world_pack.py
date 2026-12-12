"""Verify the playable package uses the same import path as other worlds."""

from hashlib import sha256
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from world_engine.application.quoted_speech_guard import visible_dialogue_targets
from world_engine.application.simulation_jobs import SimulationJobs
from world_engine.application.visibility import project_player_state
from world_engine.application.world_packs import load_world_pack, write_world_pack
from world_engine.content.living_world_presets import attach_living_world_v2
from world_engine.content.gensokyo_cast_habitats import HABITATS
from world_engine.content.gensokyo_reference import _id
from world_engine.content.gensokyo_mist_reports import RUMOR_ID, report_id
from world_engine.content.gensokyo_living_v4 import build_living_v4_archive
from world_engine.content.gensokyo_world import (
    CAUSAL_PACK_VERSION,
    CHAPTERS,
    LEGACY_CAUSAL_PACK_VERSION,
    PREVIOUS_CAUSAL_PACK_VERSION,
    PRE_STRATEGY_FEEDBACK_CAUSAL_PACK_VERSION,
    _STANDING_RELATIONSHIP_GOALS,
    actor_id,
    build_archive,
    build_opening,
    world_source_index,
)
from world_engine.domain.components import PlaceRoute
from world_engine.domain.challenges import open_challenges, settle_challenge
from world_engine.domain.errors import InvalidEvent
from world_engine.domain.models import JobStatus, WorldState
from world_engine.domain.combat import combat_death_protection_enabled
from world_engine.domain.living_world_profiles import LivingWorldProfile
from world_engine.domain.npc_plans import NpcPlanStep
from world_engine.domain.npc_plans import NPC_SHARED_TRAINING_POLICY
from world_engine.rules.contracts import RuleContext
from world_engine.rules.engine import RULES_VERSION, route_access_reason
from world_engine.runtime import build_application, local_identity
from world_engine.simulation.npc_capabilities import build_default_npc_capability_registry, preflight_npc_plan_step
from world_engine.simulation.npc_routine_schedule import next_npc_routine_tick, npc_routine_candidate


def test_historical_red_mist_archive_keeps_original_registration(tmp_path):
    archived = Path(__file__).resolve().parents[2] / ".runtime/world-packs/gensokyo-world-1.3.0.zip"
    if not archived.is_file():
        pytest.skip("The original distributed 1.3.0 archive is unavailable on this host.")
    origin = "http://127.0.0.1:8000"
    with TestClient(build_application(data_directory=tmp_path, run_simulation_worker=False), base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        data = archived.read_bytes()
        headers = {"Content-Type": "application/zip", "Origin": origin}
        preview = client.post("/api/v1/packs/import/preview", headers=headers, content=data).raise_for_status().json()
        world = client.post("/api/v1/packs/import", headers=headers | {
            "X-World-Pack-Sha256": preview["archive_sha256"], "X-Story-Opening": "scarlet-mist",
            "Idempotency-Key": "historical-scarlet-mist",
        }, content=data).raise_for_status().json()
        view = client.get(f"/api/v1/worlds/{world['world_id']}/view", params={
            "mode": "author", "branch_id": world["active_branch_id"],
        }).raise_for_status().json()
        state = view["state"]
        assert state["metadata"]["pack_version"] == "1.3.0"
        old_report = next(row for row in state["challenges"] if row["challenge_id"] == str(report_id("observation")))
        assert "report" not in old_report and old_report["pass_level"] == "1"
        incident = next(row for row in state["scheduled_events"] if row["id"] == str(_id("world:incident:scarlet-mist")))
        variant, = incident["payload"]["variants"]
        assert [gate["kind"] for gate in variant["when"]] == ["challenge_passed", "world_condition"]


def test_red_mist_registration_requires_owned_sources_and_present_recipient():
    state = WorldState.model_validate(build_opening(CHAPTERS[0])["scenario"])
    player = state.player_id
    shrine = _id("place:shrine")
    actor = state.entities[player].model_copy(update={"location_id": shrine})
    at_shrine = state.model_copy(update={"entities": state.entities | {player: actor}})
    heard = report_id("hearsay")

    def available(scene):
        return {item["challenge_id"] for item in open_challenges(scene, player)}

    assert str(heard) in available(at_shrine)
    assert str(report_id("observation")) not in available(at_shrine)
    missing_source = at_shrine.model_copy(update={"knowledge": [row for row in state.knowledge if row.id != RUMOR_ID]})
    assert str(heard) not in available(missing_source)
    with pytest.raises(InvalidEvent):
        settle_challenge(missing_source, heard, player, _id("test:red-mist:unheard"))
    reimu = state.entities[actor_id("reimu")]
    absent = at_shrine.model_copy(update={"entities": at_shrine.entities | {
        reimu.id: reimu.model_copy(update={"location_id": _id("place:human-village")}),
    }})
    assert str(heard) not in available(absent)
    with pytest.raises(InvalidEvent):
        settle_challenge(absent, heard, player, _id("test:red-mist:absent"))


def test_gensokyo_authors_its_living_profile_instead_of_using_engine_theme_detection():
    opening = WorldState.model_validate(build_opening(CHAPTERS[0], causal_world=True)["scenario"])
    attached = attach_living_world_v2(opening, spotlight_limit=4)
    profile = LivingWorldProfile.model_validate(attached.metadata["living_world_profile"])
    actor = next(
        entity for entity in attached.entities.values()
        if entity.kind in {"character", "person"} and entity.id != attached.player_id
        and "inner_state" in entity.components
    )
    player = attached.entities[attached.player_id]
    place = attached.entities[player.location_id]

    assert profile.profile_id == "author.gensokyo-world"
    assert actor.components["inner_state"]["life_pursuit"] in profile.life_pursuits
    assert profile.regional_questions and profile.growth_tracks
    assert place.components["macro_state"]["clocks"][0]["title"] == profile.macro_clock.title


def test_scarlet_mist_scene_shows_the_current_lead_and_no_future_incident():
    scenario = build_opening(CHAPTERS[0])["scenario"]
    player = scenario["player_id"]
    opportunities = project_player_state(scenario, player)["scene_opportunities"]
    lead, = opportunities
    assert lead["place_name"] == "博丽神社"
    assert "红雾" in lead["title"]
    assert lead["draft"]["mode"] == "ask_gm"
    assert "contact_name" not in lead

    scenario["entities"][player]["location_id"] = str(_id("place:shrine"))
    present_lead, = project_player_state(scenario, player)["scene_opportunities"]
    assert present_lead["contact_name"] == "博丽灵梦"
    assert present_lead["draft"]["mode"] == "roleplay"

    scenario["current_tick"] = int(lead["deadline_tick"])
    assert "scene_opportunities" not in project_player_state(scenario, player)


def _reachable_with_available_permits(state: WorldState) -> set[UUID]:
    player = state.entities[state.player_id]
    grants = set(player.components["capabilities"]["grants"])
    challenges = {challenge.challenge_id: challenge for challenge in state.challenges}
    while True:
        reached = set()
        pending = [player.location_id]
        while pending:
            place = pending.pop()
            if place in reached:
                continue
            reached.add(place)
            actor = player.model_copy(update={"location_id": place, "components": player.components | {
                "capabilities": player.components["capabilities"] | {"grants": sorted(grants)},
            }})
            for raw in state.entities[place].components["place"]["routes"]:
                route = PlaceRoute.model_validate(raw)
                if route_access_reason(state, actor, route) is None:
                    pending.append(route.to_place_id)

        earned = {
            award.capability for reaction in state.story_reactions for award in reaction.node.fallback.awards
            if award.actor_id == player.id and all(
                (gate.kind == "challenge_passed" and challenges[gate.challenge_id].venue_id in reached
                 and gate.actor_id == player.id
                 and Decimal(player.components["skills"]["skills"][challenges[gate.challenge_id].skill_id]["level"])
                 >= challenges[gate.challenge_id].pass_level)
                or (gate.kind == "world_condition" and gate.condition.kind == "entity_status"
                    and state.entities[gate.condition.subject_id].status == gate.condition.status)
                for gate in reaction.when
            )
        }
        additional = earned - grants
        if not additional:
            return reached
        grants.update(additional)


def test_gensokyo_cast_and_access_across_imported_openings(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    repository = app.state.worlds.repository
    scope = local_identity(tmp_path)
    origin = "http://127.0.0.1:8000"
    archive = build_archive()
    headers = {"Content-Type": "application/zip", "Origin": origin}
    registry = world_source_index()
    cast = {actor_id(slug) for slug in HABITATS}
    accessible = set()

    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        preview = client.post("/api/v1/packs/import/preview", content=archive, headers=headers).raise_for_status().json()
        assert not preview["blockers"]
        assert [row["opening_id"] for row in preview["story_openings"]] == [chapter.key for chapter in CHAPTERS]

        previous = set()
        for chapter in CHAPTERS:
            created = client.post("/api/v1/packs/import", content=archive, headers=headers | {
                "Idempotency-Key": chapter.key,
                "X-World-Pack-Sha256": preview["archive_sha256"],
                "X-Story-Opening": chapter.key,
            }).raise_for_status().json()
            world_id, branch_id = map(UUID, (created["world_id"], created["active_branch_id"]))
            view = repository.read_world(scope, world_id, branch_id)
            state = view.state
            assert repository.replay(scope, world_id, branch_id, from_genesis=True).state_hash == view.state_hash
            assert all(citation.source_id in registry for row in state.world_book_entries
                       for citation in row.provenance.citations)
            present = cast.intersection(state.entities)
            assert previous <= present
            assert present == {goal.owner_id for goal in state.goals}
            assert present == {UUID(schedule.payload["actor_id"]) for schedule in state.scheduled_events
                               if schedule.handler_id == "npc.goal_review"}
            assert actor_id(chapter.contact) in present
            previous = present

            reached = _reachable_with_available_permits(state)
            accessible.update(actor for actor in present if state.entities[actor].location_id in reached)

    assert len(cast) == 116
    assert present == cast
    assert accessible == cast


def test_causal_19_adds_evidence_goals_and_preserves_18_and_17_builder_semantics():
    current = WorldState.model_validate(build_opening(CHAPTERS[0], causal_world=True)["scenario"])
    before_feedback = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version=PRE_STRATEGY_FEEDBACK_CAUSAL_PACK_VERSION,
    )["scenario"])
    previous = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version=PREVIOUS_CAUSAL_PACK_VERSION,
    )["scenario"])
    old = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version=LEGACY_CAUSAL_PACK_VERSION,
    )["scenario"])
    day = current.calendar.day_seconds
    current_reviews = [row for row in current.scheduled_events if row.handler_id == "npc.goal_review"]
    old_reviews = [row for row in old.scheduled_events if row.handler_id == "npc.goal_review"]

    assert sha256(build_archive(causal_world=True, pack_version="1.9.0")).hexdigest() == (
        "b7567be952bfaa6a5f25ced7a58f91d8b0c1da8cfd7cc9b74d011528909fdaee"
    )
    assert current.metadata["pack_version"] == CAUSAL_PACK_VERSION == "1.11.0"
    assert current.organizational_strategies and all(
        row.rules_version in {"organization_strategy.v1", "organization_strategy.v4"}
        for row in current.organizational_strategies.values()
    )
    assert before_feedback.metadata["pack_version"] == PRE_STRATEGY_FEEDBACK_CAUSAL_PACK_VERSION
    assert before_feedback.organizational_strategies and all(
        row.rules_version in {"organization_strategy.v1", "organization_strategy.v3"}
        for row in before_feedback.organizational_strategies.values()
    )
    assert current.metadata["npc_recurrent_arrival_reviews_v1"] is True
    assert current.metadata["npc_goal_choice_ignition_v1"] is True
    assert current.metadata["social_contact_personality_v2"] is True
    assert len(current_reviews) == len({goal.owner_id for goal in current.goals})
    assert len({row.due_tick for row in current_reviews}) == len(current_reviews)
    assert all(row.repeat_ticks == 14 * day and row.max_runs == 20_000 for row in current_reviews)

    assert previous.metadata["pack_version"] == PREVIOUS_CAUSAL_PACK_VERSION
    assert previous.metadata["npc_recurrent_arrival_reviews_v1"] is True
    assert previous.metadata.get("npc_goal_choice_ignition_v1") is None
    assert previous.metadata.get("social_contact_personality_v2") is None
    assert sha256(build_archive(
        causal_world=True, pack_version=PREVIOUS_CAUSAL_PACK_VERSION,
    )).hexdigest() == "609ef867058a9131eacfe30837cfaafa3306374b45dfcea20ce8b0d15db65cc1"
    old_standing_ids = {actor_id(key) for key in _STANDING_RELATIONSHIP_GOALS}
    assert old.metadata["pack_version"] == LEGACY_CAUSAL_PACK_VERSION
    assert old.metadata.get("npc_recurrent_arrival_reviews_v1") is None
    assert old.metadata.get(NPC_SHARED_TRAINING_POLICY) is None
    assert {UUID(row.payload["actor_id"]) for row in old_reviews if row.repeat_ticks is not None} == (
        {goal.owner_id for goal in old.goals} & old_standing_ids
    )

    arrivals = {arrival.actor.id: arrival for arrival in current.story_arrivals}
    mystia, yuuka, minoriko = (actor_id(key) for key in ("mystia", "yuuka", "minoriko"))
    mystia_arrival, yuuka_arrival, minoriko_arrival = (arrivals[ident] for ident in (mystia, yuuka, minoriko))
    assert current.metadata[NPC_SHARED_TRAINING_POLICY] is True

    main_goals = {goal.owner_id: goal for goal in current.goals if goal.id == _id("world:goal:reimu")
                  or goal.id == _id("world:goal:marisa")}
    reimu_goal = main_goals[actor_id("reimu")]
    assert {condition.kind for condition in reimu_goal.conditions} == {"reach_location", "npc_action_completed"}
    reimu_action = next(condition for condition in reimu_goal.conditions if condition.kind == "npc_action_completed")
    assert reimu_action.capability_id == "world.action.explore.v1"
    assert reimu_action.argument_key == "focus"
    assert reimu_action.argument_value == "核对人里异状最先出现的地点和时辰"
    marisa_goal = main_goals[actor_id("marisa")]
    assert not marisa_goal.auto_complete and not marisa_goal.conditions
    mountain = WorldState.model_validate(build_opening(CHAPTERS[3], causal_world=True)["scenario"])
    nitori_goal = next(goal for goal in mountain.goals if goal.id == _id("world:goal:nitori"))
    nitori_action = next(condition for condition in nitori_goal.conditions if condition.kind == "npc_action_completed")
    assert nitori_action.capability_id == "world.action.explore.v1"
    assert nitori_action.argument_value == "实测山溪水位升降和水轮供水稳定性"
    assert all(
        not goal.auto_complete or bool(goal.conditions)
        for goal in current.goals
    )
    assert all(
        "reach_location" not in {condition.kind for condition in goal.conditions}
        or "npc_action_completed" in {condition.kind for condition in goal.conditions}
        for goal in current.goals
    )
    for arrival in current.story_arrivals:
        for goal in arrival.goals:
            kinds = {condition.kind for condition in goal.conditions}
            assert not goal.auto_complete or bool(kinds)
            assert "reach_location" not in kinds or "npc_action_completed" in kinds

    mystia_goal, = [goal for goal in mystia_arrival.goals if goal.id == _id("world:role-goal:mystia:practice")]
    assert mystia_goal.auto_complete is True
    assert mystia_goal.conditions[0].kind == "skill_practice_minimum"
    assert mystia_goal.conditions[0].quantity == 2 * 3600
    mystia_skill = mystia_goal.conditions[0].skill_id
    assert mystia_skill in mystia_arrival.actor.components["skills"]["skills"]

    yuuka_goal, = [goal for goal in yuuka_arrival.goals if goal.id == _id("world:role-goal:yuuka:practice")]
    assert yuuka_goal.conditions[0].kind == "skill_practice_minimum"
    assert yuuka_goal.conditions[0].skill_id in yuuka_arrival.actor.components["skills"]["skills"]

    assert not any(goal.id == _id("world:role-goal:minoriko:autumn-sister")
                   for goal in minoriko_arrival.goals)

    minoriko_goal, = [goal for goal in mountain.goals
                      if goal.id == _id("world:role-goal:minoriko:autumn-sister")]
    assert minoriko_goal.counterpart_id == actor_id("shizuha")
    assert minoriko_goal.conditions[0].kind == "npc_action_completed"
    assert minoriko_goal.conditions[0].argument_key == "utterance"
    assert minoriko_goal.conditions[0].argument_value == "交流本季花期和收获"
    assert actor_id("shizuha") in {
        relation.to_id if relation.from_id == minoriko else relation.from_id
        for relation in mountain.relations
        if relation.from_id == minoriko or relation.to_id == minoriko
    }
    world_id, command_id = uuid4(), uuid4()
    train = preflight_npc_plan_step(
        mountain, mystia,
        NpcPlanStep(
            capability_id="world.action.train.v1",
            arguments={"skill_id": mystia_skill, "duration_ticks": 2 * 3600},
        ),
        RuleContext(
            world_id=world_id, branch_id=uuid5(world_id, "branch"), command_id=command_id,
            actor_id=mystia, ruleset_version=RULES_VERSION,
        ),
        registry=build_default_npc_capability_registry(),
    )
    assert train.status == "interval_required" and train.required_ticks == 2 * 3600

    previous_opening = WorldState.model_validate(build_opening(
        CHAPTERS[0], causal_world=True, pack_version=PREVIOUS_CAUSAL_PACK_VERSION,
    )["scenario"])
    previous_reimu = next(goal for goal in previous_opening.goals if goal.id == _id("world:goal:reimu"))
    previous_marisa = next(goal for goal in previous_opening.goals if goal.id == _id("world:goal:marisa"))
    assert previous_reimu.conditions == [
        next(condition for condition in previous_reimu.conditions if condition.kind == "reach_location")
    ]
    assert previous_reimu.auto_complete is True
    assert previous_marisa.auto_complete is True

    old_arrivals = {arrival.actor.id: arrival for arrival in old.story_arrivals}
    assert all(
        not any(goal.id in {
            _id("world:role-goal:mystia:practice"), _id("world:role-goal:yuuka:practice"),
            _id("world:role-goal:minoriko:autumn-sister"),
        } for goal in old_arrivals[ident].goals)
        for ident in (mystia, yuuka, minoriko)
    )


def test_red_mist_save_opens_the_full_timeline_with_private_knowledge(tmp_path):
    source = load_world_pack(build_archive(causal_world=True))
    opening = source.template["story_openings"][0]
    scenario = opening["scenario"]
    trigger = next(row for row in scenario["story_followups"] if row["node"]["title"] == "迟来的春天")
    arrival = next(row for row in scenario["story_arrivals"] if row["actor"]["id"] == str(actor_id("yukari")))
    assert arrival["trigger_id"] == trigger["followup_id"]
    assert trigger["delay_ticks"] > 24 * 3600
    assert next(row for row in scenario["world_book_entries"] if row["source_key"] == "yukari")[
        "visibility"
    ] == "author_only"
    assert len(scenario["story_arrivals"]) == 107

    # Run the published opening and its actual arrival definitions with a short
    # author-configured clock. The release's multi-month interval is checked above.
    main = next(row for row in scenario["scheduled_events"] if row["id"] == trigger["after_id"])
    main["due_tick"] = 2
    for followup in scenario["story_followups"]:
        followup["delay_ticks"] = 3
    player_spec = scenario["entities"][scenario["player_id"]]
    player_spec["location_id"] = str(_id("place:shrine"))
    archive = write_world_pack(manifest=source.manifest, template={"story_openings": [opening]})
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    scope = local_identity(tmp_path)
    repository = app.state.worlds.repository
    jobs = SimulationJobs(repository)
    origin = "http://127.0.0.1:8000"
    headers = {"Origin": origin, "Content-Type": "application/zip"}
    yukari = actor_id("yukari")
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        preview = client.post("/api/v1/packs/import/preview", content=archive, headers=headers).raise_for_status().json()
        created = client.post("/api/v1/packs/import", content=archive, headers=headers | {
            "Idempotency-Key": "red-mist-with-continuation", "X-World-Pack-Sha256": preview["archive_sha256"],
            "X-Story-Opening": "scarlet-mist",
        }).raise_for_status().json()
        world_id, branch_id = map(UUID, (created["world_id"], created["active_branch_id"]))
        before = repository.read_world(scope, world_id, branch_id)
        assert yukari not in before.state.entities
        assert all(record.holder_id != yukari for record in before.state.knowledge)
        path = f"/api/v1/worlds/{world_id}"
        netherworld = _id("place:netherworld")
        assert before.state.entities[netherworld].status == "closed"
        route_options = client.get(f"{path}/view").raise_for_status().json()["state"]["travel_options"]
        assert all(row["destination_name"] != "冥界" for row in route_options)
        permit_id = _id("world:passage:gensokyo.netherworld_passage")
        filed = client.post(f"{path}/challenges/{permit_id}/attempt", headers={"Idempotency-Key": "netherworld-permit"}, json={
            "branch_id": str(branch_id), "actor_id": scenario["player_id"], "expected_state_version": str(before.branch.state_version),
        }).raise_for_status().json()
        assert filed["passed"]
        before = repository.read_world(scope, world_id, branch_id)
        assert "gensokyo.netherworld_passage" not in before.state.entities[before.state.player_id].components[
            "capabilities"
        ]["grants"]
        def advance_until(target):
            now = repository.read_world(scope, world_id, branch_id)
            job = client.post(f"{path}/world-advance", headers={"Idempotency-Key": f"continue-to-{target}"}, json={
                "branch_id": str(branch_id), "expected_state_version": str(now.branch.state_version),
                "duration_seconds": target - now.state.current_tick,
            }).raise_for_status().json()
            lease = repository.claim_job("gensokyo-continuation")
            assert lease is not None and lease.job_id == UUID(job["job_id"])
            for _ in range(96):
                jobs.advance(scope, lease)
                if repository.read_job(scope, lease.job_id).status == JobStatus.SUCCEEDED:
                    break
            assert repository.read_job(scope, lease.job_id).status == JobStatus.SUCCEEDED

        late_report = str(_id("world:incident:unclaimed-land:report"))

        def view():
            return client.get(f"{path}/view").raise_for_status().json()["state"]

        assert all(row["challenge_id"] != late_report for row in view()["local_challenges"])
        advance_until(65)
        assert any(row["challenge_id"] == late_report for row in view()["local_challenges"])
        middle = repository.read_world(scope, world_id, branch_id)
        report = client.post(f"{path}/challenges/{late_report}/attempt", headers={"Idempotency-Key": "later-report"}, json={
            "branch_id": str(branch_id), "actor_id": scenario["player_id"],
            "expected_state_version": str(middle.branch.state_version),
        }).raise_for_status().json()
        assert report["passed"]
        advance_until(90)
        assert all(row["challenge_id"] != late_report for row in view()["local_challenges"])
        after = repository.read_world(scope, world_id, branch_id)
        assert after.state.entities[yukari].name == "八云紫"
        assert {goal.owner_id for goal in after.state.goals} == {actor_id(key) for key in HABITATS}
        reachable = _reachable_with_available_permits(after.state)
        assert all(after.state.entities[actor_id(key)].location_id in reachable for key in HABITATS)
        assert all(entity.status == "active" for entity in after.state.entities.values())
        assert next(entry for entry in after.state.world_book_entries if entry.source_key == "yukari").visibility == "public"
        assert str(actor_id("sanae")) in after.state.entities[_id("organization:moriya-faith")].components[
            "governance"
        ]["members"]
        route_options = client.get(f"{path}/view").raise_for_status().json()["state"]["travel_options"]
        assert any(row["destination_name"] == "冥界" for row in route_options)
        established, = [record for record in after.state.knowledge if record.holder_id == yukari]
        assert established.received_tick == 5
        assert established.visibility.policy == "private"
        assert established.source_event_id is not None and established.provenance[0].kind == "pack"
        assert any(row.handler_id == "npc.goal_review" and row.payload["actor_id"] == str(yukari)
                   for row in after.state.scheduled_events)
        yukari_review = next(row for row in after.state.scheduled_events
                             if row.handler_id == "npc.goal_review" and row.payload["actor_id"] == str(yukari))
        assert yukari_review.repeat_ticks == 14 * after.state.calendar.day_seconds
        assert yukari_review.max_runs == 20_000
        assert repository.replay(scope, world_id, branch_id, from_genesis=True).state_hash == after.state_hash


def test_reimu_has_recurring_patrol_with_weather_fallback():
    state = WorldState.model_validate(build_opening(CHAPTERS[0])["scenario"])
    reimu = actor_id("reimu")
    excluded = set(state.entities) - {reimu}
    day = state.calendar.day_seconds
    due = next_npc_routine_tick(state, 2 * day, excluded_actor_ids=excluded)
    assert due is not None and due > day
    travel = npc_routine_candidate(state.model_copy(update={"current_tick": due}), excluded_actor_ids=excluded)
    assert travel is not None and travel.actor_id == reimu
    assert travel.reason == "primary"

    village = state.entities[_id("place:human-village")]
    village_place = village.components["place"] | {"environment": {"weather": "storm"}}
    changed = village.model_copy(update={"components": village.components | {"place": village_place}})
    storm = state.model_copy(update={"entities": state.entities | {village.id: changed}, "current_tick": due})
    assert npc_routine_candidate(storm, excluded_actor_ids=excluded) is None


def test_every_original_actor_is_an_eligible_dialogue_target_at_their_opening_location():
    state = WorldState.model_validate(build_opening(CHAPTERS[-1])["scenario"])
    player = state.entities[state.player_id]
    actors = {actor_id(key) for key in HABITATS}
    venues = {state.entities[ident].location_id for ident in actors}
    eligible = set()
    for venue in venues:
        visitor = player.model_copy(update={"location_id": venue})
        current = state.model_copy(update={"entities": state.entities | {player.id: visitor}})
        eligible.update(UUID(ident) for ident in visible_dialogue_targets(current, player.id))
    assert actors <= eligible


def test_living_v4_welcome_letter_can_be_read_and_replied_to_through_http(tmp_path):
    archive = build_living_v4_archive()
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    repository = app.state.worlds.repository
    scope = local_identity(tmp_path)
    origin = "http://127.0.0.1:8000"
    headers = {"Origin": origin, "Content-Type": "application/zip"}
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        preview = client.post("/api/v1/packs/import/preview", headers=headers, content=archive).raise_for_status().json()
        created = client.post("/api/v1/packs/import", headers=headers | {
            "X-World-Pack-Sha256": preview["archive_sha256"],
            "X-Story-Opening": "lunar-envoys",
            "Idempotency-Key": "living-v4-letter-reply",
        }, content=archive).raise_for_status().json()
        world_id, branch_id = map(UUID, (created["world_id"], created["active_branch_id"]))
        path = f"/api/v1/worlds/{world_id}"
        before = repository.read_world(scope, world_id, branch_id)
        letter, = before.state.async_letters
        assert letter.sender_id == actor_id("eirin")
        assert letter.delivery_place_id == before.state.entities[before.state.player_id].location_id
        assert before.state.entities[letter.delivery_place_id].name == "永远亭"
        projected, = project_player_state(
            before.state.model_dump(mode="json"), str(before.state.player_id)
        )["own_private_letters"]
        assert projected["can_read"] and projected["can_reply"]
        assert "红雾" not in letter.text and "永远亭" in letter.text

        session_id = uuid4()
        player_id = before.state.player_id

        def send_scene_action(action, text):
            current = repository.read_world(scope, world_id, branch_id)
            request_id = uuid4()
            prepared = client.post(f"{path}/messages", headers={
                "Origin": origin, "Idempotency-Key": str(request_id),
            }, json={
                "world_id": str(world_id), "branch_id": str(branch_id), "request_id": str(request_id),
                "session_id": str(session_id), "actor_id": str(player_id),
                "expected_state_version": str(current.branch.state_version),
                "mode": "action", "text": text, "draft": {"operation": "prepare"},
                "scene_action": action,
            }).raise_for_status().json()
            draft = prepared["action_draft"]
            assert draft["can_confirm"] and not prepared["world_effect"]
            confirmation_id = uuid4()
            return client.post(f"{path}/messages", headers={
                "Origin": origin, "Idempotency-Key": str(confirmation_id),
            }, json={
                "world_id": str(world_id), "branch_id": str(branch_id), "request_id": str(confirmation_id),
                "session_id": str(session_id), "actor_id": str(player_id),
                "expected_state_version": str(current.branch.state_version),
                "mode": "action", "text": "确认", "draft": {
                    "operation": "confirm", "draft_id": draft["draft_id"], "revision": draft["revision"],
                },
            }).raise_for_status().json()

        read = send_scene_action({
            "kind": "async_letter", "letter_id": str(letter.letter_id), "operation": "read",
        }, "我拆开读永琳送来的信")
        assert read["world_effect"]
        after_read = repository.read_world(scope, world_id, branch_id)
        assert after_read.state.async_letters[0].read_tick == after_read.state.current_tick
        assert after_read.state.async_letters[0].reply_letter_id is None

        reply_text = "信收到了。我会先看看永远亭周围的状况，再决定要不要加入调查。"
        reply = send_scene_action({
            "kind": "async_letter", "letter_id": str(letter.letter_id), "operation": "reply",
            "reply_text": reply_text,
        }, "写信回复永琳")
        assert reply["world_effect"]
        replay = repository.replay(scope, world_id, branch_id, from_genesis=True)
        parent = next(row for row in replay.state.async_letters if row.letter_id == letter.letter_id)
        sent, = [row for row in replay.state.async_letters if row.reply_to_letter_id == letter.letter_id]
        assert parent.reply_letter_id == sent.letter_id and parent.read_tick is not None
        assert sent.text == reply_text
        assert sent.delivery_place_id == before.state.entities[player_id].location_id
        assert sent.delivered_tick == replay.state.current_tick


def test_living_v4_registered_spell_card_contest_keeps_health_unchanged(tmp_path):
    source = load_world_pack(build_living_v4_archive())
    template = source.template
    red_mist = next(row for row in template["story_openings"] if row["opening_id"] == "scarlet-mist")
    scenario = red_mist["scenario"]
    player_id = scenario["player_id"]
    reimu_id = str(actor_id("reimu"))
    shrine_id = str(_id("place:shrine"))
    scenario["entities"][player_id]["location_id"] = shrine_id
    for item in scenario["entities"].values():
        artifact = item.get("components", {}).get("narrative_artifact")
        if artifact and artifact.get("tracking_version") == "held_item_location.v1" and artifact.get("holder_id") == player_id:
            item["location_id"] = shrine_id
    scenario["entities"][player_id]["components"]["health"] = {"current": 1, "maximum": 1}
    reimu_spec = scenario["entities"][reimu_id]
    reimu_spec["location_id"] = shrine_id
    reimu_spec["components"]["health"] = {"current": 1, "maximum": 1}
    declaration_skill = scenario["entities"][player_id]["components"]["skills"]["skills"]["gensokyo.declaration"]
    declaration_skill.update({"level": "12", "experience": 200, "trained_ticks": 60_000,
                              "last_practiced_tick": 0})
    prepared_state = WorldState.model_validate(scenario)
    reimu = prepared_state.entities[actor_id("reimu")]
    assert combat_death_protection_enabled(prepared_state, reimu) is False
    archive = write_world_pack(manifest=source.manifest, template=template, assets=source.assets)

    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    repository = app.state.worlds.repository
    scope = local_identity(tmp_path)
    origin = "http://127.0.0.1:8000"
    headers = {"Origin": origin, "Content-Type": "application/zip"}
    with TestClient(app, base_url=origin) as client:
        client.get("/api/v1/session").raise_for_status()
        preview = client.post("/api/v1/packs/import/preview", headers=headers, content=archive).raise_for_status().json()
        created = client.post("/api/v1/packs/import", headers=headers | {
            "X-World-Pack-Sha256": preview["archive_sha256"],
            "X-Story-Opening": "scarlet-mist",
            "Idempotency-Key": "living-v4-contest-nonlethal",
        }, content=archive).raise_for_status().json()
        world_id, branch_id = map(UUID, (created["world_id"], created["active_branch_id"]))
        path = f"/api/v1/worlds/{world_id}"
        player_id = UUID(player_id)

        def read():
            return repository.read_world(scope, world_id, branch_id)

        def player_view():
            return client.get(f"{path}/view", params={"branch_id": str(branch_id)}).raise_for_status().json()["state"]

        challenge_id = _id("world:challenge:declaration")
        contest, = player_view()["local_contests"]
        assert contest["can_invite"] is False
        assert contest["qualification"]["title"] == "博丽神社的符卡声明"
        assert contest["qualification"]["skill_label"] == "符卡声明"
        assert contest["qualification"]["pass_level"] == "12"
        assert contest["qualification"]["completion_required"] is True
        assert contest["qualification"]["public_details_available"] is True
        assert not {"current_level", "passed", "report"} & contest["qualification"].keys()
        challenge = read()
        attempted = client.post(f"{path}/challenges/{challenge_id}/attempt", headers={
            "Origin": origin, "Idempotency-Key": str(uuid4()),
        }, json={
            "branch_id": str(branch_id), "actor_id": str(player_id),
            "expected_state_version": str(challenge.branch.state_version),
        })
        assert attempted.status_code == 200, attempted.text
        response = attempted.json()
        assert response["passed"] is True
        assert player_view()["local_contests"][0]["can_invite"] is True

        before_contest = read().state
        reimu = before_contest.entities[actor_id("reimu")]
        health_before = {
            ident: before_contest.entities[ident].components["health"]
            for ident in (player_id, reimu.id)
        }
        contest_id = _id("world:contest:shrine")

        def contest_action(action):
            current = read()
            return client.post(f"{path}/contests", headers={
                "Origin": origin, "Idempotency-Key": str(uuid4()),
            }, json={
                "branch_id": str(branch_id), "actor_id": str(player_id),
                "expected_state_version": str(current.branch.state_version), "action": action,
            }).raise_for_status().json()

        invite = contest_action({
            "operation": "invite", "definition_id": str(contest_id),
            "recipient_id": str(reimu.id), "routine": "boundary-line",
        })
        assert invite["status"] == "invited"
        assert contest_action({"operation": "ask_npc", "contest_id": invite["contest_id"]})["status"] == "accepted"
        score = contest_action({"operation": "settle", "contest_id": invite["contest_id"]})
        assert score["status"] == "settled" and score["rounds"] == 3

        final = read().state
        assert {
            ident: final.entities[ident].components["health"] for ident in health_before
        } == health_before
        assert combat_death_protection_enabled(final, final.entities[reimu.id]) is False
        assert final.entities[player_id].components.get("combat_encounter") is None
        assert final.entities[reimu.id].components.get("combat_encounter") is None
