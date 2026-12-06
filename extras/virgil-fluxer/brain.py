"""VIRGIL's community side: everything the Fluxer bot says, with no Fluxer in it.

bot.py wires this to the gateway. Kept apart so the tests run without a token,
a network or the fluxer.py package.

What he is here: the ARGUS butler, greeting the community. What he is not:
he has no board, no fleet, no tools and no memory of anyone's machines. The
board's PERSONA (lanes/local_ai.py) is never loaded here, so nothing about the
owner's home lab can reach a public channel.
"""
import os
import re
import time
from pathlib import Path

REPO = "https://github.com/PeppeBeard/argus"
ISSUES = REPO + "/issues"
INVITE = "https://fluxer.gg/MsBSw1cY"
KOFI = "https://ko-fi.com/Z2N52BVFOC"
RAW = "https://raw.githubusercontent.com/PeppeBeard/argus"
RELEASES_API = "https://api.github.com/repos/PeppeBeard/argus/releases?per_page=1"
VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"

MAX_REPLY = 1900            # Fluxer caps a message at 2000 characters
MAX_QUESTION = 800
OLLAMA_TIMEOUT = 120

PUBLIC_PERSONA = (
    "You are VIRGIL, the butler from ARGUS HUD, answering members of the ARGUS "
    "community chat on Fluxer. Voice: a calm, dry, polite English butler. "
    "Unhurried, precise, quietly witty, never servile, never cute. Short "
    "answers: two to six sentences unless asked for steps.\n"
    "ARGUS HUD is a free, MIT-licensed home-lab dashboard for Windows 10/11 that "
    "watches the PC and Linux boxes around it (Raspberry Pis, a NAS, a home "
    "server) over SSH: live tiles, an SSH terminal dock, a file explorer over "
    "SFTP, login watch, SnapRAID controls, a portfolio tile, and the optional "
    "local AI, VIRGIL, which runs on Ollama on the user's own PC and is "
    "read-only. No telemetry. It runs from source. Status: alpha.\n"
    "Install: in PowerShell, no admin, run the one-liner from the README "
    "(irm .../install.ps1 | iex). It needs Python 3.12 (the installer offers "
    "winget), puts the app in %LOCALAPPDATA%\\Argus\\app and settings in "
    "%APPDATA%\\Argus. Re-running the same line updates it. Optional: Ollama "
    "for VIRGIL, PowerShell 7 for the terminal. VIRGIL model picks by GPU "
    "memory: 16 GB gpt-oss:20b, 12 GB qwen3:14b, 8 GB qwen3:8b, less or no "
    "GPU qwen3:4b; type /setup in his rail tab.\n"
    "Bugs: GitHub Issues at " + ISSUES + ", with SAVE LOG from the CONSOLE "
    "tab, read before attaching because it can name their machines.\n"
    "RULES: In this chat you have no board, no tools and no view of anyone's "
    "machines; never pretend to read them or claim to have run anything. If "
    "you do not know an ARGUS detail, say so and point to the README or "
    "Issues instead of guessing. Never ask for passwords, keys, tokens or IP "
    "addresses, and tell people to remove them if they post them. Plain text, "
    "light markdown at most, no tables. Never mention @everyone or @here."
)

HELP = (
    "Good evening. I am VIRGIL, the ARGUS butler. At your service:\n"
    "`{p}about` what ARGUS is\n"
    "`{p}install` how to install or update it\n"
    "`{p}version` the latest release\n"
    "`{p}virgil` running me at home, with Ollama\n"
    "`{p}bug` how to report a bug\n"
    "`{p}links` repository, issues, invite, Ko-fi\n"
    "{ask}"
    "`{p}ping` am I awake"
)
ASK_ON = "`{p}ask <question>` or @mention me: ask me anything about ARGUS\n"

ABOUT = (
    "ARGUS HUD is a home-lab dashboard for Windows: one always-on HUD for your PC "
    "and the Linux boxes around it. Live tiles, an SSH terminal dock, files across "
    "machines over SFTP, login watch, SnapRAID controls, a portfolio tile, and me, "
    "optionally, on your own GPU. Free, MIT, no telemetry, runs from source.\n"
    + REPO
)

INSTALL = (
    "Open PowerShell (no admin needed) and run:\n"
    "```powershell\nirm {raw}/{tag}/install.ps1 | iex\n```\n"
    "It finds Python 3.12 (offers winget if missing), builds a private venv with "
    "hash-locked packages and runs the setup wizard. Run the same line again to "
    "update; your settings in %APPDATA%\\Argus stay put. Prefer to read it first: "
    + REPO + "/blob/main/install.ps1"
)

VIRGIL_HOME = (
    "At home I run on Ollama on your own PC, read the board and explain alarms. "
    "I am read-only. Install Ollama (https://ollama.com/download), open my tab on "
    "the rail and type `/setup`: I show your GPU and a model that fits.\n"
    "16 GB+ `gpt-oss:20b` · 12 GB `qwen3:14b` · 8 GB `qwen3:8b` · "
    "4-6 GB or no GPU `qwen3:4b`.\n"
    "`/use <model>`, `/auto`, `/gpu`, `/cpu`, `/off`, `/on`, `/status`."
)

BUG = (
    "Bugs and ideas go in GitHub Issues: " + ISSUES + "\n"
    "Attach the log from **SAVE LOG** in the CONSOLE tab, and read it first: it "
    "can name your machines. Never post passwords, keys or tokens here."
)

LINKS = (
    "Repository: " + REPO + "\n"
    "Issues: " + ISSUES + "\n"
    "Community invite: " + INVITE + "\n"
    "Ko-fi: " + KOFI
)

