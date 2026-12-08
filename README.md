<p align="center"><img src="assets/argus-blink.svg" width="128" height="128" alt="The Argus eye"></p>

# Argus HUD

A home-lab dashboard for Windows: one always-on HUD for your PC and the Linux
boxes around it (a Raspberry Pi or two, a NAS, a home server). Live tiles, an
SSH terminal dock, a file explorer across machines, login watch, SnapRAID
controls, a portfolio tile and an optional local AI (VIRGIL, via Ollama) that
reads the board and tells you what's wrong.

Free and MIT licensed. No telemetry: nothing about you or your machines leaves
your PC. Runs from source, so there's no packed .exe for antivirus to choke on,
and you can read every line before you run it.

> Status: **alpha (v0.1.5-alpha)**. It works on the author's fleet and a few
> friends' PCs, it has rough edges, and bug reports are very welcome.

### Built with AI, made with heart

Argus is vibecoded: every line was written with Claude, Anthropic's AI, and
steered, tested and lived with by one person on a real home lab. The code is
AI-built; the ideas, the taste and the stubbornness are human. It's open source
so you can read all of it, and if something looks off, an issue is the best
compliment you can give.

## Install

Open PowerShell (no admin needed) and run:

```powershell
irm https://raw.githubusercontent.com/PeppeBeard/argus/v0.1.5-alpha/install.ps1 | iex
```

Prefer to read it first? Download [`install.ps1`](install.ps1), read it, run `.\install.ps1`.
It finds Python 3.12 (offers winget if missing), pulls the source into
`%LOCALAPPDATA%\Argus\app`, builds a private venv with hash-locked packages, runs
the setup wizard and adds a Start Menu shortcut. Options: `-Ref <tag>` (pin a
release), `-Autostart`, `-Uninstall`. To update, run the same line again: your
settings stay put.

