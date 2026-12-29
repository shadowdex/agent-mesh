import os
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
# Enough to run programs and find CLI logins; no credentials.
SAFE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR")


def load_dotenv() -> None:
    """Load .env without overriding variables that are already set."""
    path = Path(os.environ.get("SWARM_ENV_FILE", ROOT / ".env"))
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#") and value:
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def init_env(path: Path = ROOT / ".env") -> list[str]:
    """Add missing passwords to .env. Returns the names added, never the values."""
    text = path.read_text() if path.is_file() else ""
    present = {line.partition("=")[0] for line in text.splitlines() if line.partition("=")[2]}
    added = [n for n in ("REDIS_PASSWORD", "DASHBOARD_PASSWORD") if n not in present]
    if added:
        lines = [line for line in text.splitlines() if line.partition("=")[0] not in added]
        lines += [f"{name}={secrets.token_urlsafe(24)}" for name in added]
        path.touch(mode=0o600)
        path.write_text("\n".join(lines) + "\n")
    return added


def load_config() -> dict:
    with open(os.environ.get("SWARM_CONFIG", ROOT / "swarm.toml"), "rb") as handle:
        return tomllib.load(handle)


def _redis_url() -> str:
    url = os.environ.get("SWARM_REDIS_URL") or load_config()["redis"]["url"]
    password = os.environ.get("REDIS_PASSWORD")
    if password and "@" not in url:
        url = url.replace("://", f"://:{quote(password, safe='')}@", 1)
    return url


@dataclass
class Settings:
    redis_url: str = field(default_factory=lambda: (load_dotenv(), _redis_url())[1])
    prefix: str = field(default_factory=lambda: os.environ.get("SWARM_PREFIX", "swarm"))
    home: Path = field(
        default_factory=lambda: Path(os.environ.get("SWARM_HOME", str(ROOT / ".swarm")))
    )
    # A job idle for longer than this is taken over by another worker.
    idle_ms: int = field(default_factory=lambda: int(os.environ.get("SWARM_IDLE_MS", "15000")))
    max_attempts: int = 3
    max_revisions: int = 2


def worker_config(role: str) -> dict:
    config = load_config()["workers"][role]
    if config["auth"] not in ("subscription", "api_key"):
        raise ValueError(f"{role}: auth must be 'subscription' or 'api_key'")
    return config


def auth_env_name(provider: str, auth: str) -> str | None:
    return (API_KEY_ENV if auth == "api_key" else SUBSCRIPTION_ENV).get(provider)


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
    return {n: os.environ[n] for n in names if os.environ.get(n)}  # skip empty ones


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
