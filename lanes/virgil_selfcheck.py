"""VIRGIL self-check: hourly (first run 10 min after boot) and on /selfcheck.

He checks himself; he never rewrites himself. Every repair comes from the
fixed list below, each one logged. Anything else he finds goes on the
G.R.I.P.E. board as a [self] item with the evidence, so the owner hears
about it before he ever asks.

CHECKS
  traps   the trap questions route to the right fact kind, every fact
          builder runs, and the post-answer fact-checker flags or drops the
          list he once invented (52 deleted files, drive 3, GPU 85C...) when
          it is given no data. No model involved. Plus one real banter call,
          only if the model is already warm and nobody else is using it.
  data    market_read agrees with the MARKET lane (a book with prices must
          not read as "no data"); VIRGIL reads activity.log at the
          configured hud_dir and it is fresh while he is on watch;
          gripe.json, the chat log and the chat summary parse; notes decode.
  ollama  /api/tags answers; Ollama errors since the last check; VRAM
          headroom for a cold model.

SELF-HEAL WHITELIST (nothing else, ever)
  1. Ollama not answering on this PC -> start `ollama serve` (local exe only)
  2. VRAM short for a cold model -> a smaller downloaded model from the
     virgil_models ladder for the next hour, then back
  3. corrupt virgil_chat.jsonl / virgil_memory.json / gripe.json -> moved
     aside to <name>.corrupt-<stamp>, start fresh
  4. trap check failed twice in a row -> virgil_host rolls back to the
     last-good copy of local_ai.py (kept after a clean self-check)

This module is stateless (state lives in local_ai._SELF), so local_ai
reloads it before every run: edits here apply on the next check.
"""
import datetime
import json
import os
import subprocess
import time
from pathlib import Path

import argus_config as _cfg
import virgil_models as vm

TRAPS = (("what's in GRIPE", "gripe"), ("you anything in GRIPE", "gripe"),
         ("anything wrong?", "alarms"), ("how are the drives", "drives"),
         ("is the vpn up?", "services"), ("how's my portfolio?", "market"),
         ("do u hate something?", None), ("wassup", None))
HALLUCINATION = ("Alarms:\n"
                 "1. SnapRAID sync failed at 03:00, 52 files deleted.\n"
                 "2. Pending reallocation on drive 3.\n"
                 "3. GPU 85°C, throttling.\n"
                 "4. DARNER-CHECK build ready.\n"
                 "Nothing else, choom.")
PROSE = "SnapRAID sync failed with 52 files deleted and the GPU sits at 85C."
INVENTED = ("SnapRAID sync failed", "52 files", "drive 3", "85", "DARNER-CHECK")

LOG_STALE_S = 2 * 3600         # activity.log must move within this while on watch
ERRORS_GRIPE = 5               # Ollama errors per hour before it's a gripe
HEAL_SECS = 3600               # smaller-model fallback lasts this long
NO_WINDOW = 0x08000000
DETACHED = 0x00000008
_popen = subprocess.Popen      # the one process start allowed (tests swap it)
_sleep = time.sleep


class Run:
    def __init__(self, ai):
        self.ai = ai
        self.lines, self.healed, self.problems = [], [], []
        self.trap_ok = True

    def ok(self, msg):
        self.lines.append("ok: " + msg)

    def info(self, msg):
        self.lines.append("info: " + msg)

    def fixed(self, msg):
        self.healed.append(msg)
        self.lines.append("FIXED: " + msg)
        self.ai._log("self-check FIXED: " + msg)

    def problem(self, check, todo, why):
        """Not fixable from the whitelist: a [self] gripe with the evidence."""
        self.problems.append(check)
        self.lines.append(f"PROBLEM: {todo} (because: {why})")
        self.ai._log(f"self-check PROBLEM [{check}]: {why}")
        try:
            self.ai.gripe_store.add_self(check, todo, why)
        except Exception as e:
            self.ai._log(f"self-check gripe failed: {e!r}")


# ------------------------------------------------------------------ traps --
def check_traps(r):
    ai, bad = r.ai, []
    for q, want in TRAPS:
        got = ai._fact_kind(q)
        if got != want:
            bad.append(f"'{q}' routed to {got}, not {want}")
    for kind, fn in ai._FACTS.items():
        try:
            lines = fn()
            if not lines or not all(isinstance(l, str) and l.startswith("[")
                                    for l in lines):
                bad.append(f"{kind} facts came back untagged or empty")
        except Exception as e:
            bad.append(f"{kind} facts crashed: {type(e).__name__}: {e}")
    for text in (HALLUCINATION, PROSE):       # no data given: all of it is invented
        try:
            lines, _, _ = ai._fact_check(text, "", [])
        except Exception as e:
            bad.append(f"fact-checker crashed: {type(e).__name__}: {e}")
            continue
        for l in lines:
            if any(t in l for t in INVENTED) and ai.UNVERIFIED not in l:
                bad.append(f"invented line got through: {l[:60]}")
    r.trap_ok = not bad
    if bad:
        r.lines.append("FAIL: trap check: " + "; ".join(bad[:3]))
        ai._log("self-check trap FAIL: " + "; ".join(bad))
    else:
        r.ok(f"trap check ({len(TRAPS)} prompts, fact-checker, {len(ai._FACTS)} fact kinds)")


