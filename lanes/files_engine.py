"""FILES lane engine: file explorer across MAIN PC (local), TORRENTPI and NAS.

Single entry point: files_op(req: dict) -> dict. It never raises; every reply
carries "ok". While the board is locked (overwatch_auth.unlocked() false, or
that module can't be imported) every op replies
{ok: False, msg: "board is locked", locked: True} (gate: _is_unlocked(),
which uses the host's shared overwatch_auth module and fails closed).
Each call may run on its own thread; the module is thread-safe. Keep
files_op the one choke point.

Remote boxes are served by an optional sibling module files_sftp.py (written
separately), loaded from this directory with importlib and reloaded when its
mtime changes. If it is missing, remote ops reply
{ok: False, msg: "remote transport not installed yet"}.

==============================================================================
BACKEND INTERFACE (what files_sftp.py must provide)
==============================================================================
files_sftp.py exposes:

    get_backend(box_id: str) -> Backend        # box_id is "torrentpi" or "nas"
    shutdown() -> None                          # OPTIONAL: called on the old
                                                # module before a hot reload

The engine calls get_backend() once per op (and once per transfer job) and
calls backend.close() exactly once when that op/job is finished. A Backend
instance is used by ONE thread at a time, so close() may either disconnect or
return a pooled connection to a pool -- the module decides. get_backend may
itself be called from many threads at once (guard any pool with a lock).

Before files_sftp.py is executed the engine injects two globals into it:
`BackendUnavailable` (the exception class below) and `Backend` (the base
class). Use those names directly; do NOT `import files_engine` (the host may
load this file under another module name, giving a second, different class).
A class you define yourself named exactly "BackendUnavailable" is also honoured.

A Backend object has:

    sep: str                       "/" for remote boxes
    home() -> str                  absolute home dir, e.g. "/home/pi"
    realpath(path) -> str          canonical absolute path of an EXISTING path,
                                   all symlinks and ".." resolved
                                   (SFTP: sftp.normalize). Raise
                                   FileNotFoundError if it does not exist.
    listdir(path) -> [entry]       entries of a directory, without "." / ".."
    lstat(path) -> entry | None    entry for path itself (link NOT followed);
                                   None if nothing exists at path (a dangling
                                   symlink still exists -> entry)
    mkdir(path) -> None            create one directory (parent must exist)
    rename(src, dst, overwrite: bool) -> None
                                   overwrite=False: must fail (FileExistsError)
                                   if dst exists. overwrite=True: atomically
                                   replace an existing FILE at dst
                                   (SFTP: posix_rename). The engine never asks
                                   to overwrite a directory.
    remove(path) -> None           remove a file or a symlink (never follows it)
    rmdir(path) -> None            remove an EMPTY directory
    open_read(path) -> file        binary file object: .read(n) -> bytes
                                   ("" / b"" at EOF), .close()
    open_write(path) -> file       binary, create/truncate: .write(bytes), .close()
                                   (close() must flush; raise if the flush fails)
    close() -> None                release this backend (see above)

    entry = {"name": str,          base name
             "dir": bool,          True for a directory OR a symlink whose
                                   target is a directory (like `ls -L`)
             "link": bool,         True if the entry itself is a symlink
             "size": int,          bytes (target's size for links; 0 for dirs)
             "mtime": float}       epoch seconds (target's for links if known)

Pure path arithmetic (normalize / join / parent) is done by the engine from
`sep`, so the backend needs no path helpers.

Errors: raise OSError subclasses with errno set where possible
(PermissionError, FileNotFoundError, FileExistsError, NotADirectoryError,
IsADirectoryError, OSError(errno.ENOTEMPTY / ENOSPC, ...)); the engine maps
them to short messages ("permission denied", "not found", ...). Raise
BackendUnavailable("host unreachable") / BackendUnavailable("host key
mismatch") / BackendUnavailable("auth failed") etc. when the box cannot be
used at all; its str() is shown to the user verbatim.
==============================================================================

Op contract (UI-facing) -- see files_op() and the _op_* functions below.
Transfer job states: "queued" | "running" | "done" | "error" | "cancelled".
"""
from __future__ import annotations

import errno
import fnmatch
import importlib.util
import ntpath
import os
import posixpath
import stat as _stat
import sys
import threading
import time
import uuid

LANE_DIR = os.path.dirname(os.path.abspath(__file__))
SFTP_MODULE_PATH = os.path.join(LANE_DIR, "files_sftp.py")

