"""GitHub and GitLab, through their own CLIs (`gh`, `glab`) and your login."""

import json
import subprocess
import uuid
from contextlib import suppress

from . import repo
from .config import Settings, load_config, own_env
from .store import Store


def run(command: list[str], stdin: str = "") -> str:
    # Always give an input, or a CLI could wait for an answer in the terminal.
    done = subprocess.run(
        command,
        env=own_env(),
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if done.returncode:
        name, problem = " ".join(command[:3]), done.stderr.strip()[-500:]
        raise RuntimeError(f"{name} failed: {problem}")
    return done.stdout


PAGE = 100  # the most GitLab returns at once


class GitHub:
    name = "github"

    def issues(self, project: str, label: str) -> list[dict]:
        command = ["gh", "issue", "list", "--repo", project, "--label", label]
        command += ["--state", "open", "--limit", "1000"]
        return json.loads(run([*command, "--json", "number,title,body"]))

    def clone(self, project: str, path) -> None:
        run(["gh", "repo", "clone", project, str(path)])

    def find_request(self, project: str, branch: str) -> str | None:
        command = ["gh", "pr", "list", "--repo", project, "--head", branch]
        found = json.loads(run([*command, "--state", "all", "--json", "url"]))
        return found[0]["url"] if found else None

    def open_draft(
        self, project: str, branch: str, title: str, body: str
    ) -> str:
        command = ["gh", "pr", "create", "--draft", "--repo", project]
        command += ["--head", branch, "--title", title, "--body-file", "-"]
        return run(command, stdin=body).strip()


class GitLab:
    name = "gitlab"

    def issues(self, project: str, label: str) -> list[dict]:
        command = ["glab", "issue", "list", "--repo", project]
        command += ["--label", label, "--output", "json"]
        command += ["--per-page", str(PAGE), "--page"]
        found, page = [], 1
        while len(found) == PAGE * (page - 1):  # the last page was full
            found += json.loads(run([*command, str(page)]))
            page += 1
        return [
            {
                "number": issue["iid"],
                "title": issue["title"],
                "body": issue.get("description") or "",
            }
            for issue in found
        ]

    def clone(self, project: str, path) -> None:
        run(["glab", "repo", "clone", project, str(path)])

    def find_request(self, project: str, branch: str) -> str | None:
        command = ["glab", "mr", "list", "--repo", project, "--all"]
        out = run([*command, "--source-branch", branch, "--output", "json"])
        found = json.loads(out)
        return found[0]["web_url"] if found else None

    def open_draft(
        self, project: str, branch: str, title: str, body: str
    ) -> str:
        command = ["glab", "mr", "create", "--draft", "--repo", project]
        command += ["--source-branch", branch, "--title", title]
        return run([*command, "--description", body, "--yes"]).strip()


FORGES = {"github": GitHub, "gitlab": GitLab}


def prepare(settings: Settings, directory: str, clone) -> str:
    """Clone on first use, then fetch. Returns the commit tasks start from."""
    path = repo.repo_path(settings, directory)
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        clone(path)
    else:
        repo.remote_git(path, "fetch", "-q", "--prune", "origin")
        # Follow the branch now checked out there, or the new default one.
        with suppress(RuntimeError):  # none: keep the one we know
            repo.remote_git(path, "remote", "set-head", "origin", "--auto")
    try:
        return repo.git(path, "rev-parse", "origin/HEAD")
    except RuntimeError:
        raise RuntimeError(
            "the repository is not on a branch: check one out, then try again"
        ) from None


def first_stage() -> str:
    return "triage" if "triage" in load_config()["workers"] else "develop"


def configured_name(forge: str, project: str) -> str:
    """What swarm.toml calls this project, or '' if it is not there."""
    known = load_config().get("repositories", {})
    for name, entry in known.items():
        if (entry.get("forge"), entry.get("project")) == (forge, project):
            return name
    return ""


async def import_issues(
    settings: Settings, forge, project: str, label: str
) -> list[str]:
    """Queue each open labelled issue once. Clones on first use."""
    directory = repo.slug(forge.name, project)
    base = prepare(settings, directory, lambda path: forge.clone(project, path))
    created, name = [], configured_name(forge.name, project)
    for issue in forge.issues(project, label):
        known = {
            "project": directory,
            "source": project,
            "issue": str(issue["number"]),
        }
        if name:
            known["repository"] = name
        if task_id := await import_issue(settings, issue, base, known):
            created.append(task_id)
    return created


async def import_issue(
    settings: Settings, issue: dict, base: str, known: dict[str, str]
) -> str | None:
    """Queue one issue, unless it was already imported."""
    store, task_id = Store(settings), f"task-{uuid.uuid4().hex[:8]}"
    imported = store.key("issues")
    name = f"{known['source']}#{known['issue']}"
    if not await store.redis.hsetnx(imported, name, task_id):
        return None
    text = f"{issue['title']}\n\n{issue.get('body') or ''}"[:8000]
    try:
        await store.submit(task_id, text, base, first_stage(), **known)
    except Exception:
        # Not queued: let the next import try again.
        if not await store.task(task_id):
            await store.redis.hdel(imported, name)
        raise
    return task_id


async def publish(settings: Settings, forge, project: str, task_id: str) -> str:
    """Open a draft request for an approved task. Only a person runs this."""
    task = await Store(settings).task(task_id)
    if task.get("status") != "approved":
        raise RuntimeError(f"{task_id} is not approved")
    if task.get("source") != project:
        # Never push one project's code, or the sample, to another repository.
        raise RuntimeError(f"{task_id} was not created from {project}")
    branch = f"swarm/{task_id}"
    if url := forge.find_request(project, branch):
        return url
    clone = repo.repo_path(settings, task["project"])
    pushed = f"{task['commit']}:refs/heads/{branch}"
    repo.remote_git(clone, "push", "origin", pushed)
    title = task["description"].strip().splitlines()[0][:100]
    body = f"Prepared by the agent swarm ({task_id}). Review before merging."
    if issue := task.get("issue"):
        body += f"\n\nCloses #{issue}"
    return forge.open_draft(project, branch, title, body)
