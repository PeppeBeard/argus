"""Pre-push privacy scan: refuse to publish anything from YOUR private config.

Reads the values that make your setup yours (hosts, MACs, SSH users, ISINs,
drive ids, your Windows user name, board account names) from
%APPDATA%\\Argus\\config.json and auth\\users.json at run time - so this
script itself contains nothing private - then searches every commit in the
repo history plus the working tree for them, along with generic secret
patterns (private keys, GitHub/AWS/API tokens). Commit messages, tag
messages, author/committer lines and binary files (images, icons) are
checked too.

Anything else you never want published (your email, real name, a
nickname...) goes in config.json as "privacy_terms": ["...", "..."].

    python scripts/privacy-scan.py            # scan; exit 1 on any hit
    python scripts/privacy-scan.py --install  # add it as the git pre-push hook

Exit 0 = clean. Hits print file:line with the value masked.
"""
import getpass
import unicodedata
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("ARGUS_HOME")
            or Path(os.environ.get("APPDATA", Path.home())) / "Argus")

# Words that are generic or part of the public code base, never "private".
ALLOW = {"argus", "admin", "root", "pi", "nas", "torrentpi", "main-pc",
         "main pc", "downloads", "user", "ubuntu", "debian", "overwatch",
         "255.255.255.255", "",
         # "katana" is the code id of the local-PC lane (katana_lane.py), so it
         # is in every build; your real board name is still checked if it differs.
         "katana"}

GENERIC = [
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("github token", r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    ("aws key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("google key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("openai/anthropic key", r"\bsk-(ant-)?[A-Za-z0-9_-]{24,}"),
    ("slack token", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("private LAN IP", r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b(?<!192\.168\.1\.255)"),
]


def private_values():
    vals = {}

    def add(kind, v):
        if isinstance(v, str):
            v = v.strip()
            if len(v) >= 3 and v.lower() not in ALLOW:
                vals[v] = kind

    cfg_file = HOME / "config.json"
    if not cfg_file.exists():
        print(f"privacy-scan: no {cfg_file}; only generic patterns are checked")
        cfg = {}
    else:
        cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
    b = cfg.get("board_host") or {}
    add("board host name", b.get("name"))
    add("board ip", b.get("ip"))
    add("lan broadcast", cfg.get("lan_broadcast"))
    for role, m in (cfg.get("machines") or {}).items():
        for k in ("host", "admin_user", "board_user", "files_home"):
            add(f"{role}.{k}", m.get(k))
        mac = (m.get("mac") or "").replace(":", "").replace("-", "")
        if mac:
            add(f"{role}.mac", mac)
            add(f"{role}.mac", ":".join(mac[i:i + 2] for i in range(0, 12, 2)))
        for r in m.get("files_write_roots") or []:
            add(f"{role}.write_root", r)
        for d in m.get("smart_drives") or []:
            add(f"{role}.drive", d)
            add(f"{role}.drive serial", d.rsplit("_", 1)[-1])
    for role, users in (cfg.get("known_ssh_users") or {}).items():
        for u in users:
            add(f"{role} ssh user", u)
    for p in cfg.get("portfolio") or []:
        add("portfolio isin", p.get("isin"))
        add("portfolio symbol", p.get("yahoo"))
        name = " ".join(str(p.get("name") or "").split())
        # Multi-word names only: a lone "NVIDIA" would flag nvidia-smi. Its
        # ISIN and symbol above still catch a single-word holding.
        if len(name.split()) >= 2:
            add("portfolio name", name)
            ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
            add("portfolio name", ascii_name)
            first = name.split()[0]
            if len(first) >= 8:                  # a long fund-house name on its own
                add("portfolio name", first)
    for t in cfg.get("privacy_terms") or []:
        add("privacy term", t)
    for k in ("hud_dir", "terminal_cwd"):
        add(k, cfg.get(k))
    add("windows user", getpass.getuser())
    add("home dir", str(Path.home()))
    uf = HOME / "auth" / "users.json"
    if uf.exists():
        try:
            for name in (json.loads(uf.read_text(encoding="utf-8")).get("users") or {}):
                add("board account", name)
        except Exception:
            pass
    return vals


def git(*a):
    return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def git_bytes(*a):
    return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True).stdout


def as_text(raw):
    """Text views of a file: UTF-8, plus Latin-1 and UTF-16 for binaries
    (PNG text chunks, EXIF, ICO/EXE resources), so nothing hides in an image."""
    views = [raw.decode("utf-8", "replace")]
    if b"\0" in raw[:8192] or not raw.isascii():
        views.append(raw.decode("latin-1"))
        views.append(raw.decode("utf-16-le", "ignore"))
    return "\n".join(views)


def scan():
    vals = private_values()
    pats = [(f"private: {kind}", re.compile(
        r"(?<![\w.])" + re.escape(v) + r"(?![\w])", re.I))
        for v, kind in vals.items()]
    pats += [(k, re.compile(p)) for k, p in GENERIC]
    revs = git("rev-list", "--branches", "--tags").split()   # what can be pushed
    hits = []

    def check(path, text, label):
        for n, line in enumerate(text.splitlines(), 1):
            for kind, rx in pats:
                m = rx.search(line)
                if m:
                    v = m.group(0)
                    masked = v[:2] + "*" * max(1, len(v) - 4) + v[-2:]
                    hits.append(f"{path}:{n} [{label}] {kind}: {masked}")

    # commit messages + author/committer lines, and annotated tag messages
    for rec in git("log", "--branches", "--tags",
                   "--format=%H%n%an <%ae>%n%cn <%ce>%n%B%x00").split("\0"):
        rec = rec.strip("\n")
        if rec:
            check("(commit message)", rec, "commit " + rec[:7])
    for rec in git("for-each-ref", "refs/tags", "--format=%(refname:short)%n%(taggername) "
                   "%(taggeremail)%n%(contents)%00").split("\0"):
        rec = rec.strip("\n")
        if rec:
            check("(tag message)", rec, "tag " + rec.split("\n", 1)[0])
    # every blob in every commit, plus the working tree (tracked + untracked, not ignored)
    targets = [("history", r) for r in revs] + [("worktree", None)]
    seen = set()
    for label, rev in targets:
        if rev:
            listing = git("ls-tree", "-r", rev).splitlines()
            items = [(ln.split()[2], ln.split("\t", 1)[1]) for ln in listing]
        else:
            files = git("ls-files", "-co", "--exclude-standard").splitlines()
            items = [(None, f) for f in files]
        for blob, path in items:
            key = blob or ("wt", path)
            if key in seen:
                continue
            seen.add(key)
            try:
                raw = git_bytes("cat-file", "-p", blob) if blob else (REPO / path).read_bytes()
            except OSError:
                continue
            check(path, as_text(raw), label + (" " + rev[:7] if rev else ""))
    return hits, len(vals)


def install():
    hook = REPO / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\n# Argus privacy gate: refuse to push private data.\n"
                    f'"{sys.executable}" "$(git rev-parse --show-toplevel)/scripts/privacy-scan.py" || {{\n'
                    '  echo "push BLOCKED by privacy-scan (see above)"; exit 1; }\n',
                    encoding="utf-8", newline="\n")
    print(f"installed {hook}")


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
        sys.exit(0)
    hits, n = scan()
    if hits:
        print(f"privacy-scan: {len(hits)} hit(s) - NOT safe to push:")
        for h in hits[:200]:
            print("  " + h)
        sys.exit(1)
    print(f"privacy-scan: clean ({n} private values + generic secret patterns, full history + worktree)")
