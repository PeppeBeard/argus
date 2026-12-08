"""Lane checker: does a community lane follow the Argus lane rules?

A lane is lanes/<id>_lane.py plus its manifest lanes/<id>.lane.json.
This script reads both and NEVER imports or runs the lane's Python (it
reads the syntax tree), so it is safe to run on a stranger's pull request.
The lane's JS runs in a bare node `vm` context (no DOM, no network
objects) to prove it survives a hot reload; that is a test harness, not a
sandbox, which is why CI runs it on `pull_request` with no secrets.

    python scripts/check-lane.py countdown            # one lane, by id
    python scripts/check-lane.py lanes/countdown_lane.py
    python scripts/check-lane.py --all                # every community lane
    python scripts/check-lane.py --changed origin/main   # lanes a PR touches (CI)

    --no-node   skip the JS run (node missing)     --strict  warnings fail too

Checks, in order: manifest (docs/lanes/lane-manifest.schema.json) ->
module contract (LANE_ID, TITLE, RENDER_FN, BODY_HTML, RENDER_JS, CSS,
collect, COLLECT_KEYS) -> lock gating -> imports vs declared permissions
-> banned Python -> hot-reload-safe JS (only `var` globals with the
manifest prefix, DOM built in <prefix>Mount, no network from the page,
lane_cmd only to itself) -> scoped CSS -> no hard-coded hosts, IPs, MACs,
home paths or emails -> privacy scan (scripts/privacy-scan.py values).
Exit 0 = pass. See docs/lanes/AUTHORING.md for the why of each rule.
"""
import argparse
import ast
import importlib.util
import ipaddress
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LANES = REPO / "lanes"
SCHEMA = REPO / "docs" / "lanes" / "lane-manifest.schema.json"

# ------------------------------------------------------------ results ----


class Report:
    def __init__(self, lid):
        self.lid = lid
        self.errors = []
        self.warns = []

    def err(self, where, msg):
        self.errors.append(f"{where}: {msg}")

    def warn(self, where, msg):
        self.warns.append(f"{where}: {msg}")


def _rel(p):
    try:
        return p.relative_to(REPO).as_posix()
    except ValueError:
        return p.name


# ------------------------------------------------- tiny JSON Schema -----
# Just the keywords lane-manifest.schema.json uses, so CI needs no
# third-party package (and the schema file stays the one source of truth).

def _typeok(v, t):
    return {"object": isinstance(v, dict), "array": isinstance(v, list),
            "string": isinstance(v, str), "boolean": isinstance(v, bool),
            "number": isinstance(v, (int, float)) and not isinstance(v, bool),
            "integer": isinstance(v, int) and not isinstance(v, bool)}[t]


def validate(v, s, path="manifest"):
    out = []
    if "const" in s and v != s["const"]:
        out.append(f"{path}: must be {s['const']!r}")
    if "enum" in s and v not in s["enum"]:
        out.append(f"{path}: {v!r} not one of {s['enum']}")
    if "type" in s and not _typeok(v, s["type"]):
        return out + [f"{path}: must be {s['type']}"]
    if isinstance(v, str):
        if len(v) < s.get("minLength", 0):
            out.append(f"{path}: shorter than {s['minLength']}")
        if "maxLength" in s and len(v) > s["maxLength"]:
            out.append(f"{path}: longer than {s['maxLength']}")
        if "pattern" in s and not re.search(s["pattern"], v):
            out.append(f"{path}: {v!r} does not match {s['pattern']}")
    if isinstance(v, list):
        if s.get("uniqueItems") and len({json.dumps(x, sort_keys=True) for x in v}) != len(v):
            out.append(f"{path}: duplicate items")
        for i, x in enumerate(v):
            out += validate(x, s.get("items", {}), f"{path}[{i}]")
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                out.append(f"{path}: missing '{k}'")
        props = s.get("properties", {})
        for k, x in v.items():
            if "propertyNames" in s:
                out += validate(k, s["propertyNames"], f"{path} key {k!r}")
            if k in props:
                out += validate(x, props[k], f"{path}.{k}")
            elif s.get("additionalProperties") is False:
                out.append(f"{path}: unknown field '{k}'")
            elif isinstance(s.get("additionalProperties"), dict):
                out += validate(x, s["additionalProperties"], f"{path}.{k}")
    return out


# ------------------------------------------------------- Python side ----

