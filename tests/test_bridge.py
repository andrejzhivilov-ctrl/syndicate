"""Eva's bridge: what reaches Claude Code, what Andrii gets back, and what is kept (29.11.2026)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("eva_bridge", ROOT / "eva" / "bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "HOME", tmp_path)
    monkeypatch.setattr(bridge, "STATE_DIR", tmp_path / "eva")
    monkeypatch.setattr(bridge, "WORKSPACE", tmp_path / "work" / "syndicate")
    monkeypatch.setattr(bridge, "OBSIDIAN", tmp_path / "obsidian")
    monkeypatch.setattr(bridge, "PROMPTS", ROOT / "eva")
    monkeypatch.setattr(bridge, "SEED_SKILLS", tmp_path / "seed")
    monkeypatch.setattr(bridge, "SSH_KEY", tmp_path / "no-key")
    return tmp_path


def test_claude_code_keeps_its_own_prompt_and_gets_her_rules_and_soul(home):
    line = bridge.command("sonnet", home / "p.md", "12345678-1234-1234-1234-123456789abc")
    assert line[line.index("--permission-mode") + 1] == "bypassPermissions" and "--resume" in line
    assert "--append-system-prompt-file" in line and "--system-prompt-file" not in line
    assert not {"--tools", "--strict-mcp-config", "--allowedTools"} & set(line)  # all of Claude Code, her connectors
    prompt = bridge.system_prompt()
    assert "Ти — Єва" in prompt and "У `main` не пуш і PR не зливай" in prompt and "{WORKSPACE}" not in prompt
    with pytest.raises(ValueError):
        bridge.command("--help", home / "p.md", None)
    with pytest.raises(ValueError):
        bridge.command("sonnet", home / "p.md", "x; rm -rf /")


def test_the_soul_she_tuned_wins(home):
    (home / "eva").mkdir()
    (home / "eva" / "soul.md").write_text("Єва, як вона себе налаштувала", encoding="utf-8")
    prompt = bridge.system_prompt()
    assert "як вона себе налаштувала" in prompt and "Правила Єви" in prompt  # the rules stay hers to read, not edit


def test_a_paid_key_never_reaches_the_cli(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "paid")
    assert "ANTHROPIC_API_KEY" not in bridge.environment()  # it would bill instead of the subscription


def test_a_limit_and_a_lost_login_are_named():
    limited = bridge.read_output(json.dumps({"is_error": True, "result": "You've hit your limit"}), 1)
    assert limited["reason"] == "subscription_limit"
    assert bridge.read_output("Not logged in · Please run /login", 1)["reason"] == "not_logged_in"
    ok = bridge.read_output(json.dumps({"result": "готово", "session_id": "s"}), 0)
    assert ok == {"status": "ok", "response": "готово", "session_id": "s"}
    assert bridge.read_output(json.dumps({"result": ""}), 0)["status"] == "unavailable"  # empty is not an answer


class _Claude:
    def __init__(self, results):
        self.results, self.calls = list(results), []

    def turn(self, prompt, model, session):
        self.calls.append((model, session))
        return self.results.pop(0)


def test_a_session_is_resumed_then_started_again_when_lost_or_old(home):
    state = {"model": "haiku"}
    claude = _Claude([{"status": "ok", "response": "так", "session_id": "11111111-1111-1111-1111-111111111111"},
                      {"status": "unavailable", "reason": "session_not_found"},
                      {"status": "ok", "response": "ще", "session_id": "22222222-2222-2222-2222-222222222222"}])
    assert bridge.answer(claude, state, "привіт", now=1000.0) == "так"
    assert bridge.answer(claude, state, "ще", now=1100.0) == "ще"
    assert claude.calls == [("haiku", None), ("haiku", "11111111-1111-1111-1111-111111111111"), ("haiku", None)]
    assert bridge.session_to_resume(state, 1100.0 + bridge.SESSION_MAX_AGE_S) is None  # a day old: fresh start
    state["turns"] = bridge.SESSION_MAX_TURNS
    assert bridge.session_to_resume(state, 1200.0) is None  # too long: fresh start saves the limits


def test_a_failure_is_said_in_words():
    reply = bridge.answer(_Claude([{"status": "unavailable", "reason": "subscription_limit"}]), {}, "x")
    assert reply.startswith("Не можу відповісти") and "ліміт" in reply


def test_commands_need_no_model_turn(home):
    state, claude = {"session": "s"}, bridge.Claude()
    assert "нову розмову" in bridge.run_command("/new", state, claude) and "session" not in state
    assert "opus" in bridge.run_command("/model opus", state, claude) and state["model"] == "opus"
    assert "Можна" in bridge.run_command("/model gpt", state, claude) and state["model"] == "opus"
    assert "нічого не виконується" in bridge.run_command("/stop", state, claude)
    assert "Модель: opus" in bridge.run_command("/status", state, claude)
    assert bridge.run_command("/звіт", state, claude) is None  # not ours: Eva gets it


def test_a_file_is_saved_and_named_by_its_path():
    fetched = []

    def fetch(file_id, name):
        fetched.append((file_id, name))
        return Path("/data/inbox/2026-11-29/120000_voice.ogg")

    voice = bridge.prompt_for({"voice": {"file_id": "F1"}}, fetch)
    assert voice == "Андрій надіслав голосове: /data/inbox/2026-11-29/120000_voice.ogg" and fetched == [("F1", "voice.ogg")]
    doc = bridge.prompt_for({"document": {"file_id": "F2", "file_name": "../../звіт 1.pdf"}, "caption": "глянь"}, fetch)
    assert "Підпис: глянь" in doc and fetched[-1][1] == ".._.._звіт_1.pdf"  # no path out of the inbox
    photo = bridge.prompt_for({"photo": [{"file_id": "small"}, {"file_id": "big"}]}, fetch)
    assert fetched[-1][0] == "big" and "фото" in photo
    failed = bridge.prompt_for({"video": {"file_id": "F3"}}, lambda f, n: None)
    assert "не вдалося" in failed and "20 МБ" in failed
    assert bridge.prompt_for({"text": "  привіт "}, fetch) == "привіт" and bridge.prompt_for({}, fetch) is None


def test_long_answers_are_cut_for_telegram():
    parts = bridge.chunks("рядок\n" * 2000)
    assert len(parts) > 1 and all(len(p) <= bridge.MAX_MESSAGE for p in parts)
    assert "".join(parts).count("рядок") == 2000


def test_every_exchange_goes_to_the_second_brain(home):
    bridge.journal("питання", "відповідь", datetime(2026, 11, 29, 21, 5))
    note = (home / "obsidian" / "Єва" / "Журнал" / "2026-11-29.md").read_text(encoding="utf-8")
    assert "**Андрій:** питання" in note and "**Єва:** відповідь" in note and "21:05" in note


def test_reflection_runs_once_a_night_at_four_kyiv():
    four = datetime(2026, 11, 29, 2, 10, tzinfo=timezone.utc)  # 04:10 in Kyiv
    assert bridge.reflection_due({}, four)
    assert not bridge.reflection_due({"reflected": "2026-11-29"}, four)
    assert not bridge.reflection_due({}, datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc))


def test_skills_are_seeded_once_and_the_token_never_reaches_argv(home, monkeypatch):
    (home / "seed" / "watch").mkdir(parents=True)
    (home / "seed" / "watch" / "SKILL.md").write_text("seed", encoding="utf-8")
    calls = []

    def run(line, **kwargs):
        calls.append(line)
        if line[:2] == ["git", "clone"]:
            (home / "work" / "syndicate" / ".git").mkdir(parents=True)
        return subprocess.CompletedProcess(line, 0, "", "")

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert bridge.prepare(run) == "no_github_token"
    assert (home / ".claude" / "skills" / "watch" / "SKILL.md").read_text(encoding="utf-8") == "seed"
    (home / ".claude" / "skills" / "watch" / "SKILL.md").write_text("її версія", encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh-token")
    assert bridge.prepare(run) == "cloned" and bridge.prepare(run) == "ready"
    assert (home / ".claude" / "skills" / "watch" / "SKILL.md").read_text(encoding="utf-8") == "її версія"
    assert not any("secret-gh-token" in part for line in calls for part in line)


def test_the_server_is_reachable_only_with_andriis_key(home, monkeypatch):
    bridge._ssh_config()
    assert not (home / ".ssh" / "config").exists()
    key = home / "id_ed25519"
    key.write_text("k", encoding="utf-8")
    monkeypatch.setattr(bridge, "SSH_KEY", key)
    bridge._ssh_config()
    config = (home / ".ssh" / "config").read_text(encoding="utf-8")
    assert "Host server" in config and "User root" in config and str(key) in config


def test_only_andrii_is_served(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "42")
    assert bridge.from_owner({"from": {"id": 42}, "chat": {"type": "private"}})
    assert not bridge.from_owner({"from": {"id": 7}, "chat": {"type": "private"}})
    assert not bridge.from_owner({"from": {"id": 42}, "chat": {"type": "group"}})
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "")
    assert not bridge.from_owner({"from": {}, "chat": {"type": "private"}})  # no owner set: nobody
