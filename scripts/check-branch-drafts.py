"""Exercise last-played branch and draft isolation with local browser and temporary SQLite.

Build the frontend before running. The contacts, principal/actor switch,
duplicate display label and unavailable-branch responses are simulated. All
messages are intercepted and the temporary branches' final heads are checked.
"""

from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlparse
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def browse(url, world, first, second, twin, expected_place, restored):
    from playwright.sync_api import expect, sync_playwright

    first, second, twin = map(str, (first, second, twin))
    entry = f"{url}/?world={world}&branch={first}&page=play"
    a, b, other = (str(uuid4()) for _ in range(3))
    question = "你对此还了解些什么？"
    posted, errors = [], []
    holder, available, alternate, letter = b, True, False, False
    as_other_actor, as_restored = False, False
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(20000)
        expect.set_options(timeout=15000)
        page.on("pageerror", lambda exc: errors.append(str(exc)[:120]))

        def serve(route):
            req = route.request
            if not req.url.startswith(url + "/"):
                return route.abort()
            path = urlparse(req.url).path
            if req.method == "POST" and "/messages" in path:
                body = req.post_data_json
                posted.append(body)
                return route.fulfill(
                    json={
                        "message_id": body["request_id"],
                        "request_id": body["request_id"],
                        "kind": "clarification",
                        "content": "只检查草稿。",
                        "world_effect": False,
                        "elapsed_ticks": "0",
                    }
                )
            if req.method != "GET":
                return route.abort()
            if as_restored and path.startswith("/api/v1/"):
                # Switch API data directories while keeping the same tab and
                # origin. The restored app manages its own local session.
                result = restored.get(req.url.removeprefix(url))
                return route.fulfill(
                    status=result.status_code,
                    body=result.content,
                    content_type=result.headers.get("content-type", "application/json"),
                )
            if not path.endswith(("/view", "/branches", "/session", "/conversation")):
                return route.continue_()
            response = route.fetch()
            if response.status != 200:
                return route.fulfill(response=response)
            data = response.json()
            if path.endswith("/branches"):
                # SQLite enforces unique labels. Simulate an imported list with
                # duplicate display labels without bypassing that constraint.
                for row in data["items"]:
                    if row["branch_id"] == twin:
                        row["label"] = "新分支"
                if not available:
                    data["items"] = [
                        row for row in data["items"] if row["branch_id"] != second
                    ]
            if path.endswith("/session") and alternate:
                data["principal"] = {"id": other, "display_name": "临时访客"}
            if path.endswith("/conversation") and as_other_actor:
                data["actor_id"] = other
            if path.endswith("/view"):
                if not available and data["branch"]["branch_id"] == second:
                    return route.fulfill(status=404, json={"detail": "unavailable"})
                state = data["state"]
                entities = state["entities"]
                player = entities[state["player_id"]]
                if as_other_actor:
                    state["player_id"] = other
                    entities[other] = dict(player, id=other, name="接替者")
                for person in (a, b):
                    entities[person] = {
                        "id": person,
                        "name": "同行者",
                        "kind": "character",
                        "status": "active",
                        "location_id": player["location_id"],
                        "components": {"public_role": "街坊"},
                    }
                if letter:
                    state["own_private_letters"] = [
                        {
                            "letter_id": "test",
                            "sender_id": a,
                            "recipient_id": state["player_id"],
                            "sender_name": "同行者",
                            "recipient_name": "林禾",
                            "text": "一封来信。",
                            "sent_tick": "0",
                            "delivery_status": "delivered",
                            "can_read": True,
                            "can_reply": True,
                        }
                    ]
                state["scene_followups"] = [
                    {
                        "id": source,
                        "person_id": who,
                        "person_name": "同行者",
                        "summary": "有人保管那幅画。",
                        "source_label": "实物保管",
                        "tick": "0",
                        "question": question,
                    }
                    for source, who in (("first", a), ("second", holder))
                ]
                state["scene_continuity"] = {
                    "location_id": player["location_id"],
                    "continuing_matters": [
                        {
                            "id": "receipt",
                            "kind": "discovered_topic",
                            "title": "往来",
                            "summary": "已有签到记录。",
                            "updated_tick": "0",
                            "evidence_ids": ["receipt"],
                            "people": [
                                {"id": holder, "name": "同行者", "role": "contact"}
                            ],
                            "followup": {"mode": "roleplay", "text": question},
                        }
                    ],
                }
            return route.fulfill(response=response, json=data)

        page.route("**/*", serve)
        text = page.get_by_label("发送给 GM", exact=True)
        branch = page.get_by_label("当前分支", exact=True)
        nav = page.locator(".primary-nav")
        library = page.get_by_label("返回世界库")
        card = page.locator(".world-card").filter(has_text="沿海原档")
        mode = page.locator(".mode-option.selected")
        stale = page.locator(".scene-draft-stale")
        send = page.get_by_label("发送消息", exact=True)
        recipient = page.locator(".composer-recipient")
        follow = page.locator(".play-scene-followup").get_by_role(
            "button", name="准备追问"
        )

        def ready(which, draft):
            expect(branch).to_have_value(which)
            expect(text).to_be_enabled()
            expect(text).to_have_value(draft)

        def history():
            nav.get_by_text("历史与分支", exact=True).click()
            expect(text).to_have_count(0)

        def play():
            with page.expect_response(
                lambda res: "/view?" in res.url and res.status == 200
            ):
                nav.get_by_text("游玩", exact=True).click()
            expect(text).to_be_enabled()

        page.goto(entry)
        ready(first, "")
        page.locator(".mode-option").filter(has_text="问 GM").click()
        text.fill("主分支问题")
        branch.select_option(second)
        ready(second, "")
        page.locator(".mode-option").filter(has_text="问 GM").click()
        text.fill("只问近况")
        history()
        play()
        ready(second, "只问近况")
        expect(mode).to_have_text("问 GM")
        library.click()
        card.get_by_text("预览上次游玩分支").click()
        preview = card.locator(".world-card-detail")
        for field in ("新分支", "321", "林禾", expected_place):
            expect(preview).to_contain_text(field)
        card.get_by_text("继续上次游玩").click()
        ready(second, "只问近况")
        expect(mode).to_have_text("问 GM")
        branch.select_option(twin)
        ready(twin, "")
        library.click()
        page.locator(".world-card").filter(has_text="沿海副本").get_by_text(
            "打开默认分支"
        ).click()
        expect(text).to_be_enabled()
        expect(text).to_have_value("")
        library.click()
        card.get_by_text("打开默认分支").click()
        ready(first, "主分支问题")
        branch.select_option(second)
        ready(second, "只问近况")
        assert not posted
        print(
            "branch, twin-label, world, GM draft and scoped preview passed", flush=True
        )

        history()
        as_other_actor = True
        play()
        ready(second, "")
        history()
        as_other_actor = False
        play()
        ready(second, "只问近况")
        alternate = True
        page.get_by_label("重新连接").click()
        expect(page.locator(".workspace-copy")).to_contain_text("临时访客")
        ready(second, "")
        alternate = False
        page.get_by_label("重新连接").click()
        ready(second, "只问近况")
        assert not posted
        print("principal and actor draft separation passed", flush=True)

        as_restored = True
        with page.expect_response(
            lambda res: res.url.endswith("/worlds") and res.status == 200
        ):
            page.get_by_label("重新连接").click()
        ready(second, "")
        text.fill("副本草稿")
        library.click()
        expect(page.locator(".world-card-branch-actions")).to_have_count(1)
        expect(page.locator(".world-card").filter(has_text="沿海副本")).to_have_count(0)
        card.get_by_text("继续上次游玩").click()
        ready(second, "副本草稿")
        as_restored = False
        with page.expect_response(
            lambda res: res.url.endswith("/worlds") and res.status == 200
        ):
            page.get_by_label("重新连接").click()
        ready(second, "只问近况")
        assert not posted
        print(
            "verified backup copy with matching IDs and independent owner passed",
            flush=True,
        )

        text.fill("")
        expect(follow).to_have_count(2)
        follow.nth(1).click()
        expect(recipient).to_contain_text("同行者")
        text.fill("请说说那时的情况。")
        history()
        play()
        ready(second, "请说说那时的情况。")
        expect(mode).to_have_text("角色说话")
        expect(recipient).to_contain_text("同行者")
        history()
        holder = a
        play()
        ready(second, "请说说那时的情况。")
        expect(stale).to_contain_text("原场景入口已失效")
        expect(send).to_be_disabled()
        expect(recipient).to_be_hidden()
        text.press("Enter")
        assert not posted
        stale.get_by_role("button", name="清除草稿").click()
        history()
        holder = b
        play()
        ready(second, "")
        follow.nth(1).click()
        text.fill("请说说那时的情况。")
        with page.expect_request(
            lambda req: req.method == "POST" and "/messages" in req.url
        ):
            text.press("Enter")
        expect(text).to_be_enabled()
        assert len(posted) == 1
        assert posted[0]["mode"] == "roleplay" and posted[0]["branch_id"] == second
        assert (
            posted[0]["dialogue_target_id"] == b
            and posted[0]["dialogue_context_id"] == "second"
        )
        print(
            "edited duplicate clue, transferred custody and original recipient passed",
            flush=True,
        )

        def prepare_matter():
            page.locator(".play-scene-layer-nav button").filter(has_text="行动").click()
            page.locator(".play-scene-continuity").get_by_role(
                "button", name="准备交谈"
            ).click()
            expect(recipient).to_contain_text("同行者")
            text.fill("后来怎么样？")

        prepare_matter()
        history()
        holder = a
        play()
        ready(second, "后来怎么样？")
        expect(stale).to_contain_text("原场景入口已失效")
        expect(send).to_be_disabled()
        text.press("Enter")
        assert len(posted) == 1
        stale.get_by_role("button", name="清除草稿").click()
        history()
        holder = b
        play()
        ready(second, "")
        prepare_matter()
        with page.expect_request(
            lambda req: req.method == "POST" and "/messages" in req.url
        ):
            text.press("Enter")
        expect(text).to_be_enabled()
        assert len(posted) == 2
        assert (
            posted[1]["dialogue_target_id"] == b
            and posted[1]["dialogue_context_id"] == "receipt"
        )
        assert posted[1]["dialogue_context_kind"] == "continuity"
        print("reassigned matter blocked and current recipient preserved", flush=True)

        memory = (
            page.locator(".play-scene-layer-nav button")
            .filter(has_text="记忆")
            .locator("small")
        )
        before = int(memory.inner_text()) if memory.count() else 0
        history()
        letter = True
        play()
        expect(memory).to_have_text(str(before + 1))
        print("one letter adds exactly one memory", flush=True)

        # An explicit deep link wins even if local storage points to the fork.
        page.goto(entry)
        ready(first, "")
        branch.select_option(second)
        ready(second, "")
        with page.expect_response(lambda res: res.url.endswith("/branches")):
            library.click()
        expect(card.get_by_text("继续上次游玩")).to_be_visible()
        available = False
        card.get_by_text("继续上次游玩").click()
        expect(page.locator(".toast")).to_contain_text("已回退到默认分支")
        ready(first, "")
        assert len(posted) == 2 and not errors, errors
        print("direct link and unavailable-branch fallback passed", flush=True)
        page.locator(".mode-option").filter(has_text="问 GM").click()
        text.fill("只看一看")
        history()
        play()
        ready(first, "只看一看")
        assert len(posted) == 2
        with page.expect_request(
            lambda req: req.method == "POST" and "/messages" in req.url
        ):
            text.press("Enter")
        expect(text).to_be_enabled()
        assert len(posted) == 3 and posted[-1]["branch_id"] == first
        assert posted[-1]["mode"] == "ask_gm" and "dialogue_target_id" not in posted[-1]
        assert not errors, errors
        print("restored question submitted once as ask_gm", flush=True)
        browser.close()


