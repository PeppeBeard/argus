# Writing an Argus lane

A **lane** is one tile on the board: a Python half that gathers data, and a
JS/CSS half that draws it. This guide covers writing one, testing it on your
own board, and sending it in. Read [TRUST.md](TRUST.md) first. It explains
why lanes get reviewed before they ship and why some things are off limits.

- [What you need (no account)](#what-you-need-no-account)
- [Quick start](#quick-start)
- [How a lane runs](#how-a-lane-runs)
- [The Python half](#the-python-half)
- [The JS half](#the-js-half)
- [CSS](#css)
- [Settings and machine data](#settings-and-machine-data)
- [What the checker refuses, and why](#what-the-checker-refuses-and-why)
- [Try it on your board](#try-it-on-your-board)
- [Send it in](#send-it-in)

The worked example is [`lanes/countdown_lane.py`](../../lanes/countdown_lane.py)
(COUNTDOWN: days left until dates you list). The manifest format is in
[MANIFEST.md](MANIFEST.md).

## What you need (no account)

Writing a lane and running it on your own board needs **no account of any
kind**: no GitHub, no Cloudflare, no sign-up. It all happens on your PC.

| Step | Needs |
|---|---|
| write, check and try a lane | Argus installed, Python 3.12, a copy of the source |
| the JS part of the check | [Node.js](https://nodejs.org) 18 or newer. **Optional**: without it the checker skips that part and says so |
| share it with everyone (optional) | a free GitHub account, to open a pull request |

The kit's scripts use only the Python standard library, so there is no
`pip install`. They find everything relative to the folder they sit in
(your clone), plus your Argus install folder, which `try-lane.py` looks up
for you.

**Set up a fresh clone:**

```powershell
git clone https://github.com/PeppeBeard/argus.git
cd argus
python scripts\check-lane.py --all
```

No git? Download the source ZIP from GitHub instead (no account needed to
download), unpack it, and run the same command from that folder. `PASS` on
the sample lane (COUNTDOWN) means your setup works.

## Quick start

```powershell
python scripts\new-lane.py weather --title "WEATHER" --prefix wx --author your-github-handle --desc "Forecast for the place in lane_settings."
```

This writes two files from [`lanes/_template`](../../lanes/_template) and
checks them right away:

| File | What it is |
|---|---|
| `lanes/weather_lane.py` | the lane: `collect()`, optional `command()`, `CSS`, `BODY_HTML`, `RENDER_JS` |
| `lanes/weather.lane.json` | the manifest: who wrote it, what it touches, how it behaves when locked |

Edit, then check again:

```powershell
python scripts\check-lane.py weather
```

`PASS` means the rules below are met. It does not mean the lane is good. A
person still reads it.

## How a lane runs

```
every 2 s, board telemetry thread           page (WebView2), every 2 s
──────────────────────────────────          ─────────────────────────────
collect({}) ──► snapshot["weather"] ──────► render_weather(d)
                                             d.weather = what collect returned
button click ◄── command(cmd) ◄─ lane_cmd('weather', json) ◄─ wxAct(...)
```

- `manifest.py` lists the lanes the board installs. Installed lanes show
  up in **ADD +**. The user decides which ones sit on the board.
- **Hot reload.** When a lane file is saved, the board imports it again,
  checks the contract and pushes the new JS and CSS into the running page.
  No restart. A broken save is rejected and the old version keeps running.
  Because of this, the module's top level runs **again on every save**, and
  so does `RENDER_JS`. Most rules below follow from that.
- **Lock.** With accounts set up, the board locks. `lane_cmd` is refused
  while it is locked (the host gates the whole API), but `collect()` keeps
  running, because the tiles stay visible behind the lock screen. Your
  `collect()` decides what a locked board shows.

## The Python half

The module must define these (the checker reads them as literals):

| Name | Value |
|---|---|
| `LANE_ID` | `"weather"`, the same as the manifest `id` and the file name |
| `TITLE` | the tile header, the same as the manifest `title` |
| `RENDER_FN` | `"render_weather"` |
| `COLLECT_KEYS` | every key `collect()` returns, each starting with `weather_` |
| `CONSUME_KEYS` | `[]` (reading another lane's keys ties you to its internals) |
| `BODY_HTML` | `'<div id="lweather">&gt; loading...</div>'`, only the empty root |
| `CSS` | `lane_layout.css("#lweather") + """...your rules..."""` |
| `RENDER_JS` | one `r"""..."""` string |
| `def collect(ctx=None)` | returns a dict, the data for the page |
| `def command(cmd, *_)` | optional, handles button presses |

**collect()** runs on the board's single telemetry thread every 2 seconds,
one lane after another. A slow lane makes every tile lag, so:

- Stay well under a second. If a source is slow (a web API, SSH), fetch it
  every few minutes and cache the result in a module-level dict. Return the
  cache from `collect()`.
- Exceptions are caught. The page gets `d.weather._err` and the tile shows
  it. Raising is fine; hanging is not, so always pass a `timeout`.
- Return only what the tile shows. The snapshot also feeds the local AI and
  the board log.
- When `shows_when_locked` is `false` (the default), start with:

  ```python
  if not _unlocked():
      return {"weather_locked": True, ...empty values...}
  ```

**command(cmd)** gets the JSON string the page sent. Parse it, check the
`op` against a fixed list, and never pass what the page sent to a shell,
a path or a URL. Refuse while locked, even though the host already does.
Return `{"ok": bool, "msg": str, ...}`.

**Imports.** You get the standard library, `psutil`, and three board modules:

- `lane_layout`, the shared tile look. Call `importlib.reload(lane_layout)` at the top, as the template does.
- `argus_config`, for config.json.
- `overwatch_auth`, for `unlocked()`.

`urllib.request` needs the `network` permission, `subprocess` needs
`subprocess`, and `paramiko` needs `ssh`. Anything else, such as a new pip
package or another board module, needs a maintainer to agree first. Open an
issue before you build on it.

**Module state** such as caches and toggles lives in module-level dicts. It
resets when the file is saved or the board restarts. Keep anything that
must last in Python, never in browser storage, because that outlives the
lock screen.

## The JS half

All lanes share one page. Your JS runs next to every other tile's, and
`RENDER_JS` is evaluated again on every hot reload. So:

1. **Only `var` and `function` at the top level, all starting with your
   `js_prefix`.** With prefix `wx`, that means `wxMount`, `wxAct` and
   `var WX = WX || {...}`. The one exception is `render_weather`. A
   top-level `let`/`const`/`class` breaks on the second evaluation: either
   it throws "already declared", or the reloaded code gets its own copy of
   the state while `onclick` handlers still point at the old one.
   `var X = X || {...}` keeps your state across a reload.
2. **Build the DOM in `wxMount()`.** `BODY_HTML` is only the empty root.
   `wxMount()` finds `#lweather`, builds the inner elements once, and
   returns the part you redraw. Call it at the start of `render_weather`,
   so a reload that hands you a fresh root just builds it again.
3. **No top-level side effects.** Top-level code only declares. No DOM
   access, no listeners, no timers. The checker loads your JS twice in node
   without a DOM to prove this.
4. **`render_weather(d)` must survive any `d`**: `{}`, a missing lane key,
   `_err`, or the locked payload. The checker calls it with each of those.
5. **Talk to Python only through `lane_cmd`, with your own id:**

   ```js
   r = JSON.parse(await window.pywebview.api.lane_cmd('weather', JSON.stringify({op: 'refresh'})));
   ```

6. **Escape data.** Wrap every value from `d` in `esc()`. Prefer
   `laneSetHtml(el, html)` over `el.innerHTML = ...`, because it only
   changes what changed, so there is no flicker and no lost focus.

Helpers the board gives you: `esc(s)`, `laneSetHtml(el, html)`,
`heroHtml({num, unit, lab, alert})`, `cardHtml({lab, val, pct, hot})` and
`rowHtml(...)`. These classes come from `lane_layout`: `.hero-row`, `.grp`
(section header), `.grid` and `.card`.

## CSS

Every selector starts with your root, `#lweather`, including those inside
`@media` and `@container`. Unscoped CSS would restyle the whole board. Use
the board's colour variables: `--red`, `--yellow`, `--purple`, `--dim`,
`--text` and `--border`.

## Settings and machine data

Nothing about the user's machines goes in code: no host, IP, MAC, user name,
path, city or API key. The lane reads its own block of
`%APPDATA%\Argus\config.json`:

```json
"lane_settings": {
  "weather": {"latitude": 52.37, "longitude": 4.9, "units": "metric"}
}
```

```python
def _settings():
    s = (_cfg.get("lane_settings") or {}).get(LANE_ID) or {}
    return s if isinstance(s, dict) else {}
```

Declare every key under `settings` in the manifest, with its type, a
description and a default. Treat the values as untrusted (a hand-edited
file): check types, clamp numbers, cap lengths. If a lane has to read other
config, such as a machine from `machines`, the checker warns and the PR has
to say why.

Example values in docs and defaults use `192.0.2.x` (an address range
reserved for documentation), never a real one.

## What the checker refuses, and why

| Rule | Why |
|---|---|
| top-level code other than imports, constants and defs | it runs again on every save. A thread started there multiplies |
| `eval`, `exec`, `compile`, `__import__`, `importlib.import_module` | code that review can't see |
| `os.system`, `os.popen`, `shell=True`, `os.exec*`/`spawn*` | shell strings are how injections happen. Pass argument lists |
| `ctypes`, `pickle`, `marshal`, `winreg`, `multiprocessing` | native calls, code loading, the registry, hidden processes |
| an import, file write or file read that isn't in `permissions` | the manifest has to tell the truth about what the lane does |
| a URL whose host isn't in `endpoints` | the reviewer checks every host the lane calls |
| a hard-coded IP (other than 127.0.0.1 or 192.0.2.x), MAC, `.lan`/`.local` name, home path or email | personal data, which belongs in config.json |
| a hit from `privacy-scan.py` | when run locally, your own config values (hosts, users, names) are checked too |
| JS `let`/`const`/`class` at the top level, or globals without the prefix | hot reload and the shared page |
| JS `fetch`, `XMLHttpRequest`, `WebSocket`, dynamic `import()` | all network goes through Python, where review sees it and the lock applies |
| `localStorage`, `sessionStorage`, `indexedDB`, cookies | stored data outlives the lock screen |
| `setInterval` | it stacks up on every reload. The board already calls `render_` every 2 s |
| `pywebview.api.<anything but lane_cmd>`, or `lane_cmd` to another lane | a lane can't power off machines or open terminals |
| `.parentNode`, `.closest`, `PINNED`, `NET_HOST`, `WOL_OK` | stay inside your own tile |
| unscoped CSS, or `BODY_HTML` with markup | they break other tiles and hot reload |

Warnings (`warn`) don't fail CI, but the reviewer will ask about them.
`--strict` makes them fail too.

## Try it on your board

The board runs from its install folder, not from your clone. `try-lane.py`
finds that folder, checks the lane, copies it in and switches it on:

```powershell
python scripts\try-lane.py weather
```

1. Within about 2 seconds the board hot-adds it. Open **ADD +** and attach it.
   If nothing appears, the CONSOLE tab shows `HOT-ADD weather REJECTED: <reason>`.
2. Edit the copy in the install folder. Every save hot-reloads the tile.
   When it works, copy it back to your clone and run the checker.
3. `python scripts\try-lane.py weather --remove` takes it out again.

`python scripts\try-lane.py --where` prints the folder it found. It tries
`--to <folder>` first, then the `ARGUS_APP_DIR` environment variable, then
the folder of the `ARGUS_BOOT` task the installer creates, then the
installer's default `%LOCALAPPDATA%\Argus\app`. If you installed with
`install.ps1 -Dir <folder>`, it finds that through the task, or pass `--to`.

An Argus update replaces the install folder, which removes your test copy.
Your `lane_settings` in `%APPDATA%\Argus` stay. That is on purpose: the only
lanes that survive updates are the ones that ship with Argus.

`python scripts\new-lane.py ... --register` adds the id to `manifest.py` in
your **clone**. Use it when your PR should switch the lane on for everyone
(the reviewer decides).

## Send it in

**Optional.** A lane that only you use never has to leave your PC. Sharing it
means a pull request on GitHub, which needs a free GitHub account.

1. Fork, branch, and add **only** `lanes/<id>_lane.py` and
   `lanes/<id>.lane.json`, plus a `manifest.py` line if you want it
   installed. Changes to board code go in a separate PR.
2. Run `python scripts\check-lane.py <id>`, and
   `python scripts\privacy-scan.py` to check your config values against
   your whole branch.
3. Open the PR. CI runs the checker on the lanes you changed (`lane-check`).
   Fill in the checklist in the PR template: what the lane does, every
   endpoint and why, and what a locked board shows.
4. A maintainer reads every line. Expect questions about warnings,
   permissions and endpoints.