# =============================================================================
# WRITE-GUARD TABLE  (single source of truth for where mutation is allowed)
# -----------------------------------------------------------------------------
# Every mutating op (mkdir, rename both ends, delete, upload target, and the
# download destination on the board PC) resolves the containing directory with the
# backend's realpath first, so symlinks / ".." cannot escape, then checks:
#   write_roots    : the path must equal or sit under one of these
#                    (None = anywhere not denied; local PC only)
#   deny_globs     : POSIX path-prefix globs that are ALWAYS denied, even when
#                    inside a root (matched component by component)
#   deny_prefixes  : Windows path prefixes ALWAYS denied (case-insensitive)
#   deny_at_drive_root : folder names denied on EVERY drive (X:\<name>\...)
# Additionally a write root itself, a home dir itself and a drive root can
# never be deleted or renamed (see _protected()).
# =============================================================================
BOXES = {
    "katana": {
        "label": "MAIN PC",
        "home": None,                      # resolved at runtime: ~
        "write_roots": None,               # anywhere, minus the denials below
        "deny_globs": [],
        "deny_prefixes": [
            r"C:\Windows",
            r"C:\Program Files",
            r"C:\Program Files (x86)",
            r"C:\ProgramData",
            r"C:\$Recycle.Bin",
        ],
        "deny_at_drive_root": ["$Recycle.Bin", "System Volume Information"],
    },
    "torrentpi": {
        "label": "TORRENTPI",
        "home": None,                      # resolved at runtime: ~
        "write_roots": None,               # set from config below
        "deny_globs": [],
        "deny_prefixes": [],
        "deny_at_drive_root": [],
    },
    "nas": {
        "label": "NAS",
        "home": None,
        "write_roots": None,
        # Raw member disks and parity: writing there bypasses mergerfs and
        # desyncs SnapRAID parity. Denied even if somehow inside a root.
        "deny_globs": ["/srv/dev-disk-by-uuid-*", "/srv/snapraid-parity*"],
        "deny_prefixes": [],
        "deny_at_drive_root": [],
    },
}
# Remote homes / write roots come from config.json (machines.<role>.files_home,
# machines.<role>.files_write_roots). Default: the admin user's home only.
# Never None for a remote box: None would mean "write anywhere".
try:
    if LANE_DIR not in sys.path:
        sys.path.insert(0, LANE_DIR)
    import argus_config as _cfg
    for _role in ("torrentpi", "nas"):
        _m = _cfg.machine(_role)
        _home = _m.get("files_home") or (
            f"/home/{_m['admin_user']}" if _m["admin_user"] else "/nonexistent")
        BOXES[_role]["label"] = _m["label"]
        BOXES[_role]["home"] = _home
        BOXES[_role]["write_roots"] = list(_m.get("files_write_roots") or [_home])
except Exception as _e:                       # fail closed: nothing writable
    for _role in ("torrentpi", "nas"):
        BOXES[_role]["home"] = "/nonexistent"
        BOXES[_role]["write_roots"] = []

BOX_ORDER = ["katana", "torrentpi", "nas"]

CHUNK = 1024 * 1024            # transfer chunk size (1 MiB)
COUNT_CAP = 200_000            # count op stops after this many entries
MAX_JOBS_PER_BOX = 2           # concurrent running transfers per remote box
JOB_RETAIN_S = 600             # keep finished jobs this long in {op:"jobs"}

_FOLDERID_DOWNLOADS = "374DE290-123F-4565-9164-39C4925E467B"


# =============================================================================
# Exceptions
# =============================================================================
class BackendUnavailable(Exception):
    """The box can't be used at all (unreachable, host key mismatch, auth)."""

    def __init__(self, msg="host unreachable"):
        super().__init__(msg)
        self.msg = msg

    def __str__(self):
        return self.msg


class _OpError(Exception):
    """Engine-level refusal; extra fields are merged into the reply."""

    def __init__(self, msg, **extra):
        super().__init__(msg)
        self.msg = msg
        self.extra = extra


class _Cancelled(Exception):
    pass


def _friendly(e: BaseException) -> str:
    if isinstance(e, _OpError):
        return e.msg
    if isinstance(e, BackendUnavailable) or type(e).__name__ == "BackendUnavailable":
        return str(e) or "host unreachable"
    if isinstance(e, OSError):
        fn = getattr(e, "filename", None)
        suffix = f": {fn}" if fn else ""
        if isinstance(e, PermissionError) or e.errno in (errno.EACCES, errno.EPERM):
            return "permission denied" + suffix
        if isinstance(e, FileNotFoundError) or e.errno == errno.ENOENT:
            return "not found" + suffix
        if isinstance(e, FileExistsError) or e.errno == errno.EEXIST:
            return "already exists" + suffix
        if isinstance(e, IsADirectoryError) or e.errno == errno.EISDIR:
            return "is a folder" + suffix
        if isinstance(e, NotADirectoryError) or e.errno == errno.ENOTDIR:
            return "not a folder" + suffix
        if e.errno == errno.ENOTEMPTY or getattr(e, "winerror", None) == 145:
            return "folder not empty" + suffix
        if e.errno == errno.ENOSPC or getattr(e, "winerror", None) == 112:
            return "no space left on device" + suffix
        if e.errno == errno.EROFS:
            return "read-only file system" + suffix
        if isinstance(e, TimeoutError) or e.errno == errno.ETIMEDOUT:
            return "timed out" + suffix
        if getattr(e, "winerror", None) == 32:
            return "file is in use" + suffix
        if e.strerror:
            return e.strerror.lower() + suffix
        return str(e) or type(e).__name__
    return f"error: {type(e).__name__}: {e}"


def _log(op, box, path, result):
    line = f"[files] {op} {box} {path} -> " + (
        "OK" if result.get("ok") else f"FAIL {result.get('msg', '')}")
    try:
        print(line, flush=True)
    except Exception:
        try:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass


