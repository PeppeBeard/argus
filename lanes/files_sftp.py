"""FILES lane remote transport: TORRENTPI + NAS over Windows OpenSSH.

Zero new dependencies. Logs in as your admin accounts (admin_user in
config.json) with the personal key held by ssh-agent, exactly like the dock's
terminal tabs. NEVER the board's 'overwatch' key, NEVER sudo: anything the
admin account may not touch comes back as "permission denied".

Host keys are checked against ~/.ssh/known_hosts with
StrictHostKeyChecking=yes: an unknown or changed key refuses to connect.

How it works
  * Metadata ops (listdir, lstat, realpath, mkdir, rename, remove, rmdir)
    go over ONE long-lived ssh session per backend running a tiny python3
    JSON-lines helper on the Pi (_RPC_SRC below). Paths travel as JSON
    strings (surrogateescape on both ends), never through a shell, so odd
    file names cannot inject anything.
  * File bodies (open_read / open_write) each get their own ssh process
    streaming raw bytes over stdin/stdout, so the engine sees plain chunked
    file objects (progress + cancel per chunk).
  * Idle RPC sessions are pooled per box and closed after POOL_IDLE_S.

Loaded by files_engine.py, which injects `Backend` and `BackendUnavailable`
before execution (fallbacks below are only for standalone testing).
"""
import errno
import json
import os
import queue
import subprocess
import threading
import time

SSH_EXE = r"C:\Windows\System32\OpenSSH\ssh.exe"   # Git's ssh has no agent
CREATE_NO_WINDOW = 0x08000000
POOL_IDLE_S = 120
POOL_MAX = 3            # idle sessions kept per box
RPC_TIMEOUT_S = 60      # one metadata call (rename across a big dir etc.)
CONNECT_TIMEOUT_S = 12

import argus_config as _cfg


def _hosts():
    out = {}
    for role in ("torrentpi", "nas"):
        m = _cfg.machine(role)
        if m["host"] and m["admin_user"]:
            out[role] = (m["admin_user"], m["host"])
    return out


HOSTS = _hosts()

try:
    BackendUnavailable                          # injected by the engine
except NameError:                               # standalone use
    class BackendUnavailable(Exception):
        pass
try:
    Backend                                     # injected by the engine
except NameError:
    class Backend:
        pass


# ------------------------------------------------------------ remote side --
# Runs on the Pi as the admin user. stdin: one JSON request per line,
# stdout: one JSON reply per line. Exits on EOF.
_RPC_SRC = r'''
import json, os, stat, sys
def ent(p, name):
    st = os.lstat(p)
    link = stat.S_ISLNK(st.st_mode)
    t = st
    if link:
        try: t = os.stat(p)
        except OSError: t = st
    d = stat.S_ISDIR(t.st_mode)
    return {"name": name, "dir": d, "link": link,
            "size": 0 if d else t.st_size, "mtime": t.st_mtime}
def op_realpath(p):
    os.lstat(p)
    r = os.path.realpath(p)
    os.lstat(r)
    return r
def op_listdir(p):
    out = []
    with os.scandir(p) as it:
        for e in it:
            try: out.append(ent(e.path, e.name))
            except OSError: pass
    return out
def op_lstat(p):
    try: return ent(p, os.path.basename(p.rstrip("/")) or "/")
    except FileNotFoundError: return None
def op_mkdir(p): os.mkdir(p)
def op_rename(s, d, ow):
    if not ow and os.path.lexists(d):
        raise FileExistsError(errno.EEXIST, "exists", d)
    os.rename(s, d)
def op_remove(p):
    if stat.S_ISDIR(os.lstat(p).st_mode):
        raise IsADirectoryError(errno.EISDIR, "is a directory", p)
    os.unlink(p)
def op_rmdir(p): os.rmdir(p)
import errno
OPS = {k[3:]: v for k, v in globals().items() if k.startswith("op_")}
sys.stdout.write("READY\n"); sys.stdout.flush()
for line in sys.stdin:
    try:
        q = json.loads(line)
        r = {"ok": True, "r": OPS[q["op"]](*q["a"])}
    except OSError as e:
        r = {"ok": False, "errno": e.errno or 0, "msg": e.strerror or str(e)}
    except Exception as e:
        r = {"ok": False, "errno": 0, "msg": repr(e)}
    sys.stdout.write(json.dumps(r) + "\n"); sys.stdout.flush()
'''

