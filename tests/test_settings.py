import asyncio
import os
import stat
import tomllib

import pytest

from swarm import config_editor
from swarm.config import Settings, load_config, reload_dotenv
from swarm.providers import ADAPTERS, Request
from swarm.store import Store
from swarm.supervisor import run
from swarm.toml_edit import rewrite
from tests.helpers import AUTH, HEADERS, client, save, signed_in, write_config

SECRET = "/api/config/secret"
MOCK = {"provider": "mock", "auth": "subscription"}


def with_comments(text):
    return [line for line in text.splitlines() if "#" in line]


def test_saving_keeps_comments_and_changes_only_what_was_asked(files):
    config, _ = files
    before = config.read_text()
    mine = {"me": {"forge": "github", "project": "acme/app"}}
    with signed_in() as http:
        form = http.get("/api/config").json()
        role = form["roles"]["developer"] | {"max": 2}
        changes = {
            "version": form["version"],
            "roles": {"developer": role},
            "repositories": mine,
        }
        saved = http.post("/api/config", json=changes)
        assert saved.status_code == 200, saved.text
        assert saved.json()["roles"]["developer"]["max"] == 2
        assert saved.json()["editable"] is True
        assert http.post("/api/config", json=changes).status_code == 409

        text = config.read_text()
        assert tomllib.loads(text)["repositories"] == mine
        kept = [x for x in with_comments(text) if "max = 2" not in x]
        assert kept == with_comments(before)
        assert save(http, repositories={}).status_code == 200
        assert "repositories" not in load_config()


BAD = [
    {"roles": {"developer": MOCK | {"min": 3, "max": 1}}},
    {"roles": {"developer": MOCK | {"min": 0, "max": 1, "grants": ["nope"]}}},
    {"limits": {"soft_cpu_percent": 99}},
    {"limits": {"max_workers": 1}},
    {"repositories": {"sample": {"forge": "github", "project": "a/b"}}},
    {"repositories": {"bad": {"forge": "github", "project": "--web/x"}}},
    {"repositories": {"gone": {"path": "/nonexistent"}}},
    {"checks": {"commands": [["sh"]]}},
]


@pytest.mark.parametrize("changes", BAD)
def test_bad_values_change_nothing(files, changes):
    config, _ = files
    before = config.read_text()
    with signed_in() as http:
        answer = save(http, **changes)
        assert answer.status_code in (400, 422), answer.text
    assert config.read_text() == before


def test_secrets_are_written_but_never_returned(files):
    _, dotenv = files
    body = {"name": "GH_TOKEN", "value": "very-secret-token"}
    with signed_in() as http:
        saved = http.post(SECRET, json=body)
        assert saved.status_code == 200
        shown = saved.text + http.get("/api/config").text
        assert "very-secret-token" not in shown
        assert "GH_TOKEN=very-secret-token" in dotenv.read_text()
        assert stat.S_IMODE(dotenv.stat().st_mode) == 0o600
        assert os.environ["GH_TOKEN"] == "very-secret-token"
        http.post(SECRET, json=body | {"value": ""})
        assert "GH_TOKEN" not in dotenv.read_text()
        assert "GH_TOKEN" not in os.environ


PROTECTED = ("REDIS_PASSWORD", "DASHBOARD_PASSWORD", "PATH", "SWARM_REDIS_URL")


def test_other_variables_and_values_are_refused(files):
    with signed_in() as http:
        for name in PROTECTED:
            refused = http.post(SECRET, json={"name": name, "value": "x"})
            assert refused.status_code == 400, name
        for value in ("abc\nDASHBOARD_PASSWORD=x", "abc #x", "'abc"):
            body = {"name": "GH_TOKEN", "value": value}
            answer = http.post(SECRET, json=body)
            assert answer.status_code == 400 and "abc" not in answer.text


def test_writing_needs_a_password_and_the_header(files, monkeypatch):
    body = {"name": "GH_TOKEN", "value": "x"}

    def post(**options):
        with client() as http:
            return http.post(SECRET, json=body, **options).status_code

    assert post(headers=HEADERS) == 401
    assert post(auth=AUTH) == 403
    monkeypatch.delenv("DASHBOARD_PASSWORD")
    files[1].write_text("")
    assert post(headers=HEADERS) == 403


