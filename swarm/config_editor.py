"""Change swarm.toml and .env from the dashboard.

Only listed settings can change. Check commands, Redis and the passwords
cannot: whoever can edit a command could run anything on this machine. Secrets
are written, never read back.
"""

import hashlib
import json
import os
import re
import threading
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from redis import Redis

from . import preflight
from .config import (
    API_KEY_ENV,
    MODEL_NAME,
    SAFE_ENV,
    SUBSCRIPTION_ENV,
    Settings,
    check_provider,
    config_path,
    env_path,
    file_env_names,
    load_config,
    reload_dotenv,
)
from .limits import Limits, check_room
from .roles import (
    BUILTIN_KIND,
    STAGES,
    check_name,
    kind_of,
    stage_of,
    validate_roles,
)
from .store import Store, group_of
from .tasks import SAMPLE
from .toml_edit import replace_file, rewrite

Provider = Literal["mock", "claude", "codex", "gemini", "grok"]
Login = Literal["subscription", "api_key"]
PROVIDERS = ["mock", "claude", "codex", "gemini", "grok"]
GRANT_SECRETS = ["GH_TOKEN", "GITLAB_TOKEN", "MYSQL_READONLY_URL"]
SAFE_SECRET = re.compile(r"[A-Z0-9_]*(_KEY|_TOKEN|_URL|_SECRET)")
PROJECT = re.compile(r"[A-Za-z0-9_][\w.-]*(/[A-Za-z0-9_][\w.-]*)+")
# One change at a time, or two could pass the same version check.
writing = threading.Lock()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Role(Strict):
    provider: Provider
    auth: Login
    model: str = Field("", pattern=f"^{MODEL_NAME.pattern}$")
    min: int = Field(ge=0, le=100)
    max: int = Field(ge=1, le=100)
    fallback_to_api_key: bool = False
    grants: list[str] = []
    # Who gets the work after success. `then`: an extra review after checks.
    next: list[str] | None = None
    then: str | None = None
    # Roles you define only.
    kind: Literal["edit", "verdict"] | None = None
    instructions: str | None = Field(None, max_length=4000)


class Budget(Strict):
    job_timeout_seconds: int = Field(ge=10, le=86400)
    max_task_cost_usd: float = Field(ge=0, le=10000)
    max_daily_cost_usd: float = Field(ge=0, le=100000)
    max_daily_model_calls: int = Field(ge=0, le=1000000)


class Repository(Strict):
    path: str | None = Field(None, max_length=1000)
    forge: Literal["github", "gitlab"] | None = None
    project: str | None = Field(None, max_length=200)

    def entry(self) -> dict[str, str]:
        return self.model_dump(exclude_none=True)


class Changes(Strict):
    version: str
    roles: dict[str, Role] | None = None
    remove: list[str] = []  # roles you defined
    budget: Budget | None = None
    limits: dict | None = None
    repositories: dict[str, Repository] | None = None  # the whole new set


class ModelLogin(Strict):
    provider: Provider
    auth: Login


class Probe(Strict):
    """One connection to try."""

    role: ModelLogin | None = None
    secret: str | None = None
    repository: Repository | None = None


class Stale(RuntimeError):
    pass


# ---- reading


def secret_names() -> list[str]:
    grants = load_config().get("grants", {}).values()
    names = [
        *API_KEY_ENV.values(),
        *SUBSCRIPTION_ENV.values(),
        *GRANT_SECRETS,
        *(name for grant in grants for name in grant["env"]),
    ]

    def allowed(name: str) -> bool:
        # Never the swarm's own settings or what changes how programs run.
        return bool(
            SAFE_SECRET.fullmatch(name) and not name.startswith("SWARM_")
        )

    return list(filter(allowed, dict.fromkeys(names)))


def version() -> str:
    return hashlib.sha256(config_path().read_bytes()).hexdigest()[:16]


def role_form(role: dict) -> dict:
    """One role, exactly as `save` accepts it back."""
    known = {k: v for k, v in role.items() if k in Role.model_fields}
    return Role(**known).model_dump(exclude_none=True)


def read() -> dict:
    reload_dotenv()
    config, from_file = load_config(), file_env_names()

    def secret(name: str) -> dict:
        present = bool(os.environ.get(name))
        # One exported in the shell wins over .env and cannot be set here.
        shell = present and name not in from_file
        return {"name": name, "set": present, "shell": shell}

    grants = config.get("grants", {})
    return {
        "version": version(),
        "providers": PROVIDERS,
        "grants": {name: grant["env"] for name, grant in grants.items()},
        "roles": {n: role_form(r) for n, r in config["workers"].items()},
        "builtin": list(STAGES),
        "budget": config["budget"],
        "limits": config["limits"],
        "repositories": config.get("repositories", {}),
        "secrets": [secret(name) for name in secret_names()],
    }


