"""Shared helpers for capability modules (not a capability itself)."""


def try_cmd(cmd):
    """Shell: run cmd plainly; if that fails, `sudo -n` the same exact
    line (works only where the owner granted exactly that line). Prints
    __VIA plain|sudo|locked first so the parser knows which route worked.
    cmd must start with the program name (looked up with command -v)."""
    prog, _, args = cmd.partition(" ")
    return (f'_p=$(command -v {prog} || echo /usr/sbin/{prog}); '
            f'if _o=$($_p {args} 2>/dev/null); then echo __VIA plain; '
            f'elif _o=$(sudo -n $_p {args} 2>/dev/null); then echo __VIA sudo; '
            f'else echo __VIA locked; fi; printf "%s\\n" "$_o"')


def run_via(info, cmd):
    """Shell: run cmd the way discovery found works (plain or sudo -n)."""
    prog, _, args = cmd.partition(" ")
    pre = "sudo -n " if info.get("via") == "sudo" else ""
    return f'{pre}$(command -v {prog} || echo /usr/sbin/{prog}) {args}'


def split_via(lines):
    """('plain'|'sudo'|'locked'|None, rest lines)."""
    via, rest = None, []
    for l in lines:
        if via is None and l.startswith("__VIA "):
            via = l.split()[1]
        else:
            rest.append(l)
    return via, rest


def dur(s):
    if s is None:
        return "?"
    s = int(s)
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d}d {h}h" if d else (f"{h}h {m}m" if h else f"{m}m")


def gb(n_bytes):
    """Human size: 512 B, 3.4 MB, 12 GB, 3.6 TB."""
    v = float(n_bytes or 0)
    for u in ("B", "KB", "MB", "GB"):
        if v < 1024:
            return f"{v:.0f} {u}" if v >= 10 or u == "B" else f"{v:.1f} {u}"
        v /= 1024
    return f"{v:.1f} TB"
