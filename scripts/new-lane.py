"""Scaffold a community lane from lanes/_template.

    python scripts/new-lane.py weather --title "WEATHER" --prefix wx \
        --author your-github-handle --desc "Forecast for the place in lane_settings."

Writes lanes/<id>_lane.py and lanes/<id>.lane.json, then runs the checker
on them. --register also lists the id in this clone's lanes/manifest.py
(for a PR that should install it for everyone). To see it on your own
board, use scripts/try-lane.py. No account or network needed; nothing is
downloaded and nothing outside lanes/ is touched.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LANES = REPO / "lanes"
TPL = LANES / "_template"
RESERVED = {"host", "ts", "lumo", "template"}


def register(lid):
    mf = LANES / "manifest.py"
    src = mf.read_text(encoding="utf-8")
    m = re.search(r"^LANES = \[\n(.*?)^\]", src, re.S | re.M)
    if not m:
        sys.exit("new-lane: could not find the LANES = [...] list in manifest.py; add it by hand")
    if re.search(rf'^\s*"{lid}",', m.group(1), re.M):
        print(f"manifest.py already lists {lid}")
        return
    src = src[:m.end(1)] + f'    "{lid}",\n' + src[m.end(1):]
    mf.write_text(src, encoding="utf-8", newline="\n")
    print(f"registered {lid} in lanes/manifest.py")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("id", help="lane id: a-z then a-z/0-9, 2-16 chars")
    ap.add_argument("--title", help="tile header, max 24 chars (default: ID upper-cased)")
    ap.add_argument("--prefix", help="JS global prefix, 2-8 chars (default: first 3 of id)")
    ap.add_argument("--author", default="your-github-handle")
    ap.add_argument("--desc", default="One line on what this lane shows.")
    ap.add_argument("--register", action="store_true", help="add the id to lanes/manifest.py")
    ap.add_argument("--force", action="store_true", help="overwrite existing files")
    a = ap.parse_args()

    lid = a.id.strip()
    if not re.fullmatch(r"[a-z][a-z0-9]{1,15}", lid) or lid in RESERVED:
        sys.exit("new-lane: id must be 2-16 chars, a-z then a-z/0-9, and not reserved")
    title = (a.title or lid.upper())[:24]
    pfx = (a.prefix or lid[:3]).lower()
    if not re.fullmatch(r"[a-z][a-z0-9]{1,7}", pfx):
        sys.exit("new-lane: --prefix must be 2-8 chars, a-z then a-z/0-9")
    for bad, why in (('"', "double quotes"), ("\\", "backslashes"), ("\n", "newlines")):
        if bad in title + a.desc + a.author:
            sys.exit(f"new-lane: no {why} in --title/--desc/--author")
    desc = a.desc if len(a.desc) >= 10 else a.desc + " (describe me)"

    py, mj = LANES / f"{lid}_lane.py", LANES / f"{lid}.lane.json"
    if (py.exists() or mj.exists()) and not a.force:
        sys.exit(f"new-lane: {py.name} or {mj.name} already exists (use --force)")
    ver = (REPO / "VERSION").read_text(encoding="utf-8").strip().split("-")[0]
    subs = {"__ID__": lid, "__TITLE__": title, "__PREFIX__": pfx,
            "__PFXU__": pfx.upper(), "__AUTHOR__": a.author,
            "__DESC__": desc[:200], "__ARGUS__": ver}
    for tpl, out in (("lane.py.tmpl", py), ("lane.json.tmpl", mj)):
        text = (TPL / tpl).read_text(encoding="utf-8")
        for k, v in subs.items():
            text = text.replace(k, v)
        out.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {out.relative_to(REPO).as_posix()}")
    if a.register:
        register(lid)
    print(flush=True)
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "check-lane.py"), lid])
    print("\nnext: edit collect() and RENDER_JS, check with "
          f"`python scripts/check-lane.py {lid}`, try it on your board with "
          f"`python scripts/try-lane.py {lid}`. Guide: docs/lanes/AUTHORING.md")
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
