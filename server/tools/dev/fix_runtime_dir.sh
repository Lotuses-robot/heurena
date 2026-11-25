#!/bin/bash
# Give the sandbox its own runtime directory, via systemd, and restart.
#
# Why RuntimeDirectory rather than `chown heurena /run`:
#
#   * /run is cleared on every boot. A one-off chown works until the machine
#     reboots, then the service fails in a way nobody is watching for.
#   * RuntimeDirectory is created by systemd with the unit's User=, removed
#     when the unit stops, and re-created on every start. The permission is
#     part of the unit, so it cannot drift.
#
# The alternative -- keep running as root -- also works, but the whole point
# of the isolate migration is that the driver no longer needs it.
set -eu

UNIT=/etc/systemd/system/heurena-sandbox.service
STAMP=$(date +%H%M%S)
cp -a "$UNIT" "$UNIT.bak-$STAMP"
echo "backed up to $UNIT.bak-$STAMP"

cat > "$UNIT" <<'EOF'
[Unit]
Description=Heurena sandbox
After=network-online.target
Wants=network-online.target

[Service]
Type=simple

# The isolate migration removed the need for root: `unisolate` built cgroups
# itself, isolate is setuid and does it for us. `heurena` is in the `isolate`
# group, which is what lets it execute /usr/bin/isolate (4754 root:isolate).
User=heurena
Group=heurena

# /run is root-owned and cleared on boot, so the lock and the evaluation tree
# cannot live directly under it. systemd creates this directory owned by the
# unit's user and removes it on stop -- the permission is part of the unit
# instead of a one-off chown that a reboot would undo.
RuntimeDirectory=heurena-sandbox
RuntimeDirectoryMode=0750

ExecStart=/usr/local/bin/heurena-sandbox \
    --server-url http://192.168.1.107:8081 \
    --lock-file /run/heurena-sandbox/lock \
    --tmp-root /run/heurena-sandbox/eval \
    --log-level debug

Restart=always
RestartSec=5
StandardOutput=append:/var/log/heurena-sandbox.log
StandardError=append:/var/log/heurena-sandbox.log

[Install]
WantedBy=multi-user.target
EOF

echo "--- verify ---"
systemd-analyze verify "$UNIT" 2>&1 | head -5 || true

systemctl daemon-reload
systemctl restart heurena-sandbox
sleep 6

echo "--- state ---"
systemctl is-active heurena-sandbox
ps -o user:12,pid,cmd -p "$(systemctl show heurena-sandbox -p MainPID --value)" 2>/dev/null
echo "--- runtime dir ---"
ls -la /run/heurena-sandbox 2>/dev/null || echo "(not created)"
echo "--- log ---"
tail -8 /var/log/heurena-sandbox.log