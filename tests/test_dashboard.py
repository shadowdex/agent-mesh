import asyncio
import shutil
import subprocess

import pytest

from swarm import tasks
from swarm.config import ROOT, Settings
from swarm.dashboard import live
from swarm.runs import run_steps
from swarm.snapshot import Snapshot
from tests.helpers import client, wait_for

PATHS = (
    "/static/app.css",
    "/static/js/main.js",
    "/static/js/scene3d.js",
    "/logo.svg",
)


def test_page_and_scripts_are_served_without_inline_script(monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    with client() as http:
        page = http.get("/")
        # Without its own rule, a script falls back to 'self'.
        assert "script-src" not in page.headers["content-security-policy"]
        assert page.text.count("<script") == 1
        for path in PATHS:
            assert http.get(path).status_code == 200


def test_static_files_need_the_login(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "pw")
    with client() as http:
        assert http.get("/static/js/main.js").status_code == 401
        assert http.get("/api/stream").status_code == 401


def check_state(state, task_id):
    [row] = [t for t in state["tasks"] if t["id"] == task_id]
    assert row["title"] == "Fix half-cent rounding in line_total"
    assert row["stage"] == ""
    assert row["created"] <= row["started_at"] <= row["finished_at"]
    assert row["steps"][-1]["stage"] == "review"
    for step in row["steps"]:
        assert step["started"] <= step["finished"] and step["name"]
    assert state["counts"]["approved"] == 1
    resources = {r["id"] for r in state["resources"]}
    assert resources == {"git", "checks", "redis", "model:mock"}


def check_detail(detail):
    kinds = [e["kind"] for e in detail["history"]]
    assert kinds[0] == "created"
    assert kinds.count("claimed") == kinds.count("finished") == 2
    assert detail["passed"] is True
    assert "invoice.py" in detail["diff"]


def test_state_detail_and_stream_follow_a_task(env):
    env("developer")
    env("reviewer")

    async def scenario():
        settings = Settings()
        text = "Fix half-cent rounding in line_total\nmore detail"
        task_id, _ = await tasks.create(settings, text)
        await wait_for(task_id, "approved")
        snapshot = Snapshot(settings)
        check_state(await snapshot.state(), task_id)
        check_detail(await snapshot.detail(task_id))
        assert await snapshot.detail("task-nope") is None

        stream = live(snapshot, None, 0.01)
        assert (await anext(stream)).startswith("retry:")
        assert (await anext(stream)).startswith("event: state\n")
        await stream.aclose()

    asyncio.run(scenario())


def test_stream_survives_a_broken_config(env, base_config):
    async def scenario():
        stream = live(Snapshot(Settings()), None, 0.01)
        await anext(stream)
        good = base_config.read_text()
        base_config.write_text("[limits\n")
        broken = await anext(stream)
        assert broken.startswith("event: unavailable\ndata: swarm.toml")
        base_config.write_text(good)
        assert (await anext(stream)).startswith("event: state\n")
        await stream.aclose()

    asyncio.run(scenario())


def test_unreachable_redis_is_reported(monkeypatch):
    monkeypatch.setenv("SWARM_REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    with client() as http:
        for path in ("/api/state", "/api/tasks/task-1"):
            answer = http.get(path)
            assert answer.status_code == 503
            assert answer.json()["detail"] == "Redis is not reachable"


def test_a_step_whose_worker_died_is_not_shown_as_running():
    def event(kind, agent, at, **more):
        return {
            "kind": kind,
            "stage": "develop",
            "agent": agent,
            "at": at,
            **more,
        }

    steps = run_steps(
        [
            event("claimed", "dead", 1),
            event("claimed", "next", 2),
            event("finished", "next", 3, status="awaiting_review"),
        ]
    )
    assert [s["status"] for s in steps] == ["interrupted", "awaiting_review"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is not installed")
def test_dashboard_scripts():
    done = subprocess.run(
        ["node", "--test", "tests/js/dashboard.test.mjs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