STDLIB_OK = {
    "json", "time", "datetime", "math", "re", "threading", "collections",
    "functools", "itertools", "statistics", "typing", "dataclasses", "enum",
    "string", "textwrap", "html", "random", "hashlib", "base64", "zoneinfo",
    "calendar", "decimal", "fractions", "uuid", "platform", "importlib",
    "os", "pathlib", "sys", "types", "concurrent", "csv", "operator",
    "copy", "bisect", "heapq", "contextlib", "struct", "binascii", "secrets",
    "psutil",                     # pinned in requirements.in
}
CORE_OK = {"lane_layout", "argus_config", "overwatch_auth"}
NEEDS = {                                # import -> permission it needs
    "socket": "network", "ssl": "network", "urllib": "network",
    "http": "network", "ftplib": "network", "smtplib": "network",
    "paramiko": "ssh", "subprocess": "subprocess", "glob": "files_read",
    "shutil": "files_write", "sqlite3": "files_write",
}
BANNED_IMPORTS = {
    "ctypes": "native calls skip every review",
    "pickle": "unpickling runs code", "marshal": "loads code objects",
    "shelve": "pickle underneath", "multiprocessing": "spawns hidden processes",
    "winreg": "the registry is not a lane's business",
    "requests": "not a dependency of Argus: use urllib.request",
    "builtins": "no patching the interpreter",
}
BANNED_CALLS = {                         # by bare name or .attr, any receiver
    "eval": "runs arbitrary code", "exec": "runs arbitrary code",
    "compile": "builds code at run time", "__import__": "hidden import",
    "import_module": "hidden import (import what you use at the top)",
}
BANNED_DOTTED = {                        # by full dotted name
    "os.system": "shell command", "os.popen": "shell command",
    "os.startfile": "opens programs", "os.kill": "killing processes",
}
BANNED_PREFIX = ("os.exec", "os.spawn", "os.fork")
WRITE_CALLS = {"write_text", "write_bytes", "unlink", "rmdir", "rmtree",
               "mkdir", "makedirs", "touch", "chmod", "copyfile", "copytree"}
WRITE_DOTTED = {"os.remove", "os.rename", "os.replace", "shutil.move",
                "shutil.copy", "shutil.copy2"}
READ_CALLS = {"read_text", "read_bytes", "listdir", "scandir", "iterdir",
              "rglob"}
REQUIRED = ("LANE_ID", "TITLE", "RENDER_FN", "BODY_HTML", "RENDER_JS", "CSS")
FORBIDDEN_ATTRS = {"PINNED": "pinned slots are host chrome, not community lanes",
                   "NET_HOST": "host power/WOL buttons are for machine lanes only",
                   "WOL_OK": "host power/WOL buttons are for machine lanes only"}


