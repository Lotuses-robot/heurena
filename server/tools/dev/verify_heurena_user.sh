#!/bin/bash
# Can the sandbox service (user `heurena`, NOT root) actually use isolate?
#
# Every spike so far ran as root. Production runs as `heurena`. Four things
# could break when the uid changes, and all four decide how files get in:
#
#   1. can `heurena` execute /usr/bin/isolate at all?   (it is 4754 root:isolate)
#   2. can `heurena` --init a box?                      (boxes are per-uid)
#   3. can `heurena` write into the box dir it just made?
#   4. does a bind-mounted external dir work as /box?
#
# Claim under test: "box dir is root-owned and non-root cannot write, so the
# service must bind-mount instead of copying files in."
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"

echo "=== identity checks ==="
id heurena
echo "  isolate perms: $(stat -c '%a %U:%G' /usr/bin/isolate)"

echo
echo "=== 1. can heurena execute isolate? ==="
$RUNAS isolate --version 2>&1 | head -2

BOX=910
echo
echo "=== 2. can heurena --init a box? ==="
ROOT=$($RUNAS isolate --box-id=$BOX --cg --cleanup 2>&1; $RUNAS isolate --box-id=$BOX --cg --init 2>&1)
echo "  init -> ${ROOT:-<empty>}"
if [ -d "$ROOT" ]; then
    echo "  box root perms: $(stat -c '%a %U:%G' "$ROOT")"
    B="$ROOT/box"
    echo "  box dir perms : $(stat -c '%a %U:%G' "$B")"
    echo
    echo "=== 3. can heurena write into the box dir? ==="
    if $RUNAS bash -c "echo hello > '$B/probe.txt'" 2>/dev/null; then
        echo "  write by heurena: OK   ($(stat -c '%a %U:%G' "$B/probe.txt"))"
    else
        echo "  write by heurena: DENIED"
    fi
    # the box uid is the one that owns the box dir
    BOXUID=$(stat -c %u "$B")
    echo "  box dir owner uid: $BOXUID  ($(getent passwd "$BOXUID" || echo 'not in passwd'))"
    echo
    echo "=== 4. bind-mount an external dir as /box ==="
    EXT=/root/iso-tests/extbox
    rm -rf "$EXT"; mkdir -p "$EXT"
    printf '#include <cstdio>\nint main(){printf("hello from bind mount\\n");}\n' > "$EXT/h.cpp"
    chmod -R 0777 "$EXT"
    chown -R root:root "$EXT"
    # run as heurena, bind EXT at /box, compile from there
    $RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=64 \
        --time=120 --silent -E PATH=/usr/bin:/bin \
        '--dir=box=' "--dir=box=$EXT:rw" -- /usr/bin/g++ -O2 h.cpp -o h 2>&1 | head -3
    echo "  binary built: $(test -f "$EXT/h" && echo YES || echo no)"
    $RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
        --time=10 --silent '--dir=box=' "--dir=box=$EXT" -- ./h 2>&1 | head -2

    echo
    echo "=== 5. the failure mode: box dir default rule, non-root wrote files ==="
    echo "  (files written by root into the box dir -- can heurena read them?)"
    echo rootfile > "$B/rootfile.txt"; chmod 0644 "$B/rootfile.txt"
    $RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
        --time=10 --silent -- /bin/cat ./rootfile.txt 2>&1 | head -2

    $RUNAS isolate --box-id=$BOX --cg --cleanup 2>&1 | head -2
fi

echo
echo "(done)"