def test_env_file_is_read_as_compose_reads_it(files, monkeypatch):
    lines = [
        "SWARM_T1=old",
        "export SWARM_T1=new # why",
        "SWARM_T2='a # b' # c",
        "# SWARM_T3=x",
    ]
    files[1].write_text("\n".join(lines))
    reload_dotenv()
    assert os.environ["SWARM_T1"] == "new"
    assert os.environ["SWARM_T2"] == "a # b"
    assert "SWARM_T3" not in os.environ


class Calm:
    def sample(self):
        return 0.0, 0.0


async def agents(store, role, not_among=frozenset()):
    for _ in range(150):
        known = await store.redis.smembers(store.key("agents"))
        found = {a for a in known if a.startswith(role)} - not_among
        if found:
            return found
        await asyncio.sleep(0.1)
    raise AssertionError(f"no new {role}")


def running(scenario):
    """Run a scenario beside a supervisor."""

    async def both():
        settings = Settings()
        supervisor = asyncio.create_task(run(settings, 0.2, Calm()))
        try:
            await scenario(Store(settings), supervisor)
        finally:
            supervisor.cancel()
            await asyncio.gather(supervisor, return_exceptions=True)

    asyncio.run(both())


def test_running_workers_restart_when_their_settings_change(env, base_config):
    async def scenario(store, _):
        developers = await agents(store, "developer")
        reviewers = await agents(store, "reviewer")
        write_config(base_config, workers__developer__max=2)
        assert await agents(store, "developer", developers)
        # A role that did not change keeps its workers.
        assert await store.redis.smembers(store.key("agents")) >= reviewers

    running(scenario)


def test_a_broken_edit_does_not_stop_the_swarm(env, base_config):
    async def scenario(store, supervisor):
        developers = await agents(store, "developer")
        base_config.write_text("[limits\n")
        await asyncio.sleep(1)
        assert not supervisor.done()
        write_config(base_config, workers__developer__max=2)
        assert await agents(store, "developer", developers)

    running(scenario)


def test_model_name_reaches_every_cli(tmp_path):
    def command(adapter, **extra):
        login = "subscription"
        request = Request("developer", "do it", tmp_path, login, **extra)
        return adapter().command(request)

    for adapter in ADAPTERS.values():
        assert "--model" not in command(adapter)
        chosen = command(adapter, model="m-1")
        assert chosen[chosen.index("--model") + 1] == "m-1"


def test_a_model_name_cannot_be_an_option(files):
    with signed_in() as http:
        developer = http.get("/api/config").json()["roles"]["developer"]

        def choose(model):
            return save(http, roles={"developer": developer | {"model": model}})

        assert choose("--dangerously-skip-permissions").status_code == 422
        assert choose("sonnet").status_code == 200
    workers = load_config()["workers"]
    assert workers["developer"]["model"] == "sonnet"
    assert "model" not in workers["triage"]


def test_unusual_characters_survive_repeated_saves():
    text = '[workers.docs]\ninstructions = ""\n'
    odd = "a\u2028b\x85c\x7fd"
    for value in (odd, odd + "!"):
        changes = {"workers.docs": {"instructions": value}}
        text = rewrite(text, changes)
        assert tomllib.loads(text)["workers"]["docs"]["instructions"] == value


def test_a_key_in_use_cannot_be_cleared(files):
    config, dotenv = files
    dotenv.write_text("ANTHROPIC_API_KEY=x\n")
    login = {"provider": "claude", "auth": "api_key"}
    config.write_text(rewrite(config.read_text(), {"workers.developer": login}))
    with pytest.raises(ValueError, match="used by developer"):
        config_editor.set_secret("ANTHROPIC_API_KEY", "")
    assert "ANTHROPIC_API_KEY=x" in dotenv.read_text()


def test_a_layout_the_editor_cannot_change_is_refused_clearly():
    text = '[workers.docs]\nnext = [\n    "reviewer",\n]\n'
    with pytest.raises(ValueError, match="edit it by hand"):
        rewrite(text, {"workers.docs": {"next": ["developer"]}})
