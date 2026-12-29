"""GitHub and GitLab, through their own CLIs (`gh`, `glab`) and your login."""

import json
import subprocess
import uuid

from . import repo
from .config import Settings, load_config
from .store import Store


def run(command: list[str], cwd=None, stdin: str | None = None) -> str:
    done = subprocess.run(command, cwd=cwd, input=stdin, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{' '.join(command[:3])} failed: {done.stderr.strip()[-500:]}")
    return done.stdout


class GitHub:
    def issues(self, project: str, label: str) -> list[dict]:
        out = run(["gh", "issue", "list", "--repo", project, "--label", label,
                   "--state", "open", "--limit", "50", "--json", "number,title,body"])  # fmt: skip
        return json.loads(out)

    def clone(self, project: str, path) -> None:
        run(["gh", "repo", "clone", project, str(path)])

    def find_request(self, project: str, branch: str) -> str | None:
        out = run(["gh", "pr", "list", "--repo", project, "--head", branch,
                   "--state", "all", "--json", "url"])  # fmt: skip
        found = json.loads(out)
        return found[0]["url"] if found else None

    def open_draft(self, project: str, branch: str, title: str, body: str) -> str:
        return run(["gh", "pr", "create", "--draft", "--repo", project, "--head", branch,
                    "--title", title, "--body-file", "-"], stdin=body).strip()  # fmt: skip


class GitLab:
    def issues(self, project: str, label: str) -> list[dict]:
        out = run(["glab", "issue", "list", "--repo", project, "--label", label, "--output", "json"])
        return [
            {"number": i["iid"], "title": i["title"], "body": i.get("description") or ""}
            for i in json.loads(out)
        ]

    def clone(self, project: str, path) -> None:
        run(["glab", "repo", "clone", project, str(path)])

    def find_request(self, project: str, branch: str) -> str | None:
        out = run(["glab", "mr", "list", "--repo", project, "--source-branch", branch,
                   "--all", "--output", "json"])  # fmt: skip
        found = json.loads(out)
        return found[0]["web_url"] if found else None

    def open_draft(self, project: str, branch: str, title: str, body: str) -> str:
        return run(["glab", "mr", "create", "--draft", "--repo", project, "--source-branch", branch,
                    "--title", title, "--description", body, "--yes"]).strip()  # fmt: skip


FORGES = {"github": GitHub, "gitlab": GitLab}


def first_stage() -> str:
    return "triage" if "triage" in load_config()["workers"] else "develop"


async def import_issues(settings: Settings, forge, project: str, label: str) -> list[str]:
    """Queue each open labelled issue once. Clones the project on first use."""
    path = repo.repo_path(settings)
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        forge.clone(project, path)
    base = repo.git(path, "rev-parse", "HEAD")
    store, created = Store(settings), []
    for issue in forge.issues(project, label):
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        if not await store.redis.hsetnx(store.key("issues"), f"{project}#{issue['number']}", task_id):
            continue
        description = f"{issue['title']}\n\n{issue.get('body') or ''}"[:8000]
        await store.submit(task_id, description, base, first_stage())
        await store.redis.hset(store.task_key(task_id), "issue", str(issue["number"]))
        created.append(task_id)
    return created


async def publish(settings: Settings, forge, project: str, task_id: str) -> str:
    """Open a draft request for an approved task. Only ever run by a person."""
    task = await Store(settings).task(task_id)
    if task.get("status") != "approved":
        raise RuntimeError(f"{task_id} is not approved")
    branch = f"swarm/{task_id}"
    if url := forge.find_request(project, branch):
        return url
    repo.git(repo.repo_path(settings), "push", "origin", f"{task['commit']}:refs/heads/{branch}")
    title = task["description"].splitlines()[0][:100]
    body = f"Prepared by the agent swarm ({task_id}). Review before merging."
    if issue := task.get("issue"):
        body += f"\n\nCloses #{issue}"
    return forge.open_draft(project, branch, title, body)
