#!/bin/bash
# Installs the NAS control panel's NAS-side pieces. Run ON THE NAS as:
#   sudo bash /path/to/nas-panel/install.sh
# What it does (and nothing else):
#   1. /usr/local/sbin/argus-snapraid  (root:root 0755)
#   2. nightly sync 03:00 + Sunday scrub 04:30 (systemd timers, run as root)
#   3. /etc/sudoers.d/62-argus-snapraid: the board may run ONLY
#      'argus-snapraid <verb>' for 6 fixed verbs. Checked with visudo
#      before it goes live; a bad file is never installed.
# Undo: sudo bash /path/to/nas-panel/install.sh --remove
set -euo pipefail
SRC=$(cd "$(dirname "$0")" && pwd)
BIN=/usr/local/sbin/argus-snapraid
SUD=/etc/sudoers.d/62-argus-snapraid
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

if [ "${1:-}" = "--remove" ]; then
    systemctl disable --now argus-snapraid-sync.timer argus-snapraid-scrub.timer 2>/dev/null || true
    rm -f /etc/systemd/system/argus-snapraid-{sync,scrub}.{service,timer} "$SUD" "$BIN"
    systemctl daemon-reload
    echo "removed (state in /var/lib/argus-snapraid kept)"; exit 0
fi

echo "sha256 of the script being installed:"
sha256sum "$SRC/argus-snapraid"
install -o root -g root -m 0755 "$SRC/argus-snapraid" "$BIN"

for job in sync scrub; do
cat > /etc/systemd/system/argus-snapraid-$job.service <<EOF
[Unit]
Description=Argus scheduled SnapRAID $job
[Service]
Type=oneshot
ExecStart=$BIN $job
EOF
done
cat > /etc/systemd/system/argus-snapraid-sync.timer <<EOF
[Unit]
Description=Nightly SnapRAID sync (Argus)
[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/argus-snapraid-scrub.timer <<EOF
[Unit]
Description=Weekly SnapRAID scrub (Argus)
[Timer]
OnCalendar=Sun *-*-* 04:30:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now argus-snapraid-sync.timer argus-snapraid-scrub.timer

TMP=$(mktemp)
cat > "$TMP" <<EOF
# Argus NAS panel: SnapRAID verbs only.
${BOARD_USER:-argus} ALL=(root) NOPASSWD: $BIN diff, $BIN sync, $BIN scrub, $BIN stop, $BIN refresh, $BIN force-sync
EOF
chmod 0440 "$TMP"
visudo -cf "$TMP"
install -o root -g root -m 0440 "$TMP" "$SUD"
rm -f "$TMP"
visudo -c >/dev/null && echo "sudoers OK"

echo "first status read (takes a little while)..."
"$BIN" refresh
systemctl list-timers 'argus-snapraid-*' --no-pager
echo "DONE"
