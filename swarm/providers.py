"""Model providers. Each one edits files in a worktree and reports usage."""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from .config import check_provider

FIX = '''from decimal import ROUND_HALF_UP, Decimal


def line_total(unit_price: str, quantity: int) -> float:
    """Return the line total rounded to cents, halves rounding up."""
    total = Decimal(unit_price) * quantity
    return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
'''


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited for {retry_after}s")
        self.retry_after = retry_after


@dataclass
class Usage:
    tokens: int = 0
    cost_usd: float | None = None


class MockProvider:
    """Applies a canned fix. SWARM_MOCK_* variables simulate trouble."""

    def __init__(self):
        self.rate_limits = int(os.environ.get("SWARM_MOCK_RATE_LIMIT", "0"))

    async def run_agent(self, worktree: Path, description: str, revision: int) -> Usage:
        await asyncio.sleep(float(os.environ.get("SWARM_MOCK_DELAY", "0")))
        if self.rate_limits:
            self.rate_limits -= 1
            raise RateLimited(float(os.environ.get("SWARM_MOCK_RETRY_AFTER", "5")))
        target = worktree / "invoice.py"
        if revision == 0 and os.environ.get("SWARM_MOCK_BAD_FIRST"):
            target.write_text(target.read_text() + "\n# first attempt: no real fix\n")
        else:
            target.write_text(FIX)
        return Usage(tokens=len(description.split()) + len(FIX.split()))


def make_provider(name: str, auth: str):
    problem = check_provider(name, auth)
    if problem:
        raise SystemExit(f"provider {name}: {problem}")
    if name != "mock":
        raise SystemExit(f"provider {name}: adapter not implemented yet, use 'mock'")
    return MockProvider()
