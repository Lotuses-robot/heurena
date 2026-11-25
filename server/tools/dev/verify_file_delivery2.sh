#!/bin/bash
# Redo the file-delivery comparison. The last run failed on my own bugs:
#   - A: printf expanded \n into real newlines  (use a heredoc)
#   - B: the bind mount was :rw but the writer is the *box uid* (1000xx),
#        not heurena -- so a 0755 dir owned by heurena cannot receive it.
#        That is a real property, not a bug; make the dir writable by the
#        box uid and retest.
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
BOX=912
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1

SRC=$(mktemp /tmp/delivery.XXXXXX.cpp)
cat > "$SRC" <<'CPP'
#include <cstdio>
int main() { printf("delivery path works\n"); return 0; }
CPP

echo "=== A. write directly into the box dir (CMS's way) ==="
ROOT=$($RUNAS isolate --box-id=$BOX --cg --init 2>&1)
B="$ROOT/box"
cp "$SRC" "$B/h.cpp"; chown heurena:heurena "$B/h.cpp"; chmod 0644 "$B/h.cpp"
echo "  box dir $(stat -c '%a %U:%G' "$B") / h.cpp $(stat -c '%a %U:%G' "$B/h.cpp")"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=64 \
    --time=120 --silent -E PATH=/usr/bin:/bin -- /usr/bin/g++ -O2 h.cpp -o h 2>&1 | head -3
echo "  built: $(test -f "$B/h" && echo YES || echo no)"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$B" -- ./h 2>&1 | head -2
echo "  box contents after: $(ls "$B" | tr '\n' ' ')"

echo
echo "=== B. bind mount a 0777 external dir ==="
EXT=/var/lib/isolate/extbox-probe
rm -rf "$EXT"; mkdir -p "$EXT"; chmod 0777 "$EXT"
cp "$SRC" "$EXT/h.cpp"; chmod 0644 "$EXT/h.cpp"
echo "  ext dir $(stat -c '%a %U:%G' "$EXT")"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=64 \
    --time=120 --silent -E PATH=/usr/bin:/bin \
    '--dir=box=' "--dir=box=$EXT:rw" -- /usr/bin/g++ -O2 h.cpp -o h 2>&1 | head -3
echo "  built: $(test -f "$EXT/h" && echo YES || echo no)  owner: $(stat -c '%a %U:%G' "$EXT/h" 2>/dev/null)"
echo "  -- run it back, read-only --"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$EXT" -- ./h 2>&1 | head -2

echo
echo "=== C. can the box uid write OUT of a read-only-mounted ext dir? ==="
echo "  (the run above mounted EXT without :rw -- try to create a file)"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$EXT" \
    -- /bin/sh -c 'touch ./escaped && echo WROTE || echo denied' 2>&1 | head -2

echo
echo "=== D. does a 0777 ext dir let the box uid read the model on run? ==="
head -c 1048576 /dev/urandom > "$EXT/model.bin"; chmod 0644 "$EXT/model.bin"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 \
    --time=10 --silent '--dir=box=' "--dir=box=$EXT" \
    -- /usr/bin/python3 -c 'import os; print("model read:", os.path.getsize("model.bin"))' 2>&1 | head -2

$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
rm -rf "$EXT" "$SRC"
echo
echo "(done)"