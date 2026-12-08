"""Argus first-run setup: add your machines, test SSH, write config.json.

    python argus_setup.py            (the installer runs this for you)

What it does, in plain words:
  1. Makes sure you have an SSH key (offers to create ~/.ssh/id_ed25519).
  2. For each machine: asks IP + user, checks port 22, then tries a
     key login. If the key isn't on the machine yet, it offers to copy
     your PUBLIC key over; ssh itself asks for that password once.
     Argus never sees or stores a password.
  3. Optional: VIRGIL, the local AI. Checks for Ollama and your GPU's
     memory, suggests a model that fits, and can download it. Skip it and
     VIRGIL stays asleep; set him up later with /setup in his chat.
  4. Writes %APPDATA%\\Argus\\config.json (merging with what's there).

Run it again any time to add or change a machine.
"""
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lanes"))
import argus_config as C  # noqa: E402
import virgil_models as VM  # noqa: E402

SSH = shutil.which("ssh") or r"C:\Windows\System32\OpenSSH\ssh.exe"
KEYGEN = shutil.which("ssh-keygen") or r"C:\Windows\System32\OpenSSH\ssh-keygen.exe"
KEY = Path.home() / ".ssh" / "id_ed25519"

ROLES = [
    ("nas", "NAS", "NAS (Raspberry Pi / Debian, OpenMediaVault, optional SnapRAID)"),
    ("torrentpi", "DOWNLOADS", "Download box (Raspberry Pi / Debian, docker, qBittorrent)"),
]


def say(msg=""):
    print(msg, flush=True)


def ask(q, default=""):
    tail = f" [{default}]" if default else ""
    try:
        a = input(f"{q}{tail}: ").strip()
    except EOFError:
        a = ""
    return a or default


def yes(q, default=True):
    a = ask(q + (" (Y/n)" if default else " (y/N)")).lower()
    return default if not a else a.startswith("y")


