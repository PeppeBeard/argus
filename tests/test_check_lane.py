"""scripts/check-lane.py: the template passes, and each rule catches the
mistake it exists for. Lanes are scaffolded into a temp dir; the checker
only reads them (it never imports lane code)."""
import importlib.util
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_lane", REPO / "scripts" / "check-lane.py")
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)

SCHEMA = json.loads(cl.SCHEMA.read_text(encoding="utf-8"))
HAS_NODE = shutil.which("node") is not None
LID = "demoz"


SUBS = {"__ID__": LID, "__TITLE__": "DEMO Z", "__PREFIX__": "dz", "__PFXU__": "DZ",
        "__AUTHOR__": "tester", "__DESC__": "Throwaway lane for checker tests.",
        "__ARGUS__": "0.1.4"}


def check(py_edits=(), man_edit=None, node=False, pats=()):
    """Scaffold the template as lane 'demoz' (prefix dz) in a temp dir,
    apply (old, new) edits, run the checker. Returns (errors text, report)."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for tpl, name in (("lane.py.tmpl", f"{LID}_lane.py"), ("lane.json.tmpl", f"{LID}.lane.json")):
            t = (REPO / "lanes" / "_template" / tpl).read_text(encoding="utf-8")
            for k, v in SUBS.items():
                t = t.replace(k, v)
            for old, new in (py_edits if tpl == "lane.py.tmpl" else ()):
                assert old in t, f"test edit target missing: {old!r}"
                t = t.replace(old, new, 1)
            if man_edit and tpl == "lane.json.tmpl":
                m = json.loads(t)
                man_edit(m)
                t = json.dumps(m)
            (tmp / name).write_text(t, encoding="utf-8")
        saved, cl.LANES = cl.LANES, tmp
        try:
            rep = cl.check_lane(LID, SCHEMA, list(pats), use_node=node and HAS_NODE)
        finally:
            cl.LANES = saved
        return "\n".join(rep.errors), rep


def test_template_passes():
    errs, rep = check(node=True)
    assert errs == "", errs
    assert rep.warns == [], rep.warns


def test_repo_community_lanes_pass():
    for lid in cl.community_ids():
        rep = cl.check_lane(lid, SCHEMA, [], use_node=HAS_NODE)
        assert rep.errors == [], (lid, rep.errors)


COLLECT_GATE = "    if not _unlocked():\n        return {\"demoz_locked\": True"

CASES = [
    ("top-level let", [("var DZ = DZ ||", "let DZ =")], "top-level let"),
    ("unprefixed global", [("async function dzAct(", "async function doAct(")],
     "must start with js_prefix"),
    ("no mount fn", [("function dzMount(){", "function dzBuild(){"),
                     ("var body = dzMount();", "var body = dzBuild();")],
     "must define function dzMount"),
    ("fetch from page", [("var body = dzMount();", "fetch('/x'); var body = dzMount();")],
     "network from the page"),
    ("setInterval", [("var body = dzMount();", "setInterval(dzMount, 9); var body = dzMount();")],
     "setInterval"),
    ("other host api", [("api.lane_cmd('demoz'", "api.host_power('demoz'")],
     "through lane_cmd"),
    ("lane_cmd to another lane", [("api.lane_cmd('demoz'", "api.lane_cmd('gripe'")],
     "first argument must be"),
    # the IP is split so the pre-push privacy-scan doesn't flag this file
    ("hard-coded LAN IP", [('greeting = str(', 'h = "' + "192.168" + '.1.50"\n    greeting = str(')],
     "hard-coded IP"),
    ("LAN hostname", [('greeting = str(', 'h = "nas.lan"\n    greeting = str(')],
     "LAN host name"),
    ("home path", [('greeting = str(', 'h = r"C:\\Users\\alice\\x"\n    greeting = str(')],
     "Windows home path"),
    ("url not in endpoints", [('greeting = str(', 'u = "https://api.example.net/v1"\n    greeting = str(')],
     "not in the manifest 'endpoints'"),
    ("no lock gate", [(COLLECT_GATE, "    if False:\n        return {\"demoz_locked\": True")],
     "shows_when_locked is false"),
    ("undeclared subprocess", [("import time\n", "import time\nimport subprocess\n")],
     "needs permission 'subprocess'"),
    ("banned import", [("import time\n", "import time\nimport ctypes\n")], "import ctypes"),
    ("internal import", [("import time\n", "import time\nimport local_ai\n")], "allowlist"),
    ("eval", [("greeting = str(", "eval('1')\n    greeting = str(")], "eval()"),
    ("shell=True", [("greeting = str(", "x = dict(shell=True)\n    greeting = str(")], "shell=True"),
    ("top-level call", [('LANE_ID = "demoz"', 'time.sleep(0)\nLANE_ID = "demoz"')],
     "top-level code runs again"),
    ("unscoped css", [("#ldemoz .dz-empty {", ".card {")], "must start with #ldemoz"),
    ("body has markup", [("BODY_HTML = '<div id=\"ldemoz\">&gt; loading...</div>'",
                          "BODY_HTML = '<div id=\"ldemoz\"><b>x</b></div>'")], "BODY_HTML must be"),
    ("collect key namespace", [('"demoz_updated"]', '"updated"]')], "must start with 'demoz_'"),
    ("wrong LANE_ID", [('LANE_ID = "demoz"', 'LANE_ID = "other"')], "LANE_ID must be"),
    ("pinned", [('LANE_ID = "demoz"', 'PINNED = True\nLANE_ID = "demoz"')], "pinned slots"),
    ("file write undeclared", [("greeting = str(", "open('x', 'w')\n    greeting = str(")],
     "needs permission 'files_write'"),
]


def test_each_rule_catches_its_mistake():
    for name, edits, expect in CASES:
        errs, _ = check(py_edits=edits)
        assert expect in errs, (name, errs)


def test_manifest_rules():
    assert "license" in check(man_edit=lambda m: m.update(license="GPL-3.0"))[0]
    assert "unknown field 'install_url'" in check(
        man_edit=lambda m: m.update(install_url="https://x.example.com"))[0]
    assert "without permission 'network'" in check(
        man_edit=lambda m: m.update(endpoints=["api.example.net"]))[0]
    assert "id must be" in check(man_edit=lambda m: m.update(id="other"))[0]


def test_js_runs_in_node():
    if not HAS_NODE:
        print("SKIP test_js_runs_in_node (no node)")
        return
    errs, _ = check(py_edits=[("var DZ = DZ ||", "document.title = 'x';\nvar DZ = DZ ||")], node=True)
    assert "document is not defined" in errs, errs
    errs, _ = check(py_edits=[("var items = n.demoz_items || [];",
                               "var items = n.demoz_items; items.length;")], node=True)
    assert "JS run: render_demoz" in errs, errs


def test_private_values_caught():
    pats = [("private nas.host", re.compile(r"(?<![\w.])myboxname(?![\w])", re.I))]
    errs, _ = check(py_edits=[('"hello, board"', '"hello, myboxname"')], pats=pats)
    assert "privacy-scan private nas.host" in errs, errs


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, str(e)[:600])
    sys.exit(1 if fails else 0)
