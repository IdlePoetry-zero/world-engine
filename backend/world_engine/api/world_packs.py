"""Bounded, authenticated world template ZIP operations."""

from typing import Annotated
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Header, Request
from fastapi.responses import Response
from pydantic import StringConstraints, ValidationError
from starlette.concurrency import run_in_threadpool

from world_engine.application.errors import ApplicationFailure
from world_engine.application.authored_world_pack_builder import (
    AuthoredWorldPackBuildError, AuthoredWorldPackBuilder, loads_authored_world_pack,
)
from world_engine.application.recommended_world_packs import RecommendedWorldPackApplication
from world_engine.application.template_migration import TemplateMigrationApplication
from world_engine.application.world_pack_import import WorldPackApplication
from world_engine.application.world_packs import (
    MAX_WORLD_PACK_BYTES, STORY_OPENING_ID_PATTERN, OpeningPlayerSetup, WorldPackArchiveError,
)
from world_engine.domain.json_types import JsonObject
from world_engine.domain.models import MembershipRole

from .contracts import RequestModel
from .serialization import wire


async def _archive_body(request: Request) -> bytes:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/zip":
        raise ApplicationFailure("WORLD_PACK_FORMAT_REQUIRED", "请上传世界包 ZIP。", status_code=415)
    return await _bounded_pack_body(request)


async def _bounded_pack_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WORLD_PACK_BYTES:
            raise ApplicationFailure("WORLD_PACK_TOO_LARGE", "世界包资料超出大小限制。", status_code=413)
        body.extend(chunk)
    return bytes(body)


class TemplateUpdateCommit(RequestModel):
    preview_id: UUID
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class PackAuthoringPreview(RequestModel):
    manifest: JsonObject
    template: JsonObject


class PackAuthoringExport(PackAuthoringPreview):
    expected_archive_sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class RecommendedWorldPackImport(RequestModel):
    opening_id: Annotated[str, StringConstraints(pattern=STORY_OPENING_ID_PATTERN)]
    player_setup: OpeningPlayerSetup | None = None


async def _pack_authoring_body(request: Request, contract: type[PackAuthoringPreview]):
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise ApplicationFailure("PACK_AUTHORING_JSON_REQUIRED", "请提交 JSON 世界包清单和开局模板。", status_code=415)
    raw = await _bounded_pack_body(request)
    try:
        return contract.model_validate(loads_authored_world_pack(raw.decode("utf-8")))
    except (ValueError, UnicodeError, RecursionError):
        raise ApplicationFailure("PACK_AUTHORING_INPUT_INVALID", "请核对清单、开局模板与预览摘要。", status_code=422) from None


def world_pack_router(service: WorldPackApplication, scope, authoring=None):
    router = APIRouter(prefix="/api/v1")
    pack_authoring = AuthoredWorldPackBuilder()
    recommended = RecommendedWorldPackApplication(service)

    @router.get("/packs/recommended")
    async def list_recommended_world_packs(request: Request):
        scope(request)
        return wire(await run_in_threadpool(recommended.list))

    @router.post("/packs/recommended/{recommendation_id}/import", status_code=201)
    async def import_recommended_world_pack(
        request: Request,
        recommendation_id: str,
        body: RecommendedWorldPackImport,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=200)],
    ):
        identity = scope(request)
        return wire(await run_in_threadpool(
            recommended.import_world,
            identity,
            recommendation_id,
            idempotency_key,
            body.opening_id,
            body.player_setup,
        ))

    async def validate_author_pack(body: PackAuthoringPreview):
        try:
            preview = await run_in_threadpool(pack_authoring.build, {"manifest": body.manifest, "template": body.template})
        except AuthoredWorldPackBuildError as error:
            message = f"{error.path} · {error}" if error.path else str(error)
            raise ApplicationFailure("PACK_AUTHORING_ALIAS_INVALID", message, status_code=422) from None
        except WorldPackArchiveError as error:
            raise ApplicationFailure(error.code, str(error), status_code=422) from None
        importing = await run_in_threadpool(service.preview, preview.archive)
        if not importing["can_import"]:
            message = " ".join(importing["blockers"][:3]) or "当前引擎无法导入该世界包。"
            raise ApplicationFailure("PACK_AUTHORING_IMPORT_BLOCKED", message, status_code=422)
        return preview

    @router.post("/packs/authoring/preview")
    async def preview_author_pack(request: Request):
        scope(request)
        return wire((await validate_author_pack(await _pack_authoring_body(request, PackAuthoringPreview))).report)

    @router.post("/packs/authoring/export")
    async def export_author_pack(request: Request):
        scope(request)
        body = await _pack_authoring_body(request, PackAuthoringExport)
        preview = await validate_author_pack(body)
        if preview.archive_sha256 != body.expected_archive_sha256:
            raise ApplicationFailure("PACK_AUTHORING_PREVIEW_CHANGED", "开局内容与预览不一致，请重新预览。")
        return Response(
            preview.archive, media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="world-pack.zip"',
                     "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.post("/packs/import/preview")
    async def preview_world_pack(request: Request):
        data = await _archive_body(request)
        return wire(await run_in_threadpool(service.preview, data))

    @router.post("/packs/import", status_code=201)
    async def import_world_pack(
        request: Request,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=200)],
        x_world_pack_sha256: Annotated[str, Header(pattern=r"^[a-f0-9]{64}$")],
        x_story_opening: Annotated[str | None, Header(pattern=STORY_OPENING_ID_PATTERN)] = None,
        x_player_setup: Annotated[str | None, Header(max_length=4096)] = None,
        x_enable_living_world_v2: Annotated[bool, Header()] = False,
    ):
        identity = scope(request)
        try:
            setup = OpeningPlayerSetup.model_validate_json(unquote(x_player_setup, errors="strict")) if x_player_setup else None
        except (ValidationError, UnicodeError) as error:
            raise ApplicationFailure("PLAYER_SETUP_INVALID", "请核对开局角色的资料。", status_code=422) from error
        data = await _archive_body(request)
        return wire(await run_in_threadpool(service.import_world, identity, data, x_world_pack_sha256, idempotency_key,
                                            x_story_opening, setup, enable_living_world_v2=x_enable_living_world_v2))

    @router.get("/worlds/{world_id}/source-world-pack")
    def download_author_source_package(request: Request, world_id: UUID):
        return Response(
            service.author_source(scope(request), world_id), media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="author-world-pack-{world_id}.zip"',
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            },
        )

    if authoring is not None:
        migration = TemplateMigrationApplication(service, authoring)

        @router.post("/worlds/{world_id}/template-updates/preview")
        async def preview_template_update(request: Request, world_id: UUID, branch_id: UUID):
            identity = scope(request)
            await run_in_threadpool(service.worlds.repository.authorize_role, identity, world_id,
                                    {MembershipRole.OWNER, MembershipRole.EDITOR})
            data = await _archive_body(request)
            return wire(await run_in_threadpool(migration.preview, identity, world_id, branch_id, data))

        @router.post("/worlds/{world_id}/template-updates", status_code=201)
        def apply_template_update(request: Request, world_id: UUID, body: TemplateUpdateCommit):
            return wire(migration.commit(scope(request), world_id, body.preview_id, body.label))

    return router
