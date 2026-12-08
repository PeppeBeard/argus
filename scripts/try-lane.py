"""Try a lane from your clone on your own installed board.

    python scripts/try-lane.py weather            # check, copy in, register
    python scripts/try-lane.py weather --remove   # take it out again
    python scripts/try-lane.py --where            # just print the install folder

The board runs from its install folder, not from this clone. This copies
lanes/<id>_lane.py into <install>/lanes/ and adds the id to that folder's
manifest.py. A running board hot-adds it to ADD + within ~2 s. Edit the
copy there (each save hot-reloads), then copy it back here before you
commit. An Argus update replaces the install folder, so the test copy is
gone after the next update; your lane_settings in %APPDATA%\\Argus stay.

The install folder is found in this order:
  1. --to DIR
  2. the ARGUS_APP_DIR environment variable
  3. the working folder of the ARGUS_BOOT scheduled task (install.ps1 makes it)
  4. install.ps1's default, %LOCALAPPDATA%\\Argus\\app
No account, network or admin rights needed.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _task_dir():
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", "ARGUS_BOOT", "/xml"],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    raw = r.stdout
    text = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") \
        else raw.decode("utf-8", "replace")
    m = re.search(r"<WorkingDirectory>(.*?)</WorkingDirectory>", text, re.S)
    return Path(m.group(1).strip()) if m else None


def is_install(p):
    return p is not None and (p / "lanes" / "argus_config.py").exists() \
        and (p / "lanes" / "manifest.py").exists()


def find_install(explicit=None):
    cands = []
    if explicit:
        return Path(explicit).expanduser().resolve(), "--to"
    if os.environ.get("ARGUS_APP_DIR"):
        cands.append((Path(os.environ["ARGUS_APP_DIR"]), "ARGUS_APP_DIR"))
    td = _task_dir()
    if td:
        cands.append((td, "ARGUS_BOOT task"))
    if os.environ.get("LOCALAPPDATA"):
        cands.append((Path(os.environ["LOCALAPPDATA"]) / "Argus" / "app", "installer default"))
    for p, how in cands:
        if is_install(p):
            return p.resolve(), how
    return None, "not found"


def set_registered(manifest, lid, on):
    src = manifest.read_text(encoding="utf-8")
    m = re.search(r"^LANES = \[\n(.*?)^\]", src, re.S | re.M)
    if not m:
        sys.exit(f"try-lane: no LANES = [...] list in {manifest}; edit it by hand")
    line = re.search(rf'^\s*"{lid}",\n', m.group(1), re.M)
    if on and not line:
        src = src[:m.end(1)] + f'    "{lid}",\n' + src[m.end(1):]
    elif not on and line:
        s0 = m.start(1) + line.start()
        src = src[:s0] + src[m.start(1) + line.end():]
    else:
        return False
    manifest.write_text(src, encoding="utf-8", newline="\n")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--to", help="install folder (skips the search)")
    ap.add_argument("--remove", action="store_true", help="unregister and delete the test copy")
    ap.add_argument("--where", action="store_true", help="print the install folder and stop")
    ap.add_argument("--force", action="store_true", help="copy even if the checker fails")
    a = ap.parse_args()

    app, how = find_install(a.to)
    if a.where:
        ok = is_install(app)
        print(f"{app} ({how})" if ok else
              f"no Argus install found{' at ' + str(app) if app else ''}: pass --to <install folder>")
        sys.exit(0 if ok else 1)
    if not a.id:
        ap.error("name a lane id")
    if not is_install(app):
        sys.exit(f"try-lane: {app or 'no install'} is not an Argus install "
                 "(no lanes/argus_config.py); pass --to <install folder>")
    if app == REPO.resolve():
        sys.exit("try-lane: that is this clone; the board already runs your files")
    lid = a.id.strip()
    if not re.fullmatch(r"[a-z][a-z0-9]{1,15}", lid):
        sys.exit("try-lane: bad lane id")
    dst = app / "lanes" / f"{lid}_lane.py"
    if a.remove:
        changed = set_registered(app / "lanes" / "manifest.py", lid, False)
        if dst.exists():
            dst.unlink()
        print(f"removed {lid} from {app} ({'unregistered' if changed else 'was not registered'}). "
              "Detach its tile, or restart the board, to clear it from the screen.")
        return
    src = REPO / "lanes" / f"{lid}_lane.py"
    if not src.exists():
        sys.exit(f"try-lane: {src} not found (scripts/new-lane.py makes one)")
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "check-lane.py"), lid])
    if r.returncode and not a.force:
        sys.exit("try-lane: fix the checker errors first (or --force for a quick look)")
    shutil.copy2(src, dst)
    changed = set_registered(app / "lanes" / "manifest.py", lid, True)
    print(f"copied {src.name} -> {dst}\n{'registered' if changed else 'already registered'} "
          f"in {app / 'lanes' / 'manifest.py'} (found via {how})\n"
          "Open ADD + on the board and attach it. If it doesn't show up, the CONSOLE "
          f"tab says why (HOT-ADD {lid} REJECTED: ...).")


if __name__ == "__main__":
    main()
