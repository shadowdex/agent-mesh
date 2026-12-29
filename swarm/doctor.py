"""`swarm doctor`: is everything the swarm needs installed and reachable?"""

from . import preflight
from . import requirements as req
from .config import Settings, worker_config
from .roles import kind_of


def report(name: str, minimum, problem: str | None, required=True) -> bool:
    """Print one line. True if something needed to run is missing."""
    label = "ok  " if not problem else "FAIL" if required else "warn"
    line = f"{label}  {name:<16} >= {req.show(minimum):<9} {problem or ''}"
    print(line.rstrip())
    return bool(required and problem)


def check_tools(settings: Settings) -> bool:
    failed = [report("python", req.PYTHON_MIN, req.check_python())]
    for name, (minimum, command) in req.TOOLS.items():
        problem = req.check_command(command, minimum)
        failed.append(report(name, minimum, problem))
    problem = req.check_redis(settings.redis_url)
    failed.append(report("redis server", req.REDIS_MIN, problem))
    return any(failed)


def check_clis(roles) -> bool:
    """Only the CLIs of roles that call a model are required."""
    configs = {role: worker_config(role) for role in roles}
    used = {
        config["provider"]
        for role, config in configs.items()
        if kind_of(role, config) != "checks"
    }
    failed = [
        report(f"{name} CLI", minimum, req.check_cli(name), name in used)
        for name, minimum in req.CLIS.items()
    ]
    return any(failed)


def check_connections() -> bool:
    print("\nconnections")
    rows = preflight.role_checks()
    if not rows:
        print("ok    none needed: every role uses the mock model")
    for service, status, detail in rows:
        label = "FAIL" if status == "fail" else status
        print(f"{label:<4}  {service}: {detail}")
    return any(status == "fail" for _, status, _ in rows)


def run(settings: Settings, roles) -> int:
    """Print every check. Return 1 if something needed is missing."""
    failed = [check_tools(settings), check_clis(roles), check_connections()]
    return int(any(failed))