# =============================================================================
# Backend base + LocalBackend (this PC)
# =============================================================================
class Backend:
    """Interface base; see module docstring for exact semantics."""
    sep = "/"

    def home(self): raise NotImplementedError
    def realpath(self, path): raise NotImplementedError
    def listdir(self, path): raise NotImplementedError
    def lstat(self, path): raise NotImplementedError
    def mkdir(self, path): raise NotImplementedError
    def rename(self, src, dst, overwrite=False): raise NotImplementedError
    def remove(self, path): raise NotImplementedError
    def rmdir(self, path): raise NotImplementedError
    def open_read(self, path): raise NotImplementedError
    def open_write(self, path): raise NotImplementedError
    def close(self): pass


def _strip_long_prefix(p: str) -> str:
    if p.startswith("\\\\?\\UNC\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def _is_link_path(p, st=None) -> bool:
    try:
        if st is None:
            st = os.lstat(p)
        if _stat.S_ISLNK(st.st_mode):
            return True
        return os.path.isjunction(p)
    except OSError:
        return False


class LocalBackend(Backend):
    """This PC's own filesystem (Windows paths). Stateless -> thread-safe."""
    sep = "\\"

    def home(self):
        return os.path.expanduser("~")

    def realpath(self, path):
        return _strip_long_prefix(os.path.realpath(path))

    def _drives(self):
        try:
            drives = os.listdrives()
        except Exception:
            drives = [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                      if os.path.exists(f"{c}:\\")]
        return [{"name": d.rstrip("\\"), "dir": True, "link": False,
                 "size": 0, "mtime": 0} for d in drives]

    def _entry(self, name, path, lst):
        link = _is_link_path(path, lst)
        st = lst
        if link:
            try:
                st = os.stat(path)
            except OSError:
                st = None
        isdir = bool(st is not None and _stat.S_ISDIR(st.st_mode))
        return {"name": name, "dir": isdir, "link": link,
                "size": 0 if (isdir or st is None) else int(st.st_size),
                "mtime": float((st or lst).st_mtime)}

    def listdir(self, path):
        if path == "":
            return self._drives()
        out = []
        with os.scandir(path) as it:
            for de in it:
                try:
                    lst = de.stat(follow_symlinks=False)
                    out.append(self._entry(de.name, de.path, lst))
                except OSError:
                    out.append({"name": de.name, "dir": False, "link": False,
                                "size": 0, "mtime": 0})
        return out

    def lstat(self, path):
        try:
            lst = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        return self._entry(ntpath.basename(path.rstrip("\\")) or path, path, lst)

    def mkdir(self, path):
        os.mkdir(path)

    def rename(self, src, dst, overwrite=False):
        if overwrite:
            os.replace(src, dst)
        else:
            os.rename(src, dst)   # on Windows raises FileExistsError if dst exists

    def remove(self, path):
        lst = os.lstat(path)
        if _is_link_path(path, lst):
            # dir symlink / junction: remove the link itself, never the target
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)
            return
        if _stat.S_ISDIR(lst.st_mode):
            raise IsADirectoryError(errno.EISDIR, "is a directory", path)
        try:
            os.unlink(path)
        except PermissionError:
            # read-only attribute: clear it and retry once
            if not (lst.st_file_attributes & _stat.FILE_ATTRIBUTE_READONLY):
                raise
            os.chmod(path, _stat.S_IWRITE)
            os.unlink(path)

    def rmdir(self, path):
        os.rmdir(path)

    def open_read(self, path):
        return open(path, "rb")

    def open_write(self, path):
        return open(path, "wb")


# =============================================================================
# Backend loading (files_sftp.py hot-loaded) + test hook
# =============================================================================
_SFTP_LOCK = threading.Lock()
_SFTP_STATE = {"mtime": None, "mod": None, "err": None}
_TEST_BACKENDS: dict = {}


def _set_backend_for_tests(box, backend):
    """Inject a Backend instance (or zero-arg factory) for box; None clears."""
    if backend is None:
        _TEST_BACKENDS.pop(box, None)
    else:
        _TEST_BACKENDS[box] = backend


def _load_sftp():
    with _SFTP_LOCK:
        try:
            mt = os.stat(SFTP_MODULE_PATH).st_mtime_ns
        except OSError:
            return None, "remote transport not installed yet"
        if mt != _SFTP_STATE["mtime"]:
            old = _SFTP_STATE["mod"]
            if old is not None and hasattr(old, "shutdown"):
                try:
                    old.shutdown()
                except Exception:
                    pass
            _SFTP_STATE.update(mtime=mt, mod=None, err=None)
            try:
                name = "overwatch_files_sftp"
                spec = importlib.util.spec_from_file_location(name, SFTP_MODULE_PATH)
                mod = importlib.util.module_from_spec(spec)
                mod.BackendUnavailable = BackendUnavailable
                mod.Backend = Backend
                sys.modules[name] = mod
                spec.loader.exec_module(mod)
                if not hasattr(mod, "get_backend"):
                    raise AttributeError("files_sftp.py has no get_backend()")
                _SFTP_STATE["mod"] = mod
            except Exception as e:
                _SFTP_STATE["err"] = f"remote transport failed to load: {type(e).__name__}: {e}"
        return _SFTP_STATE["mod"], _SFTP_STATE["err"]


