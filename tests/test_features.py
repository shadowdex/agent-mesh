import asyncio
import json
import os
import stat

import psutil
import pytest

from swarm import evaluate, forge, preflight, repo
from swarm.cli import submit
from swarm.config import Settings, agent_env, init_env, worker_env
from swarm.models import Job
from swarm.prompts import parse_json
from swarm.providers import (
    LIMIT_WORDS,
    AgentError,
    Claude,
    Codex,
    RateLimited,
    Request,
    Usage,
)
from swarm.steps import Steps
from swarm.store import Store
from tests.helpers import ALL, wait_for, write_config


def fake_cli(tmp_path, monkeypatch, name, script):
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{path.parent}{os.pathsep}{os.environ['PATH']}")


def request(tmp_path, **extra):
    return Request("developer", "do it", tmp_path, "subscription", **extra)


def test_each_role_sees_only_its_own_credentials(
    tmp_path, monkeypatch, base_config
):
    write_config(
        base_config,
        workers__developer__grants=["github-read"],
        workers__developer__provider="claude",
        workers__developer__auth="api_key",
    )
    for name in (
        "GH_TOKEN",
        "ANTHROPIC_API_KEY",
        "CODEX_API_KEY",
        "MYSQL_READONLY_URL",
    ):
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
    reply = json.dumps(
        {
            "result": "done",
            "total_cost_usd": 0.02,
            "usage": {"input_tokens": 5, "output_tokens": 7},
        }
    )
    fake_cli(tmp_path, monkeypatch, "claude", f"echo '{reply}'")
    usage = asyncio.run(Claude().run(request(tmp_path)))
    assert (usage.tokens, usage.cost_usd, usage.text) == (12, 0.02, "done")

    events = [
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "ok"},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 3, "output_tokens": 4},
        },
    ]
    lines = "\n".join(f"echo '{json.dumps(e)}'" for e in events)
    fake_cli(tmp_path, monkeypatch, "codex", lines)
    assert asyncio.run(Codex().run(request(tmp_path))).tokens == 7

    fake_cli(
        tmp_path,
        monkeypatch,
        "claude",
        "echo 'usage limit reached' >&2; exit 1",
    )
    with pytest.raises(RateLimited):
        asyncio.run(Claude().run(request(tmp_path)))
    fake_cli(tmp_path, monkeypatch, "claude", "sleep 30")
    with pytest.raises(AgentError, match="exceeded"):
        asyncio.run(Claude().run(request(tmp_path, timeout=1)))


def test_parse_json_takes_the_last_object():
    assert parse_json('noise {"a": 1} then {"next": {"b": 2}} end') == {
        "next": {"b": 2}
    }
    assert parse_json('{"approve": true} {}') == {"approve": True}
    assert parse_json("no json {") == {}


def test_triage_to_security_review(env, base_config):
    write_config(base_config, ALL)

    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("triage", SWARM_MOCK_SECURITY="1")
        for role in ("developer", "reviewer", "security_reviewer"):
            env(role)
        task = await wait_for(task_id, "approved")
        assert task["triage"].startswith("triage-")
        assert task["security_reviewer"].startswith("security_reviewer-")
        assert (await Store(Settings()).recall("money-rounding"))[
            "kind"
        ] == "hypothesis"

    asyncio.run(scenario())


def test_api_key_fallback_is_opt_in(env, base_config):
    write_config(base_config, workers__developer__fallback_to_api_key=True)

    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_RATE_LIMIT="9")
        env("reviewer")
        await wait_for(task_id, "approved")

    asyncio.run(scenario())


def test_budgets_stop_model_calls(env, base_config):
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


def test_memory_keeps_versions(env):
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
        return [
            {"number": 7, "title": "Rounding", "body": "Halves round down."}
        ]

    def clone(self, project, path):
        repo.git(self.source.parent, "clone", "-q", str(self.source), str(path))

    def find_request(self, project, branch):
        return self.opened[0] if self.opened else None

    def open_draft(self, project, branch, title, body):
        assert "Closes #7" in body
        self.opened.append("https://example.test/pr/1")
        return self.opened[0]


