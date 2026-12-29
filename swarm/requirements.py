"""Required commands and minimum versions, and how to check them."""

import re
import shutil
import subprocess
import sys

from redis import Redis
from redis.exceptions import RedisError

Version = tuple[int, int, int]

# Set from features the code uses (git worktree remove, compose up --wait,
# XINFO lag) or, for the rest, a recent baseline.
TOOLS = {
    "git": ((2, 17, 0), ["git", "--version"]),
    "docker": ((20, 10, 0), ["docker", "--version"]),
    "docker compose": ((2, 1, 1), ["docker", "compose", "version"]),
    "uv": ((0, 5, 0), ["uv", "--version"]),
}
PYTHON_MIN = (3, 13, 0)
REDIS_MIN = (7, 0, 0)

# The versions the adapters were written for. Older ones may work too.
CLIS = {
    "claude": (2, 1, 358),
    "codex": (0, 160, 0),
    "gemini": (0, 74, 1),
    "grok": (1, 0, 25),
}


def parse_version(text: str) -> Version | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, match.groups())) if match else None


def show(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def compare(found: Version | None, minimum: Version) -> str | None:
    if found is None:
        return "version could not be read"
    if found < minimum:
        return f"{show(found)} is older than {show(minimum)}"
    return None


def check_command(command: list[str], minimum: Version) -> str | None:
    """Return the problem with a command, or None."""
    if shutil.which(command[0]) is None:
        return f"{command[0]} not found on PATH"
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"could not run: {type(error).__name__}"
    if done.returncode:
        return f"'{' '.join(command)}' failed"
    return compare(parse_version(done.stdout or done.stderr), minimum)


def check_cli(name: str) -> str | None:
    return check_command([name, "--version"], CLIS[name])


def check_python() -> str | None:
    return compare(tuple(sys.version_info[:3]), PYTHON_MIN)


def check_redis(url: str) -> str | None:
    try:
        with Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=3
        ) as redis:
            version = redis.info("server")["redis_version"]
    except RedisError:
        return "not reachable (run: docker compose up -d --wait)"
    return compare(parse_version(version), REDIS_MIN)
