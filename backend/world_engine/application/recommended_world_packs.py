"""Player-facing world-pack recommendations backed by bundled authored sources."""

from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from world_engine.application.errors import ApplicationFailure
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.world_packs import OpeningPlayerSetup
from world_engine.domain.models import AccessScope


GENSOKYO_COLLECTOR_ID = "gensokyo-collector"
GENSOKYO_LIVING_V4_PACK_ID = "author.gensokyo-living-v4"


@lru_cache(maxsize=1)
def _gensokyo_collector_archive() -> bytes:
    """Build and retain the authored Living World V4 package for direct play."""
    from world_engine.content.gensokyo_living_v4 import build_living_v4_archive

    archive = build_living_v4_archive()
    with ZipFile(BytesIO(archive)) as package:
        manifest = json.loads(package.read("manifest.json"))
    if manifest.get("pack_id") != GENSOKYO_LIVING_V4_PACK_ID:
        raise RuntimeError("The bundled Gensokyo recommendation has an unexpected pack id.")
    return archive


@lru_cache(maxsize=1)
def _gensokyo_collector_summary() -> dict:
    """Cache light chapter and identity choices without constructing eleven full worlds."""
    from world_engine.content.gensokyo_chronology import CHAPTERS, HISTORY_WORKS
    from world_engine.content.gensokyo_reference import build_reference_entries
    from world_engine.content.gensokyo_world import _PLAYER_PROFILES
    from world_engine.content.gensokyo_living_v4 import LIVING_V4_PACK_TITLE, LIVING_V4_PACK_VERSION, living_player_profiles

    entries = {entry.source_key: entry for entry in build_reference_entries()}
    openings = []
    for chapter in CHAPTERS:
        past = [entries[key].content for key, work in HISTORY_WORKS.items()
                if work <= chapter.work and key != chapter.key]
        openings.append({
            "opening_id": chapter.key,
            "title": entries[chapter.key].title,
            "position": chapter.position,
            "known_history": [*past[-10:], chapter.position],
            "opening_state": {"player_name": "旅人", "place_name": entries[chapter.start].title},
            "player_profiles": living_player_profiles(_PLAYER_PROFILES),
        })
    return {
        "recommendation_id": GENSOKYO_COLLECTOR_ID,
        "title": "幻想乡典藏版",
        "description": "从幻想乡异变年代的多个篇章开局，并选择玩家角色身份。",
        "pack_id": GENSOKYO_LIVING_V4_PACK_ID,
        "version": LIVING_V4_PACK_VERSION,
        "package_title": LIVING_V4_PACK_TITLE,
        "can_import": True,
        "blockers": [],
        "story_openings": openings,
    }


class RecommendedWorldPackApplication:
    def __init__(self, world_packs: WorldPackApplication):
        self.world_packs = world_packs

    def list(self) -> dict:
        return {"items": [deepcopy(_gensokyo_collector_summary())]}

    def import_world(
        self,
        scope: AccessScope,
        recommendation_id: str,
        idempotency_key: str,
        opening_id: str,
        player_setup: OpeningPlayerSetup | None,
    ) -> dict:
        if recommendation_id != GENSOKYO_COLLECTOR_ID:
            raise ApplicationFailure("RECOMMENDED_PACK_NOT_FOUND", "找不到这个推荐世界包。", status_code=404)
        archive = _gensokyo_collector_archive()
        return self.world_packs.import_world(
            scope,
            archive,
            sha256(archive).hexdigest(),
            idempotency_key,
            opening_id,
            player_setup,
        )
