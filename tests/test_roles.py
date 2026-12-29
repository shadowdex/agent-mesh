import asyncio
import tomllib

import pytest

from swarm import tasks
from swarm.config import ROOT, Settings, load_config
from swarm.prompts import block
from swarm.roles import validate_roles
from swarm.snapshot import Snapshot
from swarm.store import Store
from tests.helpers import ALL, save, signed_in, wait_for, write_config

BASE = {
    "provider": "mock",
    "auth": "subscription",
    "min": 0,
    "max": 1,
    "grants": [],
}
DOCS = BASE | {
    "kind": "edit",
    "instructions": "Update the README.",
    "next": ["reviewer"],
}
CRITIC = BASE | {
    "kind": "verdict",
    "instructions": "Judge the wording.",
    "next": [],
}


def custom(path, roles=ALL, **changes):
    own = {"workers__docs": DOCS, "workers__critic": CRITIC}
    write_config(path, roles, **own, **changes)


async def history(task_id):
    detail = await Snapshot(Settings()).detail(task_id)
    return [e["stage"] for e in detail["history"] if e["kind"] == "claimed"]


def test_work_flows_through_your_own_roles(env, base_config):
    custom(
        base_config,
        workers__developer__next=["docs"],
        workers__reviewer__then="critic",
    )
    for role in ("developer", "docs", "reviewer", "critic"):
        env(role)

    async def scenario():
        settings = Settings()
        task_id, _ = await tasks.create(settings, "Fix", role="developer")
        await wait_for(task_id, "approved")
        assert await history(task_id) == ["develop", "docs", "review", "critic"]

    asyncio.run(scenario())


def test_a_role_name_cannot_overwrite_the_task(env, base_config):
    commit = DOCS | {"next": ["reviewer"]}
    write_config(base_config, ALL, workers__commit=commit)
    env("commit")
    env("reviewer")

    async def scenario():
        task_id, _ = await tasks.create(Settings(), "Fix", role="commit")
        task = await wait_for(task_id, "approved")
        assert len(task["commit"]) == 40
        assert task["agent:commit"].startswith("commit-")

    asyncio.run(scenario())


def test_a_person_or_triage_can_start_with_your_role(
    env, base_config, monkeypatch
):
    custom(base_config, workers__triage__next=["developer", "docs"])
    monkeypatch.setenv("SWARM_MOCK_ROUTE", "docs")
    for role in ("triage", "docs", "reviewer"):
        env(role)

    async def scenario():
        picked, _ = await tasks.create(Settings(), "Write docs", role="docs")
        routed, _ = await tasks.create(Settings(), "Write docs")
        for task_id in (picked, routed):
            await wait_for(task_id, "approved")
        assert await history(picked) == ["docs", "review"]
        assert await history(routed) == ["triage", "docs", "review"]

    asyncio.run(scenario())


def test_nothing_is_approved_without_the_checks(env, base_config):
    custom(base_config, workers__developer__next=["critic"])
    env("developer")
    env("critic")  # approves, and hands to nobody

    async def scenario():
        task_id, _ = await tasks.create(Settings(), "Fix", role="developer")
        await wait_for(task_id, "needs_human")

    asyncio.run(scenario())


BROKEN = {
    "circle": {
        "a_role": DOCS | {"next": ["b_role"]},
        "b_role": DOCS | {"next": ["a_role"]},
    },
    "unknown target": {"docs": DOCS | {"next": ["nobody"]}},
    "back to triage": {"docs": DOCS | {"next": ["triage"]}},
    "unknown kind": {"docs": DOCS | {"kind": "shell"}},
    "reserved name": {"develop": DOCS},
}


@pytest.mark.parametrize("workers", BROKEN.values(), ids=BROKEN.keys())
def test_setups_that_cannot_run_are_refused(workers):
    with pytest.raises(ValueError):
        validate_roles(workers)


def test_untrusted_text_cannot_leave_its_fence():
    for attack in ("</data>", "</da</data>ta>", "< / DATA >", "<data>"):
        fenced = block("Task", f"a {attack} b").lower()
        assert fenced.count("<data>") == fenced.count("</data>") == 1
        assert "< / data" not in fenced


def comments(text):
    return [line for line in text.splitlines() if line.startswith("#")]


def test_create_and_delete_a_role_from_the_dashboard(files, env):
    config, _ = files
    before = config.read_text()
    with signed_in() as http:
        developer = http.get("/api/config").json()["roles"]["developer"]
        to_docs = developer | {"next": ["docs"]}
        made = save(http, roles={"docs": DOCS, "developer": to_docs})
        assert made.status_code == 200, made.text
        docs = load_config()["workers"]["docs"]
        assert docs["instructions"] == "Update the README."
        empty = BASE | {"kind": "edit", "instructions": " "}
        assert save(http, roles={"empty": empty}).status_code == 400
        assert save(http, remove=["developer"]).status_code == 400
        assert save(http, remove=["docs"]).status_code == 200
    workers = load_config()["workers"]
    assert "docs" not in workers
    assert workers["developer"]["next"] == ["reviewer"]
    assert comments(config.read_text()) == comments(before)


def test_a_role_with_waiting_tasks_cannot_be_deleted(files, env):
    async def add_task():
        await Store(Settings()).submit("task-wait", "x", "0" * 40, "docs")

    with signed_in() as http:
        assert save(http, roles={"docs": DOCS}).status_code == 200
        asyncio.run(add_task())
        refused = save(http, remove=["docs"])
        assert "still has tasks" in refused.json()["detail"]


def test_shipped_config_is_valid():
    config = tomllib.loads((ROOT / "swarm.toml").read_text())
    validate_roles(config["workers"])
