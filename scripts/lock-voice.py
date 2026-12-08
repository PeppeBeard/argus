"""Rebuild requirements-voice.txt (hash-locked, Windows / Python 3.12) from
requirements-voice.in, without uv: pip resolves (dry run) and reports the
exact wheel it would fetch for each package, with its sha256.

    .venv\\Scripts\\python.exe scripts\\lock-voice.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    if sys.version_info[:2] != (3, 12) or os.name != "nt":
        sys.exit("run this with the board's Python 3.12 on Windows (the lock targets it)")
    rep = Path(tempfile.mkdtemp(prefix="argus-lock-")) / "report.json"
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "-q", "--dry-run", "--ignore-installed", "--report", str(rep),
                    "-r", str(ROOT / "requirements-voice.in")], check=True)
    r = json.loads(rep.read_text(encoding="utf-8"))
    out = ["# Hash-locked optional VIRGIL voice deps for Windows / Python 3.12. Installed",
           "# by the board itself (pip --require-hashes) only when the owner opts in.",
           "# Built from requirements-voice.in by scripts/lock-voice.py: do not edit."]
    for it in sorted(r["install"], key=lambda i: i["metadata"]["name"].lower()):
        m = it["metadata"]
        h = it["download_info"]["archive_info"]["hashes"]["sha256"]
        out.append(f"{m['name']}=={m['version']} \\\n    --hash=sha256:{h}")
    (ROOT / "requirements-voice.txt").write_text("\n".join(out) + "\n", encoding="utf-8",
                                                 newline="\n")
    print(f"{len(r['install'])} packages locked")


if __name__ == "__main__":
    main()
