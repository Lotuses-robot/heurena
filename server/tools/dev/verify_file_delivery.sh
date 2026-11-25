#!/bin/bash
# Which way do files get into a box, for the *service account* (not root)?
#
# The arch design decided: "do not write the box dir; bind-mount the
# evaluation dir as /box". Its stated reason was that the box dir is
# root-owned and non-root cannot write. That was measured as root earlier,
# so it may be an artefact. Test both paths head to head as `heurena`:
#
#   A. write into the box dir directly          (what CMS does)
#   B. bind-mount an external dir as the box    (what the design proposes)
#
# And test B from a path `heurena` can actually reach -- my first attempt used
# /root/iso-tests, which heurena cannot traverse, so that DENIED proved
# nothing about bind mounts in general.
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
BOX=911
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1

echo "=== A. write the box dir directly, as heurena ==="
ROOT=$($RUNAS isolate --box-id=$BOX --cg --init 2>&1)
B="$ROOT/box"
echo "  box dir: $(stat -c '%a %U:%G' "$B")"
$RUNAS bash -c "printf '#include <cstdio>\nint main(){printf(\"direct write works\\n\");}\n' > '$B/h.cpp'"
echo "  wrote h.cpp: $(stat -c '%a %U:%G' "$B/h.cpp" 2>/dev/null || echo FAILED)"
HEUR=$(id -u heurena)
echo "  (hour dir owner is uid $HEUR, so isolate will chown the box to 100001 etc. on run)"

echo "  -- compile with the DEFAULT box rule (no --dir at all) --"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=64 \
    --time=120 --silent -E PATH=/usr/bin:/bin -- /usr/bin/g++ -O2 h.cpp -o h 2>&1 | head -3
echo "  built: $(test -f "$B/h" && echo YES || echo no)"
echo "  -- run, box read-only --"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$B" -- ./h 2>&1 | head -2

echo
echo "=== B. bind-mount an external dir, from a path heurena can reach ==="
EXT=/var/lib/isolate/extbox-probe
rm -rf "$EXT"; mkdir -p "$EXT"
printf '#include <cstdio>\nint main(){printf("bind mount works\\n");}\n' > "$EXT/h.cpp"
chown -R "$HEUR:$HEUR" "$EXT"
chmod 0755 "$EXT"; chmod 0644 "$EXT/h.cpp"
echo "  ext dir: $(stat -c '%a %U:%G' "$EXT")"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=64 \
    --time=120 --silent -E PATH=/usr/bin:/bin \
    '--dir=box=' "--dir=box=$EXT:rw" -- /usr/bin/g++ -O2 h.cpp -o h 2>&1 | head -3
echo "  built: $(test -f "$EXT/h" && echo YES || echo no)"
echo "  -- run, bind read-only --"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$EXT" -- ./h 2>&1 | head -2

echo
echo "=== C. who owns files after the box uid runs? ==="
echo "  after the compile above, box dir listing:"
ls -la "$B" 2>/dev/null | head -6
echo "  (isolate chowns the tree to the box uid during --run and back after)"

echo
echo "=== D. can the box uid escape into the ext dir? ==="
echo "  ext dir perms $(stat -c '%a' "$EXT") -- box uid is not heurena,"
echo "  so a 0700 ext dir owned by heurena would be unreadable from inside."
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
rm -rf "$EXT"
echo
echo "(done)"