def check():
    import uvicorn

    sys.path.insert(0, str(ROOT / "backend"))
    from fastapi.testclient import TestClient
    from world_engine.application.backups import BackupApplication
    from world_engine.application.restore_directory import local_restore_factory
    from world_engine.domain.models import CommandEnvelope, TimeAdvancedEvent
    from world_engine.runtime import build_application, local_identity, migrate

    if (
        os.environ.get("WORLD_ENGINE_DATABASE_URL")
        or not (ROOT / "frontend/dist/index.html").is_file()
    ):
        raise RuntimeError(
            "Require a frontend build and a clean, local database environment"
        )
    with socket.socket() as listener, TemporaryDirectory() as tmp:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = build_application(
            data_directory=Path(tmp), port=port, run_simulation_worker=False
        )
        user = local_identity(Path(tmp))
        worlds = app.state.worlds
        opening = worlds.create_world(
            user, "modern_city", "沿海原档", "林禾", "opening", seed=498
        )
        worlds.create_world(user, "modern_city", "沿海副本", "林禾", "copy", seed=498)
        world, first = opening["world_id"], opening["active_branch_id"]
        second = worlds.fork_branch(user, world, first, 0, "新分支", "second")[
            "branch_id"
        ]
        twin = worlds.fork_branch(user, world, first, 0, "同名对照", "twin")[
            "branch_id"
        ]
        repo = worlds.repository
        view = repo.read_world(user, world, second)
        state = view.state
        place = state.entities[state.entities[state.player_id].location_id].name
        repo.commit_command(
            user,
            world,
            second,
            CommandEnvelope(
                command_id=uuid4(),
                actor_id=state.player_id,
                idempotency_key="separate-time",
                expected_state_version=view.branch.state_version,
                command_type="test.separate_time",
            ),
            [TimeAdvancedEvent(to_tick=321)],
        )
        heads = {
            key: repo.read_world(user, world, key).branch.state_hash
            for key in (first, second, twin)
        }
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="error", access_log=False)
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            export = BackupApplication(
                repo, scratch_directory=Path(tmp) / "backup-scratch"
            )
            restore = local_restore_factory(
                Path(tmp),
                local_identity=local_identity,
                migrate=migrate,
                restore_with_compact_ledger=False,
                backup_scratch_directory=Path(tmp) / "backup-scratch",
            )
            with export.validate_archive(export.export_world(user, world)) as verified:
                directory = Path(restore(user, verified)["data_directory"])
            owner = local_identity(directory)
            assert owner.user_id != user.user_id
            shadow = build_application(
                data_directory=directory, port=port, run_simulation_worker=False
            )
            url = f"http://127.0.0.1:{port}"
            with TestClient(
                shadow, base_url=url, client=("127.0.0.1", 41500)
            ) as restored:
                restored.get("/api/v1/session").raise_for_status()
                browse(url, world, first, second, twin, place, restored)
                for key, head in heads.items():
                    assert (
                        shadow.state.worlds.repository.read_world(
                            owner, world, key
                        ).branch.state_hash
                        == head
                    )
            for key, head in heads.items():
                assert repo.read_world(user, world, key).branch.state_hash == head
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    check()