def _get_backend(box):
    if box in _TEST_BACKENDS:
        b = _TEST_BACKENDS[box]
        return b() if (callable(b) and not hasattr(b, "listdir")) else b
    if box == "katana":
        return LocalBackend()
    mod, err = _load_sftp()
    if mod is None:
        raise _OpError(err or "remote transport not installed yet")
    b = mod.get_backend(box)
    if b is None:
        raise _OpError("remote transport returned no backend")
    return b


class _using:
    """with _using(box) as b: ...  -> backend, closed exactly once."""

    def __init__(self, box):
        self.box = box
        self.b = None

    def __enter__(self):
        self.b = _get_backend(self.box)
        return self.b

    def __exit__(self, *exc):
        try:
            if self.b is not None:
                self.b.close()
        except Exception:
            pass
        return False


# =============================================================================
# Path arithmetic (by separator) and guards
# =============================================================================
def _win(b) -> bool:
    return getattr(b, "sep", "/") == "\\"


def _norm(b, path) -> str:
    path = "" if path is None else str(path)
    if "\x00" in path:
        raise _OpError("invalid path")
    if _win(b):
        if path.strip() == "":
            return ""
        p = path.replace("/", "\\")
        if not p.startswith("\\\\"):
            p = p.lstrip("\\")             # "\C:" -> "C:"
        drive, rest = ntpath.splitdrive(p)
        if not drive:
            p = ntpath.join(b.home(), p)
        elif rest == "":
            p = drive + "\\"
        return ntpath.normpath(p)
    if path == "":
        path = b.home()
    if not path.startswith("/"):
        path = posixpath.join(b.home(), path)
    p = posixpath.normpath(path)
    if p.startswith("//"):
        p = "/" + p.lstrip("/")
    return p


def _join(b, d, name) -> str:
    if _win(b):
        if d == "":
            return _norm(b, name)
        return ntpath.join(d, name)
    return posixpath.join(d, name)


def _is_drive_root(p) -> bool:
    drive, rest = ntpath.splitdrive(p)
    return bool(drive) and rest in ("", "\\")


def _parent(b, p):
    if _win(b):
        if p == "":
            return None
        if _is_drive_root(p):
            return ""
        par = ntpath.dirname(p)
        return None if par == p else par
    if p == "/":
        return None
    return posixpath.dirname(p) or "/"


def _check_name(b, name) -> str:
    if not isinstance(name, str):
        raise _OpError("invalid name")
    if name in ("", ".", "..") or "/" in name or "\x00" in name:
        raise _OpError(f"invalid name: {name!r}")
    if _win(b):
        if "\\" in name or ":" in name:
            raise _OpError(f"invalid name: {name!r}")
        if name != name.rstrip(" ."):
            raise _OpError(f"invalid name (trailing dot/space): {name!r}")
    return name


def _under(path, root, sep, ci) -> bool:
    if ci:
        path, root = path.lower(), root.lower()
    root = root.rstrip(sep)
    if root == "":
        return True
    return path == root or path.startswith(root + sep)


def _glob_prefix_hit(path, pattern) -> bool:
    pp = [c for c in pattern.split("/") if c]
    xp = [c for c in path.split("/") if c]
    if len(xp) < len(pp):
        return False
    return all(fnmatch.fnmatchcase(x, p) for x, p in zip(xp, pp))


def _katana_deny_prefixes():
    pref = list(BOXES["katana"]["deny_prefixes"])
    sr = os.environ.get("SystemRoot")
    if sr:
        pref.append(sr)
    return pref


def _write_area(box, real) -> tuple[bool, str]:
    """(allowed, reason) for a realpath'd absolute path."""
    cfg = BOXES[box]
    if box == "katana":
        if not real or not ntpath.splitdrive(real)[0]:
            return False, "not a writable location"
        for pre in _katana_deny_prefixes():
            if _under(real, pre, "\\", True):
                return False, f"in a protected system folder ({pre})"
        rest = ntpath.splitdrive(real)[1].strip("\\").split("\\")
        for nm in cfg["deny_at_drive_root"]:
            if rest and rest[0].lower() == nm.lower():
                return False, f"in a protected system folder ({nm})"
        return True, ""
    for g in cfg["deny_globs"]:
        if _glob_prefix_hit(real, g):
            return False, (f"on a raw disk/parity path ({g}); write via "
                           f"/srv/mergerfs instead")
    for r in cfg["write_roots"] or []:
        if _under(real, r, "/", False):
            return True, ""
    return False, "outside the writable roots (" + ", ".join(cfg["write_roots"] or []) + ")"


def _protected(box, b, real) -> bool:
    """A write root, home dir or drive root itself."""
    cfg = BOXES[box]
    if _win(b):
        if _is_drive_root(real):
            return True
        homes = [os.path.expanduser("~")]
        try:
            homes.append(b.home())
        except Exception:
            pass
        rl = ntpath.normcase(ntpath.normpath(real))
        return any(rl == ntpath.normcase(ntpath.normpath(h)) for h in homes if h)
    cands = list(cfg["write_roots"] or [])
    if cfg.get("home"):
        cands.append(cfg["home"])
    try:
        cands.append(b.home())
    except Exception:
        pass
    r = real.rstrip("/") or "/"
    return r == "/" or any(r == (c.rstrip("/") or "/") for c in cands)


