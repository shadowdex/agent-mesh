"""Model providers. Each runs one agent in a worktree and reports text and usage.

CLI adapters get no shell tool where the CLI allows that: they edit files, and the
swarm runs the checks and makes the commit.
"""

import asyncio
import json
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path

from .config import agent_env, check_provider

FIX = '''from decimal import ROUND_HALF_UP, Decimal


def line_total(unit_price: str, quantity: int) -> float:
    """Return the line total rounded to cents, halves rounding up."""
    total = Decimal(unit_price) * quantity
    return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
'''
LIMIT_WORDS = re.compile(r"rate.?limit|usage limit|session limit|quota|\b429\b|overloaded", re.IGNORECASE)
RETRY_AFTER = 300.0


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited for {retry_after}s")
        self.retry_after = retry_after


class AgentError(Exception):
    pass


@dataclass
class Usage:
    tokens: int = 0
    cost_usd: float | None = None
    text: str = ""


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


class MockProvider:
    """Applies a canned answer. SWARM_MOCK_* variables simulate trouble."""

    def __init__(self):
        self.rate_limits = int(os.environ.get("SWARM_MOCK_RATE_LIMIT", "0"))

    async def run(self, request: Request) -> Usage:
        await asyncio.sleep(float(os.environ.get("SWARM_MOCK_DELAY", "0")))
        if self.rate_limits and request.auth != "api_key":
            self.rate_limits -= 1
            raise RateLimited(float(os.environ.get("SWARM_MOCK_RETRY_AFTER", "5")))
        cost = os.environ.get("SWARM_MOCK_COST")
        usage = Usage(tokens=len(request.prompt.split()), cost_usd=float(cost) if cost else None)
        if request.role == "triage":
            usage.text = json.dumps(
                {
                    "acceptance": "Halves round up; existing tests pass.",
                    "next": "developer",
                    "security_review": bool(os.environ.get("SWARM_MOCK_SECURITY")),
                    "facts": [{"name": "money-rounding", "value": "Use Decimal for money."}],
                }
            )
        elif request.role == "security_reviewer":
            usage.text = json.dumps({"approve": True, "reason": "No new inputs or I/O."})
        else:
            target = request.tree / "invoice.py"
            if request.revision == 0 and os.environ.get("SWARM_MOCK_BAD_FIRST"):
                target.write_text(target.read_text() + "\n# first attempt: no real fix\n")
            elif target.exists():
                target.write_text(FIX)
        return usage


def _tokens(usage: dict) -> int:
    return sum(v for k, v in usage.items() if k in ("input_tokens", "output_tokens") and v)


class CLIProvider:
    name = ""

    def command(self, request: Request) -> list[str]:
        raise NotImplementedError

    def parse(self, out: str) -> tuple[Usage, str | None]:
        """Return usage and, if the CLI reported a failure, the error text."""
        raise NotImplementedError

    async def run(self, request: Request) -> Usage:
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
            out, err = await asyncio.wait_for(process.communicate(), request.timeout)
        except TimeoutError:
            raise AgentError(f"{self.name} exceeded {request.timeout:g}s") from None
        finally:
            if process.returncode is None:  # also on cancellation
                os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
        out, err = out.decode(errors="replace"), err.decode(errors="replace")
        try:
            usage, error = self.parse(out)
        except (ValueError, KeyError, TypeError, AttributeError):
            usage, error = Usage(), f"unreadable output: {out[-300:]}"
        if process.returncode or error:
            message = f"{error or ''} {err[-800:]}".strip()
            if LIMIT_WORDS.search(message):
                raise RateLimited(RETRY_AFTER)
            raise AgentError(f"{self.name} failed ({process.returncode}): {message[-500:]}")
        return usage


class Claude(CLIProvider):
    name = "claude"

    def command(self, request):
        tools = "Read,Glob,Grep" if request.readonly else "Read,Glob,Grep,Edit,Write"
        command = [
            "claude", "-p", request.prompt, "--output-format", "json",
            "--permission-mode", "default" if request.readonly else "acceptEdits",
            "--tools", tools, "--strict-mcp-config", "--setting-sources", "",
        ]  # fmt: skip
        if request.max_cost_usd:
            command += ["--max-budget-usd", f"{request.max_cost_usd:g}"]
        return command

    def parse(self, out):
        data = json.loads(out)
        text = data.get("result", "")
        usage = Usage(_tokens(data.get("usage", {})), data.get("total_cost_usd"), text)
        return usage, (text or data.get("subtype", "error")) if data.get("is_error") else None


class Codex(CLIProvider):
    name = "codex"

    def command(self, request):
        return [
            "codex", "exec", "--json", "--ephemeral", "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox", "read-only" if request.readonly else "workspace-write",
            "-C", str(request.tree), "--", request.prompt,
        ]  # fmt: skip

    def parse(self, out):
        usage, error = Usage(), None
        for line in out.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            item = event.get("item", {})
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                usage.text = item.get("text", "")
            elif event.get("type") == "turn.completed":
                usage.tokens += _tokens(event.get("usage", {}))
            elif event.get("type") == "turn.failed":
                error = event.get("error", {}).get("message", "turn failed")
        return usage, error


class Gemini(CLIProvider):
    name = "gemini"

    def command(self, request):
        mode = "default" if request.readonly else "auto_edit"
        return ["gemini", "--approval-mode", mode, "--output-format", "json", request.prompt]

    def parse(self, out):
        data = json.loads(out[out.index("{") :])
        models = data.get("stats", {}).get("models", {}).values()
        tokens = sum(m.get("tokens", {}).get("total", 0) for m in models)
        error = data.get("error")
        return Usage(tokens, None, data.get("response", "")), str(error) if error else None


class Grok(CLIProvider):
    name = "grok"

    def command(self, request):
        mode = "plan" if request.readonly else "acceptEdits"
        return ["grok", "-p", request.prompt, "--output-format", "json", "--permission-mode", mode]

    def parse(self, out):
        data = json.loads(out[out.index("{") :])
        text = data.get("result") or data.get("text") or data.get("response") or ""
        usage = Usage(_tokens(data.get("usage", {})), data.get("total_cost_usd"), text)
        error = data.get("error") or (data.get("is_error") and text)
        return usage, str(error) if error else None


ADAPTERS = {c.name: c for c in (Claude, Codex, Gemini, Grok)}


def make_provider(name: str, auth: str):
    if problem := check_provider(name, auth):
        raise SystemExit(f"provider {name}: {problem}")
    return MockProvider() if name == "mock" else ADAPTERS[name]()
