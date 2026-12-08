"""No console windows: every process the board starts from lanes/*.py passes
CREATE_NO_WINDOW (0x08000000), and nothing uses DETACHED_PROCESS (which
makes Windows ignore CREATE_NO_WINDOW, so a detached server's own children
open consoles). python tests\\test_no_console.py"""
import ast
from pathlib import Path

LANES = Path(__file__).resolve().parent.parent / "lanes"
SPAWN = {"run", "Popen", "call", "check_call", "check_output"}
NOWIN = ("NO_WINDOW", "NOWIN", "0x08000000", "0x8000000", "134217728")
# deliberate visible windows (the owner has to type into them)
ALLOWED = {("fleet.py", "_NEWCON"),       # copy-SSH-key prompt asks for a password
           ("pocket_setup.py", "_IN_TAB")}  # runs in the board's terminal tab, shares its console
DEV_ONLY = {"_gate.py"}                    # release preflight tool, not run by the board


def _calls(path):
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    alias = set()                          # _run = subprocess.run, ...
    for n in tree.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Attribute) \
                and getattr(n.value.value, "id", "") == "subprocess" \
                and n.value.attr in SPAWN:
            alias |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if (isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "subprocess"
                and f.attr in SPAWN) or (isinstance(f, ast.Name) and f.id in alias):
            yield n, src
        if isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "os" \
                and f.attr in ("system", "popen"):   # startfile = browser link, no console
            yield n, src


def test_every_lane_process_is_windowless():
    bad, seen = [], 0
    for p in sorted(LANES.glob("*.py")):
        if p.name in DEV_ONLY:
            continue
        for call, src in _calls(p):
            seen += 1
            kw = {k.arg: ast.get_source_segment(src, k.value) for k in call.keywords}
            flags = kw.get("creationflags") or ""
            if any(t in flags for t in NOWIN) or (p.name, flags) in ALLOWED:
                continue
            bad.append(f"{p.name}:{call.lineno} creationflags={flags or 'MISSING'}")
    assert seen >= 15, seen                 # the scan really found the calls
    assert not bad, "processes that can open a console:\n" + "\n".join(bad)


def test_nothing_detaches():
    for p in sorted(LANES.glob("*.py")):
        src = p.read_text(encoding="utf-8")
        assert "DETACHED_PROCESS" not in src and "0x00000008" not in src, p.name


def test_selfcheck_starts_no_processes():
    src = (LANES / "virgil_selfcheck.py").read_text(encoding="utf-8")
    assert "import subprocess" not in src and '"serve"' not in src


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
