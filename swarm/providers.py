"""Model providers. Each runs one agent and reports its answer and usage.

CLI adapters get no shell tool where the CLI allows that: they edit files, and
the swarm runs the checks and makes the commit.
"""

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .config import agent_env, check_provider
from .processes import kill_group

FIX = '''from decimal import ROUND_HALF_UP, Decimal


def line_total(unit_price: str, quantity: int) -> float:
    """Return the line total rounded to cents, halves rounding up."""
    total = Decimal(unit_price) * quantity
    return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
'''
LIMIT_WORDS = re.compile(
    r"rate.?limit|(usage|session|weekly) limit|hit your\b.{0,40}\blimit"
    r"|out of (extra usage|usage credits)|quota|\b429\b|overloaded",
    re.IGNORECASE,
)
RETRY_AFTER = 300.0


@dataclass
class Usage:
    tokens: int = 0
    cost_usd: float | None = None
    text: str = ""


class RateLimited(Exception):
    """Try again later. The work before the limit may have cost something."""

    def __init__(self, retry_after: float, usage: Usage | None = None):
        super().__init__(f"rate limited for {retry_after}s")
        self.retry_after, self.usage = retry_after, usage or Usage()


class AgentError(Exception):
    """A failed run. It may still have cost something."""

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()


@dataclass
class Request:
    role: str
    prompt: str
    tree: Path
    auth: str
    revision: int = 0
    readonly: bool = False
    timeout: float = 900
    max_cost_usd: float | None = None
    model: str = ""  # empty: the CLI's default
    kind: str = "edit"  # triage, edit or verdict

    def model_flag(self) -> list[str]:
        return ["--model", self.model] if self.model else []


def setting(name: str, default: str = "") -> str:
    return os.environ.get(f"SWARM_MOCK_{name}", default)


class MockProvider:
    """Applies a canned answer. SWARM_MOCK_* variables simulate trouble."""

    def __init__(self):
        self.rate_limits = int(setting("RATE_LIMIT", "0"))

    async def run(self, request: Request) -> Usage:
        await asyncio.sleep(float(setting("DELAY", "0")))
        if self.rate_limits and request.auth != "api_key":
            self.rate_limits -= 1
            raise RateLimited(float(setting("RETRY_AFTER", "5")))
        answers = {"triage": self.triage, "verdict": self.approve}
        text = answers.get(request.kind, self.edit)(request)
        cost = float(setting("COST")) if setting("COST") else None
        if setting("FAIL"):
            raise AgentError("simulated failure", Usage(cost_usd=cost))
        return Usage(len(request.prompt.split()), cost, text)

    def triage(self, request: Request) -> str:
        fact = {"name": "money-rounding", "value": "Use Decimal for money."}
        answer = {
            "acceptance": "Halves round up; existing tests pass.",
            "next": setting("ROUTE", "developer"),
            "security_review": bool(setting("SECURITY")),
            "facts": [fact],
        }
        return json.dumps(answer)

    def approve(self, request: Request) -> str:
        return json.dumps({"approve": True, "reason": "No new inputs or I/O."})

    def edit(self, request: Request) -> str:
        target = request.tree / "invoice.py"
        if request.revision == 0 and setting("BAD_FIRST"):
            comment = "\n# first attempt: no real fix\n"
            target.write_text(target.read_text() + comment)
        elif target.exists():
            target.write_text(FIX)
        return ""


def _tokens(usage: dict) -> int:
    return sum(
        v
        for k, v in usage.items()
        if k in ("input_tokens", "output_tokens") and v
    )