**Needs:** Windows 10/11, the OpenSSH client (built into Windows) and SSH on the
machines you want to watch. Optional: [Ollama](https://ollama.com/download) for
VIRGIL, and PowerShell 7 for the terminal (without it the terminal uses Windows
PowerShell, then cmd).

**For the glass look:** turn on *Settings > Personalization > Colors >
Transparency effects* and leave energy saver off. Without them Windows won't draw
the blur, so Argus uses a solid dark background instead and says why in the
CONSOLE tab.

## First run

The setup wizard (it runs during install) walks you through:

1. An SSH key. It offers to make one if you have none.
2. Your machines: IP or hostname, SSH user, a port 22 check and a key login test.
   If the key isn't on the machine yet, it copies your *public* key over and `ssh`
   asks that machine's password once. Argus never sees or stores a password.
3. VIRGIL (optional): it checks for Ollama and your GPU and suggests a model.

Run it again any time: `%LOCALAPPDATA%\Argus\app\.venv\Scripts\python argus_setup.py`.

## On the board

### ADD + : machines and lanes

Press **ADD +** in the board header:

- **MACHINES**: name, IP and SSH user. **TEST** checks port 22 and a key login,
  **COPY MY KEY** copies your public key over (ssh asks the password once),
  **MAKE KEY** creates one if you have none.
- **NEW LANE**: pick a lane type and a machine. **LINUX BOX** works on any Linux
  machine and can be added as many times as you like. **NAS**, **DOWNLOAD BOX** and
  **MARKET** are one per board.
- **LANES**: everything you detached. **ATTACH +** brings a tile back, **REMOVE**
  deletes it for good.

Everything goes live without restarting the board. New machines also show up in
the terminal's **+** menu.

### LINUX BOX auto-detect

A LINUX BOX lane probes the machine over SSH and builds itself from what it finds:
CPU, RAM, disks, temperature and network, plus cards for Docker containers (VPN
containers such as gluetun, qBittorrent speeds), host VPN tunnels, systemd
services, drives and SMART health, Raspberry Pi throttling, mdadm, ZFS, SnapRAID,
OpenMediaVault and SSH logins. The basics need no sudo. A card that needs more
shows LOCKED and says which command to allow.

Right-click a card to **PIN** it to the top row, **HIDE** it (alarms still fire)
or **MUTE** it (alarms off). **RESCAN** probes the box again; it also re-probes
every 10 minutes. Generic alarm rules cover every auto-detected box: down, hot,
disks full, failing drives, VPN down, strangers logging in.

### MARKET

Your own portfolio, with delayed Yahoo quotes. The quote lookups are the only
thing it sends out.

- **ADD HOLDING**: search by name, ticker or ISIN, then set shares and average buy price.
- **BOOK**: edit or delete holdings, and pick the currency totals are shown in.
- **IMPORT CSV**: paste or load a broker export, check the preview (columns can be
  remapped), then **MERGE INTO BOOK** or **REPLACE BOOK**.

### VIRGIL, the local AI (optional)

VIRGIL runs on [Ollama](https://ollama.com/download) on your own PC. He reads the
board, explains alarms, posts a one-line patrol report every 30 minutes and a
morning brief at 08:00. He is read-only: he can't run commands or change anything.

He stays asleep until you pick a model. Open his tab on the rail and type
`/setup`: he shows your GPU, whether Ollama is running, and a model that fits
your card.

| Your GPU memory | Suggested | Download |
|---|---|---|
| 16 GB+ | `gpt-oss:20b` | 14 GB |
| 12 GB | `qwen3:14b` | 9.3 GB |
| 8 GB | `qwen3:8b` | 5.2 GB |
| 4-6 GB, or no GPU | `qwen3:4b` (on the CPU without a GPU) | 2.5 GB |

| Command | Does |
|---|---|
| `/use <model> [auto\|gpu\|cpu]` | picks a model and downloads it through Ollama if needed (any Ollama model works) |
| `/auto` | GPU, falls back to the CPU when other apps hold the VRAM (default) |
| `/gpu` | GPU only, refuses when VRAM is short |
| `/cpu` | CPU only, leaves the GPU alone |
| `/off`, `/on` | puts him to sleep, wakes him |
| `/status` | what he runs right now |

His background jobs stand down while a game (or anything else) holds the GPU.

### Login lock

Optional. Click **SET UP LOCK** on the lock banner to create the first account
from the board, or run `python auth\argus-user.py add <name>`. While locked the
board keeps watching, but the terminal, files, chat and controls stay shut until
you log in.

### Also on the board

- **Terminal dock**: a local shell and SSH tabs for every machine.
- **FILES**: browse, upload and download across your PC and machines over SFTP.
- **NAS** and **DOWNLOAD BOX** lanes: SnapRAID DIFF/SYNC/SCRUB, VPN and
  qBittorrent status, HALT and REBOOT.
- **REBOOT BOARD** (header, two clicks) restarts Argus itself. **CONSOLE** shows the
  board's log, and **SAVE LOG** writes it to a file for bug reports.

## Optional add-ons

The board does everything above with no outside account. These add-ons need
one. They stay off until you set them up, and the board tells you once that
they exist.

| Add-on | What it gives you | Needs | Set up |
|---|---|---|---|
| **Argus Pocket** | A read-only phone view: tile health, alarms, VIRGIL's latest take, uptime. Add it to your home screen. | A free Cloudflare account and Node.js | **POCKET** (header) > **SET UP** |

Pocket opens no port at home: the board pushes a small, scrubbed snapshot to a
relay in *your own* Cloudflare account. It never sends IPs, MACs, account names,
drive serials or market data. More in [docs/POCKET.md](docs/POCKET.md).

### VIRGIL's voice (no account)

VIRGIL can also talk and listen. It runs entirely on your PC, needs no account
and is off until you turn it on. Type these in VIRGIL's chat:

| Command | What it gives you | Download |
|---|---|---|
| `/voice on` | He reads his answers aloud with Windows' own voice | none |
| `/voice engine kokoro` | A natural voice ([Kokoro](https://github.com/thewh1teagle/kokoro-onnx), British male by default, `/voice bf_emma` etc. to change) | ~440 MB |
| `/ears on` | Push-to-talk: hold **Right Ctrl** on its own, ask out loud, let go | ~170–560 MB, Whisper sized to your CPU |

The packages come from a hash-locked [`requirements-voice.txt`](requirements-voice.txt)
and the models are checksum-pinned. All of it goes to `%LOCALAPPDATA%\Argus\models`.
Speech-to-text ([faster-whisper](https://github.com/SYSTRAN/faster-whisper)) uses the
GPU only when there's VRAM to spare next to VIRGIL's model, otherwise the CPU. The
mic is open only while you hold the key. Change the key, mic or model with `/ears key`,
`/ears mic` or `/ears model`. The **MUTE** chip on VIRGIL's tab mutes him. Voice adds no
actions: a spoken question is just a question, never a command.

## Configure

Everything personal lives in `%APPDATA%\Argus`, outside the app folder and never
in git: `config.json`, logs, board state and the login file. Start from
[`config.example.json`](config.example.json), which uses example addresses only.

- **board_user** is a low-privilege account the board polls with (SSH key, no password).
- **admin_user** is your own account, used for terminal tabs and the file explorer
  (your SSH key, or one held by `ssh-agent`).
- **virgil** holds VIRGIL's model and where he runs, plus his optional voice
  (`voice*`, `ears*`). The `/` commands write it for you.

## Write a lane

Lanes (board tiles) are two files: a Python module and a small manifest.
`python scripts\new-lane.py <id>` scaffolds one,
`python scripts\check-lane.py <id>` checks it, and
`python scripts\try-lane.py <id>` puts it on your own board. All of this
works offline and needs **no account**. Sharing a lane with everyone is
optional and goes through a GitHub pull request, which needs a free GitHub
account. Start with the
[lane author guide](docs/lanes/AUTHORING.md) and the
[trust model](docs/lanes/TRUST.md). Community lanes reach users only after
review, inside a normal Argus update. Argus never installs lanes from a URL.

## Feedback

Bugs and ideas go in [GitHub Issues](https://github.com/PeppeBeard/argus/issues).
When something breaks, **SAVE LOG** from the CONSOLE tab helps a lot. Read it               
before you attach it, because it can name your machines.

Join the community for discussions or other topics at:
https://fluxer.gg/MsBSw1cY

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/Z2N52BVFOC)

## License

MIT, see [LICENSE](LICENSE). The vendored xterm.js files in `lanes/vendor` keep
their own MIT licenses.
