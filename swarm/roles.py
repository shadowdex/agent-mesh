"""Which roles exist, what each may do, and who may hand work to whom."""

import re

STAGES = {
    "triage": "triage",
    "developer": "develop",
    "reviewer": "review",
    "security_reviewer": "security",
}
ROLE_OF = {stage: role for role, stage in STAGES.items()}
ACTIVE = {
    "triage": "triaging",
    "develop": "developing",
    "review": "reviewing",
    "security": "auditing",
}
WAITING = {
    "develop": "queued",
    "review": "awaiting_review",
    "security": "awaiting_security",
}
BUILTIN_KIND = {
    "triage": "triage",
    "developer": "edit",
    "reviewer": "checks",
    "security_reviewer": "verdict",
}
# What a role you define may do. Deliberately, no kind runs commands.
CUSTOM_KINDS = ("edit", "verdict")
NAME = re.compile(r"[a-z][a-z0-9_]{1,29}")
RESERVED = {*STAGES, *ROLE_OF, "aside", "dead", "scheduled", "checks", "human"}


def stage_of(role: str) -> str:
    """A role's queue. Roles you define use their own name."""
    return STAGES.get(role, role)


def role_of(stage: str) -> str:
    return ROLE_OF.get(stage, stage)


def agent_field(role: str) -> str:
    """Where a task records which agent did a role's work.

    Prefixed for your own roles: one called "commit" must not overwrite the
    task's commit.
    """
    return role if role in STAGES else f"agent:{role}"


def active_status(stage: str) -> str:
    return ACTIVE.get(stage, f"{stage}_working")


def waiting_status(stage: str) -> str:
    return WAITING.get(stage, f"awaiting_{stage}")


def kind_of(role: str, config: dict) -> str:
    return BUILTIN_KIND.get(role) or config.get("kind", "")


def next_role(config: dict) -> str:
    """Who gets a role's work after success; '' means a person."""
    return next(iter(config.get("next", [])), "")


def all_stages(workers: dict) -> list[str]:
    return [*ROLE_OF, *(r for r in workers if r not in STAGES)]


def check_name(name: str) -> None:
    looks_like_status = name.startswith("awaiting_") or name.endswith(
        "_working"
    )
    if not NAME.fullmatch(name) or name in RESERVED or looks_like_status:
        raise ValueError(
            f"role name {name!r}: 2-30 lower-case letters, digits or _, "
            "and not a built-in name"
        )


def validate_roles(workers: dict) -> None:
    """Refuse a setup that could not run."""
    for name, config in workers.items():
        if name not in STAGES:
            check_custom(name, config)
        check_targets(name, config, workers)
    for name in workers:
        check_no_circle(name, workers)
    for name, config in workers.items():
        if then := config.get("then"):
            check_then(name, then, workers)


def check_custom(name: str, config: dict) -> None:
    check_name(name)
    if config.get("kind") not in CUSTOM_KINDS:
        kinds = ", ".join(CUSTOM_KINDS)
        raise ValueError(f"{name}: kind must be one of {kinds}")
    if len(config.get("next", [])) > 1:
        raise ValueError(f"{name}: hands work to one role at most")


def check_targets(name: str, config: dict, workers: dict) -> None:
    then = [config["then"]] if config.get("then") else []
    for target in [*config.get("next", []), *then]:
        if target not in workers and target not in STAGES:
            raise ValueError(f"{name}: unknown role {target!r}")
        if target == "triage":
            # Triage starts a task; going back would redo finished work.
            raise ValueError(f"{name}: work cannot go back to triage")


def check_no_circle(name: str, workers: dict) -> None:
    """Follow the success path up to the checks or a person."""

    def passes_on(role: str) -> bool:
        if role not in workers or role == "security_reviewer":
            return False
        return kind_of(role, workers[role]) in CUSTOM_KINDS

    seen, at = set(), name
    while passes_on(at):
        if at in seen:
            raise ValueError(f"{name}: work would go in a circle through {at}")
        seen.add(at)
        at = next_role(workers[at])


def check_then(name: str, then: str, workers: dict) -> None:
    own_verdict = then not in STAGES and workers[then]["kind"] == "verdict"
    if name != "reviewer" or not own_verdict:
        raise ValueError(
            "after the checks, only one of your verdict roles can run"
        )