def _str(node):
    """Static string value of a node, or None. Allows "a" + "b"."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _str(node.left), _str(node.right)
        if a is not None and b is not None:
            return a + b
    return None


def _calls_named(fn_node, name):
    """True if fn_node calls name() / x.name() / _name() anywhere."""
    for n in ast.walk(fn_node):
        if isinstance(n, ast.Call):
            f = n.func
            nm = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if nm.lstrip("_") == name:
                return True
    return False


def _is_layout_reload(st):
    """importlib.reload(lane_layout) - the one top-level call lanes may make."""
    return (isinstance(st, ast.Expr) and isinstance(st.value, ast.Call)
            and ast.unparse(st.value.func) == "importlib.reload"
            and len(st.value.args) == 1
            and ast.unparse(st.value.args[0]) == "lane_layout")


def check_python(src, path, man, rep):
    rel = _rel(path)
    try:
        tree = ast.parse(src, filename=rel)
    except SyntaxError as e:
        rep.err(f"{rel}:{e.lineno}", f"syntax error: {e.msg}")
        return None
    lid, perms = man.get("id"), set(man.get("permissions") or [])
    top, funcs, used = {}, {}, set()

    for st in tree.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 \
                and isinstance(st.targets[0], ast.Name):
            top[st.targets[0].id] = st.value
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
            top[st.target.id] = st.value
        elif isinstance(st, ast.FunctionDef):
            funcs[st.name] = st
        elif isinstance(st, (ast.Import, ast.ImportFrom, ast.ClassDef)):
            pass
        elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
            pass                                          # docstring
        elif _is_layout_reload(st):
            pass
        elif isinstance(st, ast.Try) and all(
                isinstance(x, (ast.Import, ast.ImportFrom, ast.Assign, ast.Pass))
                for blk in [st.body] + [h.body for h in st.handlers] for x in blk):
            pass                                          # optional import
        else:
            rep.err(f"{rel}:{st.lineno}", "top-level code runs again on every hot "
                    "reload (every save): move it into collect()/command() "
                    "or a function they call")

    # contract
    for a in REQUIRED:
        if a not in top:
            rep.err(rel, f"missing {a} = ...")
    if "collect" not in funcs:
        rep.err(rel, "missing def collect(ctx=None)")
    for a, why in FORBIDDEN_ATTRS.items():
        if a in top:
            rep.err(rel, f"{a}: {why}")
    if lid and "LANE_ID" in top and _str(top["LANE_ID"]) != lid:
        rep.err(rel, f"LANE_ID must be the literal '{lid}' (manifest id)")
    if "TITLE" in top and _str(top["TITLE"]) != man.get("title"):
        rep.err(rel, "TITLE must be the literal manifest title "
                f"'{man.get('title')}'")
    if lid and "RENDER_FN" in top and _str(top["RENDER_FN"]) != f"render_{lid}":
        rep.err(rel, f"RENDER_FN must be 'render_{lid}'")
    js = _str(top["RENDER_JS"]) if "RENDER_JS" in top else None
    if "RENDER_JS" in top and js is None:
        rep.err(rel, "RENDER_JS must be one string literal (r\"\"\"...\"\"\") so it can be checked")
    body = _str(top["BODY_HTML"]) if "BODY_HTML" in top else None
    if "BODY_HTML" in top and body is None:
        rep.err(rel, "BODY_HTML must be a string literal")
    css = None
    if "CSS" in top:
        node, parts, ok = top["CSS"], [], True
        # lane_layout.css("#l<id>") + """...""" is the house pattern
        stack = [node]
        while stack:
            n = stack.pop()
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
                stack += [n.right, n.left]
            elif _str(n) is not None:
                parts.append(_str(n))
            elif isinstance(n, ast.Call) and ast.unparse(n.func) == "lane_layout.css" \
                    and n.args and _str(n.args[0]) == f"#l{lid}":
                pass
            else:
                ok = False
        if ok:
            css = "".join(parts)
        else:
            rep.err(rel, f'CSS must be lane_layout.css("#l{lid}") + "..." string literals')

    for key in ("COLLECT_KEYS", "CONSUME_KEYS"):
        if key in top:
            try:
                val = ast.literal_eval(top[key])
                assert isinstance(val, list) and all(isinstance(x, str) for x in val)
            except Exception:
                rep.err(rel, f"{key} must be a literal list of strings")
                continue
            if key == "COLLECT_KEYS":
                for k in val:
                    if not k.startswith(f"{lid}_") or "." in k:
                        rep.err(rel, f"COLLECT_KEYS '{k}' must start with '{lid}_' "
                                "(one namespace per lane, no dots)")
            elif val:
                rep.warn(rel, "CONSUME_KEYS: depending on another lane's data ties "
                         "you to its internals; say why in the PR")
        elif key == "COLLECT_KEYS":
            rep.err(rel, "missing COLLECT_KEYS = [...] (the keys collect() returns)")

    if "collect" in funcs:
        a = funcs["collect"].args
        if not (a.args and len(a.defaults) >= len(a.args)) and not a.vararg:
            rep.err(f"{rel}:{funcs['collect'].lineno}", "collect must be def collect(ctx=None)")
    if "command" in funcs:
        used.add("commands")
        if "commands" not in perms:
            rep.err(rel, "def command(...) needs permission 'commands' in the manifest")
        if not _calls_named(funcs["command"], "unlocked"):
            rep.err(f"{rel}:{funcs['command'].lineno}", "command() must refuse while "
                    "the board is locked: if not overwatch_auth.unlocked(): return {...}")
    elif "commands" in perms:
        rep.warn(rel, "permission 'commands' declared but there is no def command()")
    if "collect" in funcs and not man.get("shows_when_locked") \
            and not _calls_named(funcs["collect"], "unlocked"):
        rep.err(f"{rel}:{funcs['collect'].lineno}", "shows_when_locked is false, so "
                "collect() must return the locked payload when "
                "overwatch_auth.unlocked() is False")

    # config reads: a lane's own block is lane_settings[<id>]; anything else
    # (machines, users, portfolio...) is legal but the reviewer must see why.
    cfg_names = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
                 for a in n.names if a.name == "argus_config"}
    if any(isinstance(n, ast.ImportFrom) and n.module == "argus_config" for n in ast.walk(tree)):
        rep.err(rel, "from argus_config import ...: use import argus_config as _cfg "
                "so config reads stay visible")
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and isinstance(n.func.value, ast.Name) and n.func.value.id in cfg_names:
            ok = n.func.attr == "get" and n.args and _str(n.args[0]) == "lane_settings"
            if not ok:
                rep.warn(f"{rel}:{n.lineno}", f"{n.func.value.id}.{n.func.attr}(...) reads "
                         "config outside lane_settings: say in the PR what and why")

    # imports, calls, permissions
    for n in ast.walk(tree):
        mods = []
        if isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                rep.err(f"{rel}:{n.lineno}", "relative import: lanes are flat modules")
                continue
            mods = [n.module or ""]
        for m in mods:
            root = m.split(".")[0]
            where = f"{rel}:{n.lineno}"
            if root in BANNED_IMPORTS:
                rep.err(where, f"import {m}: {BANNED_IMPORTS[root]}")
            elif root in NEEDS:
                used.add(NEEDS[root])
                if NEEDS[root] not in perms:
                    rep.err(where, f"import {m} needs permission '{NEEDS[root]}'")
            elif root not in STDLIB_OK and root not in CORE_OK:
                rep.err(where, f"import {m}: not on the lane allowlist (stdlib, "
                        "lane_layout, argus_config, overwatch_auth). Board internals "
                        "and new dependencies need a maintainer: ask in the PR")
        if isinstance(n, ast.Call):
            f = n.func
            nm = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            dotted = ast.unparse(f)
            where = f"{rel}:{n.lineno}"
            if nm in BANNED_CALLS and dotted != "re.compile":
                rep.err(where, f"{nm}(): {BANNED_CALLS[nm]}")
            if dotted in BANNED_DOTTED:
                rep.err(where, f"{dotted}(): {BANNED_DOTTED[dotted]}")
            elif dotted.startswith(BANNED_PREFIX):
                rep.err(where, f"{dotted}(): starts or replaces processes")
            for kw in n.keywords:
                if kw.arg == "shell" and not (isinstance(kw.value, ast.Constant)
                                              and kw.value.value is False):
                    rep.err(where, "shell=True: pass an argument list instead")
            if nm == "open":
                mode = n.args[1] if len(n.args) > 1 else next(
                    (k.value for k in n.keywords if k.arg == "mode"), None)
                m = _str(mode) if mode is not None else "r"
                need = "files_write" if (m is None or set(m) & set("wax+")) else "files_read"
                used.add(need)
                if need not in perms:
                    rep.err(where, f"open(..., {m!r}) needs permission '{need}'")
            elif (nm in WRITE_CALLS and isinstance(f, ast.Attribute)) \
                    or dotted in WRITE_DOTTED:
                used.add("files_write")
                if "files_write" not in perms:
                    rep.err(where, f".{nm}() looks like a file write: needs permission 'files_write'")
            elif nm in READ_CALLS and isinstance(f, ast.Attribute):
                used.add("files_read")
                if not perms & {"files_read", "files_write"}:
                    rep.err(where, f".{nm}() reads the disk: needs permission 'files_read'")
    if "network" in perms and not man.get("endpoints") and "ssh" not in perms:
        rep.warn(rel, "permission 'network' with no 'endpoints': say which hosts it calls")
    for p in sorted(perms - used - {"ssh", "network"}):
        rep.warn(rel, f"permission '{p}' declared but not used (drop it)")
    return {"js": js, "body": body, "css": css}


# ----------------------------------------------------------- JS side ----

def js_scan(js):
    """Strip comments/strings/regexes; return (clean_text, top_decls).
    top_decls = [(kind, name, line)] for declarations at depth 0."""
    out, i, n, line = [], 0, len(js), 1
    depth, decls, prev = 0, [], ""
    word_re = re.compile(r"[A-Za-z_$][\w$]*")
    while i < n:
        c = js[i]
        if c == "\n":
            line += 1
        if js.startswith("//", i):
            j = js.find("\n", i)
            i = n if j < 0 else j
            continue
        if js.startswith("/*", i):
            j = js.find("*/", i + 2)
            j = n if j < 0 else j + 2
            line += js.count("\n", i, j)
            i = j
            continue
        if c in "'\"`":
            j = i + 1
            while j < n and js[j] != c:
                j += 2 if js[j] == "\\" else 1
            line += js.count("\n", i, j)
            out.append(c + c)
            i = j + 1
            prev = "x"
            continue
        if c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^\n" or prev in ("return", "typeof")):
            j = i + 1
            cls = False
            while j < n and (js[j] != "/" or cls) and js[j] != "\n":
                if js[j] == "\\":
                    j += 1
                elif js[j] == "[":
                    cls = True
                elif js[j] == "]":
                    cls = False
                j += 1
            out.append("/r/")
            i = j + 1
            prev = "x"
            continue
        m = word_re.match(js, i)
        if m and (i == 0 or not (js[i - 1].isalnum() or js[i - 1] in "_$")):
            w = m.group(0)
            if depth == 0 and w in ("var", "let", "const", "function", "class", "async"):
                rest = js[m.end():]
                if w == "async":
                    rest2 = rest.lstrip()
                    if rest2.startswith("function"):
                        w, rest = "function", rest2[len("function"):]
                    else:
                        out.append(w)
                        i = m.end()
                        prev = w
                        continue
                nm = re.match(r"\s*\*?\s*([A-Za-z_$][\w$]*)", rest)
                decls.append((w, nm.group(1) if nm else "?", line))
                if w == "var":           # var a = 1, b = 2;
                    k, d2 = m.end(), 0
                    while k < n and not (d2 == 0 and js[k] in ";\n"):
                        if js[k] in "([{":
                            d2 += 1
                        elif js[k] in ")]}":
                            d2 -= 1
                        elif js[k] == "," and d2 == 0:
                            more = re.match(r",\s*([A-Za-z_$][\w$]*)\s*(=|,|;)", js[k:])
                            if more:
                                decls.append(("var", more.group(1), line))
                        k += 1
            out.append(w)
            i = m.end()
            prev = w
            continue
        if c in "{([":
            depth += 1
        elif c in "})]":
            depth -= 1
        if not c.isspace():
            prev = c
        elif c == "\n":
            prev = prev if prev else ""
        out.append(c)
        i += 1
    return "".join(out), decls


JS_BANNED = [
    (r"\beval\s*\(", "eval(): code from data"),
    (r"\bnew\s+Function\b|\bFunction\s*\(", "Function(): code from data"),
    (r"\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\b|\bEventSource\b|sendBeacon",
     "network from the page: fetch data in collect() (Python), where review can see it"),
    (r"\bimport\s*\(|\bimportScripts\b", "loading code at run time"),
    (r"document\.write", "document.write wipes the board"),
    (r"document\.cookie|\blocalStorage\b|\bsessionStorage\b|\bindexedDB\b",
     "browser storage outlives the lock screen: keep state in Python"),
    (r"\bwindow\.open\b|\blocation\s*(\.\s*href\s*)?=|\blocation\.(assign|replace)\b",
     "navigating the board window"),
    (r"\bsetInterval\s*\(", "setInterval stacks up on every hot reload; the board "
     "already calls your render fn every 2s"),
    (r"\.\s*(parentNode|parentElement|closest)\b", "reaching outside your own root element"),
]
JS_WARN = [
    (r"\b(window|document)\.addEventListener\b",
     "global listeners stack up on hot reload; attach to your own elements in Mount"),
    (r"\bsetTimeout\s*\(", "setTimeout chains survive a hot reload; guard them with a var flag"),
    (r"\bdocument\.(querySelector|querySelectorAll)\s*\(",
     "query from your root element (getElementById('l<id>')) so you never touch another tile"),
]


_CORE_GLOBALS = {}


def core_globals():
    """Top-level JS names of the board itself and of every lane without a
    manifest (core lanes), read from their string literals, never run."""
    if _CORE_GLOBALS:
        return _CORE_GLOBALS
    for f in sorted(LANES.glob("*.py")):
        if (LANES / f"{f.name[:-len('_lane.py')]}.lane.json").exists():
            continue                                   # community lane
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for st in tree.body:
            if isinstance(st, ast.Assign) and len(st.targets) == 1 \
                    and isinstance(st.targets[0], ast.Name) \
                    and st.targets[0].id.endswith("JS"):
                s = _str(st.value)
                if s:
                    for _, name, _ in js_scan(s)[1]:
                        _CORE_GLOBALS.setdefault(name, f.name)
    return _CORE_GLOBALS


def check_js(js, raw_src, rel, man, rep, lid):
    pfx = man.get("js_prefix") or ""
    clean, decls = js_scan(js)
    base = raw_src.find(js)
    line0 = raw_src.count("\n", 0, base) if base >= 0 else 0
    names = set()
    for kind, name, ln in decls:
        where = f"{rel}:{line0 + ln}"
        if kind in ("let", "const", "class"):
            rep.err(where, f"top-level {kind} {name}: a hot reload re-runs RENDER_JS and "
                    "splits state (or throws 'already declared'). Use var.")
            continue
        names.add(name)
        if name == f"render_{lid}":
            continue
        if not pfx or not name.lower().startswith(pfx):
            rep.err(where, f"global {name} must start with js_prefix '{pfx}' "
                    "(every lane shares one page)")
    core = core_globals()
    for name in sorted(names):
        if name in core:
            rep.err(rel, f"global {name} already exists in {core[name]}: pick another js_prefix")
    for other in community_ids():
        if other == lid:
            continue
        try:
            op = json.loads((LANES / f"{other}.lane.json").read_text(encoding="utf-8")).get("js_prefix", "")
        except (OSError, ValueError):
            continue
        if op and pfx and (op.startswith(pfx) or pfx.startswith(op)):
            rep.err(rel, f"js_prefix '{pfx}' overlaps lane '{other}' prefix '{op}'")
    if f"render_{lid}" not in names:
        rep.err(rel, f"RENDER_JS must define function render_{lid}(d)")
    if f"{pfx}Mount" not in names:
        rep.err(rel, f"RENDER_JS must define function {pfx}Mount() that builds the "
                "tile's DOM (BODY_HTML is only the empty root)")
    # pattern checks on comment/string-free text, then on raw for strings that matter
    for rx, why in JS_BANNED:
        for m in re.finditer(rx, clean):
            rep.err(f"{rel}:{line0 + clean.count(chr(10), 0, m.start()) + 1}", why)
    for rx, why in JS_WARN:
        if re.search(rx, clean):
            rep.warn(rel, why)
    if re.search(r"<script", js, re.I):
        rep.err(rel, "<script> inside RENDER_JS strings")
    for m in re.finditer(r"pywebview\s*\.\s*api\s*\.\s*([A-Za-z_]\w*)", js):
        if m.group(1) != "lane_cmd":
            rep.err(rel, f"pywebview.api.{m.group(1)}: lanes talk to the host only "
                    "through lane_cmd(<own id>, ...)")
    for m in re.finditer(r"lane_cmd\s*\(\s*([^,)]*)", js):
        arg = m.group(1).strip()
        if arg not in (f"'{lid}'", f'"{lid}"'):
            rep.err(rel, f"lane_cmd({arg}, ...): the first argument must be the "
                    f"literal '{lid}'")
    if re.search(r"\.innerHTML\s*=", clean):
        rep.warn(rel, "innerHTML =: prefer laneSetHtml(el, html) (no flicker) and "
                 "wrap every data value in esc()")


NODE_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const [jsFile, fn, lid] = process.argv.slice(2);
const code = fs.readFileSync(jsFile, 'utf8');
const out = [];
function any(){                      /* a DOM node that says yes to everything */
  const f = function(){ return p; };
  const p = new Proxy(f, {
    get(t, k){ if(k === Symbol.toPrimitive) return () => '';
               if(k === 'length') return 0;
               if(k === Symbol.iterator) return function*(){};
               return p; },
    set(){ return true; }, apply(){ return p; }, construct(){ return p; },
    has(){ return true; } });
  return p;
}
const ctx = { console: { log(){}, warn(){}, error(){} }, JSON, Math, Date, Object,
              Array, String, Number, Boolean, RegExp, Error, Promise, Symbol,
              parseInt, parseFloat, isNaN, isFinite, encodeURIComponent,
              setTimeout: () => 0, clearTimeout(){}, requestAnimationFrame: () => 0 };
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
function run(label){
  try { vm.runInContext(code, ctx, { timeout: 2000, filename: 'RENDER_JS' }); }
  catch(e){ out.push(label + ': ' + e.message); return false; }
  return true;
}
/* 1. load with NO document: top-level code may only declare things */
if(run('load (no DOM)')){
  /* 2. load again = what a hot reload does */
  run('hot reload (second load)');
  /* 3. render with the host helpers, a DOM that finds nothing, then one that finds all */
  Object.assign(ctx, { esc: s => String(s == null ? '' : s), laneSetHtml(){},
    heroHtml: () => '', cardHtml: () => '', rowHtml: () => '', laneBodyHtml: () => '' });
  const data = [{}, {ts: 0}, {[lid]: {}}, {[lid]: {_err: 'boom'}},
                {[lid]: {[lid + '_locked']: true}}];
  for(const [dname, doc] of [['no elements', {getElementById: () => null,
        querySelector: () => null, createElement: () => any(), body: any()}],
                             ['elements', any()]]){
    ctx.document = doc;
    if(typeof ctx[fn] !== 'function'){ out.push(fn + ' is not a global function'); break; }
    for(const d of data){
      try { ctx[fn](d); }
      catch(e){ out.push(fn + '(' + JSON.stringify(d) + ') with ' + dname + ': ' + e.message); }
    }
  }
}
process.stdout.write(JSON.stringify(out));
"""


