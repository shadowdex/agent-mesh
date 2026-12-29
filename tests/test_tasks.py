import asyncio
import os

import pytest

from swarm import disk, forge, preflight, repo, tasks
from swarm.config import Settings, reload_dotenv
from swarm.store import Store
from tests.helpers import HEADERS, client, wait_for, write_config
from tests.test_features import FakeForge


def project(tmp_path, name="app"):
    path = tmp_path / name
    path.mkdir()
    (path / "hello.py").write_text("x = 1\n")
    repo.git(path, "init", "-q", "-b", "main")
    repo.git(path, "add", ".")
    repo.git(path, "commit", "-q", "-m", "first")
    return path


def test_each_repository_has_its_own_copy_and_stays_current(
    env, tmp_path, base_config
):
    source = project(tmp_path)
    write_config(base_config, repositories={"app": {"path": str(source)}})
    settings = Settings()
    sample = repo.ensure_sample_repo(settings)

    base, directory = tasks.checkout(settings, "app")
    assert base == repo.git(source, "rev-parse", "HEAD") != sample
    assert (repo.repo_path(settings, directory) / "hello.py").is_file()

    repo.git(source, "commit", "-q", "--allow-empty", "-m", "second")
    newest = repo.git(source, "rev-parse", "HEAD")
    assert tasks.checkout(settings, "app")[0] == newest


def test_import_after_the_sample_uses_the_imported_project(env, tmp_path):
    async def scenario():
        settings = Settings()
        repo.ensure_sample_repo(settings)
        source = project(tmp_path)
        fake = FakeForge(source)
        [task_id] = await forge.import_issues(
            settings, fake, "acme/app", "swarm"
        )
        task = await Store(settings).task(task_id)
        assert task["base"] == repo.git(source, "rev-parse", "HEAD")

    asyncio.run(scenario())


def test_an_issue_that_was_not_queued_can_be_imported_again(
    env, tmp_path, monkeypatch
):
    async def broken(*_args, **_known):
        raise RuntimeError("no")

    async def scenario():
        settings, fake = Settings(), FakeForge(project(tmp_path))
        with monkeypatch.context() as patch:
            patch.setattr(Store, "submit", broken)
            with pytest.raises(RuntimeError):
                await forge.import_issues(settings, fake, "acme/app", "swarm")
        again = await forge.import_issues(settings, fake, "acme/app", "swarm")
        assert len(again) == 1

    asyncio.run(scenario())


def test_publish_refuses_a_task_from_elsewhere(env):
    async def scenario():
        settings = Settings()
        store = Store(settings)
        task_id, _ = await tasks.create(settings, "fix")
        key = store.task_key(task_id)
        await store.redis.hset(key, "status", "approved")
        with pytest.raises(RuntimeError, match="not created from"):
            await forge.publish(settings, FakeForge(None), "acme/app", task_id)

    asyncio.run(scenario())


def test_failed_check_queues_nothing(env, base_config):
    write_config(base_config, workers__developer__grants=["github-read"])

    async def scenario():
        settings = Settings()
        store = Store(settings)
        with pytest.raises(tasks.ChecksFailed) as failed:
            await tasks.create(settings, "fix")
        checks = {r["service"]: r["status"] for r in failed.value.checks}
        assert checks["grant: GH_TOKEN"] == "fail"
        assert not await store.redis.smembers(store.key("tasks"))

    asyncio.run(scenario())


def test_rejected_token_is_reported_without_the_token(monkeypatch):
    def refuse(_url, _headers):
        return "fail", "refused"

    monkeypatch.setattr(preflight, "http_check", refuse)
    monkeypatch.setenv("GH_TOKEN", "secret-value")
    status, detail = preflight.grant_check("GH_TOKEN")
    assert status == "fail" and "secret-value" not in detail


