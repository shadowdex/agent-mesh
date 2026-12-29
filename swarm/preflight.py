"""Before a task is queued: can every service it needs be reached?

Nothing here calls a model, so it costs no quota. Secrets are sent only to the
service they belong to and never appear in a result.
"""

import json
import os
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from redis import Redis
from redis.exceptions import RedisError

from .config import (
    API_KEY_ENV,
    Settings,
    agent_env,
    check_provider,
    granted_names,
    load_config,
    own_env,
    worker_config,
)
from .requirements import check_redis
from .roles import kind_of
from .store import Store

TIMEOUT = 10
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models"
KEY_URLS = {
    "claude": ("https://api.anthropic.com/v1/models", "x-api-key", "{}"),
    "codex": ("https://api.openai.com/v1/models", "authorization", "Bearer {}"),
    "gemini": (GEMINI, "x-goog-api-key", "{}"),
    "grok": ("https://api.x.ai/v1/models", "authorization", "Bearer {}"),
}
DEFAULT_PORTS = {
    "mysql": 3306,
    "postgres": 5432,
    "postgresql": 5432,
    "redis": 6379,
    "https": 443,
    "http": 80,
}
REFUSED = (400, 401, 403)
Verdict = tuple[str, str]  # ok, warn or fail, and why
Row = tuple[str, str, str]  # the service, then its verdict


# ---- one service


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


def http_check(url: str, headers: dict[str, str]) -> Verdict:
    host = urlsplit(url).hostname
    headers = {"user-agent": "agent-swarm", **headers}
    opener = urllib.request.build_opener(NoRedirect)
    try:
        request = urllib.request.Request(url, headers=headers)
        opener.open(request, timeout=TIMEOUT).close()
    except urllib.error.HTTPError as error:
        if error.code in REFUSED:
            return "fail", f"{host} refused the credential ({error.code})"
        return "fail", f"{host} answered with HTTP error {error.code}"
    except (OSError, ValueError):
        return "fail", f"{host} could not be reached"
    return "ok", f"accepted by {host}"