# ---- roles


def check_no_pending_work(role: str) -> None:
    """Deleting a role would strand whatever is in its queue."""
    settings, stage = Settings(), stage_of(role)
    store = Store(settings)
    stream = store.stream(stage)
    with Redis.from_url(settings.redis_url, decode_responses=True) as redis:
        later = redis.zrange(store.key("tasks", "scheduled"), 0, -1)
        groups = redis.xinfo_groups(stream) if redis.exists(stream) else []
    mine = [g for g in groups if g["name"] == group_of(stage)]
    waiting = any((g.get("lag") or 0) + g["pending"] for g in mine)
    if waiting or any(json.loads(job)["stream"] == stream for job in later):
        raise ValueError(f"{role} still has tasks in its queue")


def check_identity(name: str, role: Role, before: dict | None) -> None:
    """A role's name, type and instructions."""
    if name in STAGES:
        wrong_kind = role.kind and role.kind != BUILTIN_KIND[name]
        if wrong_kind or role.instructions:
            raise ValueError(
                f"{name}: a built-in role's type and instructions cannot change"
            )
        return
    if not before:
        check_name(name)
    elif role.kind and role.kind != before["kind"]:
        raise ValueError(
            f"{name}: delete the role and create it again to change its type"
        )
    merged = (before or {}) | role.model_dump(exclude_none=True)
    if not merged.get("kind") or not merged.get("instructions", "").strip():
        raise ValueError(f"{name}: a role needs a type and instructions")


def check_role(
    name: str, role: Role, before: dict | None, grants: dict
) -> None:
    check_identity(name, role, before)
    if unknown := [g for g in role.grants if g not in grants]:
        raise ValueError(f"{name}: unknown grants {unknown}")
    if role.min > role.max:
        raise ValueError(f"{name}: the minimum is larger than the maximum")
    login = role.provider, role.auth
    unchanged = before and login == (before["provider"], before["auth"])
    if unchanged or name == "reviewer":  # the reviewer calls no model
        return
    # A worker that cannot start would stop the whole swarm.
    if problem := check_provider(*login):
        raise ValueError(f"{name}: {problem}")


def role_values(name: str, role: Role) -> dict:
    skip = {"kind", "instructions"} if name in STAGES else set()
    return role.model_dump(exclude_none=True, exclude=skip)


def without_targets(name: str, role: dict, gone: set[str]) -> dict:
    """What must change so a role no longer points at deleted ones."""
    values = {}
    targets = role.get("next", [])
    if gone & set(targets):
        kept = [t for t in targets if t not in gone]
        if not kept and kind_of(name, role) == "edit":
            kept = ["reviewer"]
        values["next"] = kept
    if role.get("then") in gone:
        values["then"] = ""
    return values


def edit_roles(
    changes: Changes, config: dict, edits: dict[str, dict]
) -> dict[str, dict]:
    """Add the role changes to `edits`. Returns the roles as they will be."""
    workers = {name: dict(role) for name, role in config["workers"].items()}
    for name in changes.remove:
        if name in STAGES or name not in workers:
            raise ValueError(f"{name!r} is not a role you defined")
        check_no_pending_work(name)
        del workers[name]
    for name, role in (changes.roles or {}).items():
        before = workers.get(name)
        check_role(name, role, before, config.get("grants", {}))
        values = role_values(name, role)
        edits[f"workers.{name}"] = values
        workers[name] = (before or {}) | values
    gone = set(changes.remove) - set(workers)
    for name, role in workers.items():
        if values := without_targets(name, role, gone):
            role |= values
            edits.setdefault(f"workers.{name}", {}).update(values)
    validate_roles(workers)
    return workers


# ---- everything else


def check_repository(name: str, entry: dict) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name) or name == SAMPLE:
        raise ValueError(
            f"repository name {name!r}: letters, digits, - and _ only, "
            "and not 'sample'"
        )
    if set(entry) == {"path"}:
        status, detail = preflight.repository_check(entry)
        if status == "fail":
            raise ValueError(f"{name}: {detail}")
    elif set(entry) != {"forge", "project"}:
        raise ValueError(
            f"{name}: give either a local path, or a forge and a project"
        )
    # Must not look like a command-line option to gh or glab.
    elif not PROJECT.fullmatch(entry["project"]):
        raise ValueError(f"{name}: the project must look like owner/repository")


