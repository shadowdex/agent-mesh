"""The `swarm` command."""

import argparse
import asyncio
import json
import logging
import os
import sys

from redis.exceptions import RedisError

from . import doctor, evaluate, forge, preflight, service, supervisor, tasks
from .config import Settings, init_env, load_config, worker_env
from .store import Store
from .worker import Worker

EXAMPLE = "Fix half-cent rounding in line_total"


def show_checks(results: list[dict]) -> None:
    for r in results:
        line = f"{r['status']:<4}  {r['service']}: {r['detail']}"
        print(line, file=sys.stderr)


# ---- arguments


def add_submit(commands) -> None:
    add = commands.add_parser("submit", help="queue a task")
    add.add_argument("description", nargs="?", default=EXAMPLE)
    add.add_argument(
        "--repo",
        default=tasks.SAMPLE,
        help="a [repositories.*] name from swarm.toml",
    )
    add.add_argument(
        "--role", default="", help="start with this role instead of triage"
    )
    add.add_argument(
        "--skip-checks",
        action="store_true",
        help="queue even if a connection fails",
    )


def add_memory(commands) -> None:
    parser = commands.add_parser("memory", help="what the agents learned")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("verify").add_argument("name")
    set_ = actions.add_parser("set")
    set_.add_argument("name")
    set_.add_argument("value")


def add_forges(commands) -> None:
    fetch = commands.add_parser("import", help="queue labelled issues")
    fetch.add_argument("--label", default="swarm")
    publish = commands.add_parser("publish", help="open a draft PR/MR")
    for command in (fetch, publish):
        command.add_argument("project", help="owner/repository")
        command.add_argument("--forge", choices=forge.FORGES, default="github")
    publish.add_argument("task_id")


def add_service(commands) -> None:
    daemon = commands.add_parser(
        "service", help="start the swarm and dashboard at login"
    )
    daemon.add_argument("action", choices=("install", "uninstall", "status"))
    daemon.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would be written and run",
    )


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="swarm")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create passwords in .env")
    commands.add_parser("doctor", help="check tools and connections")
    commands.add_parser("up", help="start and scale workers")
    worker = commands.add_parser("worker", help="run one worker")
    worker.add_argument("role")
    dashboard = commands.add_parser("dashboard", help="serve the dashboard")
    dashboard.add_argument("--port", type=int)
    compare = commands.add_parser(
        "eval", help="compare the swarm with a single agent"
    )
    modes = ("single", "swarm", "both")
    compare.add_argument("--mode", choices=modes, default="both")
    add_submit(commands)
    add_memory(commands)
    add_forges(commands)
    add_service(commands)
    return root


# ---- commands


def run_init(_args) -> None:
    added = init_env()
    print("added to .env:", ", ".join(added) or "nothing, already set")


def run_service(args) -> None:
    raise SystemExit(service.run(args.action, args.dry_run))


def run_doctor(_args) -> None:
    settings = Settings()
    raise SystemExit(doctor.run(settings, load_config()["workers"]))


def run_up(_args) -> None:
    asyncio.run(supervisor.run(Settings()))


def run_worker(args) -> None:
    settings = Settings()
    # Drop every credential this role was not given.
    env = worker_env(args.role)
    os.environ.clear()
    os.environ.update(env)
    asyncio.run(Worker(args.role, settings).run())


def run_dashboard(args) -> None:
    from .dashboard import serve

    serve(Settings(), args.port or load_config()["dashboard"]["port"])


async def submit(
    settings: Settings,
    description: str,
    repository: str = tasks.SAMPLE,
    checks: bool = True,
    role: str = "",
) -> str:
    try:
        task_id, results = await tasks.create(
            settings, description, repository, checks, role
        )
    except tasks.ChecksFailed as failed:
        show_checks(failed.checks)
        raise SystemExit(
            "task not queued; fix the failures above (or use --skip-checks)"
        ) from None
    show_checks([r for r in results if r["status"] != "ok"])
    return task_id


def run_submit(args) -> None:
    checks = not args.skip_checks
    work = submit(Settings(), args.description, args.repo, checks, args.role)
    print(asyncio.run(work))


async def memory(settings: Settings, args) -> None:
    store = Store(settings)
    if args.action == "list":
        for entry in await store.memory():
            print(json.dumps(entry))
        return
    if args.action == "set":
        value, source = args.value, "human"
    else:
        entry = await store.recall(args.name)
        if not entry:
            raise SystemExit("no such entry")
        value, source = entry["value"], entry["source"]
    version = await store.remember(args.name, value, source, kind="fact")
    if not version:
        raise SystemExit("the name needs at least one letter or digit")
    print("version", version)


def run_memory(args) -> None:
    asyncio.run(memory(Settings(), args))


def run_import(args) -> None:
    settings = Settings()
    target = {"forge": args.forge, "project": args.project}
    results = preflight.run(settings, target)
    if any(r["status"] == "fail" for r in results):
        show_checks(results)
        raise SystemExit("nothing imported; fix the failures above")
    client = forge.FORGES[args.forge]()
    work = forge.import_issues(settings, client, args.project, args.label)
    print(*(asyncio.run(work) or ["no new issues"]), sep="\n")


def run_publish(args) -> None:
    client = forge.FORGES[args.forge]()
    work = forge.publish(Settings(), client, args.project, args.task_id)
    print(asyncio.run(work))


def run_eval(args) -> None:
    results = asyncio.run(evaluate.run(Settings(), args.mode))
    print(json.dumps(results, indent=2))


COMMANDS = {
    "init": run_init,
    "service": run_service,
    "doctor": run_doctor,
    "up": run_up,
    "worker": run_worker,
    "dashboard": run_dashboard,
    "submit": run_submit,
    "memory": run_memory,
    "import": run_import,
    "publish": run_publish,
    "eval": run_eval,
}


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        COMMANDS[args.command](args)
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
    except RedisError as error:
        raise SystemExit(f"Redis: {error}") from None
    except KeyboardInterrupt:
        pass
