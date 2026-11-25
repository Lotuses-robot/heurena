#!/bin/bash
# Is isolate's --time a CPU-time limit or a wall-clock limit?
# And does it survive a program that sleeps (i.e. does not burn CPU)?
BOX=41
isolate --box-id=$BOX --cleanup 2>/dev/null
isolate --box-id=$BOX --cg --init >/dev/null 2>&1

R=/var/lib/isolate/$BOX/box

cat > "$R/burn.py" <<'PY'
import time
t = time.process_time() + 10
a = 0
while time.process_time() < t:
    a += 1
print("finished")
PY

cat > "$R/sleep.py" <<'PY'
import time
time.sleep(5)
print("slept")
PY

echo "=== 烧 CPU 10 秒，--time=2 ==="
/usr/bin/time -f "  wall %e s" isolate --box-id=$BOX --cg --run --time=2 \
    -- /usr/bin/python3 burn.py 2>&1 | tail -3

echo
echo "=== sleep 5 秒（不烧 CPU），--time=2 ==="
/usr/bin/time -f "  wall %e s" isolate --box-id=$BOX --cg --run --time=2 \
    -- /usr/bin/python3 sleep.py 2>&1 | tail -3

echo
echo "=== sleep 5 秒，--time=2 --wall-time=1 ==="
/usr/bin/time -f "  wall %e s" isolate --box-id=$BOX --cg --run --time=2 --wall-time=1 \
    -- /usr/bin/python3 sleep.py 2>&1 | tail -3

isolate --box-id=$BOX --cleanup 2>/dev/null