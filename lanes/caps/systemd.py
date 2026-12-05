"""SYSTEMD - failed units (always worth an alarm) plus the state of the
well-known services this box actually has enabled."""
ID = "systemd"
TITLE = "SERVICES"
ORDER = 40

# unit -> label. Only the ones discovery finds enabled are watched.
NOTABLE = {
    "ssh": "SSH", "sshd": "SSH", "smbd": "SAMBA", "nmbd": "NETBIOS",
    "nfs-server": "NFS", "docker": "DOCKER", "containerd": "CONTAINERD",
    "openmediavault-engined": "OMV ENGINE", "nginx": "NGINX",
    "apache2": "APACHE", "caddy": "CADDY", "mariadb": "MARIADB",
    "mysql": "MYSQL", "postgresql": "POSTGRES", "tailscaled": "TAILSCALE",
    "fail2ban": "FAIL2BAN", "pihole-FTL": "PI-HOLE", "plexmediaserver": "PLEX",
    "jellyfin": "JELLYFIN", "cron": "CRON", "smartmontools": "SMARTD",
    "zfs-zed": "ZFS ZED", "mdmonitor": "MDADM MON", "unattended-upgrades": "AUTO UPDATES",
    "qbittorrent-nox": "QBITTORRENT", "transmission-daemon": "TRANSMISSION",
}

DETECT = ("command -v systemctl >/dev/null || exit 0; echo systemd; "
          "systemctl list-unit-files --type=service --state=enabled "
          "--no-legend --plain 2>/dev/null | awk '{print $1}'")


def detect(lines):
    if not lines or lines[0].strip() != "systemd":
        return None
    enabled = {l.strip().removesuffix(".service") for l in lines[1:]}
    watch = sorted(u for u in NOTABLE if u in enabled)
    return {"state": "ok", "watch": watch}


def poll(info, tick):
    sh = "systemctl --failed --no-legend --plain 2>/dev/null | awk '{print \"F\", $1}'"
    if info["watch"]:
        sh += ("; for u in " + " ".join(info["watch"])
               + "; do echo S $u $(systemctl is-active $u 2>/dev/null); done")
    return sh


def parse(lines, info, prev):
    failed, svc = [], {}
    for l in lines:
        f = l.split()
        if len(f) >= 2 and f[0] == "F":
            failed.append(f[1])
        elif len(f) >= 2 and f[0] == "S":
            svc[f[1]] = f[2] if len(f) >= 3 else "unknown"
    return {"failed": failed, "svc": svc}, prev


def view(data, info):
    failed = data.get("failed", [])
    tags = [(f"{len(failed)} FAILED UNIT{'S' if len(failed) != 1 else ''}"
             if failed else "SERVICES OK", not failed, ", ".join(failed))]
    cards = [{"key": f"svc:{u}", "lab": "FAILED", "val": u, "short": "FAIL",
              "hot": True, "alarm": True} for u in failed]
    for u, st in data.get("svc", {}).items():
        cards.append({"key": f"svc:{u}", "lab": NOTABLE.get(u, u.upper()),
                      "val": st.upper(), "short": st.upper(),
                      "hot": st not in ("active", "unknown"),
                      "alarm": st == "failed"})
    return {"tags": tags, "cards": cards}
