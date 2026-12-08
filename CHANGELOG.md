# Changelog

## Unreleased

- Lane kit: write your own board tiles. `scripts/new-lane.py` scaffolds a lane from `lanes/_template`, `scripts/check-lane.py` checks it (manifest, permissions, lock, hot-reload-safe JS, no hard-coded hosts, privacy scan), `scripts/try-lane.py` puts it on your own board, and CI runs the checker on pull requests. No account needed. GitHub is only for sharing a lane. Guide, manifest schema and trust model live in `docs/lanes`.
- COUNTDOWN sample lane (days left until dates in `lane_settings`). It is not in the install list yet.
- Argus Pocket (optional): a read-only phone view of your board, showing tile health, alarms, VIRGIL's latest take and uptime.
  - It needs a free Cloudflare account. **POCKET > SET UP** walks you through it in a board terminal tab and deploys a small relay to *your own* account.
  - Pair a phone by scanning a QR code, then add the page to your home screen. Each phone has its own token, and you can revoke one at any time.
  - It opens no home ports and has no actions. IPs, MACs, account names, serials and market data never leave the PC.
  - The board shows a one-time notice about Pocket (SET UP / LATER / NO THANKS), and `argus_setup.py` offers it at the end.
- VIRGIL's voice (optional, no account, all on your PC): `/voice engine kokoro` gives him a natural voice, and `/ears on` adds push-to-talk (hold Right Ctrl, ask, let go).
  - Set up from VIRGIL's chat: hash-locked packages and checksum-pinned models download only after you opt in. A dismissable tip points to it.
  - Speech-to-text uses the GPU only when there's VRAM to spare next to VIRGIL's model, otherwise the CPU. The mic is open only while you hold the key.
  - Key, mic, Whisper size and voice are set from chat. The MUTE chip is now a toggle.
  - VIRGIL stays read-only: a spoken question can never become a command.

## v0.1.4-alpha hotfix 1 - 2026-12-06

- Closing Argus with X now stays closed (only crashes relaunch).
- No more console windows popping up: VIRGIL's self-check no longer starts Ollama. He just sleeps and leaves a G.R.I.P.E. note when Ollama is off.

## v0.1.4-alpha - 2026-12-06

- VIRGIL becomes the ARGUS butler: calm British manners, and approve-to-act cards for stop qBit, reboot and re-check. Nothing runs without your click.
- Optional local voice: Windows' own voice by default, nothing to download. /voice on, /voice test, /mute (1 hour). He only speaks urgent alarms and answers to your questions.
- Hourly self-check: traps, data sources and Ollama, with self-heal from a fixed menu. Anything he can't fix lands on G.R.I.P.E. tagged [self].
- Grounding: facts come from board data, with source tags and a fact-checker. No invented alarms.
- MARKET: VIRGIL reads the MARKET lane correctly again.
- G.R.I.P.E.: resolved alarms close themselves once the check passes and things stay quiet.
- VRAM: background work no longer keeps the model loaded. GPU VRAM is graded amber from 85% and red from 95%, honestly attributed, and a round is never green while it's high.

## v0.1.3-alpha hotfix 4 - 2026-12-06

- Updating no longer leaves your board shut down: a running board restarts by itself
- VIRGIL answers fact questions from the board's own data, tags his sources and fact-checks his answers
- VIRGIL reads the MARKET lane's live numbers (shows 'no data' instead of 0)
- VIRGIL checks himself every hour and can fix a few known problems from a fixed menu
- VIRGIL the butler: asks before acting with approve cards, tidies his own G.R.I.P.E. list
- VIRGIL can speak: /voice on uses Windows' own voice (Piper is optional), /mute for an hour of quiet

## v0.1.3-alpha hotfix 3 - 2026-12-06

- Rail chat: you can select and copy message text, and each message shows its time
- VIRGIL remembers your recent chat, archives and summarises older chats, and keeps learned facts in /notes (never mistaken for live alarms)
- New G.R.I.P.E. board: VIRGIL's to-do tile built only from real alarms, add your own with /gripe, tick DONE or NAH

## v0.1.3-alpha hotfix 2 - 2026-12-06

- FILES no longer stays on 'board is locked' after you unlock the board
- VIRGIL remembers: /remember adds a note, /notes lists them, /forget removes one (kept in your private %APPDATA%\Argus\virgil_notes.md)

## v0.1.3-alpha hotfix 1 - 2026-12-05

- Taskbar shows the Argus eye instead of the Python icon (the window and the Start Menu shortcut now carry the Argus app ID)
- Installer skips the Microsoft Store build of Python, which runs sandboxed
- Small fixes now ship as hotfixes of the current version

## v0.1.3-alpha - 2026-12-05

- VIRGIL works on any PC: he sleeps until you pick a model, /setup in his chat suggests one that fits your GPU, /use downloads it
- VIRGIL's GPU check is sized from the model you picked, says "GPU memory in use by other apps" instead of blaming a game, and can fall back to the CPU (/auto, /gpu, /cpu)
- Clear hint when Ollama isn't installed or isn't running; the setup wizard offers VIRGIL as an optional step
- Terminal falls back to Windows PowerShell, then cmd, when PowerShell 7 is missing
- Glass: solid dark background when Windows transparency effects are off, instead of a grey window
- Lock banner shows the right command, and SET UP LOCK creates your first account from the board
- LUMO chat target only shows where Lumo Desktop is installed
- MARKET: the day % is the real day change again

## v0.1.2-alpha - 2026-12-05

- Security hardening from a pre-release audit: safer folder downloads in FILES, escaped remote text in tiles, stricter host and user checks
- Installer pinned to the release tag, with hash-locked Python dependencies
- Now MIT licensed, in a fresh public-ready repository
- Stronger pre-push privacy scan (fund names, tickers, commit messages, images)

## v0.1.1-alpha - 2026-12-05

- Glass panels no longer go missing, and the whole window stops flickering
- LINUX BOX auto-detect: ADD + probes a machine and builds its lane (OS, CPU, drives, SMART, Docker, qBittorrent speeds), with pin, hide and rescan
- Generic alarm rules for auto-detected boxes, with no double alarms or empty alarm text
- MARKET: edit your book from the tile (add, edit, delete, CSV import), and MARKET is always offered in ADD +
- VIRGIL reconnects by itself after a locked boot
- NAS uptime keeps the days
- Lane command payloads are no longer written to the log

## v0.1.0-alpha - 2026-12-05

- New ADD + chooser: add machines over SSH (key login test), add lanes, reattach detached ones
- Generic LINUX BOX lane - add as many as you like
- Rebranded to Argus HUD everywhere; version shown in the header and window title
- One-line pull-and-build installer with first-run setup wizard (no .exe)
- All personal settings live in %APPDATA%\Argus, never in the app folder
- Embedded terminal fixes: input in the wrong spot, vanishing echo, repeated commands, dead Enter