def local_ip():
    """The LAN IP Windows would use to reach the internet (no packet sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def port_open(host, port=22, timeout=3):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def ssh_key_login(user, host):
    r = subprocess.run([SSH, "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        "-o", "StrictHostKeyChecking=accept-new",
                        f"{user}@{host}", "echo argus-ok"],
                       capture_output=True, text=True, timeout=20)
    return r.returncode == 0 and "argus-ok" in r.stdout, (r.stderr or "").strip()


def ensure_key():
    pub = KEY.with_suffix(".pub")
    if pub.exists():
        say(f"SSH key found: {pub}")
        return pub
    say("No SSH key yet. Argus logs in with keys, never passwords.")
    if not yes("Create one now (ed25519, ~/.ssh/id_ed25519)?"):
        return None
    KEY.parent.mkdir(parents=True, exist_ok=True)
    # Empty passphrase so the board can poll unattended. Prefer a passphrase
    # + ssh-agent? Create the key yourself first and re-run setup.
    subprocess.run([KEYGEN, "-t", "ed25519", "-f", str(KEY), "-N", "", "-C",
                    f"argus@{socket.gethostname()}"], check=True)
    return pub


def copy_key(pub, user, host):
    """Append our PUBLIC key to the remote authorized_keys. ssh prompts for
    the password itself, in this console; we never touch it."""
    key = pub.read_text(encoding="utf-8").strip()
    remote = ("umask 077; mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && "
              f"grep -qxF '{key}' ~/.ssh/authorized_keys || "
              f"echo '{key}' >> ~/.ssh/authorized_keys")
    r = subprocess.run([SSH, "-o", "StrictHostKeyChecking=accept-new",
                        f"{user}@{host}", remote], timeout=120)
    return r.returncode == 0


def add_machine(cfg, pub):
    say("\nWhich kind of machine?")
    for i, (_, _, desc) in enumerate(ROLES, 1):
        say(f"  {i}. {desc}")
    pick = ask("Number", "1")
    try:
        role, label, _ = ROLES[int(pick) - 1]
    except (ValueError, IndexError):
        say("Not on the list.")
        return
    cur = (cfg.get("machines") or {}).get(role, {})
    host = ask("IP address or hostname", cur.get("host", ""))
    if not host:
        return
    if not C.valid_host(host):
        say("  ! That doesn't look like an IP or hostname (letters, digits, dots, dashes).")
        return
    if not port_open(host):
        say(f"  ! {host}:22 doesn't answer. Is the machine on and SSH enabled?")
        if not yes("  Save it anyway?", False):
            return
    admin = ask("Your SSH user on it (terminal tabs + file explorer)",
                cur.get("admin_user", "pi"))
    say("  The board polls every few seconds. Best practice is a separate")
    say("  low-privilege account for that; using your own account also works.")
    board = ask("Account the board polls with", cur.get("board_user", admin))
    bad = [u for u in (admin, board) if not C.valid_user(u)]
    if bad:
        say(f"  ! {bad[0]!r} doesn't look like a Linux user name. Nothing saved.")
        return
    m = dict(cur, label=ask("Name on the board", cur.get("label", label)).upper(),
             host=host, admin_user=admin, board_user=board)
    m.setdefault("mac", "")
    m.setdefault("wol", False)

    for user in sorted({admin, board}):
        ok, err = ssh_key_login(user, host)
        if ok:
            say(f"  OK  key login as {user}@{host}")
            continue
        say(f"  --  key login as {user}@{host} failed: {err.splitlines()[-1] if err else 'no detail'}")
        if pub and yes(f"  Copy your public key to {user}@{host}? (ssh asks the password once)"):
            if copy_key(pub, user, host) and ssh_key_login(user, host)[0]:
                say(f"  OK  key login as {user}@{host}")
            else:
                say("  !  still no key login. Check the user name, or add the key by hand.")
    cfg.setdefault("machines", {})[role] = m
    say(f"  Saved {m['label']} ({host}).")


def setup_virgil(cfg):
    """Optional local AI. Writes cfg["virgil"]; never required."""
    cur = cfg.get("virgil") or {}
    say("\n== VIRGIL (optional local AI via Ollama) ==")
    say("He reads the board and explains alarms. Runs on your own PC, nothing leaves it.")
    url = cur.get("ollama_url") or VM.DEFAULT_URL
    state, have = VM.ollama_state(url)
    if state != "running":
        say("  " + VM.not_running_hint(url))
    gpu = VM.gpu_summary()
    model, device, why = VM.suggest(gpu)
    if gpu:
        say(f"  GPU: {gpu['name']}, {gpu['total']} MiB")
    else:
        say("  No GPU Ollama can use found; VIRGIL would run on the CPU (slower).")
    if cur.get("model"):
        say(f"  Now set to: {cur['model']} ({cur.get('device', 'auto')})")
    say(f"  Suggested: {model} on {device}: {why}")
    say("  Others: qwen3:4b (2.5 GB), qwen3:8b (5.2 GB), qwen3:14b (9.3 GB), gpt-oss:20b (14 GB)")
    if not yes("Set VIRGIL up now?", bool(cur.get("model")) or state == "running"):
        say("  Skipped. VIRGIL sleeps until you type /setup in his chat on the board.")
        return
    while True:
        pick = ask("Model", cur.get("model") or model)
        if VM.valid_model(pick):
            break
        say("  ! Not an Ollama model name (like qwen3:8b).")
    if ":" not in pick:
        pick += ":latest"
    dev = ask("Run on auto (GPU, CPU when VRAM is short), gpu or cpu",
              cur.get("device") or device).lower()
    if dev not in ("auto", "gpu", "cpu"):
        dev = "auto"
    cfg["virgil"] = dict(cur, enabled=True, model=pick, device=dev)
    exe = VM.ollama_exe()
    if pick in have:
        say(f"  {pick} is already downloaded.")
    elif exe and state == "running" and yes(f"  Download {pick} now with Ollama?"):
        subprocess.run([exe, "pull", pick])
    else:
        say(f"  Later: `ollama pull {pick}`, or type /use {pick} in VIRGIL's chat.")
    say(f"  VIRGIL set to {pick} ({dev}).")


def main():
    say("== Argus setup ==")
    say(f"Config file: {C.CONFIG_FILE}\n")
    C.ensure_dirs()
    cfg = {}
    if C.CONFIG_FILE.exists():
        try:
            cfg = json.loads(C.CONFIG_FILE.read_text(encoding="utf-8-sig"))
        except Exception as e:
            say(f"Existing config unreadable ({e}); starting fresh, old file kept as .bak")
            C.CONFIG_FILE.replace(C.CONFIG_FILE.with_suffix(".json.bak"))

    ip = local_ip()
    if ip:
        cfg.setdefault("board_host", {"name": socket.gethostname().upper(), "ip": ip})
        cfg.setdefault("lan_broadcast", str(ipaddress.ip_network(ip + "/24", strict=False).broadcast_address))
        say(f"This PC: {cfg['board_host']['name']} at {cfg['board_host']['ip']}")

    pub = ensure_key()
    while yes("\nAdd a machine?", not cfg.get("machines")):
        add_machine(cfg, pub)

    setup_virgil(cfg)

    C.CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    say(f"\nWrote {C.CONFIG_FILE}")
    say("Advanced options (portfolio, NAS drives, share drive): see config.example.json.")
    setup_pocket()


def setup_pocket():
    """Optional add-on that needs an outside account: offered, never required.
    Runs after config.json is written (it edits the file itself)."""
    import pocket
    if pocket.set_up():
        say("\nArgus Pocket (phone view) is already set up.")
        return
    say("\n== Argus Pocket (optional) ==")
    say("A read-only phone view of this board: tile health, alarms, VIRGIL's latest take.")
    say("It needs a free Cloudflare account. You can also set it up later from the")
    say("board: POCKET > SET UP.")
    if yes("Set up Argus Pocket now?", False):
        import pocket_setup
        os.environ["ARGUS_POCKET_NOWAIT"] = "1"
        pocket_setup.main([])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nSetup cancelled; nothing new was written.")
