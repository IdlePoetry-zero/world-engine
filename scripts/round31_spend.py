"""Two independent durable spend ceilings for the round 31 cloud experiment.

The transport is the last gate. Before each physical send reserve a full input
context plus maximum output at the highest text rates. Persist ambiguous results
as held forever. Preserve historical holds, charge cache reads only when
reported, and allow for the maximum implicit cache write rate on every miss.
"""

from __future__ import annotations

from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

import httpx


# Nano-currency per token. Text only. No tools, alternate tiers or remote fallback.
MODELS = {
    "deepseek-flash": ("CNY", "https://api.deepseek.com/chat/completions", 1_100_000, 2000, 8000),
    "gpt-6-luna": ("USD", "https://api.openai.com/v1/chat/completions", 1_100_000, 250, 750),
    "gpt-4.1-mini": ("USD", "https://api.openai.com/v1/chat/completions", 1_100_000, 400, 1600),
}
# Authorization raised once on Dec 13 HK. These are total ceilings
# over the same durable sends table, never a fresh allocation per worker.
CAPS = {"CNY": 40_000_000_000, "USD": 10_000_000_000}
ATTEMPT = ContextVar("attempt", default=None)


def tag(value):
    return sha256(str(value).encode()).hexdigest()[:24]


# Cached writes may be implicit. Old receipts lack a write count, so bound
# every uncached token at the write price. Never reduce an existing hold;
# add the full difference in the context price for interrupted old sends.
# Historical stored bytes and the original send amounts remain auditable.
EFFECTIVE_HOLD = """CASE
    WHEN model <> 'gpt-6-luna' THEN held
    WHEN state IN ('pending','unknown') AND held < 275000000 THEN held + 55000000
    WHEN state = 'received' THEN max(held, CASE WHEN prompt <= 272000
        THEN 125*(prompt-cached) + 10*cached + 500*output
        ELSE 250*(prompt-cached) + 20*cached + 750*output END)
    ELSE held END"""