# Streams: argv[1] = "r"|"w", argv[2] = hex of the path bytes. Open errors
# are reported on stderr as "FXERR <errno> <msg>" and exit 3.
_STREAM_SRC = r'''
import os, sys, shutil
mode = sys.argv[1]
p = os.fsdecode(bytes.fromhex(sys.argv[2]))
try:
    f = open(p, "rb" if mode == "r" else "wb")
except OSError as e:
    sys.stderr.write("FXERR %d %s\n" % (e.errno or 0, e.strerror)); sys.exit(3)
try:
    if mode == "r":
        shutil.copyfileobj(f, sys.stdout.buffer, 1 << 20)
        sys.stdout.buffer.flush()
    else:
        shutil.copyfileobj(sys.stdin.buffer, f, 1 << 20)
        f.flush(); os.fsync(f.fileno())
    f.close()
except OSError as e:
    sys.stderr.write("FXERR %d %s\n" % (e.errno or 0, e.strerror)); sys.exit(3)
'''


def _py_cmd(src, *args):
    """Remote command line with NO quoting hazards: the script travels as
    hex in argv, so only [0-9a-f], spaces and one fixed literal remain."""
    return ("python3 -c 'import sys;exec(bytes.fromhex(sys.argv.pop(1)))' "
            + src.encode().hex() + "".join(" " + a for a in args))


def _ssh_argv(box, remote_cmd):
    user, host = HOSTS[box]
    return [SSH_EXE, "-T",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"ConnectTimeout={CONNECT_TIMEOUT_S}",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-o", "LogLevel=ERROR",
            f"{user}@{host}", remote_cmd]


def _ssh_failure(stderr_text):
    """Map ssh's own complaints to a BackendUnavailable, else None."""
    s = stderr_text or ""
    if ("REMOTE HOST IDENTIFICATION HAS CHANGED" in s
            or "Host key verification failed" in s
            or "No matching host key" in s):
        return BackendUnavailable("host key mismatch (check known_hosts)")
    if "Permission denied (" in s or "Too many authentication failures" in s:
        return BackendUnavailable("auth failed (is your key loaded in ssh-agent?)")
    if any(x in s for x in ("timed out", "No route to host",
                            "Connection refused", "Could not resolve",
                            "Network is unreachable", "Connection reset",
                            "Connection closed")):
        return BackendUnavailable("host unreachable")
    if "python3: not found" in s or "command not found" in s:
        return BackendUnavailable("python3 missing on the box")
    return None


def _oserror(no, msg, path=None):
    cls = {errno.EACCES: PermissionError, errno.EPERM: PermissionError,
           errno.ENOENT: FileNotFoundError, errno.EEXIST: FileExistsError,
           errno.ENOTDIR: NotADirectoryError,
           errno.EISDIR: IsADirectoryError}.get(no, OSError)
    return cls(no, msg, path) if path is not None else cls(no, msg)