def run_node(js, lid, rel, rep):
    node = shutil.which("node")
    if not node:
        rep.warn(rel, "node not found: JS hot-reload run skipped (install Node or use --no-node)")
        return
    with tempfile.TemporaryDirectory() as td:
        jf, hf = Path(td) / "lane.js", Path(td) / "harness.js"
        jf.write_text(js, encoding="utf-8")
        hf.write_text(NODE_HARNESS, encoding="utf-8")
        chk = subprocess.run([node, "--check", str(jf)], capture_output=True, text=True)
        if chk.returncode:
            rep.err(rel, "RENDER_JS syntax: " + chk.stderr.strip().splitlines()[-1][:200])
            return
        r = subprocess.run([node, str(hf), str(jf), f"render_{lid}", lid],
                           capture_output=True, text=True, timeout=30)
        try:
            problems = json.loads(r.stdout or "[]")
        except ValueError:
            problems = [r.stderr.strip()[:300] or "harness crashed"]
        for p in problems:
            hint = ""
            if "document is not defined" in p or "window." in p:
                hint = " (top-level code touched the DOM: do it in Mount)"
            rep.err(rel, f"JS run: {p}{hint}")


def check_body_css(body, css, rel, rep, lid):
    if body is not None and not re.fullmatch(
            rf'\s*<div id="l{lid}"( class="[\w -]*")?>[^<]*</div>\s*', body):
        rep.err(rel, f'BODY_HTML must be just the empty root <div id="l{lid}"></div> '
                "(placeholder text allowed); build the rest in Mount, because a hot "
                "reload does not always swap BODY_HTML")
    if css:
        flat = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        stack, sel, buf = [], [], ""     # stack: 'at' | 'rule' | 'skip'
        for ch in flat:
            if ch == "{":
                s, parent = buf.strip(), (stack[-1] if stack else "at")
                if parent != "at":
                    stack.append("skip")
                elif s.startswith("@"):
                    # @media/@container hold rules; @keyframes/@font-face don't
                    stack.append("at" if re.match(r"@(media|container|supports)\b", s) else "skip")
                else:
                    sel.append(s)
                    stack.append("rule")
                buf = ""
            elif ch == "}":
                if stack:
                    stack.pop()
                buf = ""
            elif ch == ";":
                buf = ""
            else:
                buf += ch
        for s in sel:
            for part in s.split(","):
                p = part.strip()
                if p and not re.match(rf"#l{lid}\b", p):
                    rep.err(rel, f"CSS selector '{p[:60]}' must start with #l{lid}: "
                            "unscoped CSS restyles the whole board")