def test_import_once_and_publish_once(env, tmp_path):
    async def scenario():
        settings = Settings()
        source = Settings(prefix=f"{settings.prefix}-source")
        repo.ensure_sample_repo(source)
        fake = FakeForge(repo.repo_path(source))
        [task_id] = await forge.import_issues(
            settings, fake, "acme/invoices", "swarm"
        )
        assert (
            await forge.import_issues(settings, fake, "acme/invoices", "swarm")
            == []
        )
        with pytest.raises(RuntimeError, match="not approved"):
            await forge.publish(settings, fake, "acme/invoices", task_id)
        env("developer")
        env("reviewer")
        await wait_for(task_id, "approved")
        url = await forge.publish(settings, fake, "acme/invoices", task_id)
        assert (
            await forge.publish(settings, fake, "acme/invoices", task_id) == url
        )
        assert len(fake.opened) == 1
        assert repo.git(
            repo.repo_path(source), "branch", "--list", f"swarm/{task_id}"
        )

    asyncio.run(scenario())


def test_eval_single_agent(env):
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


def test_checks_never_hang_or_crash_on_bad_projects(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    # A test that leaves a server running and prints bytes that are not text.
    (tree / "noise.py").write_text(
        "import subprocess, sys\n"
        "subprocess.Popen(['sleep', '60'])\n"
        "sys.stdout.buffer.write(b'\\xff')\n"
    )
    passed, detail = repo.run_checks(tree, [["noise"]], timeout=2)
    assert not passed and "timed out" in detail
    (tree / "pyproject.toml").write_text("[project\n")
    passed, detail = repo.run_checks(tree, [["noise"]], timeout=2)
    assert not passed and "pyproject.toml" in detail


def test_a_failed_call_still_counts(env):
    async def scenario():
        task_id = await submit(Settings(), "fix rounding")
        env("developer", SWARM_MOCK_FAIL="1", SWARM_MOCK_COST="0.5")
        await wait_for(task_id, "needs_human")
        assert await Store(Settings()).spent_today() == (1.5, 3)

    asyncio.run(scenario())


def test_dashboard_requires_the_password(monkeypatch):
    import httpx

    from swarm.dashboard import create_app

    monkeypatch.setenv("DASHBOARD_PASSWORD", "test-only")

    async def scenario():
        transport = httpx.ASGITransport(app=create_app(Settings()))
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as client:
            assert (await client.get("/api/state")).status_code == 401
            ok = await client.get("/api/state", auth=("swarm", "test-only"))
            assert ok.status_code == 200 and "memory" in ok.json()

    asyncio.run(scenario())


def test_a_limit_reached_midway_still_costs(tmp_path, monkeypatch, base_config):
    write_config(base_config, workers__developer__provider="claude")
    reply = {
        "is_error": True,
        "result": "usage limit reached",
        "total_cost_usd": 1.5,
    }
    script = f"echo '{json.dumps(reply)}'; exit 1"
    fake_cli(tmp_path, monkeypatch, "claude", script)
    with pytest.raises(RateLimited) as limit:
        asyncio.run(Claude().run(request(tmp_path)))
    assert limit.value.usage.cost_usd == 1.5


def test_nothing_a_cli_started_outlives_it(tmp_path, monkeypatch, base_config):
    write_config(base_config, workers__developer__provider="claude")
    script = "sleep 60 & echo $! > child"
    fake_cli(tmp_path, monkeypatch, "claude", script)
    with pytest.raises(AgentError, match="exceeded"):
        asyncio.run(Claude().run(request(tmp_path, timeout=1)))
    child = int((tmp_path / "child").read_text())
    if psutil.pid_exists(child):
        psutil.wait_procs([psutil.Process(child)], 5)
    assert not psutil.pid_exists(child)


def test_a_warning_does_not_hide_a_login(tmp_path, monkeypatch):
    script = "echo careful >&2; echo '{\"loggedIn\": true}'"
    fake_cli(tmp_path, monkeypatch, "claude", script)
    assert preflight.login_check("claude", dict(os.environ))[0] == "ok"


def test_a_guess_does_not_replace_a_verified_fact(env):
    async def scenario():
        store = Store(Settings())
        await store.remember("rounding", "up", "human", "fact")
        assert await store.remember("rounding", "down", "task-a") == 2
        assert (await store.recall("rounding"))["value"] == "up"
        await store.remember("rounding", "even", "human", "fact")
        assert (await store.recall("rounding"))["value"] == "even"

    asyncio.run(scenario())


def test_roles_wait_only_for_their_own_account(base_config, monkeypatch):
    monkeypatch.setattr("swarm.providers.check_provider", lambda *_: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    claude = {"workers__developer__provider": "claude"}

    def account(**changes):
        write_config(base_config, **claude, **changes)
        settings = Settings()
        return Steps("developer", settings, Store(settings)).account

    assert account() == "claude:subscription"
    assert account(workers__developer__auth="api_key") == "claude:api_key"
    fallback = {"workers__developer__fallback_to_api_key": True}
    assert account(**fallback) == "claude:api_key"


def test_the_fallback_may_spend_only_what_is_left(env, monkeypatch, tmp_path):
    limits = []

    class Costly:
        async def run(self, request):
            limits.append((request.auth, request.max_cost_usd))
            if request.auth == "subscription":
                raise RateLimited(1, Usage(cost_usd=0.5))
            return Usage()

    async def scenario():
        settings = Settings()
        store = Store(settings)
        steps = Steps("developer", settings, store)
        steps.provider = Costly()
        monkeypatch.setattr(steps, "may_use_api_key", lambda: True)
        await store.submit("task-cost", "fix", "HEAD", "develop")
        job = Job(task_id="task-cost", stage="develop", revision=0)
        task = await store.task("task-cost")
        await steps.ask(job, task, tmp_path, "fix it")

    asyncio.run(scenario())
    (_, first), (login, second) = limits
    assert login == "api_key" and second == pytest.approx(first - 0.5)


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your limit · resets 3pm",
        "You've hit your weekly limit · resets Monday",
        "You've hit your monthly spend limit",
        "Claude usage limit reached",
        "You're out of extra usage",
        "You're out of usage credits",
        "API Error: 429",
    ],
)
def test_every_wording_of_a_limit_is_recognised(message):
    assert LIMIT_WORDS.search(message)


