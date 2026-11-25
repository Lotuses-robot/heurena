#!/bin/bash
# Switch the sandbox service to the non-root account the isolate driver needs.
#
# Why the edit is a script and not a hand-typed `sed`: the file is in /etc and
# a half-written unit means the service does not come back. Backup first, then
# write the whole file, then verify with `systemd-analyze verify` before
# restarting anything.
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
#
# Keep this in step with install.sh's claim that the service runs unprivileged.
User=heurena
Group=heurena

ExecStart=/usr/local/bin/heurena-sandbox --server-url http://192.168.1.107:8081 --log-level debug
Restart=always
RestartSec=5
StandardOutput=append:/var/log/heurena-sandbox.log
StandardError=append:/var/log/heurena-sandbox.log

[Install]
WantedBy=multi-user.target
EOF

echo "--- written ---"
cat "$UNIT"
echo "--- verify ---"
systemd-analyze verify "$UNIT" 2>&1 | head -5 || true