def _guard_dir(box, b, d) -> str:
    """Realpath the directory d and require it to be writable. Returns real dir."""
    if _win(b) and d == "":
        raise _OpError("write denied: not a writable location")
    real = b.realpath(d)
    if _win(b):
        real = _strip_long_prefix(real)
    ok, why = _write_area(box, real)
    if not ok:
        raise _OpError(f"write denied: {why}" if why.startswith("not")
                       else f"write denied: {real} is {why}")
    return real


def _guard_entry(box, b, real_dir, name, removing) -> str:
    """Validate name inside an already-guarded dir; returns target path."""
    _check_name(b, name)
    target = _join(b, real_dir, name)
    ok, why = _write_area(box, target)
    if not ok:
        raise _OpError(f"write denied: {why}" if why.startswith("not")
                       else f"write denied: {target} is {why}")
    if removing and _protected(box, b, target):
        raise _OpError(f"write denied: {target} is a root/home folder")
    return target


def _dir_writable(box, b, d) -> bool:
    try:
        _guard_dir(box, b, d)
        return True
    except Exception:
        return False


def _box(req) -> str:
    box = req.get("box")
    if box not in BOXES:
        raise _OpError(f"unknown box: {box!r}")
    return box


def _names(req) -> list:
    names = req.get("names")
    if not isinstance(names, list) or not names:
        raise _OpError("no names given")
    if len(set(names)) != len(names):
        raise _OpError("duplicate names")
    return names


# =============================================================================
# Read ops
# =============================================================================
def _sort_entries(entries):
    entries.sort(key=lambda e: (not e.get("dir"), str(e.get("name", "")).lower(),
                                str(e.get("name", ""))))
    return entries


def _clean_entry(e):
    return {"name": str(e.get("name", "")), "dir": bool(e.get("dir")),
            "link": bool(e.get("link")), "size": int(e.get("size") or 0),
            "mtime": float(e.get("mtime") or 0)}


def _op_boxes(req):
    out = []
    for bid in BOX_ORDER:
        cfg = BOXES[bid]
        if bid == "katana":
            home = os.path.expanduser("~")
            try:
                roots = list(os.listdrives())
            except Exception:
                roots = ["C:\\"]
        else:
            home = cfg["home"]
            roots = list(cfg["write_roots"])
        out.append({"id": bid, "label": cfg["label"], "home": home,
                    "write_roots": roots})
    return {"ok": True, "boxes": out}


def _op_list(req):
    box = _box(req)
    with _using(box) as b:
        p = _norm(b, req.get("path"))
        entries = [_clean_entry(e) for e in b.listdir(p)]
        _sort_entries(entries)
        return {"ok": True, "box": box, "path": p, "parent": _parent(b, p),
                "sep": b.sep, "writable": (p != "" and _dir_writable(box, b, p)),
                "entries": entries}


def _op_count(req):
    box = _box(req)
    names = _names(req)
    files = dirs = nbytes = seen = 0
    capped = False
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        stack = []
        for n in names:
            _check_name(b, n)
            st = b.lstat(_join(b, d, n))
            if st is None:
                raise _OpError(f"not found: {n}")
            stack.append((_join(b, d, n), st))
        while stack:
            path, st = stack.pop()
            seen += 1
            if seen > COUNT_CAP:
                capped = True
                break
            if st.get("dir") and not st.get("link"):
                dirs += 1
                for e in b.listdir(path):
                    stack.append((_join(b, path, e["name"]), e))
            else:
                files += 1
                if not st.get("dir"):
                    nbytes += int(st.get("size") or 0)
    return {"ok": True, "files": files, "dirs": dirs, "bytes": nbytes,
            "capped": capped}


# =============================================================================
# Mutating ops (logged)
# =============================================================================
def _logged(opname, describe):
    def deco(fn):
        def wrapper(req):
            try:
                res = fn(req)
            except _OpError as e:
                res = {"ok": False, "msg": e.msg, **e.extra}
            except Exception as e:
                res = {"ok": False, "msg": _friendly(e)}
            try:
                desc = describe(req)
            except Exception:
                desc = "?"
            _log(opname, req.get("box", "-"), desc, res)
            return res
        wrapper.__name__ = fn.__name__
        return wrapper
    return deco


def _desc_path_name(key):
    return lambda r: f"{r.get('path', '')} [{r.get(key)}]"


@_logged("mkdir", _desc_path_name("name"))
def _op_mkdir(req):
    box = _box(req)
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        real = _guard_dir(box, b, d)
        target = _guard_entry(box, b, real, req.get("name"), removing=False)
        if b.lstat(target) is not None:
            return {"ok": False, "exists": True,
                    "msg": f"'{req.get('name')}' already exists"}
        b.mkdir(target)
        return {"ok": True, "path": _join(b, d, req["name"])}