class Ledger:
    def __init__(self, path: Path, line: str):
        self.path, self.line = path, line
        self.stopped = False
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sends(
                attempt TEXT PRIMARY KEY, logical TEXT, retry INTEGER, line TEXT,
                role TEXT, stamp TEXT, model TEXT, currency TEXT, held INTEGER,
                state TEXT, prompt INTEGER, cached INTEGER, output INTEGER,
                elapsed_ms INTEGER, billed_upper INTEGER, http INTEGER, reported TEXT)""")

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def summary(self):
        with closing(self.connect()) as db:
            data = db.execute(f"""SELECT currency,state,count(*),sum({EFFECTIVE_HOLD})
                FROM sends GROUP BY currency,state""").fetchall()
            return {"by_currency": data, "rejected_calls": int(self.stopped)}

    def reserve(self, model, maximum):
        identity = ATTEMPT.get()
        if not identity or model not in MODELS or type(maximum) is not int or not 1 <= maximum <= 4096:
            raise ValueError("Missing attempt or unsupported request")
        currency, _, context, rate, output = MODELS[model]
        ceiling = context * rate + maximum * output
        attempt, logical, number, role = identity
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            used, unresolved = db.execute(
                f"""SELECT coalesce(sum({EFFECTIVE_HOLD}),0),
                coalesce(sum(state='unknown'),0) FROM sends WHERE currency=?""",
                (currency,),
            ).fetchone()
            if self.stopped or used + ceiling > CAPS[currency] or unresolved >= 2:
                self.stopped = True
                raise ValueError("Currency cap or unresolved attempts")
            db.execute(
                """INSERT INTO sends
                (attempt,logical,retry,line,role,stamp,model,currency,held,state)
                VALUES(?,?,?,?,?,?,?,?,?,'pending')""",
                (
                    tag(attempt),
                    tag(logical),
                    number,
                    self.line,
                    role,
                    datetime.now(timezone.utc).isoformat(),
                    model,
                    currency,
                    ceiling,
                ),
            )
        return tag(attempt)

    def not_connected(self, key, elapsed_ms):
        # Only pool acquisition or establishing the first connection failed.
        # No request bytes were sent. Read/write failures stay fully held.
        with closing(self.connect()) as db, db:
            db.execute(
                """UPDATE sends SET state='not_connected',elapsed_ms=?,held=0,billed_upper=0
                WHERE attempt=? AND state='pending'""",
                (elapsed_ms, key),
            )

    def finish(self, key, model, maximum, elapsed_ms, status, data):
        _, _, context, rate, output_rate = MODELS[model]
        try:
            usage = data["usage"]
            prompt, generated, total = (
                usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            )
            cached = usage.get(
                "prompt_cache_hit_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            )
            if (
                not all(type(x) is int for x in (prompt, generated, cached, total))
                or not 0 <= cached <= prompt <= context
                or not 0 <= generated <= maximum
                or total != prompt + generated
                or status != 200
            ):
                raise ValueError("No trustworthy usage")
            reported = data["model"]
            if reported != model and (model, reported) not in {
                ("gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"),
                ("deepseek-flash", "deepseek-v4.1-flash-1017"),
                ("deepseek-flash", "deepseek-v4-flash"),
            }:
                raise ValueError("Unrecognized model")
            # The standard endpoint does not request extended cache retention.
            # Keep the entire non-read portion at the 30-minute write ceiling.
            if model == "gpt-6-luna":
                details = usage.get("prompt_tokens_details") or {}
                if cached != details.get("cached_tokens", 0):
                    raise ValueError("Conflicting cache counters")
                if prompt <= 272000:
                    rate, output_rate = 125, 500
                read_rate = 10 if prompt <= 272000 else 20
                cost = (prompt - cached) * rate + cached * read_rate + generated * output_rate
            else:
                cost = prompt * rate + generated * output_rate
        except (KeyError, ValueError, AttributeError, TypeError):
            with closing(self.connect()) as db, db:
                db.execute(
                    """UPDATE sends SET state='unknown', elapsed_ms=?,http=?
                    WHERE attempt=? AND state='pending'""",
                    (elapsed_ms, status, key),
                )
            self.stopped = True
            return
        with closing(self.connect()) as db, db:
            db.execute(
                """UPDATE sends SET state='received',elapsed_ms=?,http=?,prompt=?,cached=?,
                output=?,reported=?,billed_upper=?,held=? WHERE attempt=? AND state='pending'""",
                (elapsed_ms, status, prompt, cached, generated, reported, cost, cost, key),
            )


class Guard(httpx.AsyncBaseTransport):
    def __init__(self, ledger, inner, model):
        self.ledger, self.inner, self.model = ledger, inner, model

    async def handle_async_request(self, request):
        model = self.model
        try:
            body = json.loads(request.content)
            maximum = body.get("max_completion_tokens", body.get("max_tokens"))
            if (
                request.method != "POST"
                or str(request.url) != MODELS[model][1]
                or request.headers.get("host") != request.url.host
                or body.get("model") != model
                or body.get("stream") is not False
                or len(request.content) > 524288
                or not isinstance(body.get("messages"), list)
                or not body["messages"]
                or not all(isinstance(row.get("content"), str) for row in body["messages"])
                or set(body)
                - {
                    "model",
                    "messages",
                    "stream",
                    "max_tokens",
                    "max_completion_tokens",
                    "temperature",
                    "thinking",
                    "reasoning_effort",
                    "response_format",
                }
                or ("max_tokens" in body and "max_completion_tokens" in body)
            ):
                raise ValueError("Unsupported endpoint or body")
            key = self.ledger.reserve(model, maximum)
        except Exception:
            self.ledger.stopped = True
            raise httpx.RequestError("Pre-send guard stopped", request=request) from None
        started = time.monotonic()
        data = status = None
        connected = True
        try:
            try:
                response = await self.inner.handle_async_request(request)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                connected = False
                raise
            status = response.status_code
            try:
                data = json.loads(await response.aread())
            except (ValueError, TypeError):
                pass
            return response
        finally:
            elapsed_ms = round((time.monotonic() - started) * 1000)
            if connected:
                self.ledger.finish(key, model, maximum, elapsed_ms, status, data)
            else:
                self.ledger.not_connected(key, elapsed_ms)

    async def aclose(self):
        await self.inner.aclose()
