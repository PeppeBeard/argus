# VIRGIL on Fluxer

The ARGUS butler in the community chat. He answers the usual questions with
fixed commands, and, if you point him at an Ollama model, answers free-form
questions about ARGUS in his own voice.

He is **not** the board's VIRGIL: he has no board, no tools and no notes about
anyone's machines. He never loads the board's persona or files, so nothing
about the owner's home lab can reach a public channel. Answers are short, and
`@everyone`, `@here` and role pings in model output are defused before posting.

## Commands

| Command | Does |
|---|---|
| `!help` | lists the commands |
| `!about` | what ARGUS is |
| `!install` | the install line, pinned to the latest release |
| `!version` | the latest release on GitHub |
| `!virgil` | running VIRGIL at home with Ollama |
| `!bug` | how to report a bug |
| `!links` | repository, issues, invite, Ko-fi |
| `!ask <question>` or `@VIRGIL <question>` | a free-form answer from Ollama (only when `VIRGIL_MODEL` is set) |
| `!ping` | is he awake |

`!ask` has a per-member cooldown (30 s by default), answers one question at a
time, and can be limited to chosen channels.

## Run it (Windows)

1. Create a bot application in Fluxer's developer settings and copy its
   **bot token** (it looks like `123456789012345678.secret`).
2. Invite the bot to the community with the OAuth2 link from the application
   page, with the `bot` scope and at least *View Channels*, *Send Messages* and
   *Read Message History*.
3. In PowerShell:
   ```powershell
   cd <argus>\extras\virgil-fluxer
   .\run.ps1
   ```
   The first run makes `.venv`, installs `fluxer.py`, creates `.env` from
   `example.env` and opens it in Notepad. Paste the token after
   `FLUXER_BOT_TOKEN=`, save, and run `.\run.ps1` again.
4. Optional, for `!ask`: set `VIRGIL_MODEL=qwen3:8b` (or any model you have in
   Ollama) in `.env`. `.\run.ps1 -Check` tells you whether Ollama and the model
   are there.

`.env` is git-ignored. Never commit the token; if it leaks, regenerate it in
Fluxer.

## Settings (`.env`)

See [`example.env`](example.env): `FLUXER_BOT_TOKEN` (required), `VIRGIL_PREFIX`,
`VIRGIL_MODEL`, `OLLAMA_URL`, `VIRGIL_ASK_CHANNELS` (comma-separated channel
ids), `VIRGIL_COOLDOWN`, `VIRGIL_MESSAGE_CONTENT` (set `0` if the gateway
refuses the message-content intent) and `FLUXER_API_URL` (self-hosted Fluxer).

## Keep it running

The bot runs as long as the window is open. To start it with Windows, add a
Task Scheduler task "At log on" that runs
`powershell -NoProfile -WindowStyle Hidden -File <argus>\extras\virgil-fluxer\run.ps1`.
`!ask` needs Ollama running on the same PC; without it he says he is asleep and
the fixed commands keep working.

On a Linux box or VPS it is the same: Python 3.10+, `pip install -r
requirements.txt`, a `.env`, and `python bot.py` under systemd.

## Tests

```powershell
.\.venv\Scripts\python test_virgil_fluxer.py
```

No token or network needed: a fake Ollama and fake messages drive the real
command handlers.
