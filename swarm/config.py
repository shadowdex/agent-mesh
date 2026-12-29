"""swarm.toml, .env, and which program may see which credential."""

import os
import re
import secrets
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from .requirements import check_cli

ROOT = Path(__file__).resolve().parent.parent

API_KEY_ENV = {
    "claude": "ANTHROPIC_API_KEY",
    "codex": "CODEX_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "grok": "XAI_API_KEY",
}
SUBSCRIPTION_ENV = {"claude": "CLAUDE_CODE_OAUTH_TOKEN"}
# Empty means the CLI's own default. Never starts with "-", so it cannot pass
# as an option.
MODEL_NAME = re.compile(r"([A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,80})?")
PASSWORDS = ("REDIS_PASSWORD", "DASHBOARD_PASSWORD")
# Enough to run programs and find CLI logins; no credentials.
SAFE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR")


# Variables that came from .env, so that a reload can change or remove them.
_from_file: set[str] = set()


def env_path() -> Path:
    return Path(os.environ.get("SWARM_ENV_FILE", ROOT / ".env"))


def config_path() -> Path:
    return Path(os.environ.get("SWARM_CONFIG", ROOT / "swarm.toml"))


def file_env_names() -> set[str]:
    return set(_from_file)


def own_env() -> dict[str, str]:
    """For your own gh, glab and git logins, which a token meant for agents
    would replace. Tokens exported in the shell are yours."""
    hidden = {"GH_TOKEN", "GITLAB_TOKEN"} & _from_file
    return {n: value for n, value in os.environ.items() if n not in hidden}


def parse_env_line(line: str) -> tuple[str, str] | None:
    name, _, value = line.strip().removeprefix("export ").partition("=")
    name, value = name.strip(), value.strip()
    if not name or name.startswith("#") or not value:
        return None
    if value[0] in "\"'":
        value = value[1:].partition(value[0])[0]
    else:
        value = value.partition(" #")[0].rstrip()
    return (name, value) if value else None


def read_env_file() -> dict[str, str]:
    path = env_path()
    lines = path.read_text().splitlines() if path.is_file() else []
    # As in Docker Compose, the last of two lines for one variable wins.
    return dict(filter(None, map(parse_env_line, lines)))


def load_dotenv() -> None:
    """Load .env without overriding variables that are already set."""
    for name, value in read_env_file().items():
        if name not in os.environ:
            os.environ[name] = value
            _from_file.add(name)


def reload_dotenv() -> None:
    """Pick up edits to .env. Variables exported in the shell still win."""
    values = read_env_file()
    # Update in place: other threads must never see a variable briefly missing.
    for name in list(_from_file):
        if name in values:
            os.environ[name] = values[name]
        else:
            os.environ.pop(name, None)
            _from_file.discard(name)
    load_dotenv()


def init_env(path: Path | None = None) -> list[str]:
    """Add missing passwords to .env. Returns the names, never the values."""
    path = path or env_path()
    text = path.read_text() if path.is_file() else ""
    lines = text.splitlines()
    present = dict(filter(None, map(parse_env_line, lines)))
    added = [name for name in PASSWORDS if name not in present]
    if added:
        # Drop lines that name one without giving it a value.
        lines = [x for x in lines if x.partition("=")[0].strip() not in added]
        lines += [f"{name}={secrets.token_urlsafe(24)}" for name in added]
        path.touch(mode=0o600)
        path.chmod(0o600)  # it may have existed with wider permissions
        path.write_text("\n".join(lines) + "\n")
    return added


def load_config() -> dict:
    with open(config_path(), "rb") as handle:
        return tomllib.load(handle)


def _redis_url() -> str:
    load_dotenv()
    url = os.environ.get("SWARM_REDIS_URL") or load_config()["redis"]["url"]
    password = os.environ.get("REDIS_PASSWORD")
    if password and "@" not in url:
        url = url.replace("://", f"://:{quote(password, safe='')}@", 1)
    return url


def from_env(name: str, default, convert=str):
    """Reads one setting from the environment, each time it is called."""
    return lambda: convert(os.environ.get(name, default))


prefix_from_env = from_env("SWARM_PREFIX", "swarm")
home_from_env = from_env("SWARM_HOME", ROOT / ".swarm", Path)
idle_from_env = from_env("SWARM_IDLE_MS", 15000, int)


@dataclass
class Settings:
    redis_url: str = field(default_factory=_redis_url)
    prefix: str = field(default_factory=prefix_from_env)
    home: Path = field(default_factory=home_from_env)
    # A job idle for longer than this is taken over by another worker.
    idle_ms: int = field(default_factory=idle_from_env)
    max_attempts: int = 3
    max_revisions: int = 2


def worker_config(role: str) -> dict:
    config = load_config()["workers"].get(role)
    if config is None:
        raise ValueError(f"unknown role {role!r}")
    if config["auth"] not in ("subscription", "api_key"):
        raise ValueError(f"{role}: auth must be 'subscription' or 'api_key'")
    if not MODEL_NAME.fullmatch(config.get("model", "")):
        raise ValueError(f"{role}: not a model name")
    return config


def auth_env_name(provider: str, auth: str) -> str | None:
    return (API_KEY_ENV if auth == "api_key" else SUBSCRIPTION_ENV).get(
        provider
    )


def granted_names(role: str) -> list[str]:
    config = load_config()
    grants = config.get("grants", {})
    wanted = config["workers"][role].get("grants", [])
    if unknown := [g for g in wanted if g not in grants]:
        raise ValueError(f"{role}: unknown grants {unknown}")
    return [name for grant in wanted for name in grants[grant]["env"]]


def agent_env(role: str, auth: str) -> dict[str, str]:
    """What a model CLI for this role may see: its own credential and grants."""
    provider = worker_config(role)["provider"]
    names = [*SAFE_ENV, *granted_names(role)]
    if credential := auth_env_name(provider, auth):
        names.append(credential)
    return {n: os.environ[n] for n in names if os.environ.get(n)}


def worker_env(role: str) -> dict[str, str]:
    """What a worker process keeps. Other roles' credentials are dropped."""
    config = worker_config(role)
    env = agent_env(role, config["auth"])
    extra = ["REDIS_PASSWORD"]
    if config.get("fallback_to_api_key"):
        extra.append(API_KEY_ENV.get(config["provider"], ""))
    env |= {n: os.environ[n] for n in extra if n in os.environ}
    env |= {n: v for n, v in os.environ.items() if n.startswith("SWARM_")}
    return env


def check_provider(provider: str, auth: str) -> str | None:
    """Return why a provider cannot be used, or None. Never returns a secret."""
    if provider == "mock":
        return None
    if provider not in API_KEY_ENV:
        return f"unknown provider {provider!r}"
    if problem := check_cli(provider):
        return f"{provider} CLI: {problem}"
    if auth == "api_key" and not os.environ.get(API_KEY_ENV[provider]):
        return f"{API_KEY_ENV[provider]} is not set"
    return None
