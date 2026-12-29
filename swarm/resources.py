"""The services this configuration uses, and which roles reach each one."""

from .roles import kind_of


def row(kind: str, id_: str, label: str, detail: str, roles, **metrics) -> dict:
    return {
        "id": id_,
        "kind": kind,
        "label": label,
        "detail": detail,
        "roles": list(roles),
        "metrics": {k.replace("_", " "): v for k, v in metrics.items()},
    }


def model_rows(workers: dict, usage: list[dict]) -> list[dict]:
    spent = {used["provider"]: used for used in usage}
    users: dict[str, list[str]] = {}
    for role, config in workers.items():
        if kind_of(role, config) != "checks":  # the reviewer needs no model
            users.setdefault(config["provider"], []).append(role)
    return [
        row(
            "model",
            f"model:{provider}",
            f"Model: {provider}",
            "LLM provider",
            roles,
            tokens=spent.get(provider, {}).get("tokens") or "0",
            cost_estimate=spent.get(provider, {}).get("cost_estimate", "n/a"),
        )
        for provider, roles in users.items()
    ]


def checks_row(commands: list[list[str]]) -> dict:
    return row(
        "checks",
        "checks",
        "Checks",
        " and ".join(command[0] for command in commands),
        ["reviewer"],
        commands=", ".join(" ".join(command) for command in commands),
    )


def grant_rows(config: dict) -> list[dict]:
    rows = []
    for name, grant in config.get("grants", {}).items():
        roles = [
            role
            for role, worker in config["workers"].items()
            if name in worker.get("grants", [])
        ]
        if roles:
            names = ", ".join(grant["env"])
            tool = f"tool:{name}"
            rows.append(
                row("tool", tool, name, "External tool", roles, variables=names)
            )
    return rows


def resource_rows(
    config: dict, usage: list[dict], server: dict, worktrees: int
) -> list[dict]:
    workers = config["workers"]
    git = row(
        "git",
        "git",
        "Git repository",
        "Worktrees and commits",
        workers,
        worktrees=worktrees,
        repositories=", ".join(["sample", *config.get("repositories", {})]),
    )
    redis = row(
        "redis",
        "redis",
        "Redis",
        "Queues and shared memory",
        workers,
        memory=server["memory"],
        clients=server["clients"],
        ops_per_second=server["ops_per_sec"],
    )
    commands = config["checks"]["commands"]
    checks = [checks_row(commands)] if "reviewer" in workers else []
    return [
        *model_rows(workers, usage),
        git,
        *checks,
        redis,
        *grant_rows(config),
    ]