def new_repositories(changes: Changes, config: dict) -> dict | None:
    if changes.repositories is None:
        return None
    old = config.get("repositories", {})
    new = {name: r.entry() for name, r in changes.repositories.items()}
    for name, entry in new.items():
        if old.get(name) != entry:
            check_repository(name, entry)
    return new


def edit_limits(changes: Changes, config: dict, edits: dict) -> int:
    """Add the limit changes to `edits`. Returns the maximum of workers."""
    asked = changes.limits or {}
    if unknown := set(asked) - set(Limits.model_fields):
        raise ValueError(f"unknown limits {sorted(unknown)}")
    limits = Limits(**config["limits"] | asked).model_dump()
    if asked:
        edits["limits"] = {name: limits[name] for name in asked}
    return limits["max_workers"]


def save(changes: Changes) -> None:
    with writing:
        reload_dotenv()
        if changes.version != version():
            raise Stale(
                "swarm.toml changed since this form was opened; reopen it"
            )
        config, path = load_config(), config_path()
        edits: dict[str, dict] = {}
        workers = edit_roles(changes, config, edits)
        if changes.budget:
            edits["budget"] = changes.budget.model_dump()
        max_workers = edit_limits(changes, config, edits)
        check_room([w["min"] for w in workers.values()], max_workers)
        text = rewrite(
            path.read_text(),
            edits,
            new_repositories(changes, config),
            [f"workers.{name}" for name in changes.remove],
        )
        replace_file(path, text, path.stat().st_mode & 0o777)


# ---- secrets


def check_secret(name: str, value: str) -> None:
    if name not in secret_names():
        raise ValueError("that variable cannot be set here")
    quoted = value[:1] in ('"', "'") or value[-1:] in ('"', "'")
    messy = value != value.strip() or not value.isprintable() or " #" in value
    if len(value) > 4000 or quoted or messy:
        raise ValueError(
            "the value is too long, or has line breaks, ' #', or spaces or "
            "quotes at the ends"
        )
    if os.environ.get(name) and name not in file_env_names():
        raise ValueError(
            f"{name} is exported in the shell, which wins over .env"
        )


def check_unused(name: str) -> None:
    """A worker that cannot start would stop the whole swarm."""
    users = [
        role
        for role, config in load_config()["workers"].items()
        if role != "reviewer"  # it calls no model
        and config["auth"] == "api_key"
        and API_KEY_ENV.get(config["provider"]) == name
    ]
    if users:
        used = ", ".join(users)
        raise ValueError(f"{name} is used by {used}: change the login first")


def set_secret(name: str, value: str) -> None:
    """Write one variable to .env, or remove it when the value is empty."""
    with writing:
        reload_dotenv()
        check_secret(name, value)
        if not value:
            check_unused(name)
        path = env_path()
        lines = path.read_text().splitlines() if path.is_file() else []
        sets_it = re.compile(rf"\s*(export\s+)?{re.escape(name)}\s*=")
        lines = [line for line in lines if not sets_it.match(line)]
        if value:
            lines.append(f"{name}={value}")
        replace_file(path, "\n".join(lines) + "\n", 0o600)
        reload_dotenv()


# ---- trying a connection


def test_login(login: ModelLogin) -> tuple[str, str, str]:
    provider, auth = login.provider, login.auth
    label = f"{provider} ({auth.replace('_', ' ')})"
    if provider == "mock":
        return label, "ok", "built in, nothing to reach"
    if problem := check_provider(provider, auth):
        return label, "fail", problem
    if auth == "api_key":
        return label, *preflight.key_check(provider)
    # What an agent would see. With an API key present, a CLI could report
    # being signed in when the subscription is not.
    names = [*SAFE_ENV, SUBSCRIPTION_ENV.get(provider, "")]
    env = {name: os.environ[name] for name in names if os.environ.get(name)}
    return label, *preflight.login_check(provider, env)


def test_secret(name: str) -> tuple[str, str, str]:
    if name not in secret_names():
        raise ValueError("unknown variable")
    for provider, key in API_KEY_ENV.items():
        if key == name:
            return name, *preflight.key_check(provider)
    return name, *preflight.grant_check(name)


def test(probe: Probe) -> list[dict]:
    """Reach one service without calling a model."""
    reload_dotenv()
    results = []
    if probe.role:
        results.append(test_login(probe.role))
    if probe.secret:
        results.append(test_secret(probe.secret))
    if probe.repository:
        entry = probe.repository.entry()
        check_repository("test", entry)
        results.append(("repository", *preflight.repository_check(entry)))
    return preflight.as_rows(results)
