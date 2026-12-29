import argparse
import asyncio
import json
import logging
import os
import sys

from . import doctor, evaluate, forge, preflight, supervisor, tasks
from .config import Settings, init_env, load_config, worker_env
from .roles import STAGES
from .store import Store
from .worker import Worker


def show_checks(results: list[dict], out=sys.stderr) -> None:
    for r in results:
        print(f"{r['status']:<4}  {r['service']}: {r['detail']}", file=out)


async def submit(
    settings: Settings, description: str, repository: str = tasks.SAMPLE, checks: bool = True
) -> str:
    try:
        task_id, results = await tasks.create(settings, description, repository, checks)
    except tasks.ChecksFailed as failed:
        show_checks(failed.checks)
        raise SystemExit("task not queued; fix the failures above (or use --skip-checks)") from None
    show_checks([r for r in results if r["status"] != "ok"])
    return task_id


async def memory(settings: Settings, args) -> None:
    store = Store(settings)
    if args.action == "set":
        print("version", await store.remember(args.name, args.value, "human", kind="fact"))
    elif args.action == "verify":
        entry = await store.recall(args.name)
        if not entry:
            raise SystemExit("no such entry")
        print("version", await store.remember(args.name, entry["value"], entry["source"], "fact"))
    else:
        for entry in await store.memory():
            print(json.dumps(entry))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="swarm")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create passwords in .env")
    commands.add_parser("doctor")
    commands.add_parser("up", help="start and scale workers within the limits")
    commands.add_parser("worker").add_argument("role", choices=STAGES)
    add = commands.add_parser("submit")
    add.add_argument("description", nargs="?", default="Fix half-cent rounding in line_total")
    add.add_argument("--repo", default=tasks.SAMPLE, help="a [repositories.*] name from swarm.toml")
    add.add_argument("--skip-checks", action="store_true", help="queue even if a connection fails")
    commands.add_parser("dashboard").add_argument("--port", type=int)

    mem = commands.add_parser("memory").add_subparsers(dest="action", required=True)
    mem.add_parser("list")
    mem.add_parser("verify").add_argument("name")
    set_ = mem.add_parser("set")
    set_.add_argument("name")
    set_.add_argument("value")

    for name, help_ in (("import", "queue labelled issues"), ("publish", "open a draft PR/MR")):
        command = commands.add_parser(name, help=help_)
        command.add_argument("project", help="owner/repository")
        command.add_argument("--forge", choices=forge.FORGES, default="github")
        if name == "import":
            command.add_argument("--label", default="swarm")
        else:
            command.add_argument("task_id")
    ev = commands.add_parser("eval", help="compare the swarm with a single agent")
    ev.add_argument("--mode", choices=("single", "swarm", "both"), default="both")
    return root


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "init":
        added = init_env()
        print("added to .env:", ", ".join(added) if added else "nothing, already set")
        return
    settings = Settings()

    try:
        if args.command == "worker":
            env = worker_env(args.role)  # drop every credential this role was not given
            os.environ.clear()
            os.environ.update(env)
            asyncio.run(Worker(args.role, settings).run())
        elif args.command == "up":
            asyncio.run(supervisor.run(settings))
        elif args.command == "submit":
            work = submit(settings, args.description, args.repo, not args.skip_checks)
            print(asyncio.run(work))
        elif args.command == "dashboard":
            import uvicorn

            from .dashboard import create_app

            port = args.port or load_config()["dashboard"]["port"]
            uvicorn.run(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
        elif args.command == "memory":
            asyncio.run(memory(settings, args))
        elif args.command == "import":
            target = {"forge": args.forge, "project": args.project}
            results = preflight.run(settings, target)
            if any(r["status"] == "fail" for r in results):
                show_checks(results)
                raise SystemExit("nothing imported; fix the failures above")
            work = forge.import_issues(settings, forge.FORGES[args.forge](), args.project, args.label)
            print(*(asyncio.run(work) or ["no new issues"]), sep="\n")
        elif args.command == "publish":
            work = forge.publish(settings, forge.FORGES[args.forge](), args.project, args.task_id)
            print(asyncio.run(work))
        elif args.command == "eval":
            print(json.dumps(asyncio.run(evaluate.run(settings, args.mode)), indent=2))
        else:
            raise SystemExit(doctor.run(settings, load_config()["workers"]))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except KeyboardInterrupt:
        pass