def test_dashboard_creates_a_task(env, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    env("developer")
    env("reviewer")
    body = {"description": "Fix half-cent rounding in line_total"}
    with client() as http:

        def post(data, headers=HEADERS):
            return http.post("/api/tasks", json=data, headers=headers)

        # As another site's form or script would send it.
        assert post(body, {}).status_code == 403
        assert post({}).status_code == 422
        assert post(body | {"repository": "nope"}).status_code == 400
        made = post(body)
        assert made.status_code == 200
    asyncio.run(wait_for(made.json()["task_id"], "approved"))


def test_new_tasks_follow_the_branch_checked_out(env, tmp_path, base_config):
    source = project(tmp_path)
    write_config(base_config, repositories={"app": {"path": str(source)}})
    tasks.checkout(Settings(), "app")
    repo.git(source, "checkout", "-q", "-b", "other")
    repo.git(source, "commit", "-q", "--allow-empty", "-m", "on other")
    newest = repo.git(source, "rev-parse", "HEAD")
    assert tasks.checkout(Settings(), "app")[0] == newest
    assert disk.repository_list(Settings())[-1]["branch"] == "other"


def test_the_diff_shown_is_the_whole_patch(env):
    settings = Settings()
    base = repo.ensure_sample_repo(settings)
    path = repo.repo_path(settings)
    (path / "invoice.py").write_text("x = 1\n")
    repo.git(path, "commit", "-q", "-a", "-m", "work")
    repo.git(path, "commit", "-q", "--allow-empty", "-m", "nothing to add")
    commit = repo.git(path, "rev-parse", "HEAD")
    assert "invoice.py" in disk.diff(settings, "", base, commit)


def test_a_folder_inside_a_repository_is_refused(tmp_path):
    source = project(tmp_path)
    (source / "part").mkdir(exist_ok=True)
    assert preflight.repository_check({"path": str(source)})[0] == "ok"
    inside = {"path": str(source / "part")}
    assert preflight.repository_check(inside)[0] == "fail"


def test_a_package_under_src_can_be_imported(tmp_path):
    (tmp_path / "src" / "mypkg").mkdir(parents=True)
    (tmp_path / "src" / "mypkg" / "__init__.py").write_text("x = 1\n")
    test = "from mypkg import x\n\n\ndef test_x():\n    assert x\n"
    (tmp_path / "test_x.py").write_text(test)
    assert repo.run_checks(tmp_path, [["pytest", "-q"]])[0]


def test_a_deleted_branch_does_not_block_later_tasks(
    env, tmp_path, base_config
):
    source = project(tmp_path)
    write_config(base_config, repositories={"app": {"path": str(source)}})
    repo.git(source, "branch", "fix")
    tasks.checkout(Settings(), "app")
    repo.git(source, "branch", "-D", "fix")
    repo.git(source, "branch", "fix/a")
    assert tasks.checkout(Settings(), "app")[0]


def test_a_task_needs_a_description(base_config):
    with pytest.raises(ValueError, match="describe the task"):
        asyncio.run(tasks.create(Settings(), " \n ", checks=False))


def test_imported_projects_keep_their_configured_name(base_config):
    known = {"api": {"forge": "github", "project": "acme/api"}}
    write_config(base_config, repositories=known)
    assert forge.configured_name("github", "acme/api") == "api"
    assert forge.configured_name("gitlab", "acme/api") == ""


def test_a_token_for_agents_does_not_replace_your_login(files):
    _, dotenv = files
    dotenv.write_text("GH_TOKEN=for-agents\n")
    reload_dotenv()
    show = ["sh", "-c", "echo ${GH_TOKEN:-none}"]
    assert os.environ["GH_TOKEN"] == "for-agents"
    assert forge.run(show).strip() == "none"


def test_a_repository_between_branches_is_explained(env, tmp_path, base_config):
    source = project(tmp_path)
    write_config(base_config, repositories={"app": {"path": str(source)}})
    repo.git(source, "commit", "-q", "--allow-empty", "-m", "second")
    repo.git(source, "checkout", "-q", "HEAD~1")
    with pytest.raises(RuntimeError, match="not on a branch"):
        tasks.checkout(Settings(), "app")
