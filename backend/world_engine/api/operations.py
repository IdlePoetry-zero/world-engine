"""Model administration routes with safe errors and explicit discovery."""

from datetime import datetime
from typing import Callable

from fastapi import APIRouter, Query, Request

from world_engine.application.operations import ModelOperations
from world_engine.domain.errors import InvalidEvent
from .contracts import AttemptReconciliationRequest, ProviderRequest, SettingsRequest


def operations_router(operations: ModelOperations, scope: Callable) -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.get("/providers")
    def providers(request: Request):
        return {"items": [_provider_view(operations, item) for item in operations.store.list_providers(scope(request))]}

    @router.post("/providers", status_code=201)
    def create_provider(request: Request, body: ProviderRequest):
        try:
            saved = operations.store.save_provider(
                scope(request), body.model_dump(mode="json"), public_config=True,
            )
            return _provider_view(operations, saved)
        except ValueError as error:
            raise InvalidEvent("Invalid provider configuration") from error

    @router.put("/providers/{provider_id}")
    def update_provider(request: Request, provider_id: str, body: ProviderRequest):
        identity = scope(request)
        operations.store.provider(identity, provider_id)
        try:
            saved = operations.store.save_provider(
                identity, body.model_dump(mode="json"), provider_id, public_config=True,
            )
            return _provider_view(operations, saved)
        except ValueError as error:
            raise InvalidEvent("Invalid provider configuration") from error

    @router.get("/settings")
    def settings(request: Request):
        return operations.store.settings(scope(request))

    @router.put("/settings")
    def save_settings(request: Request, body: SettingsRequest):
        try:
            return operations.store.save_settings(
                scope(request), body.model_dump(exclude={"revision"}, exclude_unset=True), expected_revision=body.revision,
                protect_local_only=True,
            )
        except ValueError as error:
            raise InvalidEvent("Invalid role route") from error

    @router.get("/models")
    async def models(request: Request, provider_id: str):
        discovered = await operations.discover(scope(request), provider_id)
        return {"items": [_model_view(model) for model in discovered]}

    @router.post("/providers/{provider_id}/probe")
    async def probe(request: Request, provider_id: str):
        discovered = await operations.discover(scope(request), provider_id)
        return {"status": "discovered", "models": [_model_view(model) for model in discovered],
                "detail": "已读取供应商模型目录；这不代表生成能力已验证。"}

    @router.get("/operations/attempts")
    def attempts(request: Request, limit: int = Query(100, ge=1, le=500), cursor: str | None = None):
        try:
            page = operations.store.list_attempts_page(scope(request), limit=limit, cursor=cursor)
        except ValueError as error:
            raise InvalidEvent("Invalid attempt cursor") from error
        return {
            "items": page["items"],
            "next_cursor": page["next_cursor"],
            "has_more": page["has_more"],
        }

    @router.get("/operations/prices")
    def prices(request: Request):
        from world_engine.application.price_preview import route_prices

        return route_prices(operations, scope(request))

    @router.get("/operations/budget")
    def budget(request: Request):
        return operations.store.budget_usage(scope(request))

    @router.post("/operations/attempts/{attempt_id}/reconcile")
    def reconcile_attempt(request: Request, attempt_id: str, body: AttemptReconciliationRequest):
        try:
            return operations.store.reconcile_attempt(
                scope(request), attempt_id, billed=body.result == "billed",
                amount=body.amount, currency=body.currency,
            )
        except ValueError as error:
            raise InvalidEvent("Invalid attempt reconciliation") from error

    @router.get("/operations/calls")
    def calls(request: Request, limit: int = Query(100, ge=1, le=500), cursor: str | None = None):
        try:
            page = operations.store.list_calls_page(scope(request), limit=limit, cursor=cursor)
        except ValueError as error:
            raise InvalidEvent("Invalid call cursor") from error
        return {
            "items": [_call_view(item) for item in page["items"]],
            "next_cursor": page["next_cursor"],
            "has_more": page["has_more"],
        }

    return router


def _provider_view(operations: ModelOperations, document):
    return document | {"is_local_endpoint": operations.store.config(document).is_local_endpoint}


def _model_view(model):
    return {"id": model["model_id"], "name": model.get("display_name") or model["model_id"],
            "capability_evidence": model.get("capabilities"), "provider_id": model.get("provider_id")}


def _call_view(trace):
    provider_seconds = (datetime.fromisoformat(trace["ended_at"]) - datetime.fromisoformat(trace["started_at"])).total_seconds()
    queue_seconds = trace.get("queue_seconds")
    preparation_seconds = trace.get("preparation_seconds")
    duration_ms = (
        max(0, provider_seconds) + (queue_seconds or 0) + (preparation_seconds or 0)
    ) * 1000
    return {
        "request_id": trace["request_id"], "role": trace["role_task"], "provider": trace["provider_id"],
        "model": trace["reported_model"] or trace["requested_model"], "started_at": trace["started_at"],
        "duration_ms": duration_ms,
        "timings": {
            "preparation_ms": preparation_seconds * 1000 if preparation_seconds is not None else None,
            "queue_ms": queue_seconds * 1000 if queue_seconds is not None else None,
            "first_token_ms": trace.get("first_token_seconds") * 1000 if trace.get("first_token_seconds") is not None else None,
            "provider_ms": max(0, provider_seconds) * 1000,
            "retry_wait_ms": trace.get("retry_wait_seconds") * 1000 if trace.get("retry_wait_seconds") is not None else None,
            "validation_ms": trace.get("validation_seconds") * 1000 if trace.get("validation_seconds") is not None else None,
        },
        "usage": trace["usage"], "cost": trace["cost"],
        "status": trace["end_reason"], "trace": trace,
    }
