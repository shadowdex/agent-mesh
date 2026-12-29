"""Before a task is queued: can every service it needs be reached and signed in to?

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

from . import doctor
from .config import (
    API_KEY_ENV,
    Settings,
    agent_env,
    check_provider,
    granted_names,
    load_config,
    worker_config,
)
from .store import Store

TIMEOUT = 10
KEY_URLS = {
    "claude": ("https://api.anthropic.com/v1/models", "x-api-key", "{}"),
    "codex": ("https://api.openai.com/v1/models", "authorization", "Bearer {}"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/models", "x-goog-api-key", "{}"),
    "grok": ("https://api.x.ai/v1/models", "authorization", "Bearer {}"),
}
DEFAULT_PORTS = {"mysql": 3306, "postgres": 5432, "postgresql": 5432, "redis": 6379, "https": 443, "http": 80}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


def http_check(url: str, headers: dict[str, str]) -> tuple[str, str]:
    request = urllib.request.Request(url, headers={"user-agent": "agent-swarm", **headers})
    host = urlsplit(url).hostname
    try:
        urllib.request.build_opener(NoRedirect).open(request, timeout=TIMEOUT).close()
    except urllib.error.HTTPError as error:
        return "fail", f"{host} refused the credential (HTTP {error.code})"
    except (urllib.error.URLError, OSError, ValueError):
        return "fail", f"{host} could not be reached"
    return "ok", f"accepted by {host}"


def output(command: list[str], env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        done = subprocess.run(
            command, env=env, capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return done.returncode, done.stdout + done.stderr


def key_check(provider: str) -> tuple[str, str]:
    url, header, template = KEY_URLS[provider]
    name = API_KEY_ENV[provider]
    if not os.environ.get(name):
        return "fail", f"{name} is not set"
    return http_check(url, {header: template.format(os.environ[name]), "anthropic-version": "2023-06-01"})


def login_check(provider: str, env: dict[str, str]) -> tuple[str, str]:
    """A subscription login, asked of the CLI itself with the agent's environment."""
    if provider == "claude":
        code, text = output(["claude", "auth", "status"], env)
        try:
            signed_in = json.loads(text).get("loggedIn") is True
        except ValueError:
            signed_in = False
        return ("ok", "signed in") if code == 0 and signed_in else ("fail", "run `claude auth login`")
    if provider == "codex":
        code, _ = output(["codex", "login", "status"], env)
        return ("ok", "signed in") if code == 0 else ("fail", "run `codex login`")
    if provider == "grok":
        code, text = output(["grok", "models"], env)
        if code or "not authenticated" in text.lower():
            return "fail", "run `grok login`"
        return "ok", "signed in"
    found = (Path(env.get("HOME", "~")).expanduser() / ".gemini" / "oauth_creds.json").is_file()
    detail = "saved login found, not verified" if found else "no saved login found; cannot be verified"
    return "warn", detail


def grant_check(name: str) -> tuple[str, str]:
    value = os.environ.get(name)
    if not value:
        return "fail", f"{name} is not set in .env"
    if name == "GH_TOKEN":
        return http_check("https://api.github.com/user", {"authorization": f"Bearer {value}"})
    if name == "GITLAB_TOKEN":
        host = os.environ.get("GITLAB_HOST", "gitlab.com")
        return http_check(f"https://{host}/api/v4/user", {"private-token": value})
    if "://" in value:
        parts = urlsplit(value)
        try:
            port = parts.port or DEFAULT_PORTS.get(parts.scheme.split("+")[0])
            if parts.hostname and port:
                socket.create_connection((parts.hostname, port), timeout=TIMEOUT).close()
                return "ok", "server answers (login not verified)"
        except (OSError, ValueError):
            return "fail", f"{name}: server could not be reached"
    return "warn", f"{name} is set; no way to verify it"


def repository_check(entry: dict) -> tuple[str, str]:
    if not entry:
        return "ok", "sample project"
    if "path" in entry:
        path = Path(entry["path"]).expanduser()
        code, _ = output(["git", "-C", str(path), "rev-parse", "HEAD"])
        return ("ok", str(path)) if code == 0 else ("fail", f"{path} is not a git repository with a commit")
    command = ["gh", "repo", "view"] if entry["forge"] == "github" else ["glab", "repo", "view"]
    code, _ = output([*command, entry["project"]])
    if code:
        return "fail", f"cannot open {entry['project']}: is `{command[0]}` installed and signed in?"
    return "ok", entry["project"]


def swarm_checks(settings: Settings) -> list[tuple[str, str, str]]:
    """Redis, today's budget and whether anything will pick the task up."""
    if problem := doctor.check_redis(settings.redis_url):
        return [("Redis", "fail", problem)]
    results = [("Redis", "ok", "reachable")]
    budget = load_config()["budget"]
    try:
        with Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=3) as redis:
            spent = redis.hgetall(Store(settings).day_key())
            running = redis.exists(f"{settings.prefix}:supervisor") or redis.scard(f"{settings.prefix}:agents")
    except RedisError:
        return [("Redis", "fail", "stopped answering")]
    over = (
        float(spent.get("cost", 0)) >= budget["max_daily_cost_usd"]
        or int(spent.get("calls", 0)) >= budget["max_daily_model_calls"]
    )
    if over:  # not a failure: the swarm holds the task until the budget frees up
        results.append(("Daily budget", "warn", "used up; the task will pause"))
    else:
        results.append(("Daily budget", "ok", "available"))
    if not running:
        results.append(("Workers", "warn", "none running; the task waits until `swarm up`"))
    return results


def role_checks() -> list[tuple[str, str, str]]:
    results, seen = [], set()
    for role in load_config()["workers"]:
        config = worker_config(role)
        provider, auth = config["provider"], config["auth"]
        # The reviewer only runs local checks.
        if role != "reviewer" and provider != "mock":
            modes = [auth]
            if config.get("fallback_to_api_key") and auth == "subscription":
                modes.append("api_key")
            for mode in modes:
                label = f"{role}: {provider} ({mode})"
                if problem := check_provider(provider, mode):
                    results.append((label, "fail", problem))
                elif mode == "api_key":
                    results.append((label, *key_check(provider)))
                else:
                    results.append((label, *login_check(provider, agent_env(role, mode))))
        for name in granted_names(role):
            if name not in seen:
                seen.add(name)
                results.append((f"grant: {name}", *grant_check(name)))
    return results


def run(settings: Settings, repository: dict | None = None) -> list[dict]:
    """Check what a task needs. `repository` is None to skip that check."""
    results = swarm_checks(settings)
    if repository is not None:
        results.append(("Repository", *repository_check(repository)))
    results += role_checks()
    return [{"service": s, "status": status, "detail": d} for s, status, d in results]
