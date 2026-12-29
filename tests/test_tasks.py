import asyncio

import pytest
from fastapi.testclient import TestClient

from swarm import forge, preflight, repo, tasks
from swarm.config import Settings
from swarm.dashboard import create_app
from tests.conftest import write_config
from tests.test_features import FakeForge
from tests.test_recovery import env, wait_for  # noqa: F401  (env is a fixture)


def project(tmp_path, name="app"):
    path = tmp_path / name
    path.mkdir()
    (path / "hello.py").write_text("x = 1\n")
    repo.git(path, "init", "-q", "-b", "main")
    repo.git(path, "add", ".")
    repo.git(path, "commit", "-q", "-m", "first")
    return path


def test_each_repository_has_its_own_copy_and_stays_current(env, tmp_path, base_config):  # noqa: F811
    source = project(tmp_path)
    write_config(base_config, repositories={"app": {"path": str(source)}})
    settings = Settings()
    sample = repo.ensure_sample_repo(settings)

    base, directory = tasks.checkout(settings, "app")
    assert base == repo.git(source, "rev-parse", "HEAD") != sample
    assert (repo.repo_path(settings, directory) / "hello.py").is_file()

    repo.git(source, "commit", "-q", "--allow-empty", "-m", "second")
    assert tasks.checkout(settings, "app")[0] == repo.git(source, "rev-parse", "HEAD")


def test_import_after_the_sample_uses_the_imported_project(env, tmp_path):  # noqa: F811
    async def scenario():
        settings = Settings()
        repo.ensure_sample_repo(settings)
        source = project(tmp_path)
        [task_id] = await forge.import_issues(settings, FakeForge(source), "acme/app", "swarm")
        task = await tasks.Store(settings).task(task_id)
        assert task["base"] == repo.git(source, "rev-parse", "HEAD")

    asyncio.run(scenario())


def test_publish_refuses_a_task_from_elsewhere(env):  # noqa: F811
    async def scenario():
        settings = Settings()
        task_id, _ = await tasks.create(settings, "fix")
        await tasks.Store(settings).redis.hset(f"{settings.prefix}:task:{task_id}", "status", "approved")
        with pytest.raises(RuntimeError, match="not created from"):
            await forge.publish(settings, FakeForge(None), "acme/app", task_id)

    asyncio.run(scenario())


def test_failed_check_queues_nothing(env, base_config):  # noqa: F811
    write_config(base_config, workers__developer__grants=["github-read"])

    async def scenario():
        settings = Settings()
        with pytest.raises(tasks.ChecksFailed) as failed:
            await tasks.create(settings, "fix")
        assert any(r["service"] == "grant: GH_TOKEN" and r["status"] == "fail" for r in failed.value.checks)
        assert not await tasks.Store(settings).redis.smembers(f"{settings.prefix}:tasks")

    asyncio.run(scenario())


def test_rejected_token_is_reported_without_the_token(monkeypatch):
    monkeypatch.setattr(preflight, "http_check", lambda url, headers: ("fail", "refused"))
    monkeypatch.setenv("GH_TOKEN", "secret-value")
    status, detail = preflight.grant_check("GH_TOKEN")
    assert status == "fail" and "secret-value" not in detail


def test_dashboard_creates_a_task(env, monkeypatch):  # noqa: F811
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    env("developer")
    env("reviewer")
    with TestClient(create_app(Settings()), base_url="http://127.0.0.1") as client:
        body = {"description": "Fix half-cent rounding in line_total"}
        assert client.post("/api/tasks", json=body).status_code == 403  # cross-site form or fetch
        assert client.post("/api/tasks", json={}, headers={"x-swarm": "1"}).status_code == 422
        unknown = {**body, "repository": "nope"}
        assert client.post("/api/tasks", json=unknown, headers={"x-swarm": "1"}).status_code == 400
        made = client.post("/api/tasks", json=body, headers={"x-swarm": "1"})
        assert made.status_code == 200
        task_id = made.json()["task_id"]
    asyncio.run(wait_for(task_id, "approved"))
