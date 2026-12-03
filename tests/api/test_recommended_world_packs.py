"""Player-visible recommendations use bundled sources and normal world-pack import validation."""

from io import BytesIO
import json
from zipfile import ZipFile
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from world_engine.application import recommended_world_packs
from world_engine.application.recommended_world_packs import (
    GENSOKYO_COLLECTOR_ID,
    GENSOKYO_LIVING_V4_PACK_ID,
    RecommendedWorldPackApplication,
)
from world_engine.content.gensokyo_chronology import CHAPTERS
from world_engine.content.gensokyo_living_v4 import LIVING_V4_PACK_VERSION
from world_engine.runtime import build_application, local_identity


def test_recommendation_list_uses_cached_light_summary_without_building_archive(monkeypatch):
    monkeypatch.setattr(
        recommended_world_packs,
        "_gensokyo_collector_archive",
        lambda: pytest.fail("listing recommendations must not build or unpack the world package"),
    )

    result = RecommendedWorldPackApplication(None).list()
    [item] = result["items"]

    assert item["recommendation_id"] == GENSOKYO_COLLECTOR_ID
    assert item["pack_id"] == GENSOKYO_LIVING_V4_PACK_ID
    assert item["version"] == LIVING_V4_PACK_VERSION
    assert [opening["opening_id"] for opening in item["story_openings"]] == [chapter.key for chapter in CHAPTERS]
    assert len(item["story_openings"]) == 11
    for opening, chapter in zip(item["story_openings"], CHAPTERS, strict=True):
        assert opening["known_history"][-1] == chapter.position
        assert opening["opening_state"]["place_name"]
        if chapter.start == "eientei":
            assert opening["opening_state"]["place_name"] == "永远亭"
    assert [profile["profile_id"] for profile in item["story_openings"][0]["player_profiles"]] == [
        "village-visitor", "food-independent",
    ]


def test_recommended_gensokyo_living_v4_import_selects_chapter_and_both_player_profiles(tmp_path):
    app = build_application(data_directory=tmp_path, run_simulation_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.get("/api/v1/session").raise_for_status()

        # Existing background starts remain available alongside the recommendation.
        existing = client.get("/api/v1/packs").raise_for_status().json()["items"]
        assert {item["pack_id"] for item in existing} == {
            "low_magic_feudal", "modern_city", "long_life_cultivation",
        }

        listed = client.get("/api/v1/packs/recommended").raise_for_status().json()["items"]
        [recommended] = listed
        assert recommended["pack_id"] == GENSOKYO_LIVING_V4_PACK_ID
        opening = next(
            item for item in recommended["story_openings"] if item["opening_id"] == "mountain-shrine"
        )

        for index, profile_id in enumerate(("village-visitor", "food-independent")):
            key = f"gensokyo-recommended-{index}"
            payload = {
                "opening_id": opening["opening_id"],
                "player_setup": {"profile_id": profile_id, "name": f"典藏测试角色{index}"},
            }
            headers = {"Idempotency-Key": key}
            created = client.post(
                f"/api/v1/packs/recommended/{GENSOKYO_COLLECTOR_ID}/import",
                json=payload,
                headers=headers,
            ).raise_for_status().json()

            scope = local_identity(tmp_path)
            view = app.state.worlds.repository.read_world(
                scope, UUID(created["world_id"]), UUID(created["active_branch_id"]),
            )
            state = view.state
            player = state.entities[state.player_id]
            selected_profile = next(
                profile for profile in opening["player_profiles"] if profile["profile_id"] == profile_id
            )
            assert state.metadata["pack_id"] == GENSOKYO_LIVING_V4_PACK_ID
            assert state.metadata["pack_version"] == LIVING_V4_PACK_VERSION
            assert state.metadata["world_pack_story_opening_id"] == opening["opening_id"]
            assert player.name == f"典藏测试角色{index}"
            assert player.components["public_role"] == selected_profile["title"]
            if profile_id == "food-independent":
                assert "food" not in player.components.get("needs", {})

            duplicate = client.post(
                f"/api/v1/packs/recommended/{GENSOKYO_COLLECTOR_ID}/import",
                json=payload,
                headers=headers,
            ).raise_for_status().json()
            assert duplicate["world_id"] == created["world_id"]
            assert duplicate["duplicate"] is True


def test_bundled_manifest_id_matches_the_recommended_living_v4_pack():
    with ZipFile(BytesIO(recommended_world_packs._gensokyo_collector_archive())) as package:
        manifest = json.loads(package.read("manifest.json"))

    assert manifest["pack_id"] == GENSOKYO_LIVING_V4_PACK_ID == "author.gensokyo-living-v4"
