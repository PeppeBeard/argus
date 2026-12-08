r"""ARGUS POCKET - guided setup. Deploys the phone relay to YOUR Cloudflare account.

Started by the board (POCKET -> SET UP opens it in a terminal tab), by
`argus_setup.py`, or by hand:

    python lanes\pocket_setup.py            set up / repair (safe to re-run)
    python lanes\pocket_setup.py --remove   delete the Worker, turn Pocket off

Needs Node.js (for Cloudflare's `wrangler` tool) and a free Cloudflare
account. Your Cloudflare login happens in your browser, between you and
Cloudflare: Argus never sees your password.

What it does, step by step (each step is checked before the next):
  1. finds wrangler (installed, or `npx wrangler@4`)
  2. checks you are logged in to Cloudflare, or runs `wrangler login`
  3. creates (or reuses) the KV namespace "argus-pocket"
  4. writes %APPDATA%\Argus\pocket\worker\ (a copy of pocket\worker with
     your KV id filled in) and deploys it
  5. makes a new random push token, hands it to `wrangler secret put` via
     stdin (never on a command line) and saves it in pocket\secrets.json
  6. pushes a test snapshot and reads it back with a throwaway device token,
     then revokes that token
  7. sets "pocket": {"enabled": true, "url": ...} in config.json. The
     running board picks it up by itself; no restart.
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import argus_config as C   # noqa: E402
import pocket              # noqa: E402

SRC = HERE.parent / "pocket" / "worker"
WORK = pocket.POCKET_DIR / "worker"
NS_TITLE = "argus-pocket"
DEFAULT_NAME = "argus-pocket"
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,52}[a-z0-9]$")
# wrangler runs INSIDE the board's terminal tab and shares its console (no
# new window opens): `wrangler deploy` may ask the user to pick a
# workers.dev subdomain, so it must be able to read that console.
_IN_TAB = 0


def say(msg=""):
    print(msg, flush=True)


def step(msg):
    say(f"\n\x1b[95m== {msg}\x1b[0m")


def bad(msg):
    say(f"\x1b[91m  ! {msg}\x1b[0m")


def ok(msg):
    say(f"\x1b[92m  {msg}\x1b[0m")


def ask(q, default=""):
    try:
        a = input(f"{q}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        a = ""
    return a or default


def yes(q, default=True):
    a = ask(f"{q} ({'Y/n' if default else 'y/N'})").lower()
    return default if not a else a.startswith("y")


class Fail(Exception):
    pass


# ------------------------------------------------------------- wrangler ---
def wrangler_cmd():
    w = shutil.which("wrangler")
    if w:
        return [w]
    npx = shutil.which("npx")
    if npx:
        return [npx, "--yes", "wrangler@4"]
    return None


def run(cmd, args, stdin=None, capture=True, cwd=None):
    """Run wrangler. capture=False streams to the terminal (login, deploy)."""
    env = dict(os.environ, WRANGLER_SEND_METRICS="false", NO_COLOR="1")
    if capture:
        r = subprocess.run(cmd + args, input=stdin, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", cwd=cwd, env=env,
                           creationflags=_IN_TAB)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    # stream AND keep the output: deploy may ask questions (a new account picks
    # its workers.dev subdomain), so stdin stays the terminal and partial
    # lines (prompts) are shown as they arrive.
    p = subprocess.Popen(cmd + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         cwd=cwd, env=env, creationflags=_IN_TAB)
    buf = []
    while True:
        chunk = p.stdout.read1(4096)
        if not chunk:
            break
        t = chunk.decode("utf-8", "replace")
        buf.append(t)
        sys.stdout.write(t)
        sys.stdout.flush()
    return p.wait(), "".join(buf)


def find_ns(cmd):
    code, out = run(cmd, ["kv", "namespace", "list"])
    if code:
        raise Fail("could not list KV namespaces:\n" + out[-800:])
    a, b = out.find("["), out.rfind("]")
    if a < 0 or b < a:
        return None
    try:
        items = json.loads(out[a:b + 1])
    except ValueError:
        return None
    for n in items:
        t = str(n.get("title", ""))
        if t == NS_TITLE or t.endswith("-" + NS_TITLE):
            return n.get("id")
    return None


def write_worker(name, kv_id):
    (WORK / "src").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SRC / "src" / "index.js", WORK / "src" / "index.js")
    tpl = (SRC / "wrangler.template.jsonc").read_text(encoding="utf-8")
    out = (tpl.replace("__WORKER_NAME__", name).replace("__KV_ID__", kv_id)
              .replace("__MAIN__", "src/index.js"))
    (WORK / "wrangler.jsonc").write_text(out, encoding="utf-8")


def http(method, url, body=None, token=None):
    req = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"User-Agent": pocket.UA, "Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def wait_live(url, tries=20):
    for _ in range(tries):
        try:
            if http("GET", url + "/health").get("ok"):
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def self_test(url, push_tok):
    """Push a fake snapshot, read it back as a throwaway device, revoke it."""
    fake = {"v": 1, "ts": int(time.time()), "board": {"name": "setup test", "up_s": 0},
            "tiles": [{"id": "setup", "label": "SETUP TEST", "state": "ok"}],
            "alarms": [], "virgil": None}
    http("POST", url + "/push", fake, push_tok)
    dev = secrets.token_urlsafe(32)
    h = hashlib.sha256(dev.encode()).hexdigest()
    try:
        http("POST", url + "/admin/devices", {"op": "add", "hash": h, "name": "setup-test"}, push_tok)
    except urllib.error.HTTPError as e:
        if e.code == 409:
            raise Fail("10 phones are paired already; revoke one on the board, then re-run")
        raise
    try:
        for _ in range(10):                      # KV is eventually consistent
            r = http("GET", url + "/snap", token=dev)
            if (r.get("snap") or {}).get("board", {}).get("name") == "setup test":
                return True
            time.sleep(3)
        return False
    finally:
        http("POST", url + "/admin/devices", {"op": "revoke", "id": h[:12]}, push_tok)


def save_config(**kw):
    def f(cfg):
        p = cfg.setdefault("pocket", {})
        p.update(kw)
        p.setdefault("interval_s", pocket.DEFAULT_INTERVAL)
    C.edit(f)


# ---------------------------------------------------------------- flows ---
def setup():
    say("\x1b[91m== ARGUS POCKET setup ==\x1b[0m")
    say("A read-only phone view of this board. The board pushes a small status")
    say("snapshot (tile health, alarms, VIRGIL's latest take, uptime) to a relay in")
    say("YOUR OWN free Cloudflare account; your phone reads it from there.")
    say("No IPs, MACs, account names, drive serials or market data are ever sent,")
    say("no port is opened at home, and the phone cannot control anything.")
    if not yes("\nContinue?"):
        return 0

    step("1/7 Node.js + wrangler")
    cmd = wrangler_cmd()
    if not cmd:
        bad("Node.js was not found. Install the LTS version from https://nodejs.org")
        bad("then press SET UP again.")
        return 1
    code, out = run(cmd, ["--version"])
    if code:
        raise Fail("wrangler would not start:\n" + out[-600:])
    ok(f"wrangler {out.strip().splitlines()[-1] if out.strip() else ''}")

    step("2/7 Cloudflare login")
    code, out = run(cmd, ["whoami"])
    if code or "not authenticated" in out.lower():
        say("  A browser window opens. Log in to Cloudflare (or create a free")
        say("  account) and allow wrangler. Come back here when it says so.")
        code, _ = run(cmd, ["login"], capture=False)
        if code:
            raise Fail("Cloudflare login did not finish")
        code, out = run(cmd, ["whoami"])
        if code:
            raise Fail("still not logged in:\n" + out[-600:])
    ok("logged in")

    step("3/7 KV namespace")
    kv = find_ns(cmd)
    if not kv:
        code, out = run(cmd, ["kv", "namespace", "create", NS_TITLE])
        if code:
            raise Fail("could not create the KV namespace:\n" + out[-800:])
        kv = find_ns(cmd)
    if not kv:
        raise Fail("created the KV namespace but could not find it again")
    ok(f"using KV namespace {NS_TITLE}")

    step("4/7 Deploy the relay")
    cur = pocket.settings()
    old = re.match(r"https://([a-z0-9-]+)\.", cur["url"] or "")
    while True:
        name = ask("  Worker name", old.group(1) if old else DEFAULT_NAME).lower()
        if NAME_RX.match(name):
            break
        bad("lowercase letters, digits and dashes only")
    write_worker(name, kv)
    code, out = run(cmd, ["deploy"], cwd=str(WORK), capture=False)
    if code:
        raise Fail("deploy failed (see above)")
    m = re.search(r"https://" + re.escape(name) + r"\.[A-Za-z0-9-]+\.workers\.dev", out)
    if not m:
        bad("deployed, but the workers.dev address was not in wrangler's output.")
        say("  Cloudflare dashboard > Workers & Pages > " + name + " shows it.")
        while True:
            u = ask("  Paste the https://...workers.dev address").rstrip("/")
            if re.match(r"^https://[A-Za-z0-9.-]+\.workers\.dev$", u):
                break
        url = u
    else:
        url = m.group(0)
    ok(url)

    step("5/7 Push token")
    tok = secrets.token_urlsafe(32)
    code, out = run(cmd, ["secret", "put", "PUSH_TOKEN"], stdin=tok + "\n", cwd=str(WORK))
    if code:
        raise Fail("could not set the PUSH_TOKEN secret:\n" + out[-600:])
    pocket.POCKET_DIR.mkdir(parents=True, exist_ok=True)
    pocket._write_json(pocket.SECRETS, {"push_token": tok, "at": int(time.time())})
    ok("new push token set and saved (phones already paired keep working)")

    step("6/7 Test")
    if not wait_live(url):
        raise Fail(f"{url}/health did not answer. Try SET UP again in a minute.")
    time.sleep(2)                               # the new secret takes a moment
    passed = False
    for _ in range(5):
        try:
            passed = self_test(url, tok)
            break
        except Fail:
            raise
        except Exception as e:
            say(f"  waiting for the relay ({e})")
            time.sleep(5)
    if not passed:
        raise Fail("the relay is up but the test snapshot did not come back")
    ok("pushed a test snapshot and read it back")

    step("7/7 Turn it on")
    save_config(enabled=True, url=url)
    ok("Pocket is ON. The board starts pushing within a minute.")
    say("\nNext: on the board press POCKET > PAIR PHONE and scan the code with")
    say("your phone. Then use your browser's 'Add to Home Screen'.")
    return 0


def remove():
    step("Remove Argus Pocket")
    cur = pocket.settings()
    m = re.match(r"https://([a-z0-9-]+)\.", cur["url"] or "")
    if not yes("Delete the relay Worker from your Cloudflare account and turn Pocket off?", False):
        return 0
    cmd = wrangler_cmd()
    if m and cmd and (WORK / "wrangler.jsonc").exists():
        code, out = run(cmd, ["delete", "--name", m.group(1), "--force"], cwd=str(WORK))
        say(out[-800:])
        if code:
            bad("wrangler delete failed; remove it in the Cloudflare dashboard if needed")
    save_config(enabled=False, url="")
    try:
        pocket.SECRETS.unlink()
    except FileNotFoundError:
        pass
    ok("Pocket is off and its token is gone. The KV namespace 'argus-pocket' is kept;")
    ok("delete it in the Cloudflare dashboard if you want it gone too.")
    return 0


def main(argv):
    try:
        rc = remove() if "--remove" in argv else setup()
    except Fail as e:
        bad(str(e))
        rc = 1
    except KeyboardInterrupt:
        say("\nCancelled. Nothing after the last finished step was changed.")
        rc = 1
    if os.environ.get("ARGUS_POCKET_NOWAIT") != "1":
        try:
            input("\nPress Enter to close this tab.")
        except EOFError:
            pass
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
