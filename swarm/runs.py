"""What a task's history and fields say about its run. No Redis here."""

from .roles import (
    STAGES,
    active_status,
    agent_field,
    all_stages,
    stage_of,
    waiting_status,
)
from .store import agent_of

OVER = ("approved", "needs_human")


def new_step(event: dict) -> dict:
    return {
        "stage": event.get("stage", ""),
        "agent": event.get("agent", ""),
        "started": None,
        "finished": None,
        "status": "",
    }


def run_steps(history: list[dict]) -> list[dict]:
    """One entry per piece of work an agent took on. Oldest first."""
    steps, running = [], {}
    for event in history:
        kind = event["kind"]
        if kind == "created":
            continue
        if kind in ("claimed", "finished"):
            # One agent holds a task at a time: any other one lost it.
            for lost in running.values():
                lost["status"] = "interrupted"
        who = event.get("stage", ""), event.get("agent", "")
        step = None if kind == "claimed" else running.pop(who, None)
        if step is None:
            step = new_step(event)
            steps.append(step)
        if kind == "claimed":
            step["started"] = event["at"]
            running[who] = step
        else:
            step["finished"] = event["at"]
            step["status"] = event.get("status") or kind
    return steps


def run_times(history: list[dict], status: str) -> dict:
    """When work on a task began and, if it is over, when it ended."""
    claims = [e["at"] for e in history if e["kind"] == "claimed"]
    ends = [
        e["at"]
        for e in history
        if e["kind"] == "finished" and e.get("status") == status
    ]
    return {
        "started_at": claims[0] if claims else None,
        "finished_at": ends[-1] if status in OVER and ends else None,
    }


def current_stage(data: dict, workers: dict) -> str:
    """The queue a task is in, or '' once it is over."""
    status = data.get("status", "")
    if status in OVER:
        return ""
    if "stage" in data:
        return data["stage"]
    # Tasks from before the stage was recorded.
    for stage in all_stages(workers):
        waiting = waiting_status(stage)
        if status == active_status(stage) or status == waiting != "queued":
            return stage
    if editor := data.get("editor"):
        return stage_of(editor)
    return data.get("first") or ("triage" if "triage" in workers else "develop")


def who_worked(data: dict, workers: dict) -> tuple[dict[str, str], str]:
    """The last agent of each role, and the one at work now, if any."""
    roles = list(dict.fromkeys([*STAGES, *workers]))
    who = {role: data.get(agent_field(role), "") for role in roles}
    for role in roles:
        if data.get("status") == active_status(stage_of(role)):
            who[role] = agent_of(data.get("owner", ""))
            return who, who[role]
    return who, ""


def count_statuses(statuses: list[str | None], workers: dict) -> dict:
    active = {active_status(stage) for stage in all_stages(workers)}
    counts = {"approved": 0, "needs_human": 0, "running": 0, "queued": 0}
    for status in statuses:
        if status in OVER:
            counts[status] += 1
        elif status in active or (status or "").endswith("_working"):
            counts["running"] += 1
        else:
            counts["queued"] += 1
    return {"total": len(statuses), **counts}