# ------------------------------------------------- hosts and privacy ----

DOC_NETS = [ipaddress.ip_network(x) for x in
            ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
OK_IPS = {"127.0.0.1", "0.0.0.0", "255.255.255.255"}
TEXT_RULES = [
    (r"\b[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(\1[0-9A-Fa-f]{2}){4}\b", "MAC address"),
    (r"\b[\w-]+\.(local|lan|home|internal|localdomain|home\.arpa|fritz\.box)\b",
     "LAN host name"),
    (r"(?i)\b[a-z]:[\\/]+users[\\/]+(?!public\b|default\b|<)[\w.-]+", "Windows home path"),
    (r"/(home|Users)/(?!user\b|<|\$|\{)[a-z_][\w.-]*", "home directory path"),
    (r"\b[\w.+-]+@(?!example\.(com|org|net)\b)[\w-]+\.[\w.-]+\b", "email address"),
]


def check_text(path, text, man, rep, priv_pats):
    rel = _rel(path)
    endpoints = set(man.get("endpoints") or [])
    for n, ln in enumerate(text.splitlines(), 1):
        where = f"{rel}:{n}"
        for m in re.finditer(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])", ln):
            ip = m.group(1)
            try:
                a = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if ip in OK_IPS or any(a in net for net in DOC_NETS):
                continue
            rep.err(where, f"hard-coded IP {ip}: machine data belongs in config.json "
                    "lane_settings (examples: use 192.0.2.x)")
        for rx, what in TEXT_RULES:
            m = re.search(rx, ln)
            if m and "noreply" not in m.group(0):
                rep.err(where, f"{what} '{m.group(0)[:40]}': personal/machine data "
                        "belongs in config.json, not in the lane")
        for m in re.finditer(r"\b(?:https?|wss?)://([^/\s'\"<>:]+)", ln):
            h = m.group(1).lower()
            if h in ("localhost", "127.0.0.1"):
                rep.warn(where, f"{h} URL: if the port/service differs per user, "
                         "make it a setting")
            elif re.fullmatch(r"[\d.]+", h):
                continue                                 # IP rule above
            elif h not in endpoints and not path.name.endswith(".lane.json"):
                rep.err(where, f"URL host {h} is not in the manifest 'endpoints'")
        for kind, rx in priv_pats:
            m = rx.search(ln)
            if m:
                v = m.group(0)
                rep.err(where, f"privacy-scan {kind}: {v[:2]}{'*' * max(1, len(v) - 4)}{v[-2:]}")
    if endpoints and "network" not in (man.get("permissions") or []):
        rep.err(rel, "'endpoints' listed without permission 'network'")


