"""Fail-closed, persistent per-request budget guard for the isolated DeepSeek retest."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from threading import Event
from typing import Any
from uuid import uuid4

import httpx
from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode


# Current official DeepSeek Flash peak rates, represented as integer micro-yuan.
# Input is always charged at the cache-miss rate; cache-hit pricing is never used
# to justify releasing a reservation.
PROVIDER = "deepseek"
MODEL = "deepseek-flash"
OFFICIAL_HOST = "api.deepseek.com"
PRICE_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
PRICING_REVIEWED_ON = "2026-12-01"
INPUT_RATE_MICRO_YUAN_PER_TOKEN = 2
OUTPUT_RATE_MICRO_YUAN_PER_TOKEN = 8
CONTEXT_TOKENS = 1_048_576
MAX_OUTPUT_TOKENS = 384_000
MAX_REQUEST_BODY_BYTES = 512 * 1024
DEFAULT_CAP_MICRO_YUAN = 5_000_000
SCHEMA_VERSION = 1


class BudgetRejected(ProviderError):
    """Raised before network transmission when a request cannot be bounded."""

    def __init__(self, message: str) -> None:
        super().__init__(ProviderErrorCode.CLIENT, message, retryable=False, possibly_billed=False)


class BudgetLedger:
    """SQLite-backed reservations. Uncertain requests permanently retain their reserve."""

    def __init__(self, path: Path, *, cap_micro_yuan: int = DEFAULT_CAP_MICRO_YUAN,
                 v3_comparison: bool = False, scope_name: str | None = None) -> None:
        if cap_micro_yuan <= 0:
            raise ValueError("Budget cap must be positive")
        self.path = path.resolve()
        self.cap_micro_yuan = cap_micro_yuan
        self.scope = scope_name or ("v3_cloud_evaluation" if v3_comparison else "modern_city_continuation")
        self.models = (MODEL, "deepseek-v4-pro") if v3_comparison else (MODEL,)
        # Keep the original ledger ceiling and tariff for legacy, model-unspecified reservations.
        self.input_rate = 9 if v3_comparison else INPUT_RATE_MICRO_YUAN_PER_TOKEN
        self.output_rate = 27 if v3_comparison else OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
        self._rejected_in_process = Event()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                tables = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if not tables:
                    db.execute(
                        "CREATE TABLE budget_meta ("
                        "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                        "schema_version INTEGER NOT NULL, scope TEXT NOT NULL, "
                        "provider TEXT NOT NULL, model TEXT NOT NULL, cap_micro_yuan INTEGER NOT NULL, "
                        "input_rate_micro_yuan_per_token INTEGER NOT NULL, "
                        "output_rate_micro_yuan_per_token INTEGER NOT NULL, "
                        "context_tokens INTEGER NOT NULL, max_output_tokens INTEGER NOT NULL, "
                        "pricing_source TEXT NOT NULL, pricing_reviewed_on TEXT NOT NULL)"
                    )
                    db.execute(
                        "CREATE TABLE budget_calls ("
                        "call_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, "
                        "max_tokens INTEGER NOT NULL CHECK(max_tokens BETWEEN 0 AND 384000), "
                        "reserved_micro_yuan INTEGER NOT NULL CHECK(reserved_micro_yuan >= 0), "
                        "settled_micro_yuan INTEGER NOT NULL DEFAULT 0 CHECK(settled_micro_yuan >= 0), "
                        "status TEXT NOT NULL CHECK(status IN ('reserved','uncertain','settled','rejected')), "
                        "reason TEXT NOT NULL, "
                        "CHECK((status IN ('reserved','uncertain') AND reserved_micro_yuan > 0 AND settled_micro_yuan = 0) "
                        "OR (status = 'settled' AND settled_micro_yuan <= reserved_micro_yuan) "
                        "OR (status = 'rejected' AND reserved_micro_yuan = 0 AND settled_micro_yuan = 0)))"
                    )
                    db.execute(
                        "INSERT INTO budget_meta VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (SCHEMA_VERSION, self.scope, PROVIDER, ",".join(self.models), self.cap_micro_yuan,
                         self.input_rate, self.output_rate,
                         CONTEXT_TOKENS, MAX_OUTPUT_TOKENS, PRICE_SOURCE, PRICING_REVIEWED_ON),
                    )
                self._validate_schema(db, check_integrity=True)
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def _validate_schema(self, db: sqlite3.Connection, *, check_integrity: bool = False) -> None:
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if tables != {"budget_meta", "budget_calls"}:
            raise RuntimeError("Budget ledger schema is missing or contains unexpected tables; refusing requests")
        row = db.execute("SELECT * FROM budget_meta WHERE singleton=1").fetchone()
        expected = (
            SCHEMA_VERSION, self.scope, PROVIDER, ",".join(self.models), self.cap_micro_yuan,
            self.input_rate, self.output_rate,
            CONTEXT_TOKENS, MAX_OUTPUT_TOKENS, PRICE_SOURCE, PRICING_REVIEWED_ON,
        )
        if row is None or tuple(row[key] for key in (
            "schema_version", "scope", "provider", "model", "cap_micro_yuan",
            "input_rate_micro_yuan_per_token", "output_rate_micro_yuan_per_token",
            "context_tokens", "max_output_tokens", "pricing_source", "pricing_reviewed_on",
        )) != expected:
            raise RuntimeError("Budget ledger does not match this retest's fixed grant; refusing requests")
        if check_integrity:
            integrity = db.execute("PRAGMA quick_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError("Budget ledger integrity check failed; refusing requests")
            totals = db.execute(
                "SELECT COALESCE(SUM(CASE WHEN status='settled' THEN settled_micro_yuan "
                "WHEN status IN ('reserved','uncertain') THEN reserved_micro_yuan ELSE 0 END), 0) AS total "
                "FROM budget_calls"
            ).fetchone()
            if int(totals["total"]) > self.cap_micro_yuan:
                raise RuntimeError("Budget ledger exceeds its fixed grant; refusing requests")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def record_rejection(self, reason: str) -> None:
        with self._connection() as db:
            db.execute(
                "INSERT INTO budget_calls VALUES (?, ?, 0, 0, 0, 'rejected', ?)",
                (str(uuid4()), self._now(), reason[:80]),
            )
        self._rejected_in_process.set()

    def peak_rates(self, model: str | None = None) -> tuple[int, int]:
        if model is not None and model not in self.models:
            raise BudgetRejected("Unknown model tariff")
        if model == MODEL:
            return INPUT_RATE_MICRO_YUAN_PER_TOKEN, OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
        return self.input_rate, self.output_rate

    def reserve(self, max_tokens: int, *, model: str | None = None) -> str:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= MAX_OUTPUT_TOKENS:
            self.record_rejection("invalid_max_tokens")
            raise BudgetRejected("Request has no acceptable explicit max_tokens; blocked before transmission")
        input_rate, output_rate = self.peak_rates(model)
        amount = CONTEXT_TOKENS * input_rate + max_tokens * output_rate
        call_id = str(uuid4())
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._validate_schema(db)
                current = int(db.execute(
                    "SELECT COALESCE(SUM(CASE WHEN status='settled' THEN settled_micro_yuan "
                    "WHEN status IN ('reserved','uncertain') THEN reserved_micro_yuan ELSE 0 END), 0) "
                    "FROM budget_calls"
                ).fetchone()[0])
                if current + amount > self.cap_micro_yuan:
                    db.execute(
                        "INSERT INTO budget_calls VALUES (?, ?, ?, 0, 0, 'rejected', 'insufficient_budget')",
                        (call_id, self._now(), max_tokens),
                    )
                    db.commit()
                    self._rejected_in_process.set()
                    raise BudgetRejected("Full-context peak-price reservation does not fit the remaining authorized budget")
                db.execute(
                    "INSERT INTO budget_calls VALUES (?, ?, ?, ?, 0, 'reserved', 'awaiting_response')",
                    (call_id, self._now(), max_tokens, amount),
                )
                db.commit()
                return call_id
            except BaseException:
                if db.in_transaction:
                    db.rollback()
                raise

    def mark_uncertain(self, call_id: str, reason: str) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "UPDATE budget_calls SET status='uncertain', reason=? WHERE call_id=? AND status='reserved'",
                    (reason[:80], call_id),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def settle(self, call_id: str, *, prompt_tokens: int, completion_tokens: int, max_tokens: int) -> bool:
        if (isinstance(prompt_tokens, bool) or not isinstance(prompt_tokens, int)
                or isinstance(completion_tokens, bool) or not isinstance(completion_tokens, int)
                or prompt_tokens < 0 or prompt_tokens > CONTEXT_TOKENS
                or completion_tokens < 0 or completion_tokens > max_tokens):
            self.mark_uncertain(call_id, "usage_outside_reserved_bounds")
            return False
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT reserved_micro_yuan, status FROM budget_calls WHERE call_id=?", (call_id,),
                ).fetchone()
                # The amount encodes the full context plus the exact requested output cap.
                # Old comparison reservations used the Pro peak rate and remain intact.
                flash_bound = CONTEXT_TOKENS * INPUT_RATE_MICRO_YUAN_PER_TOKEN + max_tokens * OUTPUT_RATE_MICRO_YUAN_PER_TOKEN
                rates = self.peak_rates(MODEL) if row and row["reserved_micro_yuan"] == flash_bound else self.peak_rates()
                actual = prompt_tokens * rates[0] + completion_tokens * rates[1]
                if row is None or row["status"] != "reserved" or actual > int(row["reserved_micro_yuan"]):
                    if row is not None and row["status"] == "reserved":
                        db.execute(
                            "UPDATE budget_calls SET status='uncertain', reason='reported_cost_exceeds_reservation' WHERE call_id=?",
                            (call_id,),
                        )
                    db.commit()
                    return False
                db.execute(
                    "UPDATE budget_calls SET status='settled', settled_micro_yuan=?, reason='reported_usage' WHERE call_id=?",
                    (actual, call_id),
                )
                db.commit()
                return True
            except BaseException:
                db.rollback()
                raise

    def summary(self) -> dict[str, int]:
        with self._connection() as db:
            self._validate_schema(db)
            rows = db.execute(
                "SELECT status, COUNT(*) AS count, "
                "COALESCE(SUM(CASE WHEN status='settled' THEN settled_micro_yuan "
                "WHEN status IN ('reserved','uncertain') THEN reserved_micro_yuan ELSE 0 END), 0) AS amount "
                "FROM budget_calls GROUP BY status"
            ).fetchall()
        spent_or_reserved = sum(int(row["amount"]) for row in rows)
        return {
            "cap_micro_yuan": self.cap_micro_yuan,
            "committed_micro_yuan": spent_or_reserved,
            "remaining_micro_yuan": self.cap_micro_yuan - spent_or_reserved,
            "settled_calls": sum(int(row["count"]) for row in rows if row["status"] == "settled"),
            "uncertain_calls": sum(int(row["count"]) for row in rows if row["status"] == "uncertain"),
            "pending_calls": sum(int(row["count"]) for row in rows if row["status"] == "reserved"),
            "rejected_calls": sum(int(row["count"]) for row in rows if row["status"] == "rejected"),
        }

    def has_rejections(self) -> bool:
        with self._connection() as db:
            self._validate_schema(db)
            return db.execute("SELECT 1 FROM budget_calls WHERE status='rejected' LIMIT 1").fetchone() is not None

    def was_rejected_in_this_process(self) -> bool:
        return self._rejected_in_process.is_set()


class RejectAllTransport(httpx.AsyncBaseTransport):
    def __init__(self, ledger: BudgetLedger) -> None:
        self.ledger = ledger

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.ledger.record_rejection("non_deepseek_provider_denied")
        raise BudgetRejected("Only the guarded official DeepSeek Flash text endpoint is enabled")

    async def aclose(self) -> None:
        return None


class BudgetedDeepSeekTransport(httpx.AsyncBaseTransport):
    """Reserve every outbound POST attempt before handing it to the real transport."""

    def __init__(self, ledger: BudgetLedger, inner: httpx.AsyncBaseTransport) -> None:
        self.ledger = ledger
        self.inner = inner

    @staticmethod
    def _payload(request: httpx.Request, models: tuple[str, ...] = (MODEL,)) -> tuple[dict[str, Any], int]:
        url = request.url
        if (request.method != "POST" or url.scheme != "https" or url.host != OFFICIAL_HOST
                or url.path != "/chat/completions" or url.query or url.fragment
                or url.username or url.password or url.port not in (None, 443)):
            raise BudgetRejected("Only https://api.deepseek.com/chat/completions is allowed")
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise BudgetRejected("Compressed request bodies are not allowed through the budget guard")
        try:
            body = request.content
            if len(body) > MAX_REQUEST_BODY_BYTES:
                raise BudgetRejected("Request body exceeds the conservative 512 KiB text bound")
            payload = json.loads(body)
        except (ValueError, TypeError):
            raise BudgetRejected("Request body is not valid JSON") from None
        if not isinstance(payload, dict) or payload.get("model") not in models or payload.get("stream") is not False:
            raise BudgetRejected("Only non-streaming DeepSeek Flash requests are allowed")
        messages = payload.get("messages")
        if (not isinstance(messages, list) or not messages
                or any(not isinstance(item, dict) or not isinstance(item.get("content"), str) for item in messages)):
            raise BudgetRejected("Only text-only chat messages are allowed")
        if payload.get("n", 1) != 1 or payload.get("best_of", 1) != 1:
            raise BudgetRejected("Multiple completion choices are outside the single-request budget")
        max_tokens = payload.get("max_tokens")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= MAX_OUTPUT_TOKENS:
            raise BudgetRejected("Request must have an explicit max_tokens from 1 to 384000")
        return payload, max_tokens

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            await request.aread()
            payload, max_tokens = self._payload(request, self.ledger.models)
        except BudgetRejected as exc:
            self.ledger.record_rejection("request_outside_guard")
            raise BudgetRejected(str(exc)) from None
        except BaseException:
            self.ledger.record_rejection("request_body_unreadable")
            raise

        # Each retry reaches this transport independently and gets a new reserve.
        call_id = self.ledger.reserve(max_tokens, model=payload["model"])
        try:
            response = await self.inner.handle_async_request(request)
            body = await response.aread()
        except BaseException:
            self.ledger.mark_uncertain(call_id, "transport_or_response_read_failed")
            raise

        usage: Any = None
        try:
            data = json.loads(body)
            usage = data.get("usage") if isinstance(data, dict) else None
            if not isinstance(usage, dict):
                raise ValueError("missing usage")
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            total_tokens = usage.get("total_tokens")
            if (isinstance(prompt_tokens, bool) or not isinstance(prompt_tokens, int)
                    or isinstance(completion_tokens, bool) or not isinstance(completion_tokens, int)
                    or isinstance(total_tokens, bool) or not isinstance(total_tokens, int)
                    or total_tokens != prompt_tokens + completion_tokens):
                raise ValueError("invalid usage")
        except (ValueError, TypeError, UnicodeDecodeError):
            self.ledger.mark_uncertain(call_id, "response_usage_missing_or_invalid")
        else:
            self.ledger.settle(
                call_id, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, max_tokens=max_tokens,
            )
        return response

    async def aclose(self) -> None:
        # httpx closes supplied transports for each short-lived client. Keep the
        # shared inner transport alive until the verification process exits.
        return None
