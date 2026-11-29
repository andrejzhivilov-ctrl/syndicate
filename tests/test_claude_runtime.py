"""Eva on Claude Code: the runner's command, the sessions and the switches (Andrii, 29.11.2026)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from src import claude_runtime, hermes_gateway, hermes_tools

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("claude_runner", ROOT / "deploy" / "claude" / "runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

TOKEN = "a" * 64


@pytest.fixture
def souls(tmp_path, monkeypatch):
    (tmp_path / "eva.md").write_text("soul of eva", encoding="utf-8")
    monkeypatch.setattr(runner, "SOULS", tmp_path)
    monkeypatch.setattr(runner, "LIVE_SOULS", tmp_path / "no-live-souls")


def _body(**extra):
    return {"agent": "eva", "prompt": "привіт", "tokens": {"eva": TOKEN}, "models": {"eva": "sonnet"}, **extra}


def test_eva_is_a_full_claude_code_with_her_own_rules(souls, tmp_path):
    """Andrii, 29.11.2026 (requirement changed): Eva codes, builds and tunes herself; no fixed subagents."""
    command, prompt = runner.build(_body(notes="урок", session="12345678-1234-1234-1234-123456789abc"), tmp_path)
    assert prompt == "привіт" and "привіт" not in command  # the prompt goes over stdin, never argv
    assert "--tools" not in command and "--allowedTools" not in command and "--agents" not in command
    assert command[command.index("--permission-mode") + 1] == "bypassPermissions" and "--resume" in command
    assert "--append-system-prompt-file" in command and "--system-prompt-file" not in command  # Claude Code's prompt stays
    assert "--strict-mcp-config" not in command  # connectors she adds herself load
    servers = json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(servers) == ["syndicate"] and servers["syndicate"]["url"].endswith("/hermes/eva/mcp")
    system = (tmp_path / "system.md").read_text(encoding="utf-8")
    assert "soul of eva" in system and "урок" in system
    assert "У main не пуш і PR не зливай" in system and "ніколи не друкуй" in system and "_Кошик_агентів" in system


@pytest.mark.parametrize("bad", [
    {"agent": "sam"}, {"agent": "root"}, {"prompt": "  "}, {"tokens": {"eva": "x; rm -rf /"}},
    {"models": {"eva": "--help"}}, {"session": "not-a-uuid; ls"},
])
def test_nothing_unchecked_reaches_the_command(souls, tmp_path, bad):
    with pytest.raises(ValueError):
        runner.build({**_body(), **bad}, tmp_path)


def test_the_soul_eva_tuned_wins(souls, tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    (live / "eva.md").write_text("Єва, як вона себе налаштувала", encoding="utf-8")
    monkeypatch.setattr(runner, "LIVE_SOULS", live)
    assert runner.soul("eva") == "Єва, як вона себе налаштувала"


def test_the_runner_hides_its_secrets_from_the_cli_and_names_a_limit(souls, monkeypatch):
    monkeypatch.setenv("RUNNER_TOKEN", "door")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid-key")
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, json.dumps({"result": "готово", "session_id": "s1"}), "")

    assert runner.turn(_body(), run)["response"] == "готово"
    assert "RUNNER_TOKEN" not in seen and "ANTHROPIC_API_KEY" not in seen  # a key would bill instead of the plan
    assert seen["GITHUB_TOKEN"] == "gh"  # her pushes
    limited = runner.read_output(json.dumps({"is_error": True, "result": "You've hit your limit"}), 1)
    assert limited["reason"] == "subscription_limit"
    assert runner.read_output("Not logged in · Please run /login", 1)["reason"] == "not_logged_in"
    assert runner.authorised("Bearer door", "door") and not runner.authorised("Bearer x", "door")
    assert not runner.authorised("Bearer ", "")


def test_the_workshop_is_cloned_once_and_the_token_never_reaches_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "WORKSPACE", tmp_path / "work" / "syndicate")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["git", "clone"]:
            (tmp_path / "work" / "syndicate" / ".git").mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert runner.prepare_workspace(run) == "no_github_token" and not calls
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh-token")
    assert runner.prepare_workspace(run) == "cloned"
    assert runner.prepare_workspace(run) == "ready"
    assert not any("secret-gh-token" in part for command in calls for part in command)
    assert runner.workdir() == str(tmp_path / "work" / "syndicate")


def test_the_switch_resumes_a_session_and_starts_over_when_it_is_lost(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EVA_CLAUDE_AGENTS", "eva, sam, tyler")
    monkeypatch.setattr(hermes_gateway, "_MASTER", {"key": "master"})
    assert claude_runtime.enabled() == ["eva"] and "eva" in hermes_gateway.enabled_agents()
    sent = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        assert request.headers["Authorization"] == f"Bearer {hermes_gateway.agent_token('claude-runner')}"
        if len(sent) == 2:
            return httpx.Response(200, json={"status": "unavailable", "reason": "session_not_found"})
        return httpx.Response(200, json={"status": "ok", "response": "так", "session_id": f"id-{len(sent)}"})

    transport = httpx.MockTransport(handle)
    first = asyncio.run(hermes_gateway.hermes_chat("eva", "Мій номер +380501234567", "1", transport=transport))
    assert first["runtime"] == "claude" and first["status"] == "completed"
    assert "+380501234567" not in sent[0]["prompt"] and list(sent[0]["tokens"]) == ["eva"]
    assert sent[0]["session"] is None and sent[0]["models"]["eva"] == "sonnet"
    assert sent[0]["timeout"] == claude_runtime.AGENT_TIMEOUT_S["eva"] <= runner.MAX_TIMEOUT_S  # time to build
    asyncio.run(hermes_gateway.hermes_chat("eva", "ще", "1", transport=transport))
    assert [b["session"] for b in sent[1:]] == ["id-1", None]  # resumed, lost, started again


def test_an_old_or_long_session_is_not_resumed_and_failures_are_said_in_words(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    claude_runtime.remember("eva", "s1", None, now=1000.0)
    assert claude_runtime.session_for("eva", now=1100.0) == "s1"
    assert claude_runtime.session_for("eva", now=1000.0 + claude_runtime.SESSION_MAX_AGE_S + 1) is None
    down = asyncio.run(claude_runtime.chat("eva", "x", "", {"eva": TOKEN}, "t",
                                           transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert down["status"] == "unavailable" and down["reason"] == "unreachable" and "не відповідає" in down["response"]


def test_eva_has_the_drive_and_the_second_brain_but_no_money_tools():
    listed = [tool["name"] for tool in hermes_gateway._tools("eva")]
    assert {"obsidian_search", "note_write", "drive_save", "video_digest"} <= set(listed)
    assert not {"paper_trade"} & set(hermes_tools.granted("eva"))


def test_eva_free_text_reaches_claude_only_when_switched_over():
    source = (ROOT / "src" / "orchestrator.py").read_text(encoding="utf-8")
    assert 'own_path = agent_id == "eva" and (text is None or "eva" not in claude_runtime.enabled())' in source


def test_only_the_named_bots_answer_and_alice_keeps_the_alerts(monkeypatch):
    import deploy.runtime.agent_runner as agent_runner

    monkeypatch.delenv("EVA_TELEGRAM_AGENTS", raising=False)
    assert not agent_runner.switched_off("sam")  # unset: every bot, as before
    monkeypatch.setenv("EVA_TELEGRAM_AGENTS", "eva")
    assert agent_runner.switched_off("sam") and agent_runner.switched_off("trainer")
    assert not agent_runner.switched_off("eva") and not agent_runner.switched_off("alice")
