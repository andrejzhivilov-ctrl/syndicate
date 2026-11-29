"""The agents on Claude Code: the runner's command, the sessions and the switch (Andrii, 29.11.2026)."""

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
TEAM = ("eva", "trainer", "fin", "sam", "kira", "marshal")


@pytest.fixture
def souls(tmp_path, monkeypatch):
    for name in TEAM:
        (tmp_path / f"{name}.md").write_text(f"soul of {name}", encoding="utf-8")
    monkeypatch.setattr(runner, "SOULS", tmp_path)
    monkeypatch.setattr(runner, "LIVE_SOULS", tmp_path / "no-live-souls")


def _body(agent, names, **extra):
    return {"agent": agent, "prompt": "привіт", "tokens": {n: TOKEN for n in names},
            "models": {n: "haiku" for n in names}, **extra}


def test_one_agent_gets_only_its_own_gateway_and_no_built_in_tools(souls, tmp_path):
    command, prompt = runner.build(_body("sam", ["sam"], notes="урок"), tmp_path)
    assert prompt == "привіт" and "привіт" not in command  # the prompt goes over stdin, never argv
    assert command[command.index("--tools") + 1] == "" and "--strict-mcp-config" in command
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--allowedTools") + 1:] == ["mcp__syndicate__*"]
    servers = json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(servers) == ["syndicate"] and servers["syndicate"]["url"].endswith("/hermes/sam/mcp")
    system = (tmp_path / "system.md").read_text(encoding="utf-8")
    assert "soul of sam" in system and "урок" in system and "--agents" not in command
    assert not any(flag in command for flag in ("--dangerously-skip-permissions", "--bare"))


def test_eva_is_a_full_claude_code_and_her_subagents_keep_only_their_gateway(souls, tmp_path):
    """Andrii, 29.11.2026 (requirement changed): Eva codes, builds and tunes her team herself."""
    command, _ = runner.build(_body("eva", TEAM, session="12345678-1234-1234-1234-123456789abc"), tmp_path)
    assert "--tools" not in command and "--allowedTools" not in command and "--resume" in command
    assert command[command.index("--permission-mode") + 1] == "bypassPermissions"
    assert "--append-system-prompt-file" in command and "--system-prompt-file" not in command  # Claude Code's own prompt stays
    assert "--strict-mcp-config" not in command  # connectors she adds herself load
    system = (tmp_path / "system.md").read_text(encoding="utf-8")
    assert "У main не пуш і PR не зливай" in system and "ніколи не друкуй" in system
    team = json.loads((tmp_path / "agents.json").read_text(encoding="utf-8"))
    assert sorted(team) == ["fin", "kira", "marshal", "sam", "trainer"]
    sam = team["sam"]
    assert sam["tools"] == ["mcp__syndicate_sam__*"] and "Термінала" in sam["prompt"]
    assert sam["mcpServers"][0]["syndicate_sam"]["url"].endswith("/hermes/sam/mcp")


