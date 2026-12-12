"""Persistent model configuration and call auditing, separate from world facts."""

from __future__ import annotations

from contextlib import contextmanager
import asyncio
import base64
import binascii
from dataclasses import replace
import ipaddress
import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sqlite3
from time import perf_counter
from typing import Any, Callable
from urllib.parse import urlsplit
from uuid import uuid4

from world_engine.adapters.models.contracts import (
    AttemptRecord, CallTrace, CostRecord, CostState, DataPolicy, FinishReason, ModelRequest, ProviderConfig,
    ProviderKind, ProviderUsage, RoleTask, UsageSource, to_jsonable, utc_now,
)
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode, TransportFailureKind
from world_engine.domain.errors import Conflict, NotFound
from world_engine.domain.models import AccessScope
from world_engine.adapters.models.structured import correction_request
from .errors import ApplicationFailure
from .model_scheduler import DEFAULT_ADMISSION_SCHEDULER, EndpointAdmissionScheduler
from .narrative_stream import generate_with_progress, stream_progress


_NPC_REFLECTION_SCHEMA_REFS = frozenset({
    "npc_reflection_goal_completion_v1",
    "npc_reflection_npc_plan_review_v1",
    "npc_reflection_evidence_conflict_v1",
    "npc_reflection_investigation_case_contested_v1",
})



def _replace_trace(trace: Any, **updates: Any):
    """Enrich native traces while tolerating gateway test doubles and adapters."""
    declared = getattr(type(trace), "__dataclass_fields__", None)
    if declared is not None:
        updates = {name: value for name, value in updates.items() if name in declared}
    return replace(trace, **updates) if updates else trace

