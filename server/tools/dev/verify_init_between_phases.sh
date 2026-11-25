#!/bin/bash
# The two claims the whole file-delivery decision rests on. Both are stated
# in the arch design but neither is measured cleanly.
#
#   CLAIM 1: running `--init` between compile and run clears cg-mem and
#            cg-oom-killed, so the run phase reports clean numbers.
#   CLAIM 2: ...and does not disturb an externally bind-mounted dir.
#
# The unstated consequence: `--init` is cleanup+create, so it must DESTROY
# the box directory. If so, compiling into the box dir and then --init loses
# the binary -- which is the real reason to bind-mount, not permissions.
#
# Also settles whether --time counts forked children (decides if --processes>1
# at run time is safe for the CPU budget).
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
BOX=913
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
ROOT=$($RUNAS isolate --box-id=$BOX --cg --init 2>&1)
B="$ROOT/box"
echo "box dir: $B ($(stat -c '%a %U:%G' "$B"))"

mem() { grep "^$2:" "$1" 2>/dev/null | cut -d: -f2; }

echo
echo "=== CLAIM 1a. does cg-mem reset after --init? ==="
cat > "$B/hog.py" <<'PY'
import sys
mb = int(sys.argv[1])
b = bytearray(mb << 20)
for i in range(0, len(b), 4096): b[i] = 1
print("ok", flush=True)
PY
chown -R heurena:heurena "$B"
M1=/tmp/iso913_1.meta; M2=/tmp/iso913_2.meta; rm -f "$M1" "$M2"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=4 --time=60 \
    --silent --meta="$M1" -- /usr/bin/python3 ./hog.py 200 >/dev/null 2>&1
echo "  run1 (200MB): cg-mem=$(mem "$M1" cg-mem) KB"
$RUNAS isolate --box-id=$BOX --cg --init >/dev/null 2>&1
echo "  --init done; box dir exists: $(test -d "$B" && echo YES || echo NO)"
echo "  hog.py survives --init: $(test -f "$B/hog.py" && echo YES || echo NO)"
# re-create the script if --init wiped it, so we can measure run2
test -f "$B/hog.py" || { cat > "$B/hog.py" <<'PY'
import sys
mb = int(sys.argv[1])
b = bytearray(mb << 20)
for i in range(0, len(b), 4096): b[i] = 1
print("ok", flush=True)
PY
chown -R heurena:heurena "$B"; }
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=4 --time=60 \
    --silent --meta="$M2" -- /usr/bin/python3 ./hog.py 10 >/dev/null 2>&1
echo "  run2 (10MB) : cg-mem=$(mem "$M2" cg-mem) KB   <- ~10240 means reset"

echo
echo "=== CLAIM 1b. does cg-oom-killed persist across --init? ==="
M3=/tmp/iso913_3.meta; M4=/tmp/iso913_4.meta; rm -f "$M3" "$M4"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=65536 --processes=4 --time=60 \
    --silent --meta="$M3" -- /usr/bin/python3 ./hog.py 200 >/dev/null 2>&1
echo "  oom run : oom=$(mem "$M3" cg-oom-killed) status=$(mem "$M3" status)"
$RUNAS isolate --box-id=$BOX --cg --init >/dev/null 2>&1
test -f "$B/hog.py" || { echo "import sys
mb=int(__import__('sys').argv[1])
b=bytearray(mb<<20)
for i in range(0,len(b),4096): b[i]=1
print('ok',flush=True)" > "$B/hog.py"; chown -R heurena:heurena "$B"; }
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=2097152 --processes=4 --time=60 \
    --silent --meta="$M4" -- /usr/bin/python3 ./hog.py 10 >/dev/null 2>&1
echo "  healthy run after --init: oom='$(mem "$M4" cg-oom-killed)' status='$(mem "$M4" status)' exit=$(mem "$M4" exitcode)"
echo "  ^ empty oom field means --init cleared it"

echo
echo "=== CLAIM 2. does --init touch an externally bound dir? ==="
EXT=/var/lib/isolate/extbox-probe2
rm -rf "$EXT"; mkdir -p "$EXT"; chmod 0777 "$EXT"
echo keepme > "$EXT/artifact"; chmod 0644 "$EXT/artifact"
$RUNAS isolate --box-id=$BOX --cg --init >/dev/null 2>&1
echo "  after --init, ext artifact exists: $(test -f "$EXT/artifact" && echo YES || echo NO)"

echo
echo "=== 3. does --time count a forked child's CPU? ==="
cat > "$B/forkburn.py" <<'PY'
import os, time
pid = os.fork()
if pid == 0:
    # child burns CPU for ~3 s
    t = time.process_time()
    while time.process_time() - t < 3.0:
        pass
    os._exit(0)
os.waitpid(pid, 0)
print("parent done", flush=True)
PY
chown heurena:heurena "$B/forkburn.py"
M5=/tmp/iso913_5.meta; rm -f "$M5"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=4 --time=1 \
    --silent --meta="$M5" -- /usr/bin/python3 ./forkburn.py 2>&1 | head -2
echo "  time=$(mem "$M5" 'time') status=$(mem "$M5" status) killed=$(mem "$M5" killed)"
echo "  ^ time ~3.0 means children count; ~0.0 means they escape the CPU budget"

$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
rm -rf "$EXT" /tmp/iso913_*.meta
echo
echo "(done)"