class _Proc:
    """ssh child with stderr drained on a thread (no pipe deadlocks)."""

    def __init__(self, box, remote_cmd, stdin=False, stdout=True):
        self.p = subprocess.Popen(
            _ssh_argv(box, remote_cmd),
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE if stdout else subprocess.DEVNULL,
            stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
        self._err = []
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        for chunk in iter(lambda: self.p.stderr.read(4096), b""):
            self._err.append(chunk)

    def err_text(self):
        return b"".join(self._err).decode("utf-8", "replace")

    def fail(self, path=None):
        """Turn a dead/failed child into the right exception."""
        try:
            self.p.wait(timeout=5)
        except Exception:
            self.kill()
        time.sleep(0.05)                      # let the drain thread catch up
        t = self.err_text()
        for line in t.splitlines():
            if line.startswith("FXERR "):
                _, no, msg = (line.split(" ", 2) + [""])[:3]
                return _oserror(int(no), msg.strip(), path)
        return _ssh_failure(t) or OSError(
            errno.EIO, (t.strip().splitlines() or ["transport failed"])[-1][:160])

    def kill(self):
        try:
            self.p.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- streams --
class _ReadStream:
    def __init__(self, box, path):
        self.path = path
        self.proc = _Proc(box, _py_cmd(_STREAM_SRC, "r",
                                       os.fsencode(path).hex()))
        self._done = False

    def read(self, n=-1):
        data = self.proc.p.stdout.read(n if n and n > 0 else -1)
        if not data and not self._done:
            self._done = True
            rc = self.proc.p.wait()
            if rc != 0:
                raise self.proc.fail(self.path)
        return data

    def close(self):
        if self.proc.p.poll() is None:
            self.proc.kill()                  # cancel mid-transfer
        try:
            self.proc.p.stdout.close()
        except Exception:
            pass


class _WriteStream:
    def __init__(self, box, path):
        self.path = path
        self.proc = _Proc(box, _py_cmd(_STREAM_SRC, "w",
                                       os.fsencode(path).hex()),
                          stdin=True, stdout=False)
        self._closed = False

    def write(self, b):
        try:
            self.proc.p.stdin.write(b)
        except OSError:
            raise self.proc.fail(self.path)
        return len(b)

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.proc.p.stdin.close()
        except OSError:
            pass
        try:
            rc = self.proc.p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise OSError(errno.ETIMEDOUT, "upload did not finish")
        if rc != 0:
            raise self.proc.fail(self.path)

    def abort(self):
        self._closed = True
        self.proc.kill()


# -------------------------------------------------------------------- RPC --
class _Rpc:
    def __init__(self, box):
        self.box = box
        self.proc = _Proc(box, _py_cmd(_RPC_SRC), stdin=True)
        self.q = queue.Queue()
        self.last = time.time()
        threading.Thread(target=self._reader, daemon=True).start()
        first = self._get(CONNECT_TIMEOUT_S + 8)
        if first != "READY":
            err = self.proc.fail()
            self.close()
            raise err if isinstance(err, BackendUnavailable) else \
                BackendUnavailable(f"box helper failed: {err}")

    def _reader(self):
        for line in iter(self.proc.p.stdout.readline, b""):
            self.q.put(line.decode("utf-8", "surrogateescape").rstrip("\n"))
        self.q.put(None)

    def _get(self, timeout):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return "__TIMEOUT__"

    def alive(self):
        return self.proc.p.poll() is None

    def call(self, op, *a):
        if not self.alive():
            raise self.proc.fail()
        req = json.dumps({"op": op, "a": list(a)}) + "\n"
        try:
            self.proc.p.stdin.write(req.encode("utf-8", "surrogateescape"))
            self.proc.p.stdin.flush()
        except OSError:
            raise self.proc.fail()
        line = self._get(RPC_TIMEOUT_S)
        if line is None:
            raise self.proc.fail()
        if line == "__TIMEOUT__":
            self.close()
            raise OSError(errno.ETIMEDOUT, f"{op} timed out")
        self.last = time.time()
        r = json.loads(line)
        if r.get("ok"):
            return r.get("r")
        path = a[0] if a else None
        raise _oserror(r.get("errno") or errno.EIO, r.get("msg") or "failed", path)

    def close(self):
        try:
            self.proc.p.stdin.close()
        except Exception:
            pass
        self.proc.kill()


_POOL = {}              # box -> [idle _Rpc]
_POOL_LOCK = threading.Lock()


def _take(box):
    with _POOL_LOCK:
        idle = _POOL.setdefault(box, [])
        while idle:
            r = idle.pop()
            if r.alive() and time.time() - r.last < POOL_IDLE_S:
                return r
            r.close()
    return _Rpc(box)


def _give(rpc):
    with _POOL_LOCK:
        idle = _POOL.setdefault(rpc.box, [])
        if rpc.alive() and len(idle) < POOL_MAX:
            rpc.last = time.time()
            idle.append(rpc)
            return
    rpc.close()


def _reaper():
    while True:
        time.sleep(30)
        with _POOL_LOCK:
            for box, idle in _POOL.items():
                keep = []
                for r in idle:
                    if r.alive() and time.time() - r.last < POOL_IDLE_S:
                        keep.append(r)
                    else:
                        r.close()
                _POOL[box] = keep


_REAPER_STARTED = []


def _ensure_reaper():
    with _POOL_LOCK:
        if not _REAPER_STARTED:
            _REAPER_STARTED.append(1)
            threading.Thread(target=_reaper, daemon=True,
                             name="files-ssh-reaper").start()


# ---------------------------------------------------------------- backend --
class SshBackend(Backend):
    sep = "/"

    def __init__(self, box):
        if box not in HOSTS:
            raise BackendUnavailable(f"unknown box {box!r}")
        self.box = box
        self._rpc = None
        self._home = "/home/" + HOSTS[box][0]

    def _r(self):
        if self._rpc is None:
            self._rpc = _take(self.box)
        return self._rpc

    def _call(self, op, *a):
        try:
            return self._r().call(op, *a)
        except BackendUnavailable:
            self._drop()
            raise
        except OSError as e:
            if self._rpc is not None and not self._rpc.alive():
                self._drop()
            raise e

    def _drop(self):
        if self._rpc is not None:
            self._rpc.close()
            self._rpc = None

    def home(self):
        return self._home

    def realpath(self, path):
        return self._call("realpath", path)

    def listdir(self, path):
        return self._call("listdir", path)

    def lstat(self, path):
        return self._call("lstat", path)

    def mkdir(self, path):
        self._call("mkdir", path)

    def rename(self, src, dst, overwrite=False):
        self._call("rename", src, dst, bool(overwrite))

    def remove(self, path):
        self._call("remove", path)

    def rmdir(self, path):
        self._call("rmdir", path)

    def open_read(self, path):
        return _ReadStream(self.box, path)

    def open_write(self, path):
        return _WriteStream(self.box, path)

    def close(self):
        if self._rpc is not None:
            rpc, self._rpc = self._rpc, None
            _give(rpc)


# --------------------------------------------------------- paramiko path --
# Preferred when paramiko is installed: real SFTP over ONE shared transport
# per box (agent auth, known_hosts enforced, RejectPolicy). Each Backend gets
# its own SFTP channel on that transport (SFTPClient is not thread-safe);
# idle channels are pooled like the ssh.exe RPC sessions above.
try:
    import paramiko
except Exception:                                 # not installed -> ssh.exe
    paramiko = None

KNOWN_HOSTS = os.path.expanduser(r"~\.ssh\known_hosts")
_TRANSPORTS = {}                                  # box -> paramiko.SSHClient
_T_LOCK = threading.Lock()
_SFTP_POOL = {}                                   # box -> [(sftp, idle_since)]


def _pk_unavailable(e):
    if paramiko is not None:
        if isinstance(e, paramiko.BadHostKeyException):
            return BackendUnavailable("host key mismatch (check known_hosts)")
        if isinstance(e, paramiko.AuthenticationException):
            return BackendUnavailable("auth failed (is your key loaded in ssh-agent?)")
        if isinstance(e, paramiko.SSHException) and "known_hosts" in str(e):
            return BackendUnavailable("host key unknown (not in known_hosts)")
    if isinstance(e, (TimeoutError, ConnectionError, EOFError)) or \
            "timed out" in str(e):
        return BackendUnavailable("host unreachable")
    if isinstance(e, OSError) and e.errno in (errno.EHOSTUNREACH,
                                              errno.ENETUNREACH, 10060,
                                              10061, 10065, 11001):
        return BackendUnavailable("host unreachable")
    return BackendUnavailable(f"connection failed: {e}")


def _client(box):
    with _T_LOCK:
        c = _TRANSPORTS.get(box)
        if c is not None:
            t = c.get_transport()
            if t is not None and t.is_active():
                return c
            c.close()
            _TRANSPORTS.pop(box, None)
            _SFTP_POOL.pop(box, None)
        user, host = HOSTS[box]
        c = paramiko.SSHClient()
        try:
            c.load_host_keys(KNOWN_HOSTS)
        except OSError:
            pass
        c.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            c.connect(host, username=user, allow_agent=True,
                      look_for_keys=True, timeout=CONNECT_TIMEOUT_S,
                      banner_timeout=CONNECT_TIMEOUT_S,
                      auth_timeout=CONNECT_TIMEOUT_S)
        except Exception as e:
            c.close()
            raise _pk_unavailable(e)
        c.get_transport().set_keepalive(15)
        _TRANSPORTS[box] = c
        return c


def _sftp_take(box):
    with _T_LOCK:
        idle = _SFTP_POOL.setdefault(box, [])
        while idle:
            s, since = idle.pop()
            ch = s.get_channel()
            if time.time() - since < POOL_IDLE_S and ch is not None \
                    and not ch.closed:
                return s
            s.close()
    try:
        return _client(box).open_sftp()
    except BackendUnavailable:
        raise
    except Exception as e:
        raise _pk_unavailable(e)


def _sftp_give(box, s):
    with _T_LOCK:
        idle = _SFTP_POOL.setdefault(box, [])
        ch = s.get_channel()
        if ch is not None and not ch.closed and len(idle) < POOL_MAX:
            idle.append((s, time.time()))
            return
    s.close()


def _pk_reaper():
    while True:
        time.sleep(30)
        with _T_LOCK:
            for box in list(_SFTP_POOL):
                keep = []
                for s, since in _SFTP_POOL[box]:
                    if time.time() - since < POOL_IDLE_S:
                        keep.append((s, since))
                    else:
                        s.close()
                _SFTP_POOL[box] = keep
            # drop a transport nobody has used for a while
            for box in list(_TRANSPORTS):
                if not _SFTP_POOL.get(box) and box not in _PK_BUSY:
                    _TRANSPORTS.pop(box).close()


_PK_BUSY = {}           # box -> count of live backends (keeps transport up)


def _pk_err(e, path=None):
    """paramiko raises IOError(errno, msg) for known SFTP codes; generic
    'Failure' has no errno. Connection death -> BackendUnavailable."""
    if isinstance(e, BackendUnavailable):
        return e
    if paramiko is not None and isinstance(e, (paramiko.SSHException,
                                               EOFError)):
        return BackendUnavailable("connection lost")
    if isinstance(e, OSError) and e.errno:
        return _oserror(e.errno, e.strerror or str(e), path)
    return OSError(errno.EIO, str(e) or "failed")


def _attr_entry(name, a, follow=None):
    import stat as st
    link = st.S_ISLNK(a.st_mode or 0)
    t = follow if (link and follow is not None) else a
    d = st.S_ISDIR(t.st_mode or 0)
    return {"name": name, "dir": d, "link": link,
            "size": 0 if d else int(t.st_size or 0),
            "mtime": float(t.st_mtime or 0)}


class _PkWrite:
    def __init__(self, f, path):
        self.f, self.path = f, path

    def write(self, b):
        try:
            self.f.write(b)
        except Exception as e:
            raise _pk_err(e, self.path)
        return len(b)

    def close(self):
        try:
            self.f.close()          # flushes pipelined writes, raises on error
        except Exception as e:
            raise _pk_err(e, self.path)


class _PkRead:
    def __init__(self, f, path):
        self.f, self.path = f, path

    def read(self, n=-1):
        try:
            return self.f.read(n if n and n > 0 else None)
        except Exception as e:
            raise _pk_err(e, self.path)

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


class ParamikoBackend(Backend):
    sep = "/"

    def __init__(self, box):
        if box not in HOSTS:
            raise BackendUnavailable(f"unknown box {box!r}")
        self.box = box
        self._home = "/home/" + HOSTS[box][0]
        self._s = None

    def _sftp(self):
        if self._s is None:
            with _T_LOCK:
                _PK_BUSY[self.box] = _PK_BUSY.get(self.box, 0) + 1
            try:
                self._s = _sftp_take(self.box)
            except Exception:
                self._unbusy()
                raise
        return self._s

    def _unbusy(self):
        with _T_LOCK:
            n = _PK_BUSY.get(self.box, 1) - 1
            if n <= 0:
                _PK_BUSY.pop(self.box, None)
            else:
                _PK_BUSY[self.box] = n

    def _do(self, path, fn):
        s = self._sftp()
        try:
            return fn(s)
        except Exception as e:
            err = _pk_err(e, path)
            if isinstance(err, BackendUnavailable):
                self._discard()
            raise err

    def _discard(self):
        if self._s is not None:
            try:
                self._s.close()
            except Exception:
                pass
            self._s = None
            self._unbusy()

    def home(self):
        return self._home

    def _lstat_raw(self, s, path):
        try:
            return s.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno == errno.ENOENT:
                return None
            raise

    def realpath(self, path):
        def f(s):
            if self._lstat_raw(s, path) is None:
                raise FileNotFoundError(errno.ENOENT, "not found", path)
            r = s.normalize(path)
            if self._lstat_raw(s, r) is None:
                raise FileNotFoundError(errno.ENOENT, "not found", path)
            return r
        return self._do(path, f)

    def listdir(self, path):
        import stat as st

        def f(s):
            out = []
            for a in s.listdir_attr(path):
                if a.filename in (".", ".."):
                    continue
                follow = None
                if st.S_ISLNK(a.st_mode or 0):
                    try:
                        follow = s.stat(path.rstrip("/") + "/" + a.filename)
                    except OSError:
                        follow = None
                out.append(_attr_entry(a.filename, a, follow))
            return out
        return self._do(path, f)

    def lstat(self, path):
        import stat as st

        def f(s):
            a = self._lstat_raw(s, path)
            if a is None:
                return None
            follow = None
            if st.S_ISLNK(a.st_mode or 0):
                try:
                    follow = s.stat(path)
                except OSError:
                    follow = None
            name = path.rstrip("/").rsplit("/", 1)[-1] or "/"
            return _attr_entry(name, a, follow)
        return self._do(path, f)

    def mkdir(self, path):
        def f(s):
            if self._lstat_raw(s, path) is not None:
                raise FileExistsError(errno.EEXIST, "exists", path)
            s.mkdir(path)
        self._do(path, f)

    def rename(self, src, dst, overwrite=False):
        def f(s):
            if overwrite:
                s.posix_rename(src, dst)
            else:
                if self._lstat_raw(s, dst) is not None:
                    raise FileExistsError(errno.EEXIST, "exists", dst)
                s.rename(src, dst)
        self._do(src, f)

    def remove(self, path):
        import stat as st

        def f(s):
            a = self._lstat_raw(s, path)
            if a is None:
                raise FileNotFoundError(errno.ENOENT, "not found", path)
            if st.S_ISDIR(a.st_mode or 0):
                raise IsADirectoryError(errno.EISDIR, "is a directory", path)
            s.remove(path)
        self._do(path, f)

    def rmdir(self, path):
        def f(s):
            try:
                s.rmdir(path)
            except OSError as e:
                if not e.errno and s.listdir(path):
                    raise OSError(errno.ENOTEMPTY, "directory not empty")
                raise
        self._do(path, f)

    def open_read(self, path):
        def f(s):
            fh = s.open(path, "rb")
            fh.prefetch()
            return _PkRead(fh, path)
        return self._do(path, f)

    def open_write(self, path):
        def f(s):
            fh = s.open(path, "wb")
            fh.set_pipelined(True)
            return _PkWrite(fh, path)
        return self._do(path, f)

    def close(self):
        if self._s is not None:
            s, self._s = self._s, None
            _sftp_give(self.box, s)
            self._unbusy()


_PK_REAPER = []


def get_backend(box_id):
    """paramiko SFTP when installed, else the ssh.exe helper. Set
    FORCE_SSH_EXE = True to pin the fallback."""
    if paramiko is not None and not FORCE_SSH_EXE:
        with _T_LOCK:
            if not _PK_REAPER:
                _PK_REAPER.append(1)
                threading.Thread(target=_pk_reaper, daemon=True,
                                 name="files-sftp-reaper").start()
        return ParamikoBackend(box_id)
    _ensure_reaper()
    return SshBackend(box_id)


FORCE_SSH_EXE = False


def shutdown():
    with _POOL_LOCK:
        for idle in _POOL.values():
            for r in idle:
                r.close()
        _POOL.clear()
    try:
        with _T_LOCK:
            for idle in _SFTP_POOL.values():
                for sf, _ in idle:
                    sf.close()
            _SFTP_POOL.clear()
            for c in _TRANSPORTS.values():
                c.close()
            _TRANSPORTS.clear()
    except NameError:
        pass
