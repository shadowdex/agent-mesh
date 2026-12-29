import argparse
import asyncio
import logging
import uuid

from . import doctor, repo, supervisor
from .config import Settings
from .store import Store
from .worker import ROLE_STAGE, Worker


async def submit(settings: Settings, description: str) -> str:
    base = repo.ensure_sample_repo(settings)
    task_id = f"task-{uuid.uuid4().hex[:8]}"
    await Store(settings).submit(task_id, description, base)
    return task_id


def main() -> None:
    parser = argparse.ArgumentParser(prog="swarm")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("worker").add_argument("role", choices=ROLE_STAGE)
    add = commands.add_parser("submit")
    add.add_argument("description", nargs="?", default="Fix half-cent rounding in line_total")
    commands.add_parser("dashboard").add_argument("--port", type=int, default=8799)
    commands.add_parser("doctor")
    commands.add_parser("up", help="start and scale workers within the limits")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings()

    if args.command == "worker":
        try:
            asyncio.run(Worker(args.role, settings).run())
        except KeyboardInterrupt:
            pass
    elif args.command == "submit":
        print(asyncio.run(submit(settings, args.description)))
    elif args.command == "up":
        try:
            asyncio.run(supervisor.run(settings))
        except KeyboardInterrupt:
            pass
    elif args.command == "dashboard":
        import uvicorn

        from .dashboard import create_app

        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, log_level="warning")
    else:
        raise SystemExit(doctor.run(settings, ROLE_STAGE))