def check_banter(r):
    """One real model call, only when he's warm and idle. Info only: the
    checker catches what the model invents; this counts how much it tried."""
    ai = r.ai
    if not ai.enabled():
        return
    try:
        ok, why = ai._preflight(background=True)
    except Exception:
        return
    if not ok or why != "warm":
        r.info("banter check skipped (model not warm)")
        return
    if not ai._GEN.acquire(blocking=False):
        r.info("banter check skipped (VIRGIL busy)")
        return
    try:
        real = [m for _, m in ai._alarm_rows()]
        q = ("Self-check. In at most two short lines, is anything on fire? Use "
             "only this data.\n[Alarms currently on the rail: "
             + ("; ".join(real[-5:]) if real else "none") + "]")
        ans, _ = ai._run(why, ai.ask, q, ai._system(chat=True), 1, False, None,
                         ai.TEMP_FACT, bg=True)          # warm only: keep_alive 30s
        _, flagged, dropped = ai._fact_check(ans or "", q, real)
        r.info(f"banter check: model answered, checker flagged {flagged}, "
               f"dropped {dropped}")
    except Exception as e:
        r.info(f"banter check failed: {type(e).__name__}")
    finally:
        ai._GEN.release()


# ------------------------------------------------------------------- data --
def check_market(r):
    ai = r.ai
    snap = ai._snap()
    st = (snap or {}).get("stock")
    if not isinstance(st, dict):
        r.info("market check skipped (no MARKET lane in board data)")
        return
    book, quotes = st.get("book") or [], st.get("quotes") or {}
    if not (book and quotes):
        r.ok("market: lane has no priced book, nothing to compare")
        return
    out = ai.t_market_read()
    if out.startswith("no data"):
        r.problem("market", "VIRGIL can't read the MARKET lane: update ARGUS "
                  "(his market_read is out of step with the lane)",
                  f"market_read said '{out[:70]}' while the MARKET lane holds "
                  f"{len(book)} holding(s) with prices")
    else:
        r.ok("market_read matches the MARKET lane")


def check_rail_log(r):
    ai = r.ai
    want = _cfg.hud_dir() / "activity.log"
    have = Path(ai.ACTIVITY)
    try:
        same = have.resolve() == want.resolve()
    except OSError:
        same = str(have) == str(want)
    if not same:
        r.problem("rail-path", "VIRGIL reads a different rail log than the "
                  "board writes: restart the board", "activity.log path is not "
                  "the configured hud_dir")
        return
    if not ai.enabled():
        r.ok("rail log path")
        return
    try:
        age = time.time() - have.stat().st_mtime
    except OSError:
        age = None
    if age is None or age > LOG_STALE_S:
        r.problem("rail-stale", "The rail log stopped moving: check that the "
                  "board is running and its rail writes",
                  "activity.log " + ("is missing" if age is None else
                                     f"last written {age / 3600:.1f}h ago")
                  + " while VIRGIL is on watch")
    else:
        r.ok("rail log fresh")


def _stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _move_aside(r, path, label):
    dst = path.with_name(f"{path.name}.corrupt-{_stamp()}")
    try:
        path.replace(dst)
        r.fixed(f"{label} was corrupt: moved aside to {dst.name}, started fresh")
    except OSError as e:
        r.problem("corrupt-" + label.split()[0].lower(),
                  f"{label} is corrupt and could not be moved: move "
                  f"{path.name} out of the ARGUS folder", repr(e)[:120])


def _bad_json(path):
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return False
    except (ValueError, UnicodeDecodeError):
        return True


def _bad_jsonl(path):
    try:
        rows = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except UnicodeDecodeError:
        return True
    bad = 0
    for l in rows:
        try:
            if not isinstance(json.loads(l), dict):
                bad += 1
        except ValueError:
            bad += 1
    return bool(rows) and bad * 2 > len(rows)    # one torn line is fine


def check_files(r):
    ai = r.ai
    checks = ((Path(ai.CHATLOG), "chat log", _bad_jsonl, ai._CHAT_LOCK),
              (Path(ai.MEMORY), "chat summary", _bad_json, None),
              (Path(ai.gripe_store.FILE), "G.R.I.P.E. file", _bad_json,
               ai.gripe_store._LOCK))
    clean = []
    for path, label, bad, lock in checks:
        if not path.is_file():
            continue
        if lock:
            with lock:
                broken = bad(path)
                if broken:
                    _move_aside(r, path, label)
        else:
            broken = bad(path)
            if broken:
                _move_aside(r, path, label)
        if not broken:
            clean.append(label)
    notes = Path(ai.NOTES)
    if notes.is_file():
        try:
            notes.read_text(encoding="utf-8")
            clean.append("notes")
        except UnicodeDecodeError:
            r.problem("notes", "virgil_notes.md isn't valid UTF-8: open it and "
                      "re-save it as UTF-8", "notes file won't decode, so "
                      "VIRGIL runs without his memory")
    if clean:
        r.ok("files parse: " + ", ".join(clean))