class CLIProvider:
    name = ""

    def command(self, request: Request) -> list[str]:
        raise NotImplementedError

    def parse(self, out: str) -> tuple[Usage, str | None]:
        """Return usage and, if the CLI reported a failure, the error text."""
        raise NotImplementedError

    async def run(self, request: Request) -> Usage:
        code, out, err = await self.execute(request)
        try:
            usage, error = self.parse(out)
        except (ValueError, KeyError, TypeError, AttributeError):
            usage, error = Usage(), f"unreadable output: {out[-300:]}"
        if not code and not error:
            return usage
        message = f"{error or ''} {err[-800:]}".strip()
        if LIMIT_WORDS.search(message):
            raise RateLimited(RETRY_AFTER, usage)
        summary = f"{self.name} failed ({code}): {message[-500:]}"
        raise AgentError(summary, usage)

    async def execute(self, request: Request) -> tuple[int, str, str]:
        """Run the CLI. Returns its exit code, output and errors."""
        process = await asyncio.create_subprocess_exec(
            *self.command(request),
            cwd=request.tree,
            env=agent_env(request.role, request.auth),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            streams = await asyncio.wait_for(
                process.communicate(), request.timeout
            )
        except TimeoutError:
            late = f"{self.name} exceeded {request.timeout:g}s"
            raise AgentError(late) from None
        finally:
            # Also on cancellation, and for anything the CLI left running.
            kill_group(process.pid)
            if process.returncode is None:
                await process.wait()
        out, err = (stream.decode(errors="replace") for stream in streams)
        return process.returncode, out, err


class Claude(CLIProvider):
    name = "claude"

    def command(self, request):
        tools, mode = "Read,Glob,Grep", "default"
        if not request.readonly:
            tools, mode = f"{tools},Edit,Write", "acceptEdits"
        command = [
            "claude", "-p", request.prompt, "--output-format", "json",
            "--permission-mode", mode, "--tools", tools,
            "--strict-mcp-config", "--setting-sources", "",
            *request.model_flag(),
        ]  # fmt: skip
        if request.max_cost_usd:
            cap = max(request.max_cost_usd, 0.01)
            command += ["--max-budget-usd", f"{cap:.2f}"]
        return command

    def parse(self, out):
        data = json.loads(out)
        text = data.get("result") or ""
        tokens = _tokens(data.get("usage", {}))
        usage = Usage(tokens, data.get("total_cost_usd"), text)
        failed = data.get("is_error")
        return usage, (text or data.get("subtype", "error")) if failed else None


class Codex(CLIProvider):
    name = "codex"

    def command(self, request):
        return [
            "codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
            "--skip-git-repo-check", *request.model_flag(),
            "--sandbox", "read-only" if request.readonly else "workspace-write",
            "-C", str(request.tree), "--", request.prompt,
        ]  # fmt: skip

    def parse(self, out):
        usage, error = Usage(), None
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            kind, item = event.get("type"), event.get("item", {})
            if kind == "item.completed":
                if item.get("type") == "agent_message":
                    usage.text = item.get("text", "")
            elif kind == "turn.completed":
                usage.tokens += _tokens(event.get("usage", {}))
            elif kind == "turn.failed":
                error = event.get("error", {}).get("message", "turn failed")
        return usage, error


class Gemini(CLIProvider):
    name = "gemini"

    def command(self, request):
        mode = "default" if request.readonly else "auto_edit"
        return ["gemini", "--approval-mode", mode, "--output-format", "json",
                *request.model_flag(), request.prompt]  # fmt: skip

    def parse(self, out):
        data = json.loads(out[out.index("{") :])
        models = data.get("stats", {}).get("models", {}).values()
        tokens = sum(m.get("tokens", {}).get("total", 0) for m in models)
        error = data.get("error")
        usage = Usage(tokens, None, data.get("response") or "")
        return usage, str(error) if error else None


class Grok(CLIProvider):
    name = "grok"

    def command(self, request):
        mode = "plan" if request.readonly else "acceptEdits"
        command = ["grok", "-p", request.prompt, "--output-format", "json"]
        return [*command, "--permission-mode", mode, *request.model_flag()]

    def parse(self, out):
        data = json.loads(out[out.index("{") :])
        answers = (data.get(name) for name in ("result", "text", "response"))
        text = next(filter(None, answers), "")
        tokens = _tokens(data.get("usage", {}))
        usage = Usage(tokens, data.get("total_cost_usd"), text)
        error = data.get("error") or (data.get("is_error") and text)
        return usage, str(error) if error else None


ADAPTERS = {c.name: c for c in (Claude, Codex, Gemini, Grok)}


def make_provider(name: str, auth: str):
    if problem := check_provider(name, auth):
        raise SystemExit(f"provider {name}: {problem}")
    return MockProvider() if name == "mock" else ADAPTERS[name]()