class OperationsStore:
    """Versioned operations and player discussions; no provider credentials.

    Configuration is scoped to both tenant and account. Network requests happen
    outside connections/transactions. A trace is persisted independently of the
    eventual world commit, so failed world actions still retain incurred usage.
    Conversation tables retain player text and GM answers, not constructed model
    prompts or hidden model reasoning. Call audit tables contain neither.
    """

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 8:
                raise RuntimeError("Operational database requires a newer application")
            if version == 0:
                for statement in """
                    CREATE TABLE providers (
                        tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                        document TEXT NOT NULL, PRIMARY KEY(tenant, principal, id)
                    );
                    CREATE TABLE preferences (
                        tenant TEXT NOT NULL, principal TEXT NOT NULL,
                        document TEXT NOT NULL, PRIMARY KEY(tenant, principal)
                    );
                    CREATE TABLE calls (
                        tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                        started_at TEXT NOT NULL, document TEXT NOT NULL,
                        PRIMARY KEY(tenant, principal, id)
                    );
                    CREATE INDEX calls_recent ON calls(tenant, principal, started_at DESC);
                    PRAGMA user_version = 1;
                """.split(";"):
                    if statement.strip():
                        db.execute(statement)
            if version < 2:
                db.execute("""CREATE TABLE message_requests (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                    world_id TEXT NOT NULL, branch_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL, payload_hash TEXT NOT NULL, status TEXT NOT NULL,
                    input_text TEXT NOT NULL, result TEXT, created_at TEXT NOT NULL,
                    PRIMARY KEY(tenant, principal, id)
                )""")
                db.execute("CREATE INDEX message_history ON message_requests(tenant,principal,world_id,branch_id,session_id,created_at)")
                db.execute("PRAGMA user_version = 2")
            if version < 3:
                db.execute("""CREATE TABLE author_previews (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                    world_id TEXT NOT NULL, document TEXT NOT NULL,
                    PRIMARY KEY(tenant, principal, id)
                )""")
                db.execute("PRAGMA user_version = 3")
            if version < 4:
                db.execute("""CREATE TABLE narrative_rewrites (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, narrative_id TEXT NOT NULL,
                    style TEXT NOT NULL, claim_id TEXT, text TEXT,
                    PRIMARY KEY(tenant, principal, narrative_id, style),
                    CHECK ((claim_id IS NULL) != (text IS NULL))
                )""")
                db.execute("PRAGMA user_version = 4")
            if version < 5:
                db.execute("""CREATE TABLE model_attempts (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                    started_at TEXT NOT NULL, request_id TEXT NOT NULL, status TEXT NOT NULL,
                    reservation_state TEXT NOT NULL, reserved_amount TEXT, charged_amount TEXT,
                    currency TEXT, document TEXT NOT NULL,
                    PRIMARY KEY(tenant, principal, id)
                )""")
                db.execute("""CREATE INDEX model_attempts_recent_page
                    ON model_attempts(tenant, principal, started_at DESC, id DESC)""")
                db.execute("""CREATE INDEX model_attempts_request
                    ON model_attempts(tenant, principal, request_id, started_at)""")
                db.execute("""CREATE TABLE model_attempt_events (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL, created_at TEXT NOT NULL, event_type TEXT NOT NULL,
                    document TEXT NOT NULL,
                    PRIMARY KEY(tenant, principal, id)
                )""")
                db.execute("""CREATE INDEX model_attempt_events_by_attempt
                    ON model_attempt_events(tenant, principal, attempt_id, created_at, id)""")
                db.execute("PRAGMA user_version = 5")
            if version < 6:
                db.execute("ALTER TABLE model_attempts ADD COLUMN expires_at TEXT")
                db.execute("PRAGMA user_version = 6")
            if version < 7:
                db.execute("ALTER TABLE model_attempts ADD COLUMN unresolved_blocker INTEGER NOT NULL DEFAULT 0")
                db.execute("PRAGMA user_version = 7")
            if version < 8:
                db.execute("""CREATE TABLE model_budget_totals (
                    tenant TEXT NOT NULL, principal TEXT NOT NULL, currency TEXT NOT NULL,
                    spent_amount TEXT NOT NULL, reserved_amount TEXT NOT NULL,
                    PRIMARY KEY(tenant,principal,currency)
                )""")
                rebuilt: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = {}
                for row in db.execute(
                    "SELECT tenant,principal,currency,reservation_state,reserved_amount,charged_amount "
                    "FROM model_attempts WHERE currency IS NOT NULL AND "
                    "((reservation_state='settled' AND charged_amount IS NOT NULL) OR "
                    "(reservation_state IN ('held','unknown') AND reserved_amount IS NOT NULL))"
                ):
                    key = (row[0], row[1], row[2])
                    spent, reserved = rebuilt.get(key, (Decimal('0'), Decimal('0')))
                    if row[3] == 'settled':
                        spent += Decimal(row[5])
                    else:
                        reserved += Decimal(row[4])
                    rebuilt[key] = (spent, reserved)
                db.executemany(
                    "INSERT INTO model_budget_totals VALUES(?,?,?,?,?)",
                    [(tenant, principal, currency, str(spent), str(reserved))
                     for (tenant, principal, currency), (spent, reserved) in rebuilt.items()],
                )
                db.execute("""CREATE INDEX IF NOT EXISTS model_attempts_expiry
                    ON model_attempts(tenant,principal,expires_at)
                    WHERE status='reserved' AND expires_at IS NOT NULL""")
                db.execute("""CREATE INDEX IF NOT EXISTS model_attempts_unpriced_unknown
                    ON model_attempts(tenant,principal)
                    WHERE reservation_state='unknown' AND (reserved_amount IS NULL OR unresolved_blocker=1)""")
                db.execute("""CREATE INDEX IF NOT EXISTS model_attempts_open_currency
                    ON model_attempts(tenant,principal,currency)
                    WHERE reservation_state IN ('held','unknown') AND currency IS NOT NULL""")
                db.execute("PRAGMA user_version = 8")
            db.execute("CREATE INDEX IF NOT EXISTS calls_recent_page ON calls(tenant, principal, started_at DESC, id DESC)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def identity(scope: AccessScope):
        return str(scope.tenant_id), str(scope.user_id)

    @staticmethod
    def credential_target(scope: AccessScope, provider_id: str) -> str:
        return f"world-engine/{scope.tenant_id}/{scope.user_id}/{provider_id}"

    @staticmethod
    def _provider_origin(base_url: str) -> tuple[str, str, int]:
        """Return the normalized HTTP origin, excluding the endpoint path."""
        parsed = urlsplit(base_url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        try:
            host = ipaddress.ip_address(host).compressed
        except ValueError:
            host = host.encode("idna").decode("ascii").lower()
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        return scheme, host, port

    def list_providers(self, scope: AccessScope) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT document FROM providers WHERE tenant=? AND principal=? ORDER BY id", self.identity(scope))
            return [json.loads(row[0]) for row in rows]

    def provider(self, scope: AccessScope, provider_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT document FROM providers WHERE tenant=? AND principal=? AND id=?", (*self.identity(scope), provider_id)).fetchone()
        if row is None:
            raise NotFound("Provider does not exist")
        return json.loads(row[0])

    def save_provider(
        self,
        scope: AccessScope,
        document: dict[str, Any],
        provider_id: str | None = None,
        *,
        public_config: bool = False,
    ):
        # Instantiate the adapter's validated configuration before persistence.
        creating = provider_id is None
        provider_id = provider_id or str(uuid4())
        config = ProviderConfig(provider_id=provider_id, kind=ProviderKind(document["kind"]),
                                base_url=document["base_url"], default_model=document.get("default_model"),
                                secret_ref=document.get("secret_ref"), max_retries=document.get("max_retries", 2),
                                capability_overrides=document.get("capability_overrides", {}),
                                allow_insecure_http=document.get("allow_insecure_http", False),
                                ollama_context_tokens=document.get("ollama_context_tokens"))
        if public_config and creating and config.secret_ref and config.secret_ref.startswith("os:"):
            raise ApplicationFailure(
                "PROVIDER_CREDENTIAL_REFERENCE_CONFLICT",
                "Manage saved credentials through the provider credential endpoint.",
            )
        if not public_config and config.secret_ref and config.secret_ref.startswith("os:"):
            if config.secret_ref != "os:" + self.credential_target(scope, provider_id):
                raise ValueError("Credential reference belongs to a different account or provider")
        result = config.public_dict() | {"name": document["name"], "enabled": document.get("enabled", True)}
        with self.connect() as db:
            # Serialize read/check/write so another save cannot change the row
            # between checking its credential binding and persisting this edit.
            db.execute("BEGIN IMMEDIATE")
            existing_row = db.execute(
                "SELECT document FROM providers WHERE tenant=? AND principal=? AND id=?",
                (*self.identity(scope), provider_id),
            ).fetchone()
            if existing_row is not None:
                existing = json.loads(existing_row[0])
                if public_config:
                    # Config edits may omit a read-only reference, but only
                    # credential operations can add, replace, or clear one.
                    existing_ref = existing.get("secret_ref")
                    if config.secret_ref is not None and config.secret_ref != existing_ref:
                        raise ApplicationFailure(
                            "PROVIDER_CREDENTIAL_REFERENCE_CONFLICT",
                            "Manage saved credentials through the provider credential endpoint.",
                        )
                    result["secret_ref"] = existing_ref
                if existing.get("secret_ref") and (
                    existing["kind"] != config.kind.value
                    or self._provider_origin(existing["base_url"]) != self._provider_origin(config.base_url)
                ):
                    raise ApplicationFailure(
                        "PROVIDER_CREDENTIAL_DESTINATION_CONFLICT",
                        "Remove the saved credential before changing the provider kind or endpoint origin.",
                    )
            elif public_config and config.secret_ref and config.secret_ref.startswith("os:"):
                raise ApplicationFailure(
                    "PROVIDER_CREDENTIAL_REFERENCE_CONFLICT",
                    "Manage saved credentials through the provider credential endpoint.",
                )
            db.execute("INSERT INTO providers VALUES(?,?,?,?) ON CONFLICT(tenant,principal,id) DO UPDATE SET document=excluded.document",
                       (*self.identity(scope), provider_id, json.dumps(result, ensure_ascii=False, allow_nan=False)))
        return result

    def settings(self, scope: AccessScope) -> dict[str, Any]:
        with self.connect() as db:
            return self._read_settings(db, scope)

    def _read_settings(self, db: sqlite3.Connection, scope: AccessScope) -> dict[str, Any]:
        row = db.execute(
            "SELECT document FROM preferences WHERE tenant=? AND principal=?", self.identity(scope),
        ).fetchone()
        defaults = {
            "speed": "balanced", "depth": "deep", "routes": {}, "local_only": True,
            "cloud_allowed": False, "budget": {"mode": "unlimited", "amount": None, "currency": None},
            "revision": 0,
        }
        stored = json.loads(row[0]) if row else {}
        saved = defaults | stored
        # Old settings rows did not record user consent. Treat them as local
        # only until the user explicitly opts in, even when local_only was false.
        if "cloud_allowed" not in stored:
            saved["cloud_allowed"] = False
            saved["local_only"] = True
        elif "local_only" not in stored:
            saved["local_only"] = not saved["cloud_allowed"]
        saved.setdefault("budget", defaults["budget"])
        saved["budget"] = self._validate_budget(saved["budget"])
        return saved

    @staticmethod
    def _validate_budget(budget: Any) -> dict[str, Any]:
        if not isinstance(budget, dict) or set(budget) - {"mode", "amount", "currency"}:
            raise ValueError("budget must contain only mode, amount, and currency")
        mode = budget.get("mode", "unlimited")
        if mode not in {"unlimited", "strict"}:
            raise ValueError("budget mode must be unlimited or strict")
        amount, currency = budget.get("amount"), budget.get("currency")
        if mode == "unlimited":
            if amount is not None or currency is not None:
                raise ValueError("an unlimited budget cannot have an amount or currency")
            return {"mode": "unlimited", "amount": None, "currency": None}
        if not isinstance(amount, str) or not re.fullmatch(r"\d+(?:\.\d{1,8})?", amount):
            raise ValueError("a strict budget requires a plain decimal amount string")
        try:
            value = Decimal(amount)
        except InvalidOperation as error:
            raise ValueError("budget amount must be a finite nonnegative decimal") from error
        if not value.is_finite() or value < 0 or value.as_tuple().exponent < -8:
            raise ValueError("budget amount must be a finite nonnegative decimal with at most eight decimal places")
        if (
            not isinstance(currency, str) or len(currency) != 3 or not currency.isascii()
            or not currency.isalpha() or currency != currency.upper()
        ):
            raise ValueError("budget currency must be an uppercase three-letter code")
        return {"mode": "strict", "amount": format(value, "f"), "currency": currency}

    def save_settings(
        self, scope: AccessScope, settings: dict[str, Any], *, expected_revision: int | None = None,
        protect_local_only: bool = False,
    ) -> dict[str, Any]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._read_settings(db, scope)
            revision = current["revision"]
            if expected_revision is not None and revision != expected_revision:
                raise ApplicationFailure("SETTINGS_STALE", "运行设置已在另一处更改，请刷新后重试。")
            if protect_local_only and expected_revision is None:
                requested_cloud = settings.get("cloud_allowed")
                requested_local_only = settings.get("local_only")
                if requested_cloud is None and requested_local_only is not None:
                    requested_cloud = not requested_local_only
                enabling_cloud = requested_cloud is True and not current["cloud_allowed"]
                if enabling_cloud:
                    raise ApplicationFailure("SETTINGS_STALE", "启用外部模型服务需要最新版本的运行设置。")
            updates = dict(settings)
            if "cloud_allowed" in updates:
                if type(updates["cloud_allowed"]) is not bool:
                    raise ValueError("cloud_allowed must be a boolean")
                updates.setdefault("local_only", not updates["cloud_allowed"])
            elif "local_only" in updates:
                if type(updates["local_only"]) is not bool:
                    raise ValueError("local_only must be a boolean")
                # Legacy clients use the explicit local-only switch as their
                # cloud consent control. Its write is an explicit user choice.
                updates["cloud_allowed"] = not updates["local_only"]
            if "budget" in updates:
                updates["budget"] = self._validate_budget(updates["budget"])
            saved = current | updates | {"revision": revision + 1}
            self._validate_routes(db, scope, current["routes"], saved["routes"])
            db.execute(
                "INSERT INTO preferences VALUES(?,?,?) ON CONFLICT(tenant,principal) DO UPDATE SET document=excluded.document",
                (*self.identity(scope), json.dumps(saved, allow_nan=False)),
            )
        return saved

    def _validate_routes(
        self, db: sqlite3.Connection, scope: AccessScope, previous: dict[str, Any], routes: dict[str, Any],
    ) -> None:
        # Role and target validation also prevents silently accepting misspelled routes.
        for role, route in routes.items():
            RoleTask(role)
            if route == previous.get(role):
                continue
            primary_provider_id = route.get("provider_id")
            fallbacks = route.get("fallbacks", [])
            if fallbacks and not primary_provider_id:
                raise ValueError("Fallback providers require a primary provider")
            targets = ([route] if primary_provider_id else []) + fallbacks
            seen_targets: set[tuple[str, str | None]] = set()
            providers: dict[str, dict[str, Any]] = {}
            for target in targets:
                provider_id = target["provider_id"]
                provider = providers.get(provider_id)
                if provider is None:
                    row = db.execute(
                        "SELECT document FROM providers WHERE tenant=? AND principal=? AND id=?",
                        (*self.identity(scope), provider_id),
                    ).fetchone()
                    if row is None:
                        raise NotFound("Provider does not exist")
                    provider = json.loads(row[0])
                    providers[provider_id] = provider
                if not provider["enabled"]:
                    raise Conflict("A disabled provider cannot be selected")
                # A missing model means that provider's configured default. This
                # catches duplicates where one entry names that default explicitly.
                model = target.get("model") or provider.get("default_model")
                identity = (provider_id, model)
                if identity in seen_targets:
                    raise ValueError("A role route cannot repeat a provider/model target")
                seen_targets.add(identity)

    @staticmethod
    def _attempt_document(
        request: ModelRequest, config: ProviderConfig, attempt_id: str, attempt_number: int,
        route_reason: str, quote: CostRecord, *, status: str, reservation_state: str,
    ) -> dict[str, Any]:
        context = request.trace_context
        reservation = None
        if quote.amount is not None and quote.currency:
            reservation = {
                "amount": str(quote.amount),
                "currency": quote.currency,
                "price_source": quote.source_url,
                "price_effective_from": quote.price_effective_from.isoformat() if quote.price_effective_from else None,
            }
        return {
            "attempt_id": attempt_id,
            "request_id": context.request_id,
            "parent_trace": context.parent_trace,
            "correlation_id": context.correlation_id,
            "world_id": context.world_id,
            "branch_id": context.branch_id,
            "job_id": context.job_id,
            "role_task": request.role_task.value,
            "provider_id": config.provider_id,
            "provider_kind": config.kind.value,
            "is_local_endpoint": config.is_local_endpoint,
            "requested_model": request.model or config.default_model or "unknown",
            "attempt_number": attempt_number,
            "route_reason": route_reason,
            "started_at": utc_now().isoformat(),
            "ended_at": None,
            "elapsed_seconds": None,
            "status": status,
            "possibly_billed": None,
            "usage": to_jsonable(ProviderUsage()),
            "cost": quote.to_public_dict() if quote.state is not CostState.UNKNOWN else CostRecord().to_public_dict(),
            "reservation": reservation,
            "reservation_state": reservation_state,
            "error_code": None,
            "status_code": None,
            "provider_request_id": None,
            "retryable": False,
            "transport_failure_kind": None,
        }

    def _append_attempt_event(
        self, db: sqlite3.Connection, scope: AccessScope, attempt_id: str,
        event_type: str, document: dict[str, Any],
    ) -> None:
        db.execute(
            "INSERT INTO model_attempt_events VALUES(?,?,?,?,?,?,?)",
            (*self.identity(scope), str(uuid4()), attempt_id, utc_now().isoformat(), event_type,
             json.dumps(document, ensure_ascii=False, allow_nan=False)),
        )

    @staticmethod
    def _budget_contribution(
        reservation_state: str, reserved_amount: str | None, charged_amount: str | None,
    ) -> tuple[Decimal, Decimal]:
        if reservation_state == "settled" and charged_amount is not None:
            return Decimal(charged_amount), Decimal("0")
        if reservation_state in {"held", "unknown"} and reserved_amount is not None:
            return Decimal("0"), Decimal(reserved_amount)
        return Decimal("0"), Decimal("0")

    def _adjust_budget_total(
        self, db: sqlite3.Connection, scope: AccessScope, currency: str | None, *,
        spent_delta: Decimal = Decimal("0"), reserved_delta: Decimal = Decimal("0"),
    ) -> None:
        if currency is None or (spent_delta == 0 and reserved_delta == 0):
            return
        identity = self.identity(scope)
        row = db.execute(
            "SELECT spent_amount,reserved_amount FROM model_budget_totals "
            "WHERE tenant=? AND principal=? AND currency=?",
            (*identity, currency),
        ).fetchone()
        spent = (Decimal(row[0]) if row else Decimal("0")) + spent_delta
        reserved = (Decimal(row[1]) if row else Decimal("0")) + reserved_delta
        if spent < 0 or reserved < 0:
            raise RuntimeError("Model budget aggregate would become negative")
        if spent == 0 and reserved == 0:
            db.execute(
                "DELETE FROM model_budget_totals WHERE tenant=? AND principal=? AND currency=?",
                (*identity, currency),
            )
        else:
            db.execute(
                "INSERT INTO model_budget_totals VALUES(?,?,?,?,?) "
                "ON CONFLICT(tenant,principal,currency) DO UPDATE SET "
                "spent_amount=excluded.spent_amount,reserved_amount=excluded.reserved_amount",
                (*identity, currency, str(spent), str(reserved)),
            )

    def _update_budget_totals_for_transition(
        self, db: sqlite3.Connection, scope: AccessScope, *,
        old_state: str, old_reserved: str | None, old_charged: str | None, old_currency: str | None,
        new_state: str, new_reserved: str | None, new_charged: str | None, new_currency: str | None,
    ) -> None:
        deltas: dict[str, tuple[Decimal, Decimal]] = {}
        if old_currency is not None:
            spent, reserved = self._budget_contribution(old_state, old_reserved, old_charged)
            deltas[old_currency] = (-spent, -reserved)
        if new_currency is not None:
            spent, reserved = self._budget_contribution(new_state, new_reserved, new_charged)
            previous = deltas.get(new_currency, (Decimal("0"), Decimal("0")))
            deltas[new_currency] = (previous[0] + spent, previous[1] + reserved)
        for currency, (spent_delta, reserved_delta) in deltas.items():
            self._adjust_budget_total(
                db, scope, currency, spent_delta=spent_delta, reserved_delta=reserved_delta,
            )

    def _budget_totals(
        self, db: sqlite3.Connection, scope: AccessScope, currency: str,
    ) -> tuple[Decimal, Decimal]:
        row = db.execute(
            "SELECT spent_amount,reserved_amount FROM model_budget_totals "
            "WHERE tenant=? AND principal=? AND currency=?",
            (*self.identity(scope), currency),
        ).fetchone()
        if row is None:
            return Decimal("0"), Decimal("0")
        return Decimal(row[0]), Decimal(row[1])

    @staticmethod
    def _reconciliation_eligibility(status: str | None, reservation_state: str | None) -> dict[str, Any]:
        if reservation_state in {"settled", "released"}:
            return {"eligible": False, "reason": "already_resolved", "message": "这次尝试已经核销。"}
        if status == "reserved":
            return {"eligible": False, "reason": "attempt_in_flight", "message": "供应商请求仍在进行，完成或过期后才能核销。"}
        if reservation_state not in {"held", "unknown"}:
            return {"eligible": False, "reason": "no_open_reservation", "message": "这次尝试没有待核销的费用预留。"}
        return {"eligible": True, "reason": None, "message": None}

    def _unpriced_unknown_count(self, db: sqlite3.Connection, scope: AccessScope) -> int:
        row = db.execute(
            "SELECT COUNT(*) FROM model_attempts WHERE tenant=? AND principal=? "
            "AND reservation_state='unknown' AND (reserved_amount IS NULL OR unresolved_blocker=1)",
            self.identity(scope),
        ).fetchone()
        return int(row[0])

    def _unresolved_other_currency_count(self, db: sqlite3.Connection, scope: AccessScope, currency: str) -> int:
        row = db.execute(
            "SELECT COUNT(*) FROM model_attempts WHERE tenant=? AND principal=? "
            "AND reservation_state IN ('held','unknown') AND currency IS NOT NULL AND currency<>?",
            (*self.identity(scope), currency),
        ).fetchone()
        return int(row[0])

    def _expire_pending_attempts(self, db: sqlite3.Connection, scope: AccessScope) -> None:
        now = utc_now()
        rows = db.execute(
            "SELECT id,document FROM model_attempts "
            "WHERE tenant=? AND principal=? AND status='reserved' AND expires_at IS NOT NULL AND expires_at<=?",
            (*self.identity(scope), now.isoformat()),
        ).fetchall()
        for row in rows:
            document = json.loads(row["document"])
            document["status"] = "unknown"
            document["reservation_state"] = "unknown"
            document["possibly_billed"] = True
            document["ended_at"] = now.isoformat()
            document["error_code"] = "worker_interrupted"
            document["reconciliation_required"] = True
            document["reservation_reconciliation_required"] = True
            document["reconciliation_eligibility"] = self._reconciliation_eligibility("unknown", "unknown")
            db.execute(
                "UPDATE model_attempts SET status='unknown',reservation_state='unknown',document=?,unresolved_blocker=1 "
                "WHERE tenant=? AND principal=? AND id=?",
                (json.dumps(document, ensure_ascii=False, allow_nan=False), *self.identity(scope), row["id"]),
            )
            self._append_attempt_event(db, scope, row["id"], "expired_unknown", document)

    def reserve_attempt(
        self, scope: AccessScope, config: ProviderConfig, request: ModelRequest, *,
        attempt_id: str, attempt_number: int, route_reason: str, quote: CostRecord,
        quote_refresh: Callable[[], CostRecord] | None = None,
    ) -> None:
        identity = self.identity(scope)
        blocked: tuple[str, str] | None = None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_pending_attempts(db, scope)
            settings = self._read_settings(db, scope)
            if not config.is_local_endpoint and (
                not settings["cloud_allowed"] or settings["local_only"]
                or request.data_policy is DataPolicy.LOCAL_ONLY
            ):
                blocked = (
                    "MODEL_CLOUD_PERMISSION_REQUIRED",
                    "允许外部模型服务后才能发送此请求；当前请求尚未发送。",
                )
                reservation_state = "none"
            else:
                budget = settings["budget"]
                reservation_state = "none"
                if not config.is_local_endpoint and budget["mode"] == "strict":
                    # The initial quote may have waited on SQLite's writer lock.
                    # Resolve it again while this transaction owns the budget
                    # decision, so a price-card boundary or currency change
                    # cannot admit a stale amount.
                    if quote_refresh is not None:
                        try:
                            refreshed = quote_refresh()
                            quote = refreshed if isinstance(refreshed, CostRecord) else CostRecord()
                        except Exception:
                            # Fail closed and persist an ordinary unpriceable
                            # not_sent attempt; never use the older quote here.
                            quote = CostRecord()
                    amount = quote.amount
                    currency = quote.currency
                    if self._unpriced_unknown_count(db, scope):
                        blocked = (
                            "MODEL_BUDGET_UNRECONCILED",
                            "存在待核销、定价未知或超出预留的模型尝试；处理后才能继续严格预算请求。",
                        )
                    elif quote.state is CostState.UNKNOWN or amount is None or currency is None:
                        blocked = (
                            "MODEL_BUDGET_UNPRICEABLE",
                            "严格预算无法估价此模型请求；请求尚未发送。",
                        )
                    elif currency != budget["currency"]:
                        blocked = (
                            "MODEL_BUDGET_CURRENCY_MISMATCH",
                            "当前模型价格币种与严格预算币种不同；请求尚未发送。",
                        )
                    elif self._unresolved_other_currency_count(db, scope, budget["currency"]):
                        blocked = (
                            "MODEL_BUDGET_CURRENCY_UNRECONCILED",
                            "存在其他币种的待核销模型尝试；处理后才能继续严格预算请求。",
                        )
                    else:
                        spent, reserved = self._budget_totals(db, scope, currency)
                        if spent + reserved + amount > Decimal(budget["amount"]):
                            blocked = (
                                "MODEL_BUDGET_EXCEEDED",
                                "当前模型请求超过剩余严格预算；请求尚未发送。",
                            )
                        else:
                            reservation_state = "held"
                elif not config.is_local_endpoint:
                    # Unlimited mode does not block sends, but retain a price
                    # ceiling so later strict mode can account for unresolved
                    # outcomes and historical spend.
                    reservation_state = (
                        "held" if quote.amount is not None and quote.currency is not None
                        and quote.state is not CostState.UNKNOWN else "unknown"
                    )

            status = "not_sent" if blocked else "reserved"
            document = self._attempt_document(
                request, config, attempt_id, attempt_number, route_reason, quote,
                status=status, reservation_state=reservation_state,
            )
            reservation = document["reservation"]
            reserved_amount = reservation["amount"] if reservation_state == "held" and reservation else None
            currency = reservation["currency"] if reservation_state == "held" and reservation else None
            expires_at = (utc_now() + timedelta(
                seconds=request.timeout_policy.deadline_seconds + 120,
            )).isoformat()
            document["expires_at"] = expires_at
            if blocked:
                document["possibly_billed"] = False
                document["blocked_reason"] = blocked[0]
            db.execute(
                """INSERT INTO model_attempts
                   (tenant,principal,id,started_at,request_id,status,reservation_state,reserved_amount,charged_amount,currency,document,expires_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (*identity, attempt_id, document["started_at"], request.trace_context.request_id,
                 document["status"], reservation_state, reserved_amount, None, currency,
                 json.dumps(document, ensure_ascii=False, allow_nan=False), expires_at),
            )
            self._append_attempt_event(db, scope, attempt_id, "not_sent" if blocked else "reserved", document)
            self._adjust_budget_total(
                db, scope, currency,
                reserved_delta=Decimal(reserved_amount) if reserved_amount is not None else Decimal("0"),
            )
        if blocked is not None:
            code, message = blocked
            status_code = 403 if code == "MODEL_CLOUD_PERMISSION_REQUIRED" else 402
            raise ApplicationFailure(code, message, status_code=status_code)

    def release_attempt_before_send(
        self, scope: AccessScope, attempt_id: str, *, reason: str,
    ) -> bool:
        """Release a reservation after its deadline expires before transport starts."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status,reservation_state,reserved_amount,charged_amount,currency,document "
                "FROM model_attempts WHERE tenant=? AND principal=? AND id=?",
                (*self.identity(scope), attempt_id),
            ).fetchone()
            if row is None or row["status"] != "reserved":
                return False
            document = json.loads(row["document"])
            document.update({
                "status": "not_sent", "possibly_billed": False,
                "error_code": ProviderErrorCode.TIMEOUT.value,
                "cost": CostRecord().to_public_dict(),
                "not_sent_reason": reason,
                "ended_at": utc_now().isoformat(),
                "reservation_state": "released",
                "reservation_reconciliation_required": False,
                "reconciliation_required": False,
                "reconciliation_eligibility": self._reconciliation_eligibility("not_sent", "released"),
            })
            self._update_budget_totals_for_transition(
                db, scope,
                old_state=row["reservation_state"], old_reserved=row["reserved_amount"],
                old_charged=row["charged_amount"], old_currency=row["currency"],
                new_state="released", new_reserved=None, new_charged=None, new_currency=None,
            )
            db.execute(
                "UPDATE model_attempts SET status='not_sent',reservation_state='released', "
                "reserved_amount=NULL,charged_amount=NULL,currency=NULL,document=?,unresolved_blocker=0 "
                "WHERE tenant=? AND principal=? AND id=?",
                (json.dumps(document, ensure_ascii=False, allow_nan=False), *self.identity(scope), attempt_id),
            )
            self._append_attempt_event(db, scope, attempt_id, "deadline_expired_before_send", document)
        return True

    def _persist_attempt(
        self, db: sqlite3.Connection, scope: AccessScope, trace: CallTrace, attempt: AttemptRecord,
    ) -> dict[str, Any]:
        identity = self.identity(scope)
        row = db.execute(
            "SELECT document,status,reservation_state,reserved_amount,charged_amount,currency,unresolved_blocker FROM model_attempts "
            "WHERE tenant=? AND principal=? AND id=?",
            (*identity, attempt.attempt_id),
        ).fetchone()
        if row is None:
            context = {
                "request_id": trace.request_id,
                "parent_trace": trace.parent_trace,
                "correlation_id": trace.correlation_id,
                "world_id": trace.world_id,
                "branch_id": trace.branch_id,
                "job_id": trace.job_id,
                "role_task": trace.role_task.value,
                "provider_id": trace.provider_id,
                "provider_kind": trace.provider_kind.value,
                "requested_model": trace.requested_model,
                "attempt_number": attempt.attempt_number,
                "route_reason": attempt.route_reason,
                "started_at": attempt.started_at.isoformat(),
                "ended_at": None,
                "elapsed_seconds": None,
                "status": "reserved",
                "possibly_billed": None,
                "usage": to_jsonable(ProviderUsage()),
                "cost": CostRecord().to_public_dict(),
                "reservation": None,
                "reservation_state": "none",
                "error_code": None,
                "status_code": None,
                "provider_request_id": None,
                "retryable": False,
                "transport_failure_kind": None,
            }
            old_status = "reserved"
            old_reservation_state, reserved_amount, charged_amount, currency = "none", None, None, None
            old_unresolved_blocker = False
        else:
            context = json.loads(row["document"])
            old_status = row["status"]
            old_reservation_state = row["reservation_state"]
            reserved_amount = row["reserved_amount"]
            charged_amount = row["charged_amount"]
            currency = row["currency"]
            old_unresolved_blocker = bool(row["unresolved_blocker"])

        if attempt.outcome in {"response_received", "stream_completed"}:
            status = "completed"
        elif attempt.possibly_billed is False:
            status = "not_sent"
        elif attempt.cost.amount is not None:
            status = "failed"
        else:
            status = "unknown"

        # A terminal ledger answer is immutable. Provider receipts that arrive
        # after reconciliation are kept alongside it for audit instead of
        # reopening or reversing the human decision.
        user_reconciled = (context.get("reconciliation") or {}).get("source") == "user_confirmed"
        if row is not None and (user_reconciled or old_reservation_state in {"settled", "released"}):
            same_receipt = (
                context.get("status") == status
                and context.get("usage") == to_jsonable(attempt.usage)
                and context.get("cost") == attempt.cost.to_public_dict()
                and context.get("possibly_billed") == attempt.possibly_billed
                and context.get("provider_request_id") == attempt.provider_request_id
                and context.get("error_code") == attempt.error_code
            )
            if same_receipt:
                return context
            receipt_core = {
                "outcome": attempt.outcome,
                "possibly_billed": attempt.possibly_billed,
                "usage": to_jsonable(attempt.usage),
                "cost": attempt.cost.to_public_dict(),
                "reported_model": attempt.reported_model,
                "provider_request_id": attempt.provider_request_id,
                "status_code": attempt.status_code,
                "error_code": attempt.error_code,
            }
            prior_receipt = context.get("late_provider_receipt")
            prior_core = ({key: value for key, value in prior_receipt.items() if key != "received_at"}
                          if isinstance(prior_receipt, dict) else None)
            if prior_core == receipt_core:
                return context
            manual_cost = context.get("cost") or {}
            if user_reconciled:
                manual_result = (context.get("reconciliation") or {}).get("result")
                if manual_result == "not_billed":
                    conflicts = attempt.possibly_billed is True or (attempt.cost.amount or Decimal("0")) > 0
                elif attempt.cost.amount is None or attempt.cost.currency is None:
                    conflicts = None
                else:
                    conflicts = (
                        str(attempt.cost.amount) != str(manual_cost.get("amount"))
                        or attempt.cost.currency != manual_cost.get("currency")
                    )
            elif old_reservation_state == "settled":
                conflicts = (
                    attempt.cost.amount is None or attempt.cost.currency is None
                    or str(attempt.cost.amount) != str(manual_cost.get("amount"))
                    or attempt.cost.currency != manual_cost.get("currency")
                )
            else:
                conflicts = attempt.possibly_billed is not False
            document = context | {
                "status": status,
                "ended_at": attempt.ended_at.isoformat(),
                "elapsed_seconds": attempt.elapsed_seconds,
                "usage": to_jsonable(attempt.usage),
                "provider_request_id": attempt.provider_request_id,
                "reported_model": attempt.reported_model,
                "status_code": attempt.status_code,
                "error_code": attempt.error_code,
                "retryable": attempt.retryable,
                "transport_failure_kind": attempt.transport_failure_kind.value if attempt.transport_failure_kind else None,
                "late_provider_receipt": receipt_core | {"received_at": utc_now().isoformat()},
                "late_provider_receipt_conflict": conflicts,
                "reservation_state": old_reservation_state,
                "reservation_reconciliation_required": old_unresolved_blocker,
                "reconciliation_eligibility": self._reconciliation_eligibility(status, old_reservation_state),
            }
            encoded = json.dumps(document, ensure_ascii=False, allow_nan=False)
            db.execute(
                "UPDATE model_attempts SET status=?,document=? WHERE tenant=? AND principal=? AND id=?",
                (status, encoded, *identity, attempt.attempt_id),
            )
            self._append_attempt_event(db, scope, attempt.attempt_id, "late_provider_receipt", document)
            return document

        reservation_state = old_reservation_state
        unresolved_blocker = old_unresolved_blocker
        reconciliation_required = bool(context.get("reconciliation_required", old_unresolved_blocker))
        reservation_overrun = context.get("reservation_overrun")
        if not context.get("is_local_endpoint", False):
            if attempt.possibly_billed is False:
                if old_reservation_state in {"held", "unknown"}:
                    reservation_state = "released"
                    reserved_amount = None
                    currency = None
                unresolved_blocker = False
                reconciliation_required = False
            elif attempt.cost.amount is not None and attempt.cost.state is not CostState.UNKNOWN:
                has_reservation = (
                    old_reservation_state in {"held", "unknown"}
                    and reserved_amount is not None and currency is not None
                )
                exceeds_reservation = has_reservation and attempt.cost.currency != currency
                if has_reservation and not exceeds_reservation:
                    exceeds_reservation = attempt.cost.amount > Decimal(reserved_amount)
                if exceeds_reservation:
                    reservation_state = "unknown"
                    charged_amount = None
                    unresolved_blocker = True
                    reconciliation_required = True
                    reservation_overrun = reservation_overrun or {
                        "reason": (
                            "reported_currency_differs_from_reservation"
                            if attempt.cost.currency != currency else "estimated_cost_exceeded_reservation"
                        ),
                        "reserved_amount": str(reserved_amount),
                        "reserved_currency": currency,
                        "estimated_amount": str(attempt.cost.amount),
                        "estimated_currency": attempt.cost.currency,
                    }
                else:
                    reservation_state = "settled"
                    charged_amount = str(attempt.cost.amount)
                    currency = attempt.cost.currency or currency
                    unresolved_blocker = False
                    reconciliation_required = False
            elif old_reservation_state in {"held", "unknown"}:
                # A timeout or missing price/use data cannot prove that the
                # provider did not charge. Keep the quote and block strict
                # sends until this physical attempt is reconciled.
                reservation_state = "unknown"
                unresolved_blocker = True
                reconciliation_required = True
            else:
                # An unpriced attempt may later be followed by strict mode.
                # Do not let it disappear merely because no quote was known.
                reservation_state = "unknown"
                quote = context.get("reservation") or {}
                reserved_amount = quote.get("amount")
                currency = quote.get("currency")
                unresolved_blocker = True
                reconciliation_required = True

        document = context | {
            "attempt_id": attempt.attempt_id,
            "request_id": trace.request_id,
            "parent_trace": trace.parent_trace,
            "correlation_id": trace.correlation_id,
            "world_id": trace.world_id,
            "branch_id": trace.branch_id,
            "job_id": trace.job_id,
            "role_task": trace.role_task.value,
            "provider_id": trace.provider_id,
            "provider_kind": trace.provider_kind.value,
            "requested_model": trace.requested_model,
            "reported_model": attempt.reported_model,
            "attempt_number": attempt.attempt_number,
            "route_reason": attempt.route_reason,
            "started_at": attempt.started_at.isoformat(),
            "ended_at": attempt.ended_at.isoformat(),
            "elapsed_seconds": attempt.elapsed_seconds,
            "status": status,
            "possibly_billed": attempt.possibly_billed,
            "usage": to_jsonable(attempt.usage),
            "cost": attempt.cost.to_public_dict(),
            "reservation_state": reservation_state,
            "error_code": attempt.error_code,
            "status_code": attempt.status_code,
            "provider_request_id": attempt.provider_request_id,
            "retryable": attempt.retryable,
            "transport_failure_kind": attempt.transport_failure_kind.value if attempt.transport_failure_kind else None,
            "reservation_reconciliation_required": reconciliation_required,
            "reconciliation_required": reconciliation_required,
            "reservation_overrun": reservation_overrun,
            "reconciliation_eligibility": self._reconciliation_eligibility(status, reservation_state),
        }
        encoded = json.dumps(document, ensure_ascii=False, allow_nan=False)
        changed = row is None or row["document"] != encoded
        if row is not None:
            self._update_budget_totals_for_transition(
                db, scope,
                old_state=old_reservation_state, old_reserved=row["reserved_amount"],
                old_charged=row["charged_amount"], old_currency=row["currency"],
                new_state=reservation_state, new_reserved=reserved_amount,
                new_charged=charged_amount, new_currency=currency,
            )
        db.execute(
            """INSERT INTO model_attempts
               (tenant,principal,id,started_at,request_id,status,reservation_state,reserved_amount,charged_amount,currency,document,unresolved_blocker)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(tenant,principal,id) DO UPDATE SET
                 status=excluded.status,reservation_state=excluded.reservation_state,
                 reserved_amount=excluded.reserved_amount,charged_amount=excluded.charged_amount,
                 currency=excluded.currency,document=excluded.document,
                 unresolved_blocker=excluded.unresolved_blocker""",
            (*identity, attempt.attempt_id, attempt.started_at.isoformat(), trace.request_id,
             status, reservation_state, reserved_amount, charged_amount, currency, encoded, int(unresolved_blocker)),
        )
        if changed:
            self._append_attempt_event(db, scope, attempt.attempt_id, "observed", document)
        return document

    def record_attempt(
        self, scope: AccessScope, config: ProviderConfig, request: ModelRequest, attempt: AttemptRecord,
    ) -> dict[str, Any]:
        trace = CallTrace(
            request_id=request.trace_context.request_id,
            parent_trace=request.trace_context.parent_trace,
            world_id=request.trace_context.world_id,
            branch_id=request.trace_context.branch_id,
            job_id=request.trace_context.job_id,
            role_task=request.role_task,
            speed_profile=request.profile.speed,
            depth_profile=request.profile.depth,
            data_policy=request.data_policy,
            provider_id=config.provider_id,
            provider_kind=config.kind,
            requested_model=request.model or config.default_model or "unknown",
            reported_model=attempt.reported_model,
            started_at=attempt.started_at,
            ended_at=attempt.ended_at,
            queue_seconds=None,
            first_token_seconds=None,
            validation_seconds=None,
            attempts=(attempt,),
            finish_reason=None,
            usage=attempt.usage,
            cost=attempt.cost,
            error_code=attempt.error_code,
            end_reason=attempt.outcome,
            max_output_tokens=request.profile.max_output_tokens,
            transport_failure_kind=attempt.transport_failure_kind,
            correlation_id=request.trace_context.correlation_id,
        )
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._persist_attempt(db, scope, trace, attempt)

    def record_trace(self, scope: AccessScope, trace: CallTrace):
        data = trace.to_public_dict()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO calls VALUES(?,?,?,?,?) ON CONFLICT(tenant,principal,id) DO UPDATE SET document=excluded.document",
                (*self.identity(scope), trace.request_id, trace.started_at.isoformat(),
                 json.dumps(data, allow_nan=False)),
            )
            for attempt in getattr(trace, "attempts", ()):
                self._persist_attempt(db, scope, trace, attempt)

    def list_attempts_page(
        self, scope: AccessScope, *, limit: int = 100, cursor: str | None = None,
    ) -> dict[str, Any]:
        page_size = min(500, max(1, limit))
        cursor_key = self._decode_calls_cursor(cursor) if cursor is not None else None
        query = "SELECT started_at,id,document FROM model_attempts WHERE tenant=? AND principal=?"
        params: tuple[Any, ...] = self.identity(scope)
        if cursor_key is not None:
            started_at, attempt_id = cursor_key
            query += " AND (started_at < ? OR (started_at = ? AND id < ?))"
            params += (started_at, started_at, attempt_id)
        query += " ORDER BY started_at DESC,id DESC LIMIT ?"
        params += (page_size + 1,)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_pending_attempts(db, scope)
            rows = db.execute(query, params).fetchall()
        has_more = len(rows) > page_size
        page = rows[:page_size]
        next_cursor = self._encode_calls_cursor(page[-1][0], page[-1][1]) if has_more and page else None
        items = [json.loads(row[2]) for row in page]
        for item in items:
            item["reconciliation_eligibility"] = self._reconciliation_eligibility(
                item.get("status"), item.get("reservation_state"),
            )
        return {"items": items, "next_cursor": next_cursor, "has_more": has_more}

    def budget_usage(self, scope: AccessScope) -> dict[str, Any]:
        settings = self.settings(scope)
        budget = settings["budget"]
        result = {"mode": budget["mode"], "amount": budget["amount"], "currency": budget["currency"]}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_pending_attempts(db, scope)
            unpriced_unknown = self._unpriced_unknown_count(db, scope)
            if budget["mode"] == "unlimited":
                return result | {
                    "spent": None, "reserved": None, "remaining": None,
                    "unpriced_unknown_attempts": unpriced_unknown,
                    "other_currency_unknown_attempts": 0,
                }
            other_currency_unknown = self._unresolved_other_currency_count(db, scope, budget["currency"])
            spent, reserved = self._budget_totals(db, scope, budget["currency"])
        limit = Decimal(budget["amount"])
        remaining = max(Decimal("0"), limit - spent - reserved)
        return result | {
            "spent": str(spent),
            "reserved": str(reserved),
            "remaining": str(Decimal("0") if unpriced_unknown or other_currency_unknown else remaining),
            "unpriced_unknown_attempts": unpriced_unknown,
            "other_currency_unknown_attempts": other_currency_unknown,
        }

    def reconcile_attempt(
        self, scope: AccessScope, attempt_id: str, *, billed: bool,
        amount: str | None = None, currency: str | None = None,
    ) -> dict[str, Any]:
        if type(billed) is not bool:
            raise ValueError("billed must be a boolean")
        if billed:
            checked = self._validate_budget({"mode": "strict", "amount": amount, "currency": currency})
            amount, currency = checked["amount"], checked["currency"]
        elif amount is not None or currency is not None:
            raise ValueError("a non-billed reconciliation cannot include amount or currency")

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_pending_attempts(db, scope)
            row = db.execute(
                "SELECT document,status,reservation_state,reserved_amount,charged_amount,currency,unresolved_blocker "
                "FROM model_attempts WHERE tenant=? AND principal=? AND id=?",
                (*self.identity(scope), attempt_id),
            ).fetchone()
            if row is None:
                raise NotFound("Model attempt does not exist")
            eligibility = self._reconciliation_eligibility(row["status"], row["reservation_state"])
            if not eligibility["eligible"]:
                raise Conflict(eligibility["message"])
            document = json.loads(row["document"])
            current_budget = self._read_settings(db, scope)["budget"]
            if billed:
                document["cost"] = CostRecord(
                    state=CostState.REPORTED,
                    amount=Decimal(amount),
                    currency=currency,
                    components={"manual_reconciliation": Decimal(amount)},
                ).to_public_dict()
                currency_mismatch = (
                    (row["currency"] is not None and currency != row["currency"])
                    or (current_budget["mode"] == "strict" and currency != current_budget["currency"])
                )
                if currency_mismatch:
                    new_state, reserved_amount, charged_amount = (
                        "unknown", row["reserved_amount"], None,
                    )
                    # Keep the reserved currency (possibly absent) as the
                    # authoritative target so a corrected manual currency can
                    # clear this blocker on a later reconciliation.
                    new_currency = row["currency"]
                    document["reconciliation_required"] = True
                    document["reconciliation"] = {
                        "result": "billed", "source": "user_confirmed", "at": utc_now().isoformat(),
                        "reported_amount": amount, "reported_currency": currency,
                        "reservation_retained_reason": "currency_mismatch",
                    }
                    unresolved_blocker = True
                else:
                    new_state, reserved_amount, charged_amount = (
                        "settled", row["reserved_amount"], amount,
                    )
                    new_currency = currency
                    document["reconciliation_required"] = False
                    unresolved_blocker = False
                    document["reconciliation"] = {
                        "result": "billed", "source": "user_confirmed", "at": utc_now().isoformat(),
                    }
                document["possibly_billed"] = True
            else:
                new_state, reserved_amount, charged_amount = "released", None, None
                new_currency = None
                unresolved_blocker = False
                document["cost"] = CostRecord(
                    state=CostState.REPORTED,
                    amount=Decimal("0"),
                    currency=row["currency"],
                    components={"manual_reconciliation": Decimal("0")},
                ).to_public_dict()
                document["possibly_billed"] = False
                document["reconciliation_required"] = False
                document["reconciliation"] = {
                    "result": "not_billed", "source": "user_confirmed", "at": utc_now().isoformat(),
                }
            document["reservation_state"] = new_state
            document["reservation_reconciliation_required"] = unresolved_blocker
            document["reconciliation_eligibility"] = self._reconciliation_eligibility(
                row["status"], new_state,
            )
            self._update_budget_totals_for_transition(
                db, scope,
                old_state=row["reservation_state"], old_reserved=row["reserved_amount"],
                old_charged=row["charged_amount"], old_currency=row["currency"],
                new_state=new_state, new_reserved=reserved_amount,
                new_charged=charged_amount, new_currency=new_currency,
            )
            db.execute(
                "UPDATE model_attempts SET reservation_state=?,reserved_amount=?,charged_amount=?,currency=?,document=?,unresolved_blocker=? "
                "WHERE tenant=? AND principal=? AND id=?",
                (new_state, reserved_amount, charged_amount, new_currency,
                 json.dumps(document, ensure_ascii=False, allow_nan=False), int(unresolved_blocker),
                 *self.identity(scope), attempt_id),
            )
            self._append_attempt_event(db, scope, attempt_id, "reconciled", document)
        return document

    def list_calls(self, scope: AccessScope, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT document FROM calls WHERE tenant=? AND principal=? ORDER BY started_at DESC, id DESC LIMIT ?",
                              (*self.identity(scope), min(500, max(1, limit))))
            return [json.loads(row[0]) for row in rows]

    def list_calls_page(
        self, scope: AccessScope, *, limit: int = 100, cursor: str | None = None,
    ) -> dict[str, Any]:
        page_size = min(500, max(1, limit))
        cursor_key = self._decode_calls_cursor(cursor) if cursor is not None else None
        query = "SELECT started_at, id, document FROM calls WHERE tenant=? AND principal=?"
        params: tuple[Any, ...] = self.identity(scope)
        if cursor_key is not None:
            started_at, call_id = cursor_key
            query += " AND (started_at < ? OR (started_at = ? AND id < ?))"
            params += (started_at, started_at, call_id)
        query += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params += (page_size + 1,)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        has_more = len(rows) > page_size
        page = rows[:page_size]
        next_cursor = self._encode_calls_cursor(page[-1][0], page[-1][1]) if has_more and page else None
        return {
            "items": [json.loads(row[2]) for row in page],
            "next_cursor": next_cursor,
            "has_more": has_more,
        }

    @staticmethod
    def _encode_calls_cursor(started_at: str, call_id: str) -> str:
        encoded = json.dumps([started_at, call_id], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_calls_cursor(cursor: str) -> tuple[str, str]:
        try:
            if not cursor or len(cursor) > 2048:
                raise ValueError
            padded = cursor + "=" * (-len(cursor) % 4)
            decoded = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
            if (not isinstance(decoded, list) or len(decoded) != 2
                or not all(isinstance(value, str) and value for value in decoded)):
                raise ValueError
            return decoded[0], decoded[1]
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as error:
            raise ValueError("Invalid call cursor") from error

    @staticmethod
    def config(document: dict[str, Any]) -> ProviderConfig:
        return ProviderConfig(**{key: document[key] for key in (
            "provider_id", "kind", "base_url", "default_model", "secret_ref", "max_retries", "capability_overrides", "allow_insecure_http",
            "ollama_context_tokens",
        ) if key in document})


class ModelOperations:
    def __init__(
        self,
        store: OperationsStore,
        gateway: Any,
        *,
        scheduler: EndpointAdmissionScheduler = DEFAULT_ADMISSION_SCHEDULER,
    ):
        self.store, self.gateway, self.scheduler = store, gateway, scheduler

    async def generate(self, scope: AccessScope, request: ModelRequest):
        # This budget starts before route lookup and endpoint admission. Carry
        # the absolute process-local deadline so queues, provider retries, and
        # cross-provider fallbacks all spend the same allowance.
        request_started = perf_counter()
        deadline = request_started + request.timeout_policy.deadline_seconds
        if request.timeout_policy.deadline_at is not None:
            deadline = min(deadline, request.timeout_policy.deadline_at)
        request = replace(
            request,
            timeout_policy=replace(
                request.timeout_policy,
                deadline_at=deadline,
            ),
        )
        settings = self.store.settings(scope)
        routes = settings["routes"]
        role_route_key = request.role_task.value
        if request.role_task is RoleTask.NPC_PLAN_REVIEW and role_route_key not in routes:
            # Existing settings predate the dedicated reviewer route. Keep the
            # request's NPC_PLAN_REVIEW identity while temporarily routing it
            # through the already-configured NPC decision target.
            primary = routes.get(RoleTask.NPC_DECISION.value, {})
        elif request.role_task is RoleTask.NARRATION and role_route_key not in routes:
            primary = routes.get(RoleTask.GM_ANSWER.value, {})
        else:
            primary = routes.get(role_route_key, {})
        if not primary.get("provider_id"):
            raise ApplicationFailure("MODEL_ROUTE_REQUIRED", "尚未配置当前任务的模型。请在模型后台选择供应商和模型后重试。")
        policy = self._effective_policy(settings, request.data_policy)
        request = replace(request, refresh_data_policy=lambda: self._effective_policy(self.store.settings(scope), policy))
        target_specs = [primary, *primary.get("fallbacks", [])]
        has_alternatives = len(target_specs) > 1
        eligible: list[tuple[int, dict[str, Any], dict[str, Any], ProviderConfig]] = []
        unavailable_errors: list[Exception] = []
        for route_index, target in enumerate(target_specs):
            try:
                document = self.store.provider(scope, target["provider_id"])
            except NotFound as error:
                if not has_alternatives:
                    raise
                unavailable_errors.append(error)
                continue
            if not document["enabled"]:
                error = self._disabled_provider_error()
                if not has_alternatives:
                    raise error
                unavailable_errors.append(error)
                continue
            config = self.store.config(document)
            if not config.permits_data_policy(policy):
                unavailable_errors.append(self._local_policy_error(config, self._target_request(request, target, document, policy)))
                continue
            eligible.append((route_index, target, document, config))

        if not eligible:
            # Preserve the primary route's historical error when every saved
            # target has since become unavailable or disallowed.
            first_error = unavailable_errors[0] if unavailable_errors else None
            if isinstance(first_error, ProviderError) and first_error.call_trace is not None:
                self.store.record_trace(scope, first_error.call_trace)
            if first_error is not None:
                raise first_error
            raise ApplicationFailure("MODEL_ROUTE_REQUIRED", "尚未配置当前任务的模型。请在模型后台选择供应商和模型后重试。")

        preparation_seconds = max(0.0, perf_counter() - request_started)
        for index, (route_index, target, document, config) in enumerate(eligible):
            target_request = self._target_request(request, target, document, policy)
            target_request = replace(target_request, route_reason="primary" if route_index == 0 else "fallback")
            if index > 0:
                original_context = target_request.trace_context
                target_request = replace(
                    target_request,
                    trace_context=replace(
                        original_context,
                        request_id=str(uuid4()),
                        parent_trace=original_context.parent_trace or original_context.request_id,
                    ),
                )
            try:
                return await self._generate_target(
                    scope, target_request, config,
                    preparation_seconds=preparation_seconds if index == 0 else 0.0,
                )
            except ProviderError as error:
                hint = getattr(error, "repair_hint", None)
                attempts = len(error.call_trace.attempts) if error.call_trace else 0
                if (hint and target_request.output_schema is not None and not target_request.repair_managed_externally
                        and 0 < attempts <= config.max_retries
                        and perf_counter() < target_request.timeout_policy.deadline_at):
                    repair = correction_request(target_request, hint)
                    if repair.reserve_repair is not None and not repair.reserve_repair(repair):
                        raise
                    # Both attempts enter the scheduler and are costed independently.
                    # A failed correction exhausts this request, including fallback.
                    return await self._generate_target(
                        scope, replace(repair, route_reason="repair"), replace(config, max_retries=0),
                        preparation_seconds=0.0,
                    )
                if index + 1 >= len(eligible) or not self._allows_cross_provider_fallback(error):
                    raise
        # The list is non-empty and every call either returns or raises at its
        # terminal target, so reaching here means the loop itself was changed.
        raise RuntimeError("Model route had no executable target")

    @staticmethod
    def _effective_policy(settings: dict[str, Any], request_policy: DataPolicy = DataPolicy.CLOUD_ALLOWED) -> DataPolicy:
        cloud_allowed = settings.get("cloud_allowed", not settings.get("local_only", False))
        if request_policy is DataPolicy.LOCAL_ONLY or settings.get("local_only", False) or not cloud_allowed:
            return DataPolicy.LOCAL_ONLY
        return DataPolicy.CLOUD_ALLOWED

    @staticmethod
    def _disabled_provider_error() -> ApplicationFailure:
        return ApplicationFailure("PROVIDER_DISABLED", "当前任务使用的供应商已停用，请启用它或选择其他供应商。")

    @staticmethod
    def _target_request(request: ModelRequest, target: dict[str, Any], document: dict[str, Any], policy: DataPolicy) -> ModelRequest:
        profile = request.profile
        route_output_limit = target.get("max_output_tokens")
        if request.role_task is not RoleTask.EMBEDDING and route_output_limit is not None:
            is_bounded_npc_reflection = (
                request.role_task is RoleTask.MEMORY_SUMMARY
                and request.schema_ref in _NPC_REFLECTION_SCHEMA_REFS
            )
            if (
                (request.role_task is RoleTask.NPC_PLAN_REVIEW or is_bounded_npc_reflection)
                and profile.max_output_tokens is not None
            ):
                route_output_limit = min(route_output_limit, profile.max_output_tokens)
            profile = replace(profile, max_output_tokens=route_output_limit)
        return replace(
            request,
            model=target.get("model") or document.get("default_model"),
            data_policy=policy,
            profile=profile,
        )

    @staticmethod
    def _local_policy_error(config: ProviderConfig, request: ModelRequest) -> ProviderError:
        error = ProviderError(
            ProviderErrorCode.UNAVAILABLE,
            "Data policy forbids sending this request to a non-loopback endpoint",
        )
        context = request.trace_context
        now = utc_now()
        error.call_trace = CallTrace(
            request_id=context.request_id,
            parent_trace=context.parent_trace,
            world_id=context.world_id,
            branch_id=context.branch_id,
            job_id=context.job_id,
            role_task=request.role_task,
            speed_profile=request.profile.speed,
            depth_profile=request.profile.depth,
            data_policy=request.data_policy,
            provider_id=config.provider_id,
            provider_kind=config.kind,
            requested_model=request.model or config.default_model or "unknown",
            reported_model=None,
            started_at=now,
            ended_at=now,
            queue_seconds=None,
            first_token_seconds=None,
            validation_seconds=None,
            attempts=(),
            finish_reason=None,
            usage=ProviderUsage(),
            error_code=error.code.value,
            error_message=error.safe_message,
            end_reason="preflight_rejected",
            max_output_tokens=request.profile.max_output_tokens,
            correlation_id=context.correlation_id,
        )
        return error

    @staticmethod
    def _allows_cross_provider_fallback(error: ProviderError) -> bool:
        if error.code is ProviderErrorCode.UNAVAILABLE:
            return True
        if error.code is ProviderErrorCode.NETWORK and error.transport_failure_kind is TransportFailureKind.REMOTE_PROTOCOL:
            return True
        return error.retryable and error.code in {
            ProviderErrorCode.NETWORK,
            ProviderErrorCode.TIMEOUT,
            ProviderErrorCode.RATE_LIMITED,
            ProviderErrorCode.SERVER,
        }

    async def _generate_target(
        self, scope: AccessScope, request: ModelRequest, config: ProviderConfig, *, preparation_seconds: float = 0.0,
    ):
        enqueued_at = perf_counter()
        started_at = utc_now()
        queue_seconds = None
        provider_started = False

        def reserve(attempt_id: str, target_config: ProviderConfig, target_request: ModelRequest, attempt_number: int) -> None:
            deadline_at = target_request.timeout_policy.deadline_at
            if deadline_at is not None and perf_counter() >= deadline_at:
                return
            estimate = CostRecord()
            estimate_fn = getattr(self.gateway, "reservation_estimate", None)
            if callable(estimate_fn):
                estimate = estimate_fn(target_config, target_request, at=utc_now())
            if deadline_at is not None and perf_counter() >= deadline_at:
                return
            quote_refresh = (
                (lambda: estimate_fn(target_config, target_request, at=utc_now()))
                if callable(estimate_fn) else None
            )
            self.store.reserve_attempt(
                scope, target_config, target_request, attempt_id=attempt_id,
                attempt_number=attempt_number, route_reason=request.route_reason, quote=estimate,
                quote_refresh=quote_refresh,
            )
            if deadline_at is not None and perf_counter() >= deadline_at:
                self.store.release_attempt_before_send(
                    scope, attempt_id, reason="absolute_request_deadline_elapsed_during_budget_reservation",
                )

        def record(target_config: ProviderConfig, target_request: ModelRequest, attempt: AttemptRecord) -> None:
            self.store.record_attempt(scope, target_config, target_request, attempt)

        request = replace(request, reserve_attempt=reserve, record_attempt=record)
        try:
            async with self.scheduler.slot(
                config,
                request.profile.speed,
                deadline_at=request.timeout_policy.deadline_at,
            ) as queue_seconds:
                request = replace(request, data_policy=request.current_data_policy())
                if not config.permits_data_policy(request.data_policy):
                    raise self._local_policy_error(config, request)
                deadline_at = request.timeout_policy.deadline_at
                if deadline_at is not None and perf_counter() >= deadline_at:
                    raise TimeoutError
                provider_started = True
                progress = stream_progress.get()
                if progress is not None and request.role_task in {RoleTask.GM_ANSWER, RoleTask.NARRATION}:
                    result = await generate_with_progress(self.gateway, config, request, progress)
                else:
                    result = await self.gateway.generate(config, request)
        except asyncio.CancelledError as error:
            trace = getattr(error, "call_trace", None)
            if queue_seconds is None:
                trace = self._cancelled_in_queue(config, request, perf_counter() - enqueued_at)
            elif trace is not None:
                trace = replace(trace, queue_seconds=queue_seconds)
            if trace is not None:
                error.call_trace = _replace_trace(trace, preparation_seconds=preparation_seconds)
                self.store.record_trace(scope, error.call_trace)
            raise
        except ProviderError as error:
            if error.call_trace is not None:
                error.call_trace = _replace_trace(
                    error.call_trace, queue_seconds=queue_seconds,
                    preparation_seconds=preparation_seconds,
                )
                self.store.record_trace(scope, error.call_trace)
            raise
        except TimeoutError:
            # EndpointAdmissionScheduler uses TimeoutError only when the
            # caller's absolute request deadline expires before admission.
            # A provider gateway normally returns a traced ProviderError for
            # its own deadline; this also covers a compatible gateway that
            # raises the built-in timeout directly.
            elapsed = max(0.0, perf_counter() - enqueued_at)
            timed_out = self._deadline_timeout_error(
                config,
                request,
                started_at=started_at,
                queue_seconds=queue_seconds if queue_seconds is not None else elapsed,
                possibly_billed=provider_started,
            )
            timed_out.call_trace = replace(
                timed_out.call_trace, preparation_seconds=preparation_seconds,
            )
            self.store.record_trace(scope, timed_out.call_trace)
            raise timed_out from None
        trace = _replace_trace(
            result.call_trace, queue_seconds=queue_seconds,
            preparation_seconds=preparation_seconds,
        )
        timings = dict(getattr(result, "timings", {})) | {
            "queue_seconds": queue_seconds,
            "preparation_seconds": preparation_seconds,
        }
        result = replace(result, call_trace=trace, **({"timings": timings} if hasattr(result, "timings") else {}))
        self.store.record_trace(scope, result.call_trace)
        return result

    @staticmethod
    def _cancelled_in_queue(config: ProviderConfig, request: ModelRequest, queue_seconds: float) -> CallTrace:
        now = utc_now()
        context = request.trace_context
        return CallTrace(
            request_id=context.request_id, parent_trace=context.parent_trace, world_id=context.world_id,
            branch_id=context.branch_id, job_id=context.job_id, role_task=request.role_task,
            speed_profile=request.profile.speed, depth_profile=request.profile.depth, data_policy=request.data_policy,
            provider_id=config.provider_id, provider_kind=config.kind, requested_model=request.model or "",
            reported_model=None, started_at=now, ended_at=now, queue_seconds=queue_seconds,
            first_token_seconds=None, validation_seconds=None, attempts=(), finish_reason=FinishReason.ABORTED,
            usage=ProviderUsage(), end_reason="cancelled", max_output_tokens=request.profile.max_output_tokens,
            correlation_id=context.correlation_id,
        )

    @staticmethod
    def _deadline_timeout_error(
        config: ProviderConfig,
        request: ModelRequest,
        *,
        started_at,
        queue_seconds: float,
        possibly_billed: bool,
    ) -> ProviderError:
        now = utc_now()
        error = ProviderError(
            ProviderErrorCode.TIMEOUT,
            "Model request exceeded its end-to-end deadline",
            retryable=False,
            possibly_billed=possibly_billed,
        )
        context = request.trace_context
        error.call_trace = CallTrace(
            request_id=context.request_id,
            parent_trace=context.parent_trace,
            world_id=context.world_id,
            branch_id=context.branch_id,
            job_id=context.job_id,
            role_task=request.role_task,
            speed_profile=request.profile.speed,
            depth_profile=request.profile.depth,
            data_policy=request.data_policy,
            provider_id=config.provider_id,
            provider_kind=config.kind,
            requested_model=request.model or config.default_model or "unknown",
            reported_model=None,
            started_at=started_at,
            ended_at=now,
            queue_seconds=queue_seconds,
            first_token_seconds=None,
            validation_seconds=None,
            attempts=(),
            finish_reason=None,
            usage=ProviderUsage(),
            error_code=error.code.value,
            error_message=error.safe_message,
            end_reason="deadline_exceeded",
            max_output_tokens=request.profile.max_output_tokens,
            correlation_id=context.correlation_id,
        )
        return error

    async def discover(self, scope: AccessScope, provider_id: str):
        document = self.store.provider(scope, provider_id)
        if not document["enabled"]:
            raise Conflict("The selected provider is disabled")
        config = self.store.config(document)
        if not config.permits_data_policy(self._effective_policy(self.store.settings(scope))):
            raise ApplicationFailure("MODEL_LOCAL_ONLY", "仅本地策略已启用，无法访问非回环供应商的模型目录。", status_code=403)
        models = await self.gateway.discover(config)
        return [model.to_public_dict() for model in models]