def privacy_patterns():
    """The pre-push scanner's patterns: your real config values (when this
    machine has a config.json) + the generic secret patterns."""
    spec = importlib.util.spec_from_file_location("privacy_scan", REPO / "scripts" / "privacy-scan.py")
    ps = importlib.util.module_from_spec(spec)
    try:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            spec.loader.exec_module(ps)
            vals = ps.private_values()
    except Exception as e:
        print(f"check-lane: privacy-scan values unavailable ({e}); generic patterns only")
        vals = {}
        ps = None
    pats = [(f"private {kind}", re.compile(r"(?<![\w.])" + re.escape(v) + r"(?![\w])", re.I))
            for v, kind in vals.items()]
    if ps is not None:
        pats += [(k, re.compile(p)) for k, p in ps.GENERIC if k != "private LAN IP"]
    return pats


# -------------------------------------------------------------- driver --

def check_lane(lid, schema, priv, use_node=True):
    rep = Report(lid)
    py, mj = LANES / f"{lid}_lane.py", LANES / f"{lid}.lane.json"
    if not py.exists():
        rep.err(_rel(py), "missing")
    if not mj.exists():
        rep.err(_rel(mj), "missing: every community lane has a manifest "
                "(python scripts/new-lane.py makes one)")
    if rep.errors:
        return rep
    raw_man = mj.read_text(encoding="utf-8")
    try:
        man = json.loads(raw_man)
    except ValueError as e:
        rep.err(_rel(mj), f"not valid JSON: {e}")
        return rep
    for p in validate(man, schema):
        rep.err(_rel(mj), p)
    if man.get("id") != lid:
        rep.err(_rel(mj), f"id must be '{lid}' (the file name)")
        man["id"] = lid
    src = py.read_text(encoding="utf-8")
    rel = _rel(py)
    got = check_python(src, py, man, rep)
    if got:
        if got["js"] is not None:
            check_js(got["js"], src, rel, man, rep, lid)
            if use_node:
                run_node(got["js"], lid, rel, rep)
        check_body_css(got["body"], got["css"], rel, rep, lid)
    check_text(py, src, man, rep, priv)
    check_text(mj, raw_man, man, rep, priv)
    return rep


