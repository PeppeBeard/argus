# Argus HUD

A home-lab dashboard for Windows: one always-on HUD for your PC, a Raspberry Pi
or two and a NAS. Live tiles, an SSH terminal dock, a file explorer across
machines, login watch, SnapRAID controls and an optional local AI (VIRGIL,
via Ollama) that reads the board and tells you what's wrong.

Free. No telemetry. Runs from source, so there's no packed .exe for antivirus
to choke on, and you can read every line before you run it.

> Status: **alpha (v0.1.0-alpha)**. It works on the author's fleet, it has rough edges, and bug reports are very welcome.

## Install

Open PowerShell (no admin needed) and run:

```powershell
irm https://raw.githubusercontent.com/PeppeBeard/argus/v0.1.1-alpha/install.ps1 | iex
```

Prefer to read it first? Download [`install.ps1`](install.ps1), read it, run `.\install.ps1`.
It finds Python 3.12 (offers winget if missing), pulls the source into
`%LOCALAPPDATA%\Argus\app`, builds a private venv with pinned packages, runs the
setup wizard (add machine by IP, test SSH, copy your key) and adds a Start Menu
shortcut. Options: `-Ref v0.1.0-alpha` (pin a release), `-Autostart`, `-Uninstall`.

Requires Windows 10/11 and the OpenSSH client (built into Windows).

## Configure

Your machines live in `%APPDATA%\Argus\config.json`, outside the app folder
and never in git. Start from [`config.example.json`](config.example.json).

- **board_user** is a low-privilege account the board polls with (SSH key, no password).
- **admin_user** is your own account, used for terminal tabs and the file explorer
  (your SSH key, or one held by `ssh-agent`).
- Logs, board state and the login file also live under `%APPDATA%\Argus`.

### Add machines and lanes from the board

Press **ADD +** in the board header:

- **MACHINES**: name, IP and SSH user. **TEST** checks port 22 and a key login;
  **COPY MY KEY** opens a console where `ssh` asks that machine's password once
  and copies your *public* key over. Argus never sees or stores a password.
- **NEW LANE**: pick a lane type and a machine. **LINUX BOX** works on any Linux
  machine over plain SSH (CPU, RAM, disks, temp, network, no sudo) and can be
  added as many times as you like. **NAS** and **DOWNLOAD BOX** are one per board.
- **LANES**: everything you detached. **ATTACH +** brings a tile back,
  **REMOVE** deletes it for good.

All of it is saved in `config.json` (`machines`, `lanes`, `roles`) and goes live
without restarting the board. New machines also show up in the terminal's **+** menu.

Re-run setup any time: `%LOCALAPPDATA%\Argus\app\.venv\Scripts\python argus_setup.py`.
Optional board login: `python auth\argus-user.py add <name>`.

## Feedback

Bugs and ideas go in GitHub Issues.

## License

MIT, see [LICENSE](LICENSE). The vendored xterm.js files in `lanes/vendor` keep
their own MIT licenses.
