"""Eva: Andrii's messages in Telegram, answered by Claude Code on his subscription (29.11.2026).

SYNDICATE is one agent now. This bridge is all the code around her: it reads Andrii's Telegram messages
(long polling, nothing listens on the server), hands each to `claude -p` with her rules and soul, and sends
the answer back. Everything else (coding, notes, Google, video, skills, subagents, connectors) she does
herself with Claude Code's own tools. Only Andrii's chat is served; nobody else gets a word back.

Run: `python3 bridge.py` (the service), `python3 bridge.py say <text>` and `python3 bridge.py send <file>
[caption]` (what Eva uses from her terminal to write to Andrii mid-task). Standard library only.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

HOME = Path(os.environ.get("HOME", "/data"))
STATE_DIR = HOME / "eva"
INBOX = HOME / "inbox"
PROMPTS = Path(os.environ.get("EVA_PROMPT_DIR", "/srv/eva"))
SEED_SKILLS = Path(os.environ.get("EVA_SEED_SKILLS", "/srv/eva/skills"))
WORKSPACE = Path(os.environ.get("WORKSPACE", str(HOME / "work" / "syndicate")))
OBSIDIAN = Path(os.environ.get("OBSIDIAN_DIR", "/obsidian"))
REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "andrejzhivilov-ctrl/syndicate")
API = "https://api.telegram.org"
MODELS = ("haiku", "sonnet", "opus")
#: Token economy: a conversation is resumed until it is a day old or 40 answers long, then starts fresh.
SESSION_MAX_AGE_S = 24 * 3600
SESSION_MAX_TURNS = 40
TURN_TIMEOUT_S = int(os.environ.get("EVA_TURN_TIMEOUT_S", "3600"))
MAX_MESSAGE = 4000
KYIV = ZoneInfo("Europe/Kyiv")
REFLECTION_HOUR = int(os.environ.get("EVA_REFLECTION_HOUR", "4"))
QUIET = "ТИХО"
REFLECTION = (
    "Щоденна рефлексія. Переглянь учорашні розмови з Андрієм (журнал у Second Brain, Єва/Журнал) і свою роботу. "
    "1) Уроки, рішення й нові факти про Андрія запиши нотатками в Єва/Уроки з [[посиланнями]]. 2) Що ти робила "
    "тричі вручну, оформи скілом (про гроші, здоров'я, безпеку — лише запропонуй). 3) Перевір, чи не марнуєш "
    "ліміти: що можна робити дешевше. Нічого не вигадуй. Якщо Андрію зранку нічого не треба знати чи вирішувати, "
    "відповідай рівно: " + QUIET
)
GIT_HELPER = '!f() { test "$1" = get && echo username=x-access-token && echo "password=$GITHUB_TOKEN"; }; f'
REASONS = {"subscription_limit": "вичерпано ліміт підписки Claude, спробуй пізніше",
           "not_logged_in": "Claude не залогінений (потрібен setup-token)",
           "timeout": "задача не вклалася в годину; розбий її або продовж /далі",
           "stopped": "зупинено", "claude_failed": "Claude Code завершився з помилкою"}
#: Telegram message kinds that carry a file, and the field that holds it.
FILE_KINDS = (("voice", "голосове"), ("audio", "аудіо"), ("video", "відео"), ("video_note", "відеокружок"),
              ("document", "файл"), ("photo", "фото"))


# ── Telegram ──────────────────────────────────────────────────────────────────


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


def owner() -> str:
    return os.environ.get("TELEGRAM_OWNER_ID", "").strip()


def telegram(method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 60) -> Any:
    """One Bot API call. The URL holds the token, so it never reaches a log or an exception text."""
    body = json.dumps(params or {}).encode("utf-8")
    request = urllib.request.Request(f"{API}/bot{_token()}/{method}", data=body,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
            return json.loads(response.read()).get("result")
    except (OSError, ValueError) as exc:
        raise ConnectionError(f"telegram {method} failed: {type(exc).__name__}") from None


def _multipart(fields: Dict[str, str], name: str, path: Path) -> Tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n").encode()
    return b"".join(parts) + head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode(), boundary


def send_file(path: Path, caption: str = "") -> bool:
    body, boundary = _multipart({"chat_id": owner(), "caption": caption[:1000]}, "document", path)
    request = urllib.request.Request(f"{API}/bot{_token()}/sendDocument", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310 - fixed https host
            return bool(json.loads(response.read()).get("ok"))
    except (OSError, ValueError):
        return False


def chunks(text: str, size: int = MAX_MESSAGE) -> List[str]:
    """Telegram takes 4096 characters; cut at a line break when there is one."""
    parts, text = [], text.strip()
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > size // 2 else size
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    return parts + ([text] if text else [])


def say(text: str) -> None:
    for part in chunks(text) or ["(порожня відповідь)"]:
        try:
            telegram("sendMessage", {"chat_id": owner(), "text": part, "disable_web_page_preview": True})
        except ConnectionError:
            time.sleep(3)


def download(file_id: str, name: str) -> Optional[Path]:
    """A file Andrii sent, saved under ~/inbox/<date>/; bots can fetch at most 20 MB."""
    try:
        remote = telegram("getFile", {"file_id": file_id})["file_path"]
        folder = INBOX / datetime.now(KYIV).strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{datetime.now(KYIV).strftime('%H%M%S')}_{name}"
        with urllib.request.urlopen(f"{API}/file/bot{_token()}/{remote}", timeout=300) as response:  # noqa: S310
            target.write_bytes(response.read())
        return target
    except (ConnectionError, OSError, KeyError, TypeError):
        return None


# ── what Andrii sent ─────────────────────────────────────────────────────────


def _file_of(message: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """(file_id, file name, what it is) of an attached file, or None."""
    for kind, label in FILE_KINDS:
        item = message.get(kind)
        if not item:
            continue
        item = item[-1] if isinstance(item, list) else item  # a photo comes in sizes, the last is the largest
        default = {"voice": "voice.ogg", "video_note": "circle.mp4", "photo": "photo.jpg"}.get(kind, kind)
        name = re.sub(r"[^\w.\-]", "_", str(item.get("file_name") or default))[:80]
        return str(item["file_id"]), name, label
    return None


def prompt_for(message: Dict[str, Any], fetch: Callable[[str, str], Optional[Path]] = download) -> Optional[str]:
    """The text Eva gets for one Telegram message; a file is saved first and named by its path."""
    text = str(message.get("text") or message.get("caption") or "").strip()
    attached = _file_of(message)
    if not attached:
        return text or None
    file_id, name, label = attached
    path = fetch(file_id, name)
    if path is None:
        return f"Андрій надіслав {label}, але завантажити не вдалося (боти беруть до 20 МБ; більше — через Google Drive). {text}".strip()
    return f"Андрій надіслав {label}: {path}" + (f"\nПідпис: {text}" if text else "")


# ── Claude Code ───────────────────────────────────────────────────────────────


def _read(name: str) -> str:
    path = PROMPTS / name
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def system_prompt() -> str:
    """Her rules (fixed in the image) and her soul; a soul she tuned in ~/eva/soul.md wins."""
    live = STATE_DIR / "soul.md"
    soul = live.read_text(encoding="utf-8") if live.is_file() else _read("soul.md")
    rules = _read("rules.md").replace("{WORKSPACE}", str(WORKSPACE)).replace("{OBSIDIAN}", str(OBSIDIAN))
    return "\n\n".join(part for part in (rules.replace("{REPOSITORY}", REPOSITORY), soul) if part)


def command(model: str, prompt_file: Path, session: Optional[str]) -> List[str]:
    """Claude Code with its own system prompt plus hers; the container is the sandbox, so nothing asks."""
    if model not in MODELS:
        raise ValueError("unknown_model")
    line = ["claude", "-p", "--output-format", "json", "--model", model, "--append-system-prompt-file",
            str(prompt_file), "--max-turns", "200", "--permission-mode", "bypassPermissions"]
    return line + (["--resume", str(uuid.UUID(session))] if session else [])


def environment() -> Dict[str, str]:
    env = {**os.environ, "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    env.pop("ANTHROPIC_API_KEY", None)  # in -p a key would silently bill instead of the subscription
    return env


def read_output(stdout: str, code: int) -> Dict[str, Any]:
    """The CLI's JSON answer, or an honest reason."""
    try:
        data = json.loads(stdout)
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    text = str(data.get("result") or "").strip()
    if code == 0 and data and not data.get("is_error") and text:
        return {"status": "ok", "response": text, "session_id": data.get("session_id")}
    seen = f"{text} {stdout[:2000]}".lower()
    marks = (("subscription_limit", ("usage limit", "rate limit", "hit your limit")),
             ("not_logged_in", ("not logged in", "/login", "authentication", "oauth")),
             ("session_not_found", ("no conversation found",)))
    reason = next((name for name, words in marks if any(w in seen for w in words)), "claude_failed")
    return {"status": "unavailable", "reason": reason, "detail": (text or stdout)[:300]}


