from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
BROWSER_TOOLS = ROOT / ".runtime" / "round31" / "browser"
sys.path.insert(0, str(BROWSER_TOOLS))

from playwright.sync_api import Route, sync_playwright  # noqa: E402

WORLD_ID = "offline-world"
BRANCH_ID = "offline-branch"
PLAYER_ID = "offline-player"


def ensure(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def mock_attempts():
    return [
        {
            "attempt_id": "attempt-in-flight-001", "request_id": "request-in-flight-001",
            "role_task": "gm_answer", "provider_kind": "deepseek", "requested_model": "still-sending",
            "attempt_number": 1, "route_reason": "primary", "started_at": "2026-12-12T10:00:00Z",
            "ended_at": None, "status": "reserved", "possibly_billed": None,
            "usage": None, "cost": {"state": "unknown", "amount": None, "currency": None},
            "reservation": {"amount": "0.65", "currency": "USD"}, "reservation_state": "held",
            "reconciliation_eligibility": {
                "eligible": False, "reason": "in_flight",
                "message": "发送仍在进行中，不能核对或释放预留。",
            },
        },
        {
            "attempt_id": "attempt-billed-unknown", "request_id": "request-billed-unknown",
            "role_task": "gm_answer", "provider_kind": "deepseek", "requested_model": "unknown-bill",
            "attempt_number": 1, "route_reason": "primary", "started_at": "2026-12-12T09:00:00Z",
            "ended_at": "2026-12-12T09:00:05Z", "status": "completed", "possibly_billed": True,
            "usage": None, "cost": {"state": "unknown", "amount": None, "currency": "USD"},
            "reservation": {"amount": "0.15", "currency": "USD"}, "reservation_state": "unknown",
            "reconciliation_eligibility": {
                "eligible": True, "reason": "cost_unknown",
                "message": "请求已完成，费用仍待核对。",
            },
        },
        {
            "attempt_id": "attempt-unbilled-unknown", "request_id": "request-unbilled-unknown",
            "role_task": "npc_decision", "provider_kind": "openai_compatible", "requested_model": "unknown-no-usage",
            "attempt_number": 1, "route_reason": "fallback", "started_at": "2026-12-12T08:00:00Z",
            "ended_at": "2026-12-12T08:00:06Z", "status": "completed", "possibly_billed": None,
            "usage": None, "cost": {"state": "unknown", "amount": None, "currency": "USD"},
            "reservation": {"amount": "0.10", "currency": "USD"}, "reservation_state": "unknown",
            "reconciliation_eligibility": {
                "eligible": True, "reason": "cost_unknown",
                "message": "传输成功但缺少用量，费用仍可核对。",
            },
        },
        {
            "attempt_id": "attempt-currency-blocked", "request_id": "request-currency-blocked",
            "role_task": "npc_decision", "provider_kind": "openai_compatible", "requested_model": "eur-unknown",
            "attempt_number": 1, "route_reason": "primary", "started_at": "2026-12-12T07:00:00Z",
            "ended_at": "2026-12-12T07:00:03Z", "status": "unknown", "possibly_billed": None,
            "usage": None, "cost": {"state": "unknown", "amount": None, "currency": "EUR"},
            "reservation": {"amount": "0.05", "currency": "EUR"}, "reservation_state": "unknown",
            "reconciliation_eligibility": {
                "eligible": False, "reason": "currency_mismatch",
                "message": "核实币种与严格预算币种不同；该项仍阻断新发送。",
            },
        },
        {
            "attempt_id": "attempt-expired-released", "request_id": "request-expired-released",
            "role_task": "narration", "provider_kind": "deepseek", "requested_model": "expired-reservation",
            "attempt_number": 1, "route_reason": "primary", "started_at": "2026-12-11T10:00:00Z",
            "ended_at": "2026-12-11T10:00:02Z", "status": "failed", "possibly_billed": False,
            "usage": None, "cost": {"state": "unknown", "amount": None, "currency": "USD"},
            "reservation": None, "reservation_state": "released",
            "reconciliation_eligibility": {
                "eligible": False, "reason": "expired",
                "message": "预留已过期并释放，不能重复核对。",
            },
        },
        {
            "attempt_id": "attempt-already-settled", "request_id": "request-already-settled",
            "role_task": "narration", "provider_kind": "deepseek", "requested_model": "already-settled",
            "attempt_number": 1, "route_reason": "primary", "started_at": "2026-12-11T09:00:00Z",
            "ended_at": "2026-12-11T09:00:04Z", "status": "completed", "possibly_billed": True,
            "usage": {"input_tokens": 30, "output_tokens": 20, "total_tokens": 50},
            "cost": {"state": "reported", "amount": "0.10", "currency": "USD"},
            "reservation": None, "reservation_state": "settled",
            "reconciliation_eligibility": {
                "eligible": False, "reason": "already_reconciled",
                "message": "该记录已核销，不能重复操作。",
            },
        },
    ]


def cloud_providers():
    return [
        {
            "provider_id": "deepseek-mock", "name": "DeepSeek Mock", "kind": "deepseek",
            "base_url": "https://deepseek.example.invalid", "enabled": True,
            "is_local_endpoint": False, "default_model": "deepseek-flash",
        },
        {
            "provider_id": "compatible-mock", "name": "Compatible Mock", "kind": "openai_compatible",
            "base_url": "https://compatible.example.invalid/v1", "enabled": True,
            "is_local_endpoint": False, "default_model": "compat-long",
        },
    ]


def local_providers():
    return [{
        "provider_id": "local-mock", "name": "Local Mock", "kind": "ollama",
        "base_url": "http://127.0.0.1:11434", "enabled": True,
        "is_local_endpoint": True, "default_model": "llama-offline",
    }]


def settings_payload(mode: str):
    if mode == "local":
        return {
            "speed": "balanced", "depth": "deep", "routes": {}, "local_only": True,
            "cloud_allowed": False, "budget": {"mode": "unlimited", "amount": None, "currency": None},
            "revision": 1,
        }
    return {
        "speed": "balanced", "depth": "deep",
        "routes": {
            "gm_answer": {"provider_id": "deepseek-mock", "model": "deepseek-flash", "fallbacks": []},
            "npc_decision": {"provider_id": "compatible-mock", "model": "compat-long", "fallbacks": []},
        },
        "local_only": False, "cloud_allowed": True,
        "budget": {"mode": "strict", "amount": "1.00", "currency": "USD"}, "revision": 2,
    }


def price_payload(state):
    if state["price_mode"] == "local":
        return {"items": [{
            "provider": "Local Mock", "model": "llama-offline", "status": "local", "warnings": [],
            "routes": [{"role": "gm_answer", "fallback": 0}],
        }], "budget": {"mode": "unlimited", "remaining": None, "currency": None, "reserved": None}}
    return {
        "items": [
            {
                "provider": "DeepSeek Mock", "model": "deepseek-flash", "status": "priced", "warnings": [],
                "currency": "USD", "input": "0.15", "cached": "0.003", "output": "0.6",
                "source": "https://prices.example.invalid/deepseek", "expires_at": "2026-12-31T00:00:00Z",
                "long_input_threshold": 272000, "max": ["0.30", "0.006", "1.20"],
                "routes": [{"role": "gm_answer", "fallback": 0}],
            },
            {"provider": "Compatible Mock", "model": "expired-card-model", "status": "expired", "warnings": [],
             "expires_at": "2026-12-14T00:00:00Z", "routes": [{"role": "npc_decision", "fallback": 0}]},
            {"provider": "Compatible Mock", "model": "unlisted-model", "status": "missing", "warnings": [],
             "routes": [{"role": "narration", "fallback": 0}]},
            {"provider": "DeepSeek Mock", "model": "budget-blocked-model", "status": "priced", "warnings": ["insufficient"],
             "currency": "USD", "input": "0.3", "cached": "0.006", "output": "1.2", "source": "https://prices.example.invalid/blocked"},
            {"provider": "Compatible Mock", "model": "currency-warning-model", "status": "priced", "warnings": ["currency"],
             "currency": "EUR", "input": "0.2", "cached": "0.02", "output": "0.8", "source": "https://prices.example.invalid/currency"},
            {"provider": "DeepSeek Mock", "model": "reconcile-blocked-model", "status": "priced", "warnings": ["unreconciled"],
             "currency": "USD", "input": "0.3", "cached": "0.006", "output": "1.2", "source": "https://prices.example.invalid/reconcile"},
        ],
        "checked_at": "2026-12-12T12:00:00Z", "budget": state["budget"],
    }


def create_world_view():
    world = {
        "world_id": WORLD_ID, "title": "Offline Mock World", "active_branch_id": BRANCH_ID,
        "current_tick": "0", "state_version": "1", "status": "active", "pack_version": "offline",
    }
    branch = {"branch_id": BRANCH_ID, "label": "main", "current_tick": "0", "state_version": "1", "head_seq": "0"}
    state = {
        "entities": {PLAYER_ID: {
            "id": PLAYER_ID, "kind": "character", "name": "Offline Test Character", "status": "active",
            "location_id": "offline-place", "components": {},
        }},
        "player_id": PLAYER_ID, "calendar": {"name": "test", "day_seconds": 86400, "year_days": 360},
        "resources": {}, "relations": [], "knowledge": [], "goals": [], "scheduled_events": [],
        "travel_options": [], "itinerary_route_options": [], "own_active_travel": None,
        "own_promises": [], "own_work_assignments": [], "own_study_skills": [],
        "market_offers": [], "available_case_anchors": [], "case_files": [],
    }
    return {"world": world, "branch": branch, "state": state, "last_seq": "0", "state_hash": "offline-mock"}


def main() -> int:
    state = {
        "settings_mode": "cloud", "price_mode": "mixed", "with_world": False,
        "attempts": mock_attempts(), "reconcile_posts": [], "unexpected_api": [], "external": [],
        "budget": {
            "mode": "strict", "amount": "1.00", "currency": "USD", "spent": "0.10",
            "reserved": "0.90", "remaining": "0.00", "unpriced_unknown_attempts": 2,
            "other_currency_unknown_attempts": 1,
        },
    }
    vite_process = None
    with tempfile.TemporaryDirectory(prefix="ops-browser-", dir=BROWSER_TOOLS) as tmp_raw:
        temp_root = Path(tmp_raw)
        env_dir = temp_root / "empty-env"
        cache_dir = temp_root / "vite-cache"
        profile_dir = temp_root / "chromium-profile"
        env_dir.mkdir()
        node = shutil.which("node.exe") or shutil.which("node")
        if not node:
            raise RuntimeError("Node.js executable not found on PATH")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        vite_program = (
            "import { createServer } from 'vite';"
            "import react from '@vitejs/plugin-react';"
            "const server = await createServer({"
            "root: process.cwd(), configFile: false, plugins: [react()],"
            "envDir: process.env.OFFLINE_ENV_DIR, cacheDir: process.env.OFFLINE_CACHE_DIR,"
            "server: { host: '127.0.0.1', port: Number(process.env.OFFLINE_PORT), strictPort: true }"
            "}); await server.listen();"
            "process.on('SIGTERM', async () => { await server.close(); process.exit(0); });"
        )
        vite_env = {
            "PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "WINDIR": os.environ.get("WINDIR", ""), "TEMP": str(temp_root), "TMP": str(temp_root),
            "OFFLINE_ENV_DIR": str(env_dir), "OFFLINE_CACHE_DIR": str(cache_dir),
            "OFFLINE_PORT": str(port), "VITE_API_BASE_URL": "/api/v1",
        }
        vite_process = subprocess.Popen(
            [node, "--input-type=module", "-e", vite_program], cwd=str(ROOT / "frontend"), env=vite_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            ready = False
            for _ in range(100):
                if vite_process.poll() is not None:
                    raise RuntimeError(f"Vite exited before ready: {vite_process.returncode}")
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.4)
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    response.read()
                    conn.close()
                    ready = response.status == 200
                    if ready:
                        break
                except OSError:
                    time.sleep(0.1)
            if not ready:
                raise RuntimeError("Local Vite server did not become ready")

            with sync_playwright() as p:
                browser_binary = next((candidate for candidate in (
                    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                ) if candidate.is_file()), None)
                if browser_binary is None:
                    raise RuntimeError("No installed local Chromium browser found; refusing browser download")
                context = p.chromium.launch_persistent_context(
                    str(profile_dir), executable_path=str(browser_binary), headless=True,
                    viewport={"width": 1440, "height": 1100}, locale="zh-HK",
                    args=["--disable-background-networking", "--disable-sync", "--no-first-run", "--no-default-browser-check"],
                )
                page = context.pages[0] if context.pages else context.new_page()
                page_errors: list[str] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))

                def mock_api(route: Route) -> None:
                    request = route.request
                    parsed = urlparse(request.url)
                    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.port != port:
                        state["external"].append(request.url)
                        route.abort()
                        return
                    if not parsed.path.startswith("/api/v1/"):
                        route.continue_()
                        return
                    path = parsed.path.removeprefix("/api/v1")
                    method = request.method.upper()
                    status = 200
                    body: object = {"items": []}
                    if method == "GET" and path == "/session":
                        body = {"principal": {"id": "offline-owner", "display_name": "Offline QA"}, "permissions": ["world:read"]}
                    elif method == "GET" and path == "/worlds":
                        if state["with_world"]:
                            body = {"items": [{
                                "world_id": WORLD_ID, "title": "Offline Mock World", "active_branch_id": BRANCH_ID,
                                "current_tick": "0", "state_version": "1", "status": "active", "pack_version": "offline",
                            }]}
                        else:
                            body = {"items": []}
                    elif method == "GET" and path.endswith("/branches"):
                        body = {"items": [{"branch_id": BRANCH_ID, "label": "main", "current_tick": "0", "state_version": "1", "head_seq": "0"}]}
                    elif method == "GET" and path.endswith("/view"):
                        body = create_world_view()
                    elif method == "GET" and path.endswith("/conversation"):
                        body = {"session_id": "offline-conversation", "actor_id": PLAYER_ID, "items": []}
                    elif method == "GET" and path.endswith("/jobs"):
                        body = {"items": []}
                    elif method == "GET" and path.endswith("/constraints"):
                        body = {"items": []}
                    elif method == "GET" and path == "/settings":
                        body = settings_payload(state["settings_mode"])
                    elif method == "GET" and path == "/providers":
                        body = {"items": local_providers() if state["settings_mode"] == "local" else cloud_providers()}
                    elif method == "GET" and path == "/operations/calls":
                        body = {"items": [], "next_cursor": None}
                    elif method == "GET" and path == "/operations/prices":
                        body = price_payload(state)
                    elif method == "GET" and path == "/operations/budget":
                        body = state["budget"]
                    elif method == "GET" and path == "/operations/attempts":
                        body = {"items": state["attempts"], "next_cursor": None, "has_more": False}
                    elif method == "POST" and path.startswith("/operations/attempts/") and path.endswith("/reconcile"):
                        attempt_id = path.split("/")[-2]
                        try:
                            data = json.loads(request.post_data or "{}")
                        except json.JSONDecodeError:
                            data = {}
                        target = next((row for row in state["attempts"] if row["attempt_id"] == attempt_id), None)
                        if target is None or not target["reconciliation_eligibility"]["eligible"]:
                            status, body = 409, {"code": "NOT_ELIGIBLE", "message": "Mock prevented reconciliation."}
                        else:
                            state["reconcile_posts"].append({"attempt_id": attempt_id, "body": data})
                            old_reservation = target.get("reservation") or {}
                            if data.get("result") == "billed":
                                billed_amount = Decimal(str(data["amount"]))
                                state["budget"]["spent"] = str(Decimal(state["budget"]["spent"]) + billed_amount)
                                if old_reservation.get("currency") == state["budget"]["currency"]:
                                    state["budget"]["reserved"] = str(max(Decimal("0"), Decimal(state["budget"]["reserved"]) - Decimal(old_reservation["amount"])))
                                target["cost"] = {"state": "reported", "amount": str(billed_amount), "currency": data["currency"]}
                                target["possibly_billed"] = True
                                target["reservation_state"] = "settled"
                            elif data.get("result") == "not_billed":
                                if old_reservation.get("currency") == state["budget"]["currency"]:
                                    state["budget"]["reserved"] = str(max(Decimal("0"), Decimal(state["budget"]["reserved"]) - Decimal(old_reservation["amount"])))
                                target["possibly_billed"] = False
                                target["reservation_state"] = "released"
                            else:
                                status, body = 422, {"code": "INVALID_RESULT", "message": "Mock expected a reconciliation choice."}
                            if status == 200:
                                if target["reconciliation_eligibility"]["reason"] == "cost_unknown":
                                    state["budget"]["unpriced_unknown_attempts"] = max(0, state["budget"]["unpriced_unknown_attempts"] - 1)
                                spent = Decimal(state["budget"]["spent"])
                                reserved = Decimal(state["budget"]["reserved"])
                                amount = Decimal(state["budget"]["amount"])
                                state["budget"]["remaining"] = str(max(Decimal("0"), amount - spent - reserved))
                                target["reconciliation_eligibility"] = {
                                    "eligible": False, "reason": "already_reconciled",
                                    "message": "该记录已核销或释放，不能重复操作。",
                                }
                                body = target
                    elif method == "GET" and (path == "/packs" or path == "/world-packs" or path.startswith("/world-packs/")):
                        body = {"items": []}
                    elif method == "GET":
                        state["unexpected_api"].append({"method": method, "path": path})
                        body = {"items": []}
                    else:
                        state["unexpected_api"].append({"method": method, "path": path})
                        status, body = 403, {"code": "OFFLINE_MOCK_BLOCKED", "message": "This offline check blocks mutations."}
                    route.fulfill(status=status, content_type="application/json; charset=utf-8", body=json.dumps(body, ensure_ascii=False))

                context.route("**/*", mock_api)

                # Price card, model alias, currency, budget and unresolved-attempt warnings on the model page.
                page.goto(base_url + "/?page=operations", wait_until="domcontentloaded")
                page.wait_for_selector(".operations-page", timeout=20000)
                page.locator(".ops-tabs [role='tab']").nth(2).click()
                page.wait_for_function("() => document.querySelector('.price-note')?.textContent?.includes('价卡已到期')", timeout=15000)
                price_text = page.locator(".price-note").inner_text()
                for label in ["价卡已到期", "尚未收录", "可用预算不足", "预算与价格币种不一致", "有待核销的请求"]:
                    ensure(label in price_text, f"model page did not show price warning: {label}")
                ensure("输入超过 272000" in price_text and "有效至" in price_text, "long-input ceiling or price validity missing")
                ensure("DeepSeek Mock" in page.locator(".cloud-route-details").inner_text(), "DeepSeek route not shown")
                ensure("Compatible Mock" in page.locator(".cloud-route-details").inner_text(), "OpenAI-compatible route not shown")
                print("PASS model page: expired, missing, insufficient, currency and unreconciled warnings; both mocked cloud protocols and long-input ceiling")

                # In-flight attempt stays locked; completed unknown and missing-usage attempts can be reconciled.
                page.locator(".ops-tabs [role='tab']").nth(4).click()
                page.wait_for_selector(".physical-attempts-table", timeout=15000)
                budget_summary = page.locator(".operations-budget-summary").inner_text()
                ensure("严格预算" in budget_summary and "剩余" in budget_summary and "0.00 USD" in budget_summary, "strict budget summary missing")
                ensure("未知或其他币种" in page.locator(".budget-validation").inner_text(), "strict-budget blocker notice missing")
                ensure(page.get_by_role("button", name="核对计费").count() == 2, "only the two eligible completed-unknown attempts should be actionable")
                inflight_row = page.locator(".physical-attempts-table tbody tr").filter(has_text="发送仍在进行中")
                ensure(inflight_row.count() == 1 and inflight_row.get_by_role("button", name="核对计费").count() == 0, "in-flight reservation was offered for reconciliation")
                for message in ["币种与严格预算币种不同", "预留已过期并释放", "已核销，不能重复操作"]:
                    ensure(page.locator(".physical-attempts-table tbody tr").filter(has_text=message).count() == 1, f"missing reconciliation state message: {message}")

                billed_row = page.locator(".physical-attempts-table tbody tr").filter(has_text="unknown-bill")
                billed_row.get_by_role("button", name="核对计费").click()
                dialog = page.get_by_role("dialog", name="核对物理发送尝试")
                dialog.locator("input[inputmode='decimal']").fill("0.15")
                dialog.locator("input[maxlength='3']").fill("USD")
                dialog.get_by_role("button", name="保存核对结果").click()
                page.wait_for_function("() => document.querySelectorAll('.physical-attempts-table button').length === 1", timeout=10000)
                ensure(state["reconcile_posts"][0] == {
                    "attempt_id": "attempt-billed-unknown", "body": {"result": "billed", "amount": "0.15", "currency": "USD"},
                }, "billed reconciliation did not send the exact mock amount/currency")

                no_usage_row = page.locator(".physical-attempts-table tbody tr").filter(has_text="unknown-no-usage")
                no_usage_row.get_by_role("button", name="核对计费").click()
                dialog = page.get_by_role("dialog", name="核对物理发送尝试")
                dialog.locator("select").select_option("not_billed")
                dialog.locator("input[type='checkbox']").check()
                dialog.get_by_role("button", name="保存核对结果").click()
                page.wait_for_function("() => document.querySelectorAll('.physical-attempts-table button').length === 0", timeout=10000)
                ensure(state["reconcile_posts"][1] == {
                    "attempt_id": "attempt-unbilled-unknown", "body": {"result": "not_billed"},
                }, "missing-usage no-bill reconciliation did not complete")
                ensure(state["attempts"][1]["reconciliation_eligibility"]["eligible"] is False, "billed attempt remained eligible")
                ensure(state["attempts"][2]["reconciliation_eligibility"]["eligible"] is False, "released attempt remained eligible")
                budget_summary = page.locator(".operations-budget-summary").inner_text()
                ensure("0.25 USD" in budget_summary and "0.65 USD" in budget_summary and "0.10 USD" in budget_summary,
                       "budget summary did not reflect billed/released reservations")
                ensure(len(state["reconcile_posts"]) == 2, "unexpected reconciliation request count")
                print("PASS attempt ledger: in-flight/expired/currency-mismatch/already-settled stayed blocked; billed and no-usage outcomes reconciled once and refreshed budget")

                # Confirm local-only configuration stays explicit and does not infer a cloud price.
                state["settings_mode"] = "local"
                state["price_mode"] = "local"
                page.goto(base_url + "/?page=operations", wait_until="domcontentloaded")
                page.wait_for_selector(".operations-page", timeout=15000)
                page.locator(".ops-tabs [role='tab']").nth(2).click()
                page.wait_for_function("() => document.querySelector('.price-note')?.textContent?.includes('已选路由均使用本地连接')", timeout=15000)
                ensure("已选路由均使用本地连接" in page.locator(".price-note").inner_text(), "local-only route was not identified")
                print("PASS local-only configuration: no cloud price is implied")

                # The actual long-action form also shows the same warning before its submit control.
                state["settings_mode"] = "cloud"
                state["price_mode"] = "mixed"
                state["with_world"] = True
                page.goto(base_url + f"/?page=play&world={WORLD_ID}&branch={BRANCH_ID}", wait_until="domcontentloaded")
                page.get_by_role("button", name="打开时间推进和长行动").wait_for(timeout=20000)
                page.get_by_role("button", name="打开时间推进和长行动").click()
                panel = page.locator(".long-action-panel")
                panel.wait_for(state="visible", timeout=15000)
                note = panel.locator(".price-note")
                note.wait_for(state="visible", timeout=15000)
                long_text = note.inner_text()
                for label in ["价卡已到期", "尚未收录", "可用预算不足", "有待核销的请求"]:
                    ensure(label in long_text, f"long-action preflight did not show warning: {label}")
                ensure(panel.locator(".long-action-start").count() == 1, "long-action submit control not present beside the preflight")
                ensure(not any("world-advance" in str(x) or "long-action" in str(x) for x in state["unexpected_api"]), "unexpected long-action API path")
                print("PASS long-action preflight: price and budget warnings are visible before the action submit button; no action submitted")

                ensure(not state["external"], f"external request attempted: {state['external'][:2]}")
                ensure(not state["unexpected_api"], f"unhandled API requests: {state['unexpected_api'][:8]}")
                ensure(not page_errors, f"browser runtime errors: {page_errors[:3]}")
                context.close()
        finally:
            if vite_process is not None:
                vite_process.terminate()
                try:
                    vite_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    vite_process.kill()
                    vite_process.wait(timeout=5)
    print("PASS all checks used local mock responses only; no provider request, credential read, or world mutation was made")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
