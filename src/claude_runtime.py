"""Agents answered by Claude Code instead of Hermes (Andrii, 29.11.2026).

syndicate-agent keeps everything it kept for Hermes: the screen, PII masking (here for the prompt, in the
gateway for every tool result), the journal and the per-agent gateway tokens. Only the model turn moves to
the claude-runner container (deploy/claude), which runs on Andrii's subscription. One session per agent is
resumed until it is a day old or has had MAX_TURNS answers, so context never grows without bound.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import structlog

from src.data_paths import ensure_dir
from src.model_registry import model_for

logger = structlog.get_logger(__name__)

#: agent -> model registry key. Haiku for the everyday ones (token economy), Sonnet where judgement matters.
MODEL_KEYS = {"eva": "CLI_SONNET", "trainer": "CLI_HAIKU", "fin": "CLI_HAIKU", "sam": "CLI_SONNET",
              "kira": "CLI_HAIKU", "marshal": "CLI_SONNET"}
SUBAGENTS = {"eva": ("trainer", "fin", "sam", "kira", "marshal")}
SESSION_MAX_AGE_S = 24 * 3600
SESSION_MAX_TURNS = 30
CHAT_TIMEOUT_S = 240
#: Eva codes and builds in her workshop (deploy/claude/runner.py): a task may take most of an hour.
AGENT_TIMEOUT_S = {"eva": 3000}
REASONS = {"subscription_limit": "вичерпано ліміт підписки Claude, спробуй пізніше",
           "not_logged_in": "запускач не залогінений у Claude (потрібен setup-token)",
           "timeout": "відповідь не вклалася в час", "unreachable": "запускач Claude не відповідає"}


def enabled() -> List[str]:
    named = {part.strip() for part in os.environ.get("EVA_CLAUDE_AGENTS", "").split(",")}
    return sorted(named & MODEL_KEYS.keys())


def _sessions_path() -> Path:
    return ensure_dir("claude_sessions") / "sessions.json"


def _sessions() -> Dict[str, Any]:
    try:
        return json.loads(_sessions_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def session_for(agent: str, now: Optional[float] = None) -> Optional[str]:
    saved = _sessions().get(agent) or {}
    fresh = (now or time.time()) - float(saved.get("started", 0)) < SESSION_MAX_AGE_S
    return saved.get("id") if fresh and int(saved.get("turns", 0)) < SESSION_MAX_TURNS else None


def remember(agent: str, session: Optional[str], resumed: Optional[str], now: Optional[float] = None) -> None:
    book = _sessions()
    before = book.get(agent) or {}
    if session:
        book[agent] = {"id": session, "started": before.get("started") if resumed else (now or time.time()),
                       "turns": int(before.get("turns", 0)) + 1 if resumed else 1}
    else:
        book.pop(agent, None)
    _sessions_path().write_text(json.dumps(book), encoding="utf-8")


async def _post(body: Dict[str, Any], token: str, timeout_s: float, transport: Any) -> Dict[str, Any]:
    url = os.environ.get("CLAUDE_RUNNER_URL", "http://claude-runner:8700")
    try:
        async with httpx.AsyncClient(timeout=timeout_s + 15, transport=transport) as client:
            response = await client.post(f"{url}/turn", json=body, headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("claude_runner_failed", error_type=type(exc).__name__)
        return {"status": "unavailable", "reason": "unreachable"}


async def chat(agent: str, prompt: str, notes: str, tokens: Dict[str, str], runner_token: str, *,
               timeout_s: float = CHAT_TIMEOUT_S, transport: Any = None) -> Dict[str, Any]:
    """One turn. A lost session starts a new one once; every failure is told to Andrii in words."""
    names = (agent, *SUBAGENTS.get(agent, ()))
    timeout_s = max(timeout_s, AGENT_TIMEOUT_S.get(agent, 0))
    resumed = session_for(agent)
    body = {"agent": agent, "prompt": prompt, "notes": notes, "session": resumed, "timeout": int(timeout_s),
            "tokens": {n: tokens[n] for n in names}, "models": {n: model_for(MODEL_KEYS[n]) for n in names}}
    result = await _post(body, runner_token, timeout_s, transport)
    if resumed and result.get("reason") == "session_not_found":
        remember(agent, None, None)
        resumed = None
        result = await _post({**body, "session": None}, runner_token, timeout_s, transport)
    if result.get("status") == "ok":
        remember(agent, result.get("session_id"), resumed)
        logger.info("claude_turn", agent=agent, turns=result.get("turns"))
        return {"agent": agent, "status": "completed", "mode": "chat", "runtime": "claude",
                "response": result["response"]}
    reason = str(result.get("reason") or "claude_failed")
    logger.warning("claude_turn_unavailable", agent=agent, reason=reason)
    return {"agent": agent, "status": "unavailable", "mode": "chat", "runtime": "claude", "reason": reason,
            "response": f"Не можу відповісти: {REASONS.get(reason, reason)}."}