class Claude:
    """One turn at a time; /stop ends the running one."""

    def __init__(self) -> None:
        self.process: Optional[subprocess.Popen] = None

    def stop(self) -> bool:
        process = self.process
        if process is None or process.poll() is not None:
            return False
        process.kill()
        return True

    def turn(self, prompt: str, model: str, session: Optional[str]) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory() as folder:
            prompt_file = Path(folder) / "system.md"
            prompt_file.write_text(system_prompt(), encoding="utf-8")
            cwd = str(WORKSPACE) if WORKSPACE.is_dir() else str(HOME)
            try:
                self.process = subprocess.Popen(command(model, prompt_file, session), stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                                env=environment(), cwd=cwd)
                out, err = self.process.communicate(prompt, timeout=TURN_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.stop()
                return {"status": "unavailable", "reason": "timeout"}
            except OSError as exc:
                return {"status": "unavailable", "reason": f"claude_not_started:{type(exc).__name__}"}
            code = self.process.returncode
            if code is not None and code < 0:
                return {"status": "unavailable", "reason": "stopped"}
            return read_output(out if out or not err else err, code or 0)


# ── state: the session, the model, the update offset ─────────────────────────


def load_state() -> Dict[str, Any]:
    try:
        return json.loads((STATE_DIR / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: Dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "state.json").write_text(json.dumps(state), encoding="utf-8")


def session_to_resume(state: Dict[str, Any], now: float) -> Optional[str]:
    fresh = now - float(state.get("started", 0)) < SESSION_MAX_AGE_S
    return state.get("session") if fresh and int(state.get("turns", 0)) < SESSION_MAX_TURNS else None


def remember(state: Dict[str, Any], session: Optional[str], resumed: Optional[str], now: float) -> None:
    if not session:
        state.pop("session", None)
        return
    state["turns"] = int(state.get("turns", 0)) + 1 if resumed else 1
    state["started"] = state.get("started", now) if resumed else now
    state["session"] = session


def answer(claude: Claude, state: Dict[str, Any], prompt: str, now: Optional[float] = None) -> str:
    """One chat turn with the resumed session; a lost session starts a new one once."""
    now = now or time.time()
    model = state.get("model", os.environ.get("EVA_MODEL", "sonnet"))
    resumed = session_to_resume(state, now)
    result = claude.turn(prompt, model, resumed)
    if resumed and result.get("reason") == "session_not_found":
        resumed = None
        result = claude.turn(prompt, model, None)
    if result["status"] == "ok":
        remember(state, result.get("session_id"), resumed, now)
        return result["response"]
    reason = str(result.get("reason"))
    return f"Не можу відповісти: {REASONS.get(reason, reason)}."


# ── commands ─────────────────────────────────────────────────────────────────


def run_command(text: str, state: Dict[str, Any], claude: Claude) -> Optional[str]:
    """/new, /model, /status, /stop answered without a model turn; anything else is for Eva."""
    name, _, argument = text.partition(" ")
    name, argument = name.split("@")[0].lower(), argument.strip().lower()
    if name == "/new":
        state.pop("session", None)
        return "Почала нову розмову. Попередня збережена в журналі."
    if name == "/model":
        if argument not in MODELS:
            return f"Модель зараз {state.get('model', os.environ.get('EVA_MODEL', 'sonnet'))}. Можна: {', '.join(MODELS)}."
        state["model"] = argument
        return f"Тепер працюю на {argument}."
    if name == "/stop":
        return "Зупиняю поточну задачу." if claude.stop() else "Зараз нічого не виконується."
    if name == "/status":
        return (f"Модель: {state.get('model', os.environ.get('EVA_MODEL', 'sonnet'))}. Розмова: "
                f"{int(state.get('turns', 0))} відповідей з {SESSION_MAX_TURNS}. Репозиторій: "
                f"{'є' if WORKSPACE.is_dir() else 'немає'}. Obsidian: {'є' if OBSIDIAN.is_dir() else 'немає'}.")
    return None


# ── memory: the journal in the Second Brain ───────────────────────────────────


def journal(question: str, reply: str, when: Optional[datetime] = None) -> None:
    """Every exchange in Єва/Журнал/<date>.md; nothing is lost (Andrii, 20.11.2026)."""
    when = when or datetime.now(KYIV)
    folder = OBSIDIAN / "Єва" / "Журнал"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{when:%Y-%m-%d}.md").open("a", encoding="utf-8") as note:
            note.write(f"\n## {when:%H:%M}\n**Андрій:** {question[:2000]}\n\n**Єва:** {reply[:4000]}\n")
    except OSError:
        print("journal_unavailable", file=sys.stderr)


# ── the service ───────────────────────────────────────────────────────────────


SSH_KEY = Path(os.environ.get("EVA_SSH_KEY", "/secrets/ssh/id_ed25519"))


def _ssh_config() -> None:
    """`ssh server` = root on the host, only when Andrii put a key in /secrets/ssh."""
    if not SSH_KEY.is_file():
        return
    folder = HOME / ".ssh"
    folder.mkdir(mode=0o700, exist_ok=True)
    (folder / "config").write_text(
        f"Host server\n  HostName server\n  User root\n  IdentityFile {SSH_KEY}\n  IdentitiesOnly yes\n"
        "  StrictHostKeyChecking accept-new\n", encoding="utf-8")


def prepare(run: Callable[..., Any] = subprocess.run) -> str:
    """Seed skills Eva does not have yet, git that reads the token from the environment, her repo clone."""
    skills = HOME / ".claude" / "skills"
    if SEED_SKILLS.is_dir():
        for seed in SEED_SKILLS.iterdir():
            if seed.is_dir() and not (skills / seed.name).exists():
                shutil.copytree(seed, skills / seed.name)
    _ssh_config()
    if not os.environ.get("GITHUB_TOKEN"):
        return "no_github_token"
    for key, value in (("credential.helper", GIT_HELPER), ("user.name", "Eva (SYNDICATE)"),
                       ("user.email", "eva@syndicate.invalid")):
        run(["git", "config", "--global", key, value], check=False, capture_output=True, timeout=30)
    if (WORKSPACE / ".git").is_dir():
        return "ready"
    WORKSPACE.parent.mkdir(parents=True, exist_ok=True)
    done = run(["git", "clone", "-q", f"https://github.com/{REPOSITORY}.git", str(WORKSPACE)],
               check=False, capture_output=True, timeout=900)
    return "cloned" if done.returncode == 0 else "clone_failed"


def from_owner(message: Dict[str, Any]) -> bool:
    """Only Andrii, only in his private chat; anyone else gets no answer at all."""
    sender = str((message.get("from") or {}).get("id") or "")
    return bool(owner()) and sender == owner() and (message.get("chat") or {}).get("type") == "private"


def reflection_due(state: Dict[str, Any], now: datetime) -> bool:
    local = now.astimezone(KYIV)
    return local.hour == REFLECTION_HOUR and state.get("reflected") != local.strftime("%Y-%m-%d")


class Eva:
    def __init__(self) -> None:
        self.state = load_state()
        self.claude = Claude()
        self.jobs: "queue.Queue[Tuple[str, str]]" = queue.Queue()
        self.busy = threading.Event()

    def take(self, message: Dict[str, Any]) -> None:
        """A message from Andrii: a command now, a turn in the queue."""
        text = str(message.get("text") or "").strip()
        if text.startswith("/"):
            reply = run_command(text, self.state, self.claude)
            if reply is not None:
                save_state(self.state)
                say(reply)
                return
        prompt = prompt_for(message)
        if prompt:
            if self.busy.is_set():
                say("Прийняла, візьму після поточної задачі. Зупинити поточну: /stop")
            self.jobs.put(("chat", prompt))

    def work(self) -> None:
        while True:
            kind, prompt = self.jobs.get()
            self.busy.set()
            try:
                if kind == "reflection":
                    result = self.claude.turn(prompt, self.state.get("model", "sonnet"), None)
                    reply = result.get("response", "") if result["status"] == "ok" else ""
                    if reply and reply.strip(" .!«»\"'") != QUIET:
                        say(reply)
                    journal("(щоденна рефлексія)", reply or str(result.get("reason")))
                else:
                    reply = answer(self.claude, self.state, prompt)
                    save_state(self.state)
                    say(reply)
                    journal(prompt, reply)
            finally:
                self.busy.clear()

    def typing(self) -> None:
        while True:
            if self.busy.is_set():
                try:
                    telegram("sendChatAction", {"chat_id": owner(), "action": "typing"}, timeout=10)
                except ConnectionError:
                    pass
            time.sleep(5)

    def clock(self) -> None:
        while True:
            now = datetime.now(timezone.utc)
            if reflection_due(self.state, now):
                self.state["reflected"] = now.astimezone(KYIV).strftime("%Y-%m-%d")
                save_state(self.state)
                custom = STATE_DIR / "reflection.md"
                self.jobs.put(("reflection", custom.read_text(encoding="utf-8") if custom.is_file() else REFLECTION))
            (STATE_DIR / "heartbeat").write_text(now.isoformat(), encoding="utf-8")
            time.sleep(60)

    def poll(self) -> None:
        offset = int(self.state.get("offset", 0))
        while True:
            try:
                updates = telegram("getUpdates", {"offset": offset, "timeout": 50, "allowed_updates": ["message"]},
                                   timeout=70) or []
            except ConnectionError:
                time.sleep(5)
                continue
            for update in updates:
                offset = int(update["update_id"]) + 1
                message = update.get("message") or {}
                if from_owner(message):
                    self.take(message)
            self.state["offset"] = offset
            save_state(self.state)


def serve() -> None:
    if not (_token() and owner()):
        sys.exit("TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_ID are required")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    print("prepare:", prepare(), flush=True)
    telegram("deleteWebhook", {"drop_pending_updates": False})  # the old server used a webhook
    eva = Eva()
    for target in (eva.work, eva.typing, eva.clock):
        threading.Thread(target=target, daemon=True).start()
    eva.poll()


def main(argv: List[str]) -> None:
    if len(argv) > 2 and argv[1] == "say":
        say(" ".join(argv[2:]))
    elif len(argv) > 2 and argv[1] == "send":
        ok = send_file(Path(argv[2]), " ".join(argv[3:]))
        sys.exit(0 if ok else 1)
    else:
        serve()


if __name__ == "__main__":
    main(sys.argv)
