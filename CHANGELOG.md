# Changelog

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