def community_ids():
    return sorted(p.name[:-len(".lane.json")] for p in LANES.glob("*.lane.json"))


def changed_ids(base):
    """Lanes a PR touches. A new *_lane.py without a manifest fails; a core
    lane (existed on the base branch, no manifest) is skipped with a note."""
    r = subprocess.run(["git", "-C", str(REPO), "diff", "--name-only", f"{base}...HEAD"],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"check-lane: git diff against {base} failed: {r.stderr.strip()}")
    ids, notes = set(), []
    for f in r.stdout.split():
        m = re.fullmatch(r"lanes/([a-z][a-z0-9]*)(_lane\.py|\.lane\.json)", f)
        if m:
            lid = m.group(1)
            py, mj = LANES / f"{lid}_lane.py", LANES / f"{lid}.lane.json"
            if not py.exists() and not mj.exists():
                notes.append(f"{f}: lane removed")
                continue
            if mj.exists() or not py.exists():
                ids.add(lid)                      # community lane (or half of one)
                continue
            existed = subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", f"{base}:{f}"],
                                     capture_output=True).returncode == 0
            if existed:
                notes.append(f"{f}: core lane, not a community lane (maintainer review)")
            else:
                ids.add(lid)                      # new lane with no manifest -> fails
        elif f.startswith(("lanes/", "scripts/", ".github/")) and not f.startswith("lanes/_template/"):
            notes.append(f"{f}: core file, needs maintainer review")
    return sorted(ids), notes


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("lanes", nargs="*", help="lane ids or lanes/<id>_lane.py paths")
    ap.add_argument("--all", action="store_true", help="every lanes/*.lane.json")
    ap.add_argument("--changed", metavar="BASE", help="lanes changed since BASE (git ref)")
    ap.add_argument("--no-node", action="store_true", help="skip the JS run in node")
    ap.add_argument("--strict", action="store_true", help="warnings fail too")
    a = ap.parse_args()

    ids, notes = [], []
    for x in a.lanes:
        m = re.search(r"([a-z][a-z0-9]*)(?:_lane\.py|\.lane\.json)?$", Path(x).name)
        ids.append(m.group(1) if m else x)
    if a.all:
        ids += community_ids()
    if a.changed:
        c, notes = changed_ids(a.changed)
        ids += c
    ids = sorted(set(ids))
    if not (a.lanes or a.all or a.changed):
        ap.error("name a lane, or use --all / --changed")

    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    priv = privacy_patterns()
    failed = 0
    for lid in ids:
        rep = check_lane(lid, schema, priv, use_node=not a.no_node)
        bad = rep.errors or (a.strict and rep.warns)
        failed += bool(bad)
        print(f"{'FAIL' if bad else 'PASS'}  {lid}  "
              f"({len(rep.errors)} error(s), {len(rep.warns)} warning(s))")
        for e in rep.errors:
            print(f"  ERROR {e}")
        for w in rep.warns:
            print(f"  warn  {w}")
    for n in notes:
        print(f"NOTE  {n}")
    if not ids:
        print("check-lane: no community lanes to check")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
