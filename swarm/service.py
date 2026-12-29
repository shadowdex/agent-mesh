"""Start the supervisor and the dashboard at login, and keep them running.

macOS uses launchd agents, Linux systemd user units. Redis comes back by
itself: its container has a restart policy, provided Docker starts too.
"""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from .config import ROOT

PARTS = {"up": "supervisor", "dashboard": "dashboard"}
LOGS = ROOT / ".swarm" / "logs"
UNIT = """\
[Unit]
Description=Agent Mesh {what}

[Service]
WorkingDirectory={root}
Environment="PATH={path}"
ExecStart={command}
Restart=always
RestartSec=10
KillMode=mixed
TimeoutStopSec=130

[Install]
WantedBy=default.target
"""


# ---- what `install` writes. No credential: the programs read .env themselves.


def launchd_label(part: str) -> str:
    return f"local.agent-mesh.{part}"


def command_of(part: str) -> list[str]:
    return [sys.executable, "-m", "swarm", part]


def search_path() -> str:
    """So that claude, gh, uv and docker are still found."""
    return os.environ.get("PATH", "")


def plist(part: str) -> bytes:
    log = str(LOGS / f"{PARTS[part]}.log")
    content = {
        "Label": launchd_label(part),
        "ProgramArguments": command_of(part),
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": search_path()},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ExitTimeOut": 130,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    return plistlib.dumps(content)


def unit(part: str) -> bytes:
    command = " ".join(f'"{word}"' for word in command_of(part))
    return UNIT.format(
        what=PARTS[part], root=ROOT, path=search_path(), command=command
    ).encode()


def files(platform: str, home: Path) -> dict[Path, bytes]:
    if platform == "darwin":
        folder = home / "Library" / "LaunchAgents"
        return {folder / f"{launchd_label(p)}.plist": plist(p) for p in PARTS}
    folder = home / ".config" / "systemd" / "user"
    return {folder / f"agent-mesh-{p}.service": unit(p) for p in PARTS}


# ---- what it runs


def launchctl(action: str, home: Path) -> list[list[str]]:
    domain = f"gui/{os.getuid()}"
    if action == "install":
        paths = map(str, files("darwin", home))
        return [["launchctl", "bootstrap", domain, path] for path in paths]
    verb = "bootout" if action == "uninstall" else "print"
    labels = map(launchd_label, PARTS)
    return [["launchctl", verb, f"{domain}/{label}"] for label in labels]


def systemctl(action: str) -> list[list[str]]:
    units = [f"agent-mesh-{part}.service" for part in PARTS]
    base = ["systemctl", "--user"]
    if action == "install":
        return [[*base, "daemon-reload"], [*base, "enable", "--now", *units]]
    if action == "uninstall":
        return [[*base, "disable", "--now", *units]]
    return [[*base, "is-active", unit] for unit in units]


def commands(platform: str, action: str, home: Path) -> list[list[str]]:
    if platform == "darwin":
        return launchctl(action, home)
    return systemctl(action)


def call(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, check=False)


# ---- the actions. Each returns an exit code.


def preview(platform: str, action: str, home: Path) -> int:
    if action == "install":
        for path, content in files(platform, home).items():
            print(f"# {path}\n{content.decode()}")
    for command in commands(platform, action, home):
        print("$", " ".join(command))
    return 0


def status(platform: str, home: Path) -> int:
    failed = 0
    checks = commands(platform, "status", home)
    for what, command in zip(PARTS.values(), checks, strict=True):
        done = call(command)
        running = done.returncode == 0
        if platform == "darwin":
            running = running and "state = running" in done.stdout
        print(f"{what:<11} {'running' if running else 'not running'}")
        failed |= not running
    return int(failed)


def install(platform: str, home: Path) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    for path, content in files(platform, home).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    failed = 0
    for command in commands(platform, "install", home):
        done = call(command)
        if done.returncode:
            print(f"{' '.join(command[:2])} failed: {done.stderr.strip()}")
            failed = 1
    if not failed:
        print(f"installed; logs in {LOGS}")
    return failed


def uninstall(platform: str, home: Path) -> int:
    for command in commands(platform, "uninstall", home):
        call(command)  # fails if it was not running, which is fine
    for path in files(platform, home):
        path.unlink(missing_ok=True)
    print("uninstalled")
    return 0


def run(
    action: str,
    dry_run: bool = False,
    platform: str = sys.platform,
    home: Path | None = None,
) -> int:
    if platform not in ("darwin", "linux"):
        print("only macOS and Linux are supported")
        return 1
    home = home or Path.home()
    if dry_run:
        return preview(platform, action, home)
    actions = {"install": install, "uninstall": uninstall, "status": status}
    return actions[action](platform, home)