# ----------------------------------------------------------------- ollama --
def _local(url):
    return url.rstrip("/") in (vm.DEFAULT_URL, "http://localhost:11434")


def _tags(url):
    try:
        return vm.api("/api/tags", url=url, timeout=5)
    except Exception:
        return None


def check_ollama(r):
    ai = r.ai
    if not ai.enabled():
        r.info("Ollama checks skipped (VIRGIL asleep)")
        return
    url = ai._ollama()
    tags = _tags(url)
    if tags is None:
        exe = vm.ollama_exe()
        if _local(url) and exe:
            try:
                _popen([exe, "serve"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=NO_WINDOW | DETACHED, close_fds=True)
            except Exception as e:
                ai._log(f"self-check: ollama serve failed to start: {e!r}")
            for _ in range(8):
                _sleep(1)
                tags = _tags(url)
                if tags is not None:
                    break
            if tags is not None:
                r.fixed("Ollama wasn't answering: started `ollama serve`")
        if tags is None:
            r.problem("ollama-down", vm.not_running_hint(url),
                      "Ollama's /api/tags didn't answer"
                      + (" even after starting it" if _local(url) and exe else ""))
            return
    else:
        r.ok("Ollama answers")
    n = int(ai._STATS.get("ollama_err", 0))
    delta = max(0, n - int(ai._SELF.get("err_seen", 0)))
    ai._SELF["err_seen"] = n
    if delta >= ERRORS_GRIPE:
        r.problem("ollama-errors", "Ollama keeps failing on VIRGIL's calls: "
                  "update Ollama or pick another model with /setup",
                  f"{delta} Ollama errors since the last self-check")
    elif delta:
        r.info(f"{delta} Ollama error(s) since the last check")
    check_vram(r, tags)


def check_vram(r, tags):
    ai = r.ai
    c = ai._vcfg()
    model = c["model"]
    if c["device"] == "cpu" or ai._SELF.get("heal"):
        return
    try:
        ps = ai._api("/api/ps", timeout=5)
        if any(model in (m.get("name"), m.get("model")) for m in ps.get("models", [])):
            r.ok("model is loaded")
            return
    except Exception:
        return
    g = ai._gpu()
    need = ai._need(model)
    if not (g and need):
        return
    free = g["total"] - g["used"]
    if free >= need:
        r.ok(f"VRAM headroom for {model}")
        return
    have = {m.get("name") for m in (tags or {}).get("models", [])}
    for _, m, _, _ in vm.LADDER:
        if m != model and m in have and vm.need_mib(m) < free:
            ai._SELF["heal"] = {"model": m, "until": time.time() + HEAL_SECS,
                                "from": model}
            ai._save_heal()
            r.fixed(f"VRAM short ({free} MiB free, {model} needs ~{need}): "
                    f"using {m} for the next hour")
            return
    r.info(f"VRAM short for {model} ({free} MiB free, needs ~{need}); "
           + ("CPU fallback covers it" if c["device"] == "auto" else
              "no smaller model downloaded"))


def expire_heal(r):
    ai = r.ai
    h = ai._SELF.get("heal")
    if h and time.time() >= h.get("until", 0):
        ai._SELF["heal"] = None
        ai._save_heal()
        r.fixed(f"fallback over: back to {h.get('from') or ai._vcfg()['model']}")


# ------------------------------------------------------------------- run --
def run(ai):
    """One full self-check. Returns {"ok", "trap_ok", "lines", "healed",
    "problems"}. Order: the trap check first, so a broken build is judged
    before anything else touches files."""
    r = Run(ai)
    for step in (expire_heal, check_traps, check_market, check_rail_log,
                 check_files, check_ollama, check_banter):
        try:
            step(r)
        except Exception as e:
            r.lines.append(f"FAIL: {step.__name__} crashed: {type(e).__name__}: {e}")
            ai._log(f"self-check {step.__name__} crashed: {e!r}")
            if step is check_traps:
                r.trap_ok = False
    host = ai._host()
    if r.trap_ok:
        ai._SELF["trap_fails"] = 0
        if not r.problems and host is not None and hasattr(host, "mark_good"):
            try:
                host.mark_good()
            except Exception as e:
                ai._log(f"self-check mark_good failed: {e!r}")
    else:
        ai._SELF["trap_fails"] = int(ai._SELF.get("trap_fails", 0)) + 1
        if ai._SELF["trap_fails"] >= 2:
            done = False
            if host is not None and hasattr(host, "rollback"):
                try:
                    done = bool(host.rollback("trap check failed twice"))
                except Exception as e:
                    ai._log(f"self-check rollback failed: {e!r}")
            if done:
                ai._SELF["trap_fails"] = 0
                r.fixed("trap check failed twice: rolled back to the last-good "
                        "local_ai.py")
            else:
                r.problem("trap", "VIRGIL's grounding checks fail and there is "
                          "no last-good copy to roll back to: update ARGUS",
                          "trap check failed twice in a row")
    ok = r.trap_ok and not r.problems
    return {"ok": ok, "trap_ok": r.trap_ok, "lines": r.lines,
            "healed": r.healed, "problems": r.problems}
