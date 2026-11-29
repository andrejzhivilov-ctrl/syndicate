"""Print the runner's line of /etc/syndicate/claude-runner.env: python -m src.claude_token

Derived from the master key in Vault, so nothing new is stored there; the output is never logged.
"""
from __future__ import annotations

import asyncio
import sys

import structlog

from src.hermes_gateway import agent_token
from src.hermes_token import _master


def main() -> int:
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))
    print(f"RUNNER_TOKEN={agent_token('claude-runner', asyncio.run(_master()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
