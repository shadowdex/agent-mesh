from redis import Redis
from redis.exceptions import RedisError

from . import requirements as req
from .config import Settings, check_provider, worker_config


def check_redis(url: str) -> str | None:
    try:
        with Redis.from_url(url, decode_responses=True, socket_connect_timeout=3) as redis:
            version = redis.info("server")["redis_version"]
    except RedisError:
        return "not reachable (run: docker compose up -d --wait)"
    return req.compare(req.parse_version(version), req.REDIS_MIN)


def run(settings: Settings, roles) -> int:
    """Print every check. Return 1 if something needed to run is missing."""
    failed = False

    def report(name: str, minimum, problem: str | None, required: bool = True) -> None:
        nonlocal failed
        label = "ok  " if problem is None else "FAIL" if required else "warn"
        failed |= required and problem is not None
        print(f"{label}  {name:<16} >= {req.show(minimum):<9} {problem or ''}".rstrip())

    report("python", req.PYTHON_MIN, req.check_python())
    for name, (minimum, command) in req.TOOLS.items():
        report(name, minimum, req.check_command(command, minimum))
    report("redis server", req.REDIS_MIN, check_redis(settings.redis_url))

    configs = {role: worker_config(role) for role in roles}
    used = {config["provider"] for config in configs.values()}
    for name, minimum in req.CLIS.items():
        report(f"{name} CLI", minimum, req.check_cli(name), required=name in used)

    for role, config in configs.items():
        problem = check_provider(config["provider"], config["auth"])
        failed |= problem is not None
        print(f"{'FAIL' if problem else 'ok  '}  {role}: {config['provider']} ({config['auth']}) {problem or ''}".rstrip())

    from . import preflight  # preflight imports this module

    print("\nconnections")
    for row in preflight.role_checks():
        service, status, detail = row
        failed |= status == "fail"
        print(f"{status.upper() if status == 'fail' else status:<4}  {service}: {detail}")
    return int(failed)
