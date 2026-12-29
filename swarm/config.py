import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .requirements import check_cli

ROOT = Path(__file__).resolve().parent.parent

API_KEY_ENV = {
    "claude": "ANTHROPIC_API_KEY",
    "codex": "CODEX_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "grok": "XAI_API_KEY",
}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    redis_url: str = field(default_factory=lambda: _env("SWARM_REDIS_URL", "redis://127.0.0.1:6411/0"))
    prefix: str = field(default_factory=lambda: _env("SWARM_PREFIX", "swarm"))
    home: Path = field(default_factory=lambda: Path(_env("SWARM_HOME", str(ROOT / ".swarm"))))
    # A job idle for longer than this is taken over by another worker.
    idle_ms: int = field(default_factory=lambda: int(_env("SWARM_IDLE_MS", "15000")))
    max_attempts: int = 3
    max_revisions: int = 2


def load_config() -> dict:
    with open(os.environ.get("SWARM_CONFIG", ROOT / "workers.toml"), "rb") as handle:
        return tomllib.load(handle)


def worker_config(role: str) -> dict:
    config = load_config()["workers"][role]
    if config["auth"] not in ("subscription", "api_key"):
        raise ValueError(f"{role}: auth must be 'subscription' or 'api_key'")
    return config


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