def test_other_errors_are_not_limits():
    for message in ("Prompt is too long", "limit() takes 1 argument"):
        assert not LIMIT_WORDS.search(message)


def test_all_pages_of_issues_are_read(monkeypatch):
    def run(command, **_):
        page = int(command[-1])
        count = 100 if page == 1 else 20
        issue = {"title": "t", "description": None}
        return json.dumps(
            [issue | {"iid": page * 1000 + n} for n in range(count)]
        )

    monkeypatch.setattr(forge, "run", run)
    numbers = {i["number"] for i in forge.GitLab().issues("group/app", "ai")}
    assert len(numbers) == 120


@pytest.mark.parametrize(
    "host", ["git.example.com", "https://git.example.com/"]
)
def test_a_gitlab_host_may_be_a_name_or_a_url(monkeypatch, host):
    asked = []
    monkeypatch.setenv("GITLAB_TOKEN", "x")
    monkeypatch.setenv("GITLAB_HOST", host)
    monkeypatch.setattr(
        preflight, "http_check", lambda url, _: asked.append(url)
    )
    preflight.grant_check("GITLAB_TOKEN")
    assert asked == ["https://git.example.com/api/v4/user"]


def test_eval_revisions_share_one_budget(env, monkeypatch):
    limits = []

    async def one_try(request):
        limits.append(request.max_cost_usd)
        return False, "still wrong", Usage(cost_usd=1.5)

    monkeypatch.setattr(evaluate, "one_try", one_try)
    settings = Settings()
    base = repo.ensure_sample_repo(settings)
    asyncio.run(evaluate.single_agent(settings, "case", "fix", base))
    assert limits == [2.0, 0.5]