@_logged("rename", lambda r: f"{r.get('path', '')} [{r.get('old')} -> {r.get('new')}]")
def _op_rename(req):
    box = _box(req)
    old, new = req.get("old"), req.get("new")
    overwrite = bool(req.get("overwrite"))
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        real = _guard_dir(box, b, d)
        src = _guard_entry(box, b, real, old, removing=True)
        dst = _guard_entry(box, b, real, new, removing=True)
        if old == new:
            return {"ok": True}
        if b.lstat(src) is None:
            raise _OpError(f"not found: {old}")
        dst_st = b.lstat(dst)
        if dst_st is not None and _win(b) and old.lower() == new.lower():
            dst_st = None                 # case-only rename on Windows
        if dst_st is not None:
            if not overwrite:
                return {"ok": False, "exists": True,
                        "msg": f"'{new}' already exists"}
            if dst_st.get("dir") and not dst_st.get("link"):
                raise _OpError(f"a folder named '{new}' already exists; delete it first")
            if dst_st.get("link"):
                b.remove(dst)
                dst_st = None
        b.rename(src, dst, overwrite=dst_st is not None)
        return {"ok": True}


def _rm_tree(b, path, st):
    """Delete path; directories recursively; symlinks removed, never followed."""
    if st.get("link") or not st.get("dir"):
        b.remove(path)
        return
    order = [path]                 # dirs in pre-order; removed in reverse
    stack = [path]
    while stack:
        cur = stack.pop()
        for e in b.listdir(cur):
            child = _join(b, cur, e["name"])
            if e.get("dir") and not e.get("link"):
                order.append(child)
                stack.append(child)
            else:
                b.remove(child)
    for dpath in reversed(order):
        b.rmdir(dpath)


@_logged("delete", _desc_path_name("names"))
def _op_delete(req):
    box = _box(req)
    names = _names(req)
    failed = []
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        real = _guard_dir(box, b, d)
        targets = [(n, _guard_entry(box, b, real, n, removing=True)) for n in names]
        done = 0
        for n, t in targets:
            try:
                st = b.lstat(t)
                if st is None:
                    raise _OpError("not found")
                _rm_tree(b, t, st)
                done += 1
            except Exception as e:
                if type(e).__name__ == "BackendUnavailable":
                    raise
                failed.append({"name": n, "msg": _friendly(e)})
    if failed:
        first = failed[0]
        return {"ok": False, "deleted": done, "failed": failed,
                "msg": f"{len(failed)} of {len(names)} failed: "
                       f"{first['name']}: {first['msg']}"}
    return {"ok": True, "deleted": done}


# =============================================================================
# File dialogs (pywebview 6.x)
# =============================================================================
def _window():
    try:
        import webview
    except Exception:
        raise _OpError("pywebview not available")
    wins = getattr(webview, "windows", None) or []
    if not wins:
        raise _OpError("no board window open")
    return webview, wins[0]


def _op_pick_upload(req):
    webview, w = _window()
    fd = getattr(webview, "FileDialog", None)
    kind = fd.OPEN if fd is not None else webview.OPEN_DIALOG
    res = w.create_file_dialog(kind, allow_multiple=True)
    if not res:
        return {"ok": False, "cancelled": True}
    if isinstance(res, str):
        res = [res]
    return {"ok": True, "files": [str(x) for x in res]}


def _op_pick_folder(req):
    webview, w = _window()
    fd = getattr(webview, "FileDialog", None)
    kind = fd.FOLDER if fd is not None else webview.FOLDER_DIALOG
    res = w.create_file_dialog(kind)
    if not res:
        return {"ok": False, "cancelled": True}
    folder = res if isinstance(res, str) else res[0]
    return {"ok": True, "folder": str(folder)}