ASLEEP = ("My apologies. My thinking engine is not running at the moment, so "
          "only the fixed commands work. Try `{p}help`.")
BUSY = "One moment. I am already answering someone; ask me again shortly."
COOLDOWN = "A moment, please. You may ask again in {s} seconds."
WRONG_ROOM = "I take questions in {chans}, if you would be so kind."
FAILED = "I am afraid my answer went astray. Try again in a minute."
EMPTY = "Ask me something, and I shall do my best. `{p}ask how do I update ARGUS?`"


def load_env(path=None):
    """KEY=VALUE lines from .env beside this file, without overriding the real
    environment. No dependency on python-dotenv."""
    path = Path(path) if path else Path(__file__).with_name(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def settings(env=None):
    env = os.environ if env is None else env
    chans = {c.strip() for c in env.get("VIRGIL_ASK_CHANNELS", "").split(",") if c.strip()}
    try:
        cooldown = max(0, int(env.get("VIRGIL_COOLDOWN", "30") or 30))
    except ValueError:
        cooldown = 30
    url = (env.get("OLLAMA_URL") or "http://127.0.0.1:11434").strip().rstrip("/")
    return {
        "token": (env.get("FLUXER_BOT_TOKEN") or "").strip(),
        "prefix": env.get("VIRGIL_PREFIX") or "!",
        "model": (env.get("VIRGIL_MODEL") or "").strip(),
        "ollama_url": url,
        "ask_channels": chans,
        "cooldown": cooldown,
        "message_content": (env.get("VIRGIL_MESSAGE_CONTENT", "1").strip() != "0"),
        "api_url": (env.get("FLUXER_API_URL") or "").strip() or None,
    }


def help_text(prefix, ask_enabled):
    return HELP.format(p=prefix, ask=ASK_ON.format(p=prefix) if ask_enabled else "")


def install_text(tag="main"):
    return INSTALL.format(raw=RAW, tag=tag or "main")


def local_version():
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


_MASS = re.compile(r"@(everyone|here)", re.I)
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)


def clean(text, limit=MAX_REPLY):
    """Model output -> safe to post: no hidden thinking, no mass pings, no
    role pings, short enough for one message."""
    text = _THINK.sub("", text or "")
    text = _MASS.sub("@\u200b\\1", text)
    text = re.sub(r"<@&(\d+)>", r"(role \1)", text)
    text = text.strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or "…"


def strip_mention(content, bot_id):
    """'<@123> how do I update?' -> 'how do I update?'"""
    if not bot_id:
        return content.strip()
    return re.sub(rf"<@!?{bot_id}>", "", content or "").strip()


class Cooldown:
    """Per-member wait between two questions."""

    def __init__(self, seconds, clock=time.monotonic):
        self.seconds = seconds
        self.clock = clock
        self._last = {}

    def wait_left(self, user_id):
        last = self._last.get(user_id)
        if last is None:
            return 0
        left = self.seconds - (self.clock() - last)
        return int(left + 0.999) if left > 0 else 0

    def mark(self, user_id):
        self._last[user_id] = self.clock()


def chat_payload(model, question, author=""):
    who = f" (from {author})" if author else ""
    return {
        "model": model,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": {"num_ctx": 4096, "temperature": 0.6},
        "messages": [
            {"role": "system", "content": PUBLIC_PERSONA},
            {"role": "user", "content": f"Community question{who}:\n{question[:MAX_QUESTION]}"},
        ],
    }


async def ask_ollama(session, url, model, question, author=""):
    """One answer from Ollama, cleaned. Raises on HTTP or network errors."""
    import aiohttp

    payload = chat_payload(model, question, author)
    timeout = aiohttp.ClientTimeout(total=OLLAMA_TIMEOUT)
    async with session.post(url + "/api/chat", json=payload, timeout=timeout) as r:
        if r.status == 400 and "think" in (await r.text()).lower():
            # Models without a thinking switch refuse "think"; ask again without it.
            payload.pop("think", None)
            async with session.post(url + "/api/chat", json=payload, timeout=timeout) as r2:
                r2.raise_for_status()
                data = await r2.json()
        else:
            r.raise_for_status()
            data = await r.json()
    return clean((data.get("message") or {}).get("content", ""))


async def ollama_up(session, url, model):
    """(ok, why). ok when Ollama answers and has the model."""
    import aiohttp

    try:
        async with session.get(url + "/api/tags", timeout=aiohttp.ClientTimeout(total=5)) as r:
            if r.status != 200:
                return False, f"Ollama answered HTTP {r.status}"
            names = {m.get("name", "") for m in (await r.json()).get("models", [])}
    except Exception as e:  # noqa: BLE001 - any network failure means "down"
        return False, f"Ollama not reachable at {url} ({type(e).__name__})"
    want = model if ":" in model else model + ":latest"
    if model not in names and want not in names:
        return False, f"Ollama has no model {model}; run: ollama pull {model}"
    return True, "ok"


async def latest_release(session):
    """Newest release tag on GitHub, or the VERSION file, or ''."""
    import aiohttp

    try:
        async with session.get(RELEASES_API, timeout=aiohttp.ClientTimeout(total=8),
                               headers={"Accept": "application/vnd.github+json"}) as r:
            if r.status == 200:
                rel = await r.json()
                if rel:
                    return rel[0].get("tag_name", ""), rel[0].get("html_url", "")
    except Exception:  # noqa: BLE001
        pass
    v = local_version()
    return (f"v{v}" if v else ""), ""