def output(
    command: list[str], env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    """Exit code, output and errors. 1 if it could not run."""
    try:
        done = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, "", ""
    return done.returncode, done.stdout, done.stderr


def key_check(provider: str) -> Verdict:
    url, header, template = KEY_URLS[provider]
    name = API_KEY_ENV[provider]
    if not os.environ.get(name):
        return "fail", f"{name} is not set"
    headers = {header: template.format(os.environ[name])}
    if provider == "claude":
        headers["anthropic-version"] = "2023-06-01"
    return http_check(url, headers)


def claude_signed_in(env: dict[str, str]) -> bool:
    code, text, _ = output(["claude", "auth", "status"], env)
    try:
        return code == 0 and json.loads(text).get("loggedIn") is True
    except (ValueError, AttributeError):
        return False


def codex_signed_in(env: dict[str, str]) -> bool:
    return output(["codex", "login", "status"], env)[0] == 0


def grok_signed_in(env: dict[str, str]) -> bool:
    code, text, errors = output(["grok", "models"], env)
    said = f"{text}{errors}".lower()
    return code == 0 and "not authenticated" not in said


LOGINS = {
    "claude": (claude_signed_in, "claude auth login"),
    "codex": (codex_signed_in, "codex login"),
    "grok": (grok_signed_in, "grok login"),
}


def login_check(provider: str, env: dict[str, str]) -> Verdict:
    """A subscription login, asked of the CLI with the agent's environment."""
    if provider in LOGINS:
        signed_in, how = LOGINS[provider]
        if signed_in(env):
            return "ok", "signed in"
        return "fail", f"run `{how}`"
    # Gemini's CLI cannot say.
    home = Path(env.get("HOME", "~")).expanduser()
    if (home / ".gemini" / "oauth_creds.json").is_file():
        return "warn", "saved login found, not verified"
    return "warn", "no saved login found; cannot be verified"


def grant_check(name: str) -> Verdict:
    value = os.environ.get(name)
    if not value:
        return "fail", f"{name} is not set in .env"
    if name == "GH_TOKEN":
        headers = {"authorization": f"Bearer {value}"}
        return http_check("https://api.github.com/user", headers)
    if name == "GITLAB_TOKEN":
        host = os.environ.get("GITLAB_HOST") or "gitlab.com"
        server = host if "://" in host else f"https://{host}"
        headers = {"private-token": value}
        return http_check(f"{server.rstrip('/')}/api/v4/user", headers)
    if "://" in value:
        return server_check(name, value)
    return "warn", f"{name} is set; no way to verify it"


def server_check(name: str, url: str) -> Verdict:
    """Whether anything listens there. Never repeats the URL: it is secret."""
    try:
        parts = urlsplit(url)
        port = parts.port or DEFAULT_PORTS.get(parts.scheme.split("+")[0])
        if not parts.hostname or not port:
            return "warn", f"{name} is set; no way to verify it"
        address = parts.hostname, port
        socket.create_connection(address, timeout=TIMEOUT).close()
    except (OSError, ValueError):
        return "fail", f"{name}: server could not be reached"
    return "ok", "server answers (login not verified)"


def repository_check(entry: dict) -> Verdict:
    if not entry:
        return "ok", "sample project"
    if "path" in entry:
        path = Path(entry["path"]).expanduser()
        # Asked as a clone would: a folder inside a repository is not one.
        code, head, _ = output(["git", "ls-remote", str(path), "HEAD"])
        if code or not head:
            return "fail", f"{path} is not a git repository with a commit"
        return "ok", str(path)
    cli, project = (
        {"github": "gh"}.get(entry["forge"], "glab"),
        entry["project"],
    )
    code, *_ = output([cli, "repo", "view", project], own_env())
    if code:
        return (
            "fail",
            f"cannot open {project}: is `{cli}` installed and signed in?",
        )
    return "ok", project


# ---- the swarm itself


def swarm_checks(settings: Settings) -> list[Row]:
    """Redis, today's budget and whether anything will pick the task up."""
    if problem := check_redis(settings.redis_url):
        return [("Redis", "fail", problem)]
    store = Store(settings)
    try:
        with Redis.from_url(
            settings.redis_url, decode_responses=True, socket_connect_timeout=3
        ) as redis:
            spent = redis.hgetall(store.day_key())
            running = anyone_running(redis, store)
    except RedisError:
        return [("Redis", "fail", "stopped answering")]
    results = [("Redis", "ok", "reachable"), budget_check(spent)]
    if not running:
        waits = "none running; the task waits until `swarm up`"
        results.append(("Workers", "warn", waits))
    return results


def anyone_running(redis: Redis, store: Store) -> bool:
    if redis.exists(store.key("supervisor")):
        return True
    return any(
        redis.exists(store.key("agent", agent_id, "heartbeat"))
        for agent_id in redis.smembers(store.key("agents"))
    )


def budget_check(spent: dict) -> Row:
    budget = load_config()["budget"]
    cost, calls = float(spent.get("cost", 0)), int(spent.get("calls", 0))
    too_much = cost >= budget["max_daily_cost_usd"]
    if too_much or calls >= budget["max_daily_model_calls"]:
        # Not a failure: the swarm holds the task until the budget frees up.
        return "Daily budget", "warn", "used up; the task will pause"
    return "Daily budget", "ok", "available"


# ---- each role


def model_checks(role: str) -> list[Row]:
    """Every login a role may use for its model."""
    config = worker_config(role)
    provider, auth = config["provider"], config["auth"]
    # The reviewer only runs local checks.
    if provider == "mock" or kind_of(role, config) == "checks":
        return []
    modes = [auth]
    if config.get("fallback_to_api_key") and auth == "subscription":
        modes.append("api_key")
    return [
        (f"{role}: {provider} ({mode})", *model_check(role, provider, mode))
        for mode in modes
    ]


def model_check(role: str, provider: str, mode: str) -> Verdict:
    if problem := check_provider(provider, mode):
        return "fail", problem
    if mode == "api_key":
        return key_check(provider)
    return login_check(provider, agent_env(role, mode))


def role_checks() -> list[Row]:
    roles = load_config()["workers"]
    models = [row for role in roles for row in model_checks(role)]
    granted = dict.fromkeys(n for role in roles for n in granted_names(role))
    return models + [(f"grant: {n}", *grant_check(n)) for n in granted]


def as_rows(results: list[Row]) -> list[dict]:
    return [
        {"service": service, "status": status, "detail": detail}
        for service, status, detail in results
    ]


def run(settings: Settings, repository: dict) -> list[dict]:
    """Check everything a task on this repository needs."""
    where = ("Repository", *repository_check(repository))
    return as_rows([*swarm_checks(settings), where, *role_checks()])
