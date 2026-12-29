"""What each kind of role does with a job, and where the task goes next."""

import asyncio
import logging
import os
from pathlib import Path

from . import repo
from .config import API_KEY_ENV, Settings, load_config, worker_config
from .models import Job, Outcome, Result
from .prompts import (
    develop_prompt,
    edit_prompt,
    parse_json,
    security_prompt,
    triage_prompt,
    verdict_prompt,
)
from .providers import AgentError, RateLimited, Request, Usage, make_provider
from .roles import STAGES, kind_of, next_role, stage_of, waiting_status
from .store import Store, done_field

log = logging.getLogger("swarm")


class OverBudget(Exception):
    def __init__(self, reason: str, final: bool = False):
        super().__init__(reason)
        self.final = final  # final: this task is over, not just today


def result_of(usage: Usage, **values) -> Result:
    return Result(tokens=usage.tokens, cost_usd=usage.cost_usd, **values)


def to_person(result: Result, **fields: str) -> Outcome:
    return Outcome(result, "needs_human", fields=fields)


class Steps:
    """The work of one role. Agents propose; this code decides."""

    def __init__(self, role: str, settings: Settings, store: Store):
        self.role, self.settings, self.store = role, settings, store
        self.config = worker_config(role)
        self.kind, self.stage = kind_of(role, self.config), stage_of(role)
        self.model, self.auth = self.config["provider"], self.config["auth"]
        config = load_config()
        self.budget = config["budget"]
        self.checks = config["checks"]["commands"]
        # The reviewer only runs checks, so it needs no model.
        self.provider = None
        if self.kind != "checks":
            self.provider = make_provider(self.model, self.auth)

    @property
    def account(self) -> str:
        """Whose rate limit stops this role: with a fallback, the key's."""
        login = "api_key" if self.may_use_api_key() else self.auth
        return f"{self.model}:{login}"

    async def run(self, job: Job, owner: str) -> Outcome:
        # A folder per attempt: a worker that lost the job may still write.
        self.attempt = owner.split(":")[-1][:8]
        steps = {
            "triage": self.triage,
            "edit": self.edit,
            "checks": self.check,
            "verdict": self.judge,
        }
        return await steps[self.kind](job, await self.store.task(job.task_id))

    # ---- the four kinds

    async def triage(self, job: Job, task: dict) -> Outcome:
        tree = await self.worktree(job, task, task["base"])
        choices = self.triage_choices()
        memory = await self.store.memory_context()
        prompt = triage_prompt(task["description"], memory, choices)
        usage = await self.ask(job, task, tree, prompt)
        result = result_of(usage, detail=usage.text[-4000:])
        answer = parse_json(usage.text)
        chosen = answer.get("next")
        if not isinstance(chosen, str) or chosen not in choices:
            return to_person(result)
        await self.keep_facts(job, answer)
        secure = answer.get("security_review") is True
        stage = stage_of(chosen)
        return Outcome(
            result,
            waiting_status(stage),
            Job(task_id=job.task_id, stage=stage, revision=0),
            {
                "editor": chosen,
                "acceptance": str(answer.get("acceptance", ""))[:4000],
                "security_review": "1" if secure else "0",
            },
        )

    async def edit(self, job: Job, task: dict) -> Outcome:
        start = task.get("commit") or task["base"]
        tree = await self.worktree(job, task, start)
        prompt = await self.edit_prompt(task)
        usage = await self.ask(job, task, tree, prompt, readonly=False)
        commit = await asyncio.to_thread(self.commit, job, tree)
        fields = {"commit": commit}
        # Failed work comes back to whoever edited first.
        fields["editor"] = task.get("editor") or self.role
        result = result_of(usage, commit=commit)
        return self.hand_on(job, task, result, next_role(self.config), fields)

    async def check(self, job: Job, task: dict) -> Outcome:
        tree = await self.worktree(job, task, task["commit"])
        passed, detail = await asyncio.to_thread(
            repo.run_checks, tree, self.checks
        )
        result = Result(commit=task["commit"], passed=passed, detail=detail)
        name = f"checks-r{job.revision}.txt"
        repo.save_artifact(self.settings, job.task_id, name, detail)
        if not passed:
            return self.revise(job, task, result)
        checked = {"checked": str(job.revision)}
        return self.after_checks(job, task, result, checked)

    async def judge(self, job: Job, task: dict) -> Outcome:
        tree = await self.worktree(job, task, task["commit"])
        diff = await asyncio.to_thread(
            repo.git,
            tree,
            "diff",
            "--no-ext-diff",
            task["base"],
            task["commit"],
        )
        known = task["description"], diff
        if self.role in STAGES:
            prompt = security_prompt(*known)
        else:
            prompt = verdict_prompt(self.config["instructions"], *known)
        usage = await self.ask(job, task, tree, prompt)
        answer = parse_json(usage.text)
        approve = answer.get("approve")
        result = result_of(
            usage,
            commit=task["commit"],
            passed=approve is True,
            detail=str(answer.get("reason", ""))[:4000],
        )
        if approve is True:
            return self.accept(job, task, result)
        if approve is False:
            return self.revise(job, task, result)
        return to_person(result)  # no clear verdict

    # ---- where the task goes next

    def triage_choices(self) -> dict[str, str]:
        """Roles triage may pick: listed in its `next`, and able to edit."""
        workers = load_config()["workers"]
        return {
            role: workers[role].get("instructions", "")
            for role in self.config.get("next", [])
            if role in workers and kind_of(role, workers[role]) == "edit"
        }

    def hand_on(
        self,
        job: Job,
        task: dict,
        result: Result,
        role: str,
        fields: dict[str, str] | None = None,
    ) -> Outcome:
        """Pass the work on, once per role and revision."""
        fields = fields or {}
        if role not in load_config()["workers"] or not pending(job, task, role):
            return to_person(result, **fields)
        stage = stage_of(role)
        follow_up = job.model_copy(update={"stage": stage})
        return Outcome(result, waiting_status(stage), follow_up, fields)

    def accept(self, job: Job, task: dict, result: Result) -> Outcome:
        # Nothing is approved unless the checks passed on this very revision.
        if task.get("checked") == str(job.revision):
            return self.after_checks(job, task, result, {})
        return self.hand_on(job, task, result, next_role(self.config))

    def after_checks(
        self, job: Job, task: dict, result: Result, fields: dict[str, str]
    ) -> Outcome:
        """The checks passed: run any remaining review, then approve."""
        reviewer = load_config()["workers"].get("reviewer", {})
        security, then = "security_reviewer", reviewer.get("then")
        required = task.get("security_review") == "1"
        if required and pending(job, task, security):
            # A required review is never skipped.
            if security not in reviewer.get("next", []):
                return to_person(result, **fields)
            return self.hand_on(job, task, result, security, fields)
        if then and pending(job, task, then):
            return self.hand_on(job, task, result, then, fields)
        return Outcome(result, "approved", fields=fields)

    def revise(self, job: Job, task: dict, result: Result) -> Outcome:
        """Send failed work back to its author, a limited number of times."""
        editor = task.get("editor") or "developer"
        forbidden = (
            editor == "developer"
            and self.role in STAGES
            and editor not in self.config.get("next", [])
        )
        gone = editor not in load_config()["workers"]
        if job.revision >= self.settings.max_revisions or forbidden or gone:
            return to_person(result)
        retry = Job(
            task_id=job.task_id,
            stage=stage_of(editor),
            revision=job.revision + 1,
        )
        feedback = {"feedback": result.detail[-2000:]}
        return Outcome(result, "revision_requested", retry, feedback)

    # ---- calling a model

    async def ask(
        self,
        job: Job,
        task: dict,
        tree: Path,
        prompt: str,
        readonly: bool = True,
    ) -> Usage:
        """One call, within budget, with the opt-in API key fallback."""
        request = Request(
            role=self.role,
            prompt=prompt,
            tree=tree,
            auth=self.auth,
            revision=job.revision,
            readonly=readonly,
            timeout=self.budget["job_timeout_seconds"],
            max_cost_usd=await self.money_left(task),
            model=self.config.get("model", ""),
            kind=self.kind,
        )
        try:
            return await self.call(job, request)
        except RateLimited:
            if not self.may_use_api_key():
                raise
        log.warning("%s: subscription limit, using the API key", job.task_id)
        request.auth = "api_key"
        # The call that hit the limit may have cost something.
        task = await self.store.task(job.task_id)
        request.max_cost_usd = await self.money_left(task)
        return await self.call(job, request)

    async def call(self, job: Job, request: Request) -> Usage:
        """Run the model and count it, even if it fails."""
        failure = None
        try:
            usage = await self.provider.run(request)
        except (AgentError, RateLimited) as error:
            failure, usage = error, error.usage
        # A call refused outright by a rate limit is not a call.
        refused = isinstance(failure, RateLimited)
        if usage.tokens or usage.cost_usd or not refused:
            await self.store.record_call(
                job.task_id, self.model, usage.tokens, usage.cost_usd
            )
        if failure:
            raise failure
        return usage

    async def money_left(self, task: dict) -> float:
        """What this task may still spend. Raises if there is nothing."""
        left = self.budget["max_task_cost_usd"] - float(task.get("cost", 0))
        if left <= 0:
            raise OverBudget("task cost limit reached", final=True)
        cost, calls = await self.store.spent_today()
        too_much = cost >= self.budget["max_daily_cost_usd"]
        if too_much or calls >= self.budget["max_daily_model_calls"]:
            raise OverBudget("daily budget reached")
        return left

    def may_use_api_key(self) -> bool:
        if self.auth != "subscription":
            return False
        if not self.config.get("fallback_to_api_key"):
            return False
        key = API_KEY_ENV.get(self.model, "")
        return self.model == "mock" or bool(os.environ.get(key))

    # ---- helpers

    async def edit_prompt(self, task: dict) -> str:
        known = (
            task["description"],
            task.get("acceptance", ""),
            task.get("feedback", ""),
            await self.store.memory_context(),
        )
        if self.role in STAGES:
            return develop_prompt(*known)
        return edit_prompt(self.config["instructions"], *known)

    async def worktree(self, job: Job, task: dict, commit: str) -> Path:
        step = f"{job.task_id}-{job.stage}-{job.revision}"
        name = f"{step}-{self.attempt}"
        project = task.get("project", "")
        return await asyncio.to_thread(
            repo.add_worktree, self.settings, name, commit, project
        )

    def commit(self, job: Job, tree: Path) -> str:
        message = f"{job.task_id} {self.role} revision {job.revision}"
        repo.git(tree, "add", "-A")
        repo.git(tree, "commit", "-q", "--allow-empty", "-m", message)
        commit = repo.git(tree, "rev-parse", "HEAD")
        # Keep the commit reachable under a stable name.
        branch = f"task/{job.task_id}/r{job.revision}"
        repo.git(tree, "branch", "-f", branch, commit)
        return commit

    async def keep_facts(self, job: Job, answer: dict) -> None:
        facts = answer.get("facts")
        for fact in facts[:5] if isinstance(facts, list) else []:
            if not isinstance(fact, dict):
                continue
            name, value = fact.get("name"), fact.get("value")
            if name and value:
                await self.store.remember(str(name), str(value), job.task_id)


def pending(job: Job, task: dict, role: str) -> bool:
    """Whether a role has yet to see this revision."""
    other = job.model_copy(update={"stage": stage_of(role)})
    return other.stage != job.stage and done_field(other) not in task
