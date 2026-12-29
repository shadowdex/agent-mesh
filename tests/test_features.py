import asyncio
import json
import os
import stat

import pytest

from swarm import forge, repo
from swarm.cli import submit
from swarm.config import Settings, agent_env, init_env, worker_env
from swarm.providers import AgentError, Claude, Codex, RateLimited, Request
from swarm.roles import parse_json
from swarm.store import Store
from tests.conftest import write_config
from tests.test_recovery import env, wait_for  # noqa: F401  (env is a fixture)

ALL = ("triage", "developer", "reviewer", "security_reviewer")


def fake_cli(tmp_path, monkeypatch, name, script):
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")


def request(tmp_path, **extra):
    return Request("developer", "do it", tmp_path, "subscription", **extra)


def test_each_role_sees_only_its_own_credentials(tmp_path, monkeypatch, base_config):
    write_config(base_config, workers__developer__grants=["github-read"],
                 workers__developer__provider="claude", workers__developer__auth="api_key")
    for name in ("GH_TOKEN", "ANTHROPIC_API_KEY", "CODEX_API_KEY", "MYSQL_READONLY_URL"):
        monkeypatch.setenv(name, "x")
    developer, reviewer = worker_env("developer"), worker_env("reviewer")
    assert {"GH_TOKEN", "ANTHROPIC_API_KEY"} <= developer.keys()
    assert not {"CODEX_API_KEY", "MYSQL_READONLY_URL"} & developer.keys()
    assert not {"GH_TOKEN", "ANTHROPIC_API_KEY"} & reviewer.keys()
    assert "REDIS_PASSWORD" not in agent_env("developer", "api_key")
    assert "GH_TOKEN" not in repo.clean_env()


def test_init_adds_passwords_once(tmp_path):
    path = tmp_path / ".env"
    assert init_env(path) == ["REDIS_PASSWORD", "DASHBOARD_PASSWORD"]
    first = path.read_text()
    assert init_env(path) == [] and path.read_text() == first


def test_adapters_read_usage_and_errors(tmp_path, monkeypatch, base_config):
    write_config(base_config, workers__developer__provider="claude")
    reply = json.dumps({"result": "done", "total_cost_usd": 0.02,
                        "usage": {"input_tokens": 5, "output_tokens": 7}})
    fake_cli(tmp_path, monkeypatch, "claude", f"echo '{reply}'")
    usage = asyncio.run(Claude().run(request(tmp_path)))
    assert (usage.tokens, usage.cost_usd, usage.text) == (12, 0.02, "done")

    events = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 4}},
    ]
    lines = "\n".join(f"echo '{json.dumps(e)}'" for e in events)
    fake_cli(tmp_path, monkeypatch, "codex", lines)
    assert asyncio.run(Codex().run(request(tmp_path))).tokens == 7

    fake_cli(tmp_path, monkeypatch, "claude", "echo 'usage limit reached' >&2; exit 1")
    with pytest.raises(RateLimited):
        asyncio.run(Claude().run(request(tmp_path)))
    fake_cli(tmp_path, monkeypatch, "claude", "sleep 30")
    with pytest.raises(AgentError, match="exceeded"):
        asyncio.run(Claude().run(request(tmp_path, timeout=1)))


def test_parse_json_takes_the_last_object():
    assert parse_json('noise {"a": 1} then {"next": {"b": 2}} end') == {"next": {"b": 2}}
    assert parse_json("no json {") == {}


def test_triage_to_security_review(env, base_config):  # noqa: F811
    write_config(base_config, ALL)

    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("triage", SWARM_MOCK_SECURITY="1")
        for role in ("developer", "reviewer", "security_reviewer"):
            env(role)
        task = await wait_for(task_id, "approved")
        assert task["triage"].startswith("triage-")
        assert task["security_reviewer"].startswith("security_reviewer-")
        assert (await Store(Settings()).recall("money-rounding"))["kind"] == "hypothesis"

    asyncio.run(scenario())


def test_api_key_fallback_is_opt_in(env, base_config):  # noqa: F811
    write_config(base_config, workers__developer__fallback_to_api_key=True)

    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_RATE_LIMIT="9")
        env("reviewer")
        await wait_for(task_id, "approved")

    asyncio.run(scenario())


def test_budgets_stop_model_calls(env, base_config):  # noqa: F811
    write_config(base_config, budget__max_daily_model_calls=1)

    async def scenario():
        first = await submit(Settings(), "one")
        env("developer", SWARM_MOCK_COST="0.5")
        env("reviewer")
        await wait_for(first, "approved")
        second = await submit(Settings(), "two")
        task = await wait_for(second, "budget_paused")
        assert task["attempts"] == "0"
        assert await Store(Settings()).spent_today() == (0.5, 1)

    asyncio.run(scenario())


def test_memory_keeps_versions(env):  # noqa: F811
    async def scenario():
        store = Store(Settings())
        assert await store.remember("Schema Version!", "3", "task-a") == 1
        assert await store.remember("schema-version", "4", "human", "fact") == 2
        assert (await store.recall("schema-version", 1))["value"] == "3"
        assert await store.memory_context() == "[verified] schema-version: 4"

    asyncio.run(scenario())


class FakeForge:
    name = "github"

    def __init__(self, source):
        self.source, self.opened = source, []

    def issues(self, project, label):
        return [{"number": 7, "title": "Rounding", "body": "Halves round down."}]

    def clone(self, project, path):
        repo.git(self.source.parent, "clone", "-q", str(self.source), str(path))

    def find_request(self, project, branch):
        return self.opened[0] if self.opened else None

    def open_draft(self, project, branch, title, body):
        assert "Closes #7" in body
        self.opened.append("https://example.test/pr/1")
        return self.opened[0]


def test_import_once_and_publish_once(env, tmp_path):  # noqa: F811
    async def scenario():
        settings = Settings()
        source = Settings(prefix=f"{settings.prefix}-source")
        repo.ensure_sample_repo(source)
        fake = FakeForge(repo.repo_path(source))
        [task_id] = await forge.import_issues(settings, fake, "acme/invoices", "swarm")
        assert await forge.import_issues(settings, fake, "acme/invoices", "swarm") == []
        with pytest.raises(RuntimeError, match="not approved"):
            await forge.publish(settings, fake, "acme/invoices", task_id)
        env("developer")
        env("reviewer")
        await wait_for(task_id, "approved")
        url = await forge.publish(settings, fake, "acme/invoices", task_id)
        assert await forge.publish(settings, fake, "acme/invoices", task_id) == url
        assert len(fake.opened) == 1
        assert repo.git(repo.repo_path(source), "branch", "--list", f"swarm/{task_id}")

    asyncio.run(scenario())


def test_eval_single_agent(env):  # noqa: F811
    from swarm import evaluate

    report = asyncio.run(evaluate.run(Settings(), "single"))
    # The mock only knows the rounding bug.
    assert report["single_agent"]["accepted"] == "1/3"


def test_dependencies_get_their_own_environment(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "requirements.txt").write_text("")
    (tree / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    passed, detail = repo.run_checks(tree, [["pytest", "-q"]])
    assert passed, detail
    assert (tmp_path / "tree.venv" / "bin" / "python").exists()


def test_dashboard_requires_the_password(monkeypatch):
    import httpx

    from swarm.dashboard import create_app

    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-only")

    async def scenario():
        transport = httpx.ASGITransport(app=create_app(Settings()))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.get("/api/state")).status_code == 401
            ok = await client.get("/api/state", auth=("swarm", "test-only"))
            assert ok.status_code == 200 and "memory" in ok.json()

    asyncio.run(scenario())
