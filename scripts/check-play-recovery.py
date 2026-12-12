"""Exercise message recovery against a local app and deterministic HTTP faults."""
from __future__ import annotations

import argparse
from collections import Counter
import os
import re
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

ROOT = Path(__file__).resolve().parents[1]


def browse(url):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for mode in ("abort", "receipt", "mobile", "poll"):
            page = browser.new_page(viewport={"width": 390 if mode == "mobile" else 1440, "height": 844 if mode == "mobile" else 900})
            page.set_default_timeout(12000)
            hits = Counter()
            errors = []
            requests = []
            page.on("pageerror", lambda exc: errors.append(str(exc)[:120]))
            command = "00000000-0000-4000-a000-000000000001"
            content = "船票替你保管好了。"

            def fault(route):
                request = route.request
                if "/messages" in request.url and request.method == "POST":
                    hits["messages"] += 1
                    requests.append(request.post_data_json["request_id"])
                    if mode == "abort" and hits["messages"] == 1:
                        return
                    result = {"message_id": requests[-1], "request_id": requests[-1],
                              "kind": "dialogue", "content": content, "world_effect": True,
                              "command_id": command, "elapsed_ticks": "0"}
                    if mode == "poll":
                        result = {"message_id": requests[-1], "kind": "action", "world_effect": False,
                                  "job_id": command}
                    return route.fulfill(json=result)
                if "/commands/" in request.url:
                    hits["commands"] += 1
                    if mode == "abort" and len(requests) < 2:
                        return route.fulfill(status=404, json={"detail": "not found"})
                    return route.fulfill(json={"status": "succeeded", "result": {
                        "kind": "dialogue", "world_effect": True, "content": content, "elapsed_ticks": "0",
                    }})
                if "/jobs/" + command in request.url:
                    hits["jobs"] += 1
                    time.sleep(.045)
                    return route.fulfill(json={"job_id": command, "status": "running"})
                return route.continue_() if request.method == "GET" else route.abort()

            page.route("**/api/v1/**", fault)
            page.goto(url, wait_until="domcontentloaded")
            text = page.get_by_label("发送给 GM", exact=True)
            expect(text).to_be_enabled(timeout=22000)
            if mode == "mobile":
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(text).to_be_visible()
                page.wait_for_timeout(800)
                box = text.bounding_box()
                assert box and 0 <= box["y"] < 844, box
                print("composer_top", box["y"])
                title = page.locator(".play-scene-card .play-scene-hero-caption h2")
                expand = page.locator(".play-scene-card .play-scene-mobile-expand")
                expect(title).to_be_visible()
                expect(title).not_to_be_empty()
                expect(expand).to_be_visible()
                for name, locator in (("scene title", title), ("scene expand control", expand)):
                    bounds = locator.bounding_box()
                    assert bounds and 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 390 \
                        and 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= 844, (name, bounds)
                expect(expand).to_have_attribute("aria-expanded", "false")
                expect(expand).to_have_text("展开现场")
                expand.click()
                expect(expand).to_have_attribute("aria-expanded", "true")
                expect(expand).to_have_text("收起现场")
                expect(page.locator(".play-scene-context")).to_be_visible()
                expand.click()
                expect(expand).to_have_attribute("aria-expanded", "false")
                expect(expand).to_have_text("展开现场")
                expect(page.locator(".play-scene-context")).to_be_hidden()
                if os.environ.get("WORLD_ENGINE_BROWSER_EVIDENCE") == "1":
                    out = ROOT / ".runtime" / "browser-check"
                    out.mkdir(exist_ok=True, parents=True)
                    page.screenshot(path=str(out / "mobile.png"))
            else:
                label = {"abort": "问 GM", "poll": "行动", "receipt": "角色说话"}[mode]
                page.locator(".mode-option").filter(has_text=label).first.click()
                text.fill("请说明当前地点。" if mode == "abort" else "我先在这里等一会儿。")
                with page.expect_request(lambda req: "/messages" in req.url and req.method == "POST"):
                    text.press("Enter")
                if mode == "abort":
                    page.get_by_text("停止等待答复", exact=True).click()
                    check = page.get_by_text("核对回执", exact=True)
                    expect(check).to_be_visible()
                    # Reopening the page must not generate a new command.
                    page.reload(wait_until="domcontentloaded")
                    expect(check).to_be_visible(timeout=20000)
                    check.click()
                    expect(page.get_by_role("button", name=re.compile(r"^使用(相同|同一)请求重试$"))).to_be_enabled()
                    page.get_by_role("button", name=re.compile(r"^使用(相同|同一)请求重试$")).click()
                    expect(text).to_be_enabled()
                    assert len(requests) == 2 and requests[0] == requests[1], requests
                elif mode == "receipt":
                    copies = page.get_by_text(content, exact=False)
                    expect(copies).to_have_count(1)
                    page.wait_for_timeout(2300)
                    expect(copies).to_have_count(1)
                elif mode == "poll":
                    page.wait_for_timeout(2200)
                    assert 1 <= hits["jobs"] <= 4, hits
            if os.environ.get("WORLD_ENGINE_BROWSER_EVIDENCE") == "1" and mode == "receipt":
                out = ROOT / ".runtime" / "browser-check"
                out.mkdir(exist_ok=True, parents=True)
                page.screenshot(path=str(out / "desktop.png"), full_page=True)
            assert not errors, errors
            print(mode, dict(hits), flush=True)
            page.close()
        browser.close()


def check(browser_python):
    import uvicorn
    sys.path.insert(0, str(ROOT / "backend"))
    from world_engine.runtime import build_application, local_identity

    if os.environ.get("WORLD_ENGINE_DATABASE_URL") or not (ROOT / "frontend/dist/index.html").is_file():
        raise RuntimeError("Require a frontend build and a clean, local database environment")
    with socket.socket() as listener, TemporaryDirectory() as temporary:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        path = Path(temporary)
        app = build_application(data_directory=path, port=port, run_simulation_worker=False)
        opening = app.state.worlds.create_world(
            local_identity(path), "modern_city", "海边", "林禾", "browser-fixture", seed=498,
        )
        url = (f"http://127.0.0.1:{port}/?world={opening['world_id']}"
               f"&branch={opening['active_branch_id']}&page=play")
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            subprocess.run([browser_python, "-B", "-X", "utf8", __file__, "--child", url],
                           check=True, timeout=150)
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        browse(args.child)
    else:
        check(args.browser_python)