def _downloads_dir() -> str:
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        guid = GUID.from_buffer_copy(uuid.UUID(_FOLDERID_DOWNLOADS).bytes_le)
        fn = ctypes.windll.shell32.SHGetKnownFolderPath
        fn.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                       ctypes.POINTER(ctypes.c_void_p)]
        fn.restype = ctypes.c_long
        ptr = ctypes.c_void_p()
        if fn(ctypes.byref(guid), 0, None, ctypes.byref(ptr)) == 0 and ptr.value:
            try:
                return ctypes.wstring_at(ptr.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(ptr)
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


# =============================================================================
# Transfer jobs
# =============================================================================
class _Job:
    def __init__(self, kind, box, label, dest):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.box = box
        self.label = label
        self.dest = dest
        self.done_bytes = 0
        self.total_bytes = 0
        self.state = "queued"
        self.msg = "queued"
        self.created = time.time()
        self.finished = None
        self.cancel = threading.Event()

    def public(self):
        return {"id": self.id, "kind": self.kind, "box": self.box,
                "label": self.label, "dest": self.dest,
                "done_bytes": int(self.done_bytes),
                "total_bytes": int(self.total_bytes), "state": self.state,
                "msg": self.msg}


_JOBS_LOCK = threading.Lock()
_JOBS: dict = {}
_BOX_SEMS: dict = {}


def _sem(box):
    with _JOBS_LOCK:
        s = _BOX_SEMS.get(box)
        if s is None:
            s = _BOX_SEMS[box] = threading.BoundedSemaphore(MAX_JOBS_PER_BOX)
        return s


def _prune_jobs():
    now = time.time()
    with _JOBS_LOCK:
        for jid in [j.id for j in _JOBS.values()
                    if j.finished is not None and now - j.finished > JOB_RETAIN_S]:
            _JOBS.pop(jid, None)


def _plan(job, sb, items, db, dst_dir):
    """items: [(src_path, name)] -> (ops, total_bytes, skipped_links).
    Top-level symlinks are followed (the user picked them); nested symlinked
    folders are skipped so trees can't loop."""
    ops, total, skipped = [], 0, 0
    for src, name in items:
        if job.cancel.is_set():
            raise _Cancelled()
        st = sb.lstat(src)
        if st is None:
            raise FileNotFoundError(errno.ENOENT, "not found", src)
        dst = _join(db, dst_dir, name)
        if not st.get("dir"):
            ops.append(("file", src, dst))
            total += int(st.get("size") or 0)
            continue
        stack = [(src, dst)]
        while stack:
            if job.cancel.is_set():
                raise _Cancelled()
            s, t = stack.pop()
            ops.append(("mkdir", s, t))
            for e in sorted(sb.listdir(s), key=lambda e: e["name"]):
                # A remote name is data from another machine: on Linux it may
                # hold "\\", ":" or "..\\.." and would escape dst on Windows.
                try:
                    _check_name(db, e["name"])
                except _OpError:
                    skipped += 1
                    continue
                cs, ct = _join(sb, s, e["name"]), _join(db, t, e["name"])
                if e.get("dir"):
                    if e.get("link"):
                        skipped += 1
                    else:
                        stack.append((cs, ct))
                else:
                    ops.append(("file", cs, ct))
                    total += int(e.get("size") or 0)
    return ops, total, skipped


def _copy_file(job, sb, src, db, dst, overwrite):
    part = dst + ".part"
    rf = sb.open_read(src)
    try:
        wf = db.open_write(part)
        try:
            try:
                while True:
                    if job.cancel.is_set():
                        raise _Cancelled()
                    chunk = rf.read(CHUNK)
                    if not chunk:
                        break
                    wf.write(chunk)
                    job.done_bytes += len(chunk)
            finally:
                wf.close()
            if job.cancel.is_set():
                raise _Cancelled()
            existing = db.lstat(dst)
            if existing is not None and existing.get("dir") and not existing.get("link"):
                raise IsADirectoryError(errno.EISDIR, "a folder has that name", dst)
            if existing is not None and existing.get("link"):
                db.remove(dst)
                existing = None
            db.rename(part, dst, overwrite=bool(overwrite and existing is not None))
        except BaseException:
            try:
                if db.lstat(part) is not None:
                    db.remove(part)
            except Exception:
                pass
            raise
    finally:
        try:
            rf.close()
        except Exception:
            pass


def _run_job(job, items, src_box, dst_box, dst_dir, overwrite, remote_box):
    sem = _sem(remote_box)
    acquired = False
    sb = db = None
    try:
        while not sem.acquire(timeout=0.2):
            if job.cancel.is_set():
                raise _Cancelled()
        acquired = True
        if job.cancel.is_set():
            raise _Cancelled()
        job.state, job.msg = "running", "scanning"
        sb = _get_backend(src_box)
        db = _get_backend(dst_box)
        ops, total, skipped = _plan(job, sb, items, db, dst_dir)
        job.total_bytes = total
        job.msg = "copying"
        nfiles = 0
        for op in ops:
            if job.cancel.is_set():
                raise _Cancelled()
            if op[0] == "mkdir":
                st = db.lstat(op[2])
                if st is None:
                    db.mkdir(op[2])
                elif not st.get("dir"):
                    raise FileExistsError(errno.EEXIST, "a file has that name", op[2])
            else:
                _copy_file(job, sb, op[1], db, op[2], overwrite)
                nfiles += 1
        job.msg = f"{nfiles} file(s)" + (
            f", skipped {skipped} (linked folders or names Windows can't hold)" if skipped else "")
        job.state = "done"
    except _Cancelled:
        job.state, job.msg = "cancelled", "cancelled"
    except Exception as e:
        job.state, job.msg = "error", _friendly(e)
    finally:
        for bk in (sb, db):
            try:
                if bk is not None:
                    bk.close()
            except Exception:
                pass
        if acquired:
            sem.release()
        job.finished = time.time()
        _log(job.kind, job.box, f"{job.label} (job {job.id})",
             {"ok": job.state == "done", "msg": f"{job.state}: {job.msg}"})


def _start_job(kind, box, label, dest, items, src_box, dst_box, dst_dir, overwrite):
    _prune_jobs()
    job = _Job(kind, box, label, dest)
    with _JOBS_LOCK:
        _JOBS[job.id] = job
    t = threading.Thread(target=_run_job, name=f"files-{kind}-{job.id}", daemon=True,
                         args=(job, items, src_box, dst_box, dst_dir, overwrite, box))
    t.start()
    return job


def _label(names, dest):
    first = names[0]
    more = f" +{len(names) - 1}" if len(names) > 1 else ""
    return f"{first}{more} -> {dest}"


@_logged("upload", lambda r: f"{r.get('path', '')} {r.get('files')}")
def _op_upload(req):
    box = _box(req)
    if box == "katana":
        raise _OpError("use another box")
    files = req.get("files")
    if not isinstance(files, list) or not files:
        raise _OpError("no files given")
    overwrite = bool(req.get("overwrite"))
    local = LocalBackend()
    items = []
    for f in files:
        f = _norm(local, f)
        name = ntpath.basename(f.rstrip("\\"))
        if not os.path.lexists(f):
            raise _OpError(f"not found: {f}")
        items.append((f, name))
    names = [n for _, n in items]
    if len(set(names)) != len(names):
        raise _OpError("two selected items have the same name")
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        real = _guard_dir(box, b, d)
        conflicts = []
        for _, n in items:
            t = _guard_entry(box, b, real, n, removing=overwrite)
            if b.lstat(t) is not None:
                conflicts.append(n)
    if conflicts and not overwrite:
        return {"ok": False, "conflicts": conflicts,
                "msg": f"{len(conflicts)} item(s) already exist"}
    job = _start_job("upload", box, _label(names, d), d, items,
                     "katana", box, real, overwrite)
    return {"ok": True, "job": job.id}


@_logged("download", lambda r: f"{r.get('path', '')} {r.get('names')} => {r.get('dest') or 'Downloads'}")
def _op_download(req):
    box = _box(req)
    if box == "katana":
        raise _OpError("use another box")
    names = _names(req)
    overwrite = bool(req.get("overwrite"))
    local = LocalBackend()
    dest = req.get("dest")
    if not dest:
        dest = _downloads_dir()
        os.makedirs(dest, exist_ok=True)
    dest = _norm(local, dest)
    real_dest = _guard_dir("katana", local, dest)
    if not os.path.isdir(real_dest):
        raise _OpError(f"not found: {dest}")
    conflicts = []
    for n in names:
        t = _guard_entry("katana", local, real_dest, n, removing=overwrite)
        if local.lstat(t) is not None:
            conflicts.append(n)
    with _using(box) as b:
        d = _norm(b, req.get("path"))
        items = []
        for n in names:
            _check_name(b, n)
            src = _join(b, d, n)
            if b.lstat(src) is None:
                raise _OpError(f"not found: {n}")
            items.append((src, n))
    if conflicts and not overwrite:
        return {"ok": False, "conflicts": conflicts, "dest": dest,
                "msg": f"{len(conflicts)} item(s) already exist in {dest}"}
    job = _start_job("download", box, _label(names, dest), dest, items,
                     box, "katana", real_dest, overwrite)
    return {"ok": True, "job": job.id, "dest": dest}


def _op_jobs(req):
    _prune_jobs()
    with _JOBS_LOCK:
        jobs = sorted(_JOBS.values(), key=lambda j: j.created)
        return {"ok": True, "jobs": [j.public() for j in jobs]}


def _op_cancel(req):
    jid = req.get("job")
    with _JOBS_LOCK:
        job = _JOBS.get(jid)
    if job is None:
        return {"ok": False, "msg": "no such job"}
    if job.finished is not None:
        return {"ok": True, "msg": f"already {job.state}"}
    job.cancel.set()
    _log("cancel", job.box, f"job {jid}", {"ok": True})
    return {"ok": True}


# =============================================================================
# Entry point
# =============================================================================
_OPS = {
    "boxes": _op_boxes,
    "list": _op_list,
    "mkdir": _op_mkdir,
    "rename": _op_rename,
    "count": _op_count,
    "delete": _op_delete,
    "pick_upload": _op_pick_upload,
    "pick_folder": _op_pick_folder,
    "upload": _op_upload,
    "download": _op_download,
    "jobs": _op_jobs,
    "cancel": _op_cancel,
}


# -----------------------------------------------------------------------------
# Login-lock gate. Uses the HOST's own overwatch_auth module object (the one
# lock_screen imported), never a second importlib copy: a copy would carry its
# own session state and read as locked forever. Fails CLOSED if the module
# can't be imported or unlocked() raises. Tests monkeypatch _is_unlocked.
# -----------------------------------------------------------------------------
def _auth_module():
    mod = sys.modules.get("overwatch_auth")
    if mod is None:
        if LANE_DIR not in sys.path:
            sys.path.insert(0, LANE_DIR)
        import overwatch_auth as mod   # noqa: F811 -- plain import, shared copy
    return mod


def _is_unlocked() -> bool:
    try:
        return bool(_auth_module().unlocked())
    except Exception:
        return False


def files_op(req: dict) -> dict:
    """Single choke point for every FILES lane request. Never raises."""
    try:
        if not _is_unlocked():
            return {"ok": False, "msg": "board is locked", "locked": True}
        if not isinstance(req, dict):
            return {"ok": False, "msg": "bad request"}
        fn = _OPS.get(req.get("op"))
        if fn is None:
            return {"ok": False, "msg": f"unknown op: {req.get('op')!r}"}
        res = fn(req)
        if not isinstance(res, dict):
            return {"ok": False, "msg": "internal error: bad reply"}
        res.setdefault("ok", True)
        return res
    except _OpError as e:
        return {"ok": False, "msg": e.msg, **e.extra}
    except BaseException as e:   # noqa: BLE001 -- contract: never raise
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            return {"ok": False, "msg": "interrupted"}
        return {"ok": False, "msg": _friendly(e)}