def test_a_soul_eva_tuned_wins_and_only_eva_gets_the_github_token(souls, tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    (live / "sam.md").write_text("Сем, налаштований Євою", encoding="utf-8")
    monkeypatch.setattr(runner, "LIVE_SOULS", live)
    assert runner.soul("sam") == "Сем, налаштований Євою" and runner.soul("fin") == "soul of fin"
    monkeypatch.setenv("GITHUB_TOKEN", "gh")
    monkeypatch.setenv("RUNNER_TOKEN", "door")
    assert runner.environment("eva")["GITHUB_TOKEN"] == "gh" and "RUNNER_TOKEN" not in runner.environment("eva")
    sam = runner.environment("sam")
    assert "GITHUB_TOKEN" not in sam and sam["CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS"] == "1"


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
    assert runner.workdir("eva", "/tmp/x") == str(tmp_path / "work" / "syndicate")
    assert runner.workdir("sam", "/tmp/x") != runner.workdir("eva", "/tmp/x")


def test_eva_gets_time_for_engineering_work(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    seen = []

    def handle(request):
        seen.append(json.loads(request.content)["timeout"])
        return httpx.Response(200, json={"status": "ok", "response": "так", "session_id": "s"})

    asyncio.run(claude_runtime.chat("eva", "x", "", {n: TOKEN for n in TEAM}, "t", transport=httpx.MockTransport(handle)))
    asyncio.run(claude_runtime.chat("sam", "x", "", {"sam": TOKEN}, "t", transport=httpx.MockTransport(handle)))
    assert seen == [claude_runtime.AGENT_TIMEOUT_S["eva"], claude_runtime.CHAT_TIMEOUT_S]
    assert claude_runtime.AGENT_TIMEOUT_S["eva"] <= runner.MAX_TIMEOUT_S


@pytest.mark.parametrize("bad", [
    {"agent": "root"}, {"prompt": "  "}, {"tokens": {"sam": "x; rm -rf /"}}, {"models": {"sam": "--help"}},
    {"session": "not-a-uuid; ls"},
])
def test_nothing_unchecked_reaches_the_command(souls, tmp_path, bad):
    with pytest.raises(ValueError):
        runner.build({**_body("sam", ["sam"]), **bad}, tmp_path)


def test_the_runner_hides_its_secrets_from_the_cli_and_names_a_limit(souls, monkeypatch):
    monkeypatch.setenv("RUNNER_TOKEN", "door")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid-key")
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs["env"])
        return subprocess.CompletedProcess(command, 0, json.dumps({"result": "готово", "session_id": "s1"}), "")

    assert runner.turn(_body("sam", ["sam"]), run)["response"] == "готово"
    assert "RUNNER_TOKEN" not in seen and "ANTHROPIC_API_KEY" not in seen  # a key would bill instead of the plan
    limited = runner.read_output(json.dumps({"is_error": True, "result": "You've hit your limit"}), 1)
    assert limited["reason"] == "subscription_limit"
    assert runner.read_output("Not logged in · Please run /login", 1)["reason"] == "not_logged_in"
    assert runner.authorised("Bearer door", "door") and not runner.authorised("Bearer x", "door")
    assert not runner.authorised("Bearer ", "")


def test_the_switch_resumes_a_session_and_starts_over_when_it_is_lost(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EVA_CLAUDE_AGENTS", "eva, sam, tyler")
    monkeypatch.setattr(hermes_gateway, "_MASTER", {"key": "master"})
    assert claude_runtime.enabled() == ["eva", "sam"] and "eva" in hermes_gateway.enabled_agents()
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
    assert "+380501234567" not in sent[0]["prompt"] and sorted(sent[0]["tokens"]) == sorted(TEAM)
    assert sent[0]["session"] is None and sent[0]["models"]["eva"] == "sonnet"
    asyncio.run(hermes_gateway.hermes_chat("eva", "ще", "1", transport=transport))
    assert [b["session"] for b in sent[1:]] == ["id-1", None]  # resumed, lost, started again


def test_an_old_or_long_session_is_not_resumed_and_failures_are_said_in_words(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    claude_runtime.remember("sam", "s1", None, now=1000.0)
    assert claude_runtime.session_for("sam", now=1100.0) == "s1"
    assert claude_runtime.session_for("sam", now=1000.0 + claude_runtime.SESSION_MAX_AGE_S + 1) is None
    down = asyncio.run(claude_runtime.chat("sam", "x", "", {"sam": TOKEN}, "t",
                                           transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert down["status"] == "unavailable" and down["reason"] == "unreachable" and "не відповідає" in down["response"]


def test_new_agents_get_gateway_tools_and_no_empty_action_tool():
    for name in ("eva", "fin", "kira", "marshal"):
        listed = [tool["name"] for tool in hermes_gateway._tools(name)]
        assert "obsidian_search" in listed and "note_write" in listed and "agent_action" not in listed, name
        assert name in hermes_tools.NOTE_DIRS
        assert not {"paper_trade", "drive_save"} & set(hermes_tools.granted(name))
    assert "agent_action" in [tool["name"] for tool in hermes_gateway._tools("sam")]


def test_eva_free_text_reaches_claude_only_when_switched_over():
    source = (ROOT / "src" / "orchestrator.py").read_text(encoding="utf-8")
    assert 'own_path = agent_id == "eva" and (text is None or "eva" not in claude_runtime.enabled())' in source


def test_subagent_reports_come_through_eva_and_a_spent_limit_sends_nothing(tmp_path, monkeypatch):
    from src import agent_jobs

    monkeypatch.setenv("EVA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EVA_CLAUDE_AGENTS", "eva,sam")
    sent = []

    class Gateway:
        async def owner_user_id(self):
            return "1"

        async def send(self, agent, owner, text):
            sent.append((agent, text))
            return True

    answers = iter([{"status": "completed", "runtime": "claude", "response": "Звіт"},
                    {"status": "unavailable", "runtime": "claude", "reason": "subscription_limit", "response": "Не можу"}])

    async def chat(*args, **kwargs):
        return next(answers)

    monkeypatch.setattr(hermes_gateway, "hermes_chat", chat)
    assert asyncio.run(agent_jobs.handle("sam", {"kind": "report", "text": "t"}, Gateway()))["sent"]
    assert sent == [("eva", "Сем:\nЗвіт")]
    limited = asyncio.run(agent_jobs.handle("sam", {"kind": "report", "text": "t"}, Gateway()))
    assert limited["reason"] == "subscription_limit" and len(sent) == 1
