"""Does numpy's default thread count crash a player under procLimit: 8?

Claim to check: a Python player that imports numpy and multiplies two
matrices dies with "pthread_create failed", which the platform records as a
`crashed` violation and freezes the submission.

`pids.max` counts threads, not processes, and OpenBLAS starts one thread per
core on first use -- not at import. With 18 cores and `procLimit: 8`, the
first matmul asks for more threads than the cage allows.

Run in WSL as root:

    python3 probe_numpy_threads.py
"""

from __future__ import annotations

import os
import subprocess
import tempfile

WORK = """\
import numpy as np
a = np.random.rand(400, 400)
b = a @ a.T
print("ok", float(b.sum()))
"""

CGROUP = "/sys/fs/cgroup/npcheck"


def run_in_cgroup(label: str, script: str, env: dict | None = None) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(script)
        path = f.name

    print(f"=== {label} ===")
    argv = [os.environ.get("PYTHON", "python3"), "-E", "-s", path]
    full_env = {**os.environ, **(env or {})}
    proc = subprocess.run(argv, capture_output=True, text=True, env=full_env,
                          cwd="/sys/fs/cgroup" if False else None)
    out = (proc.stdout + proc.stderr).strip().splitlines()
    for line in out[-6:]:
        print("   ", line)
    print(f"    exit={proc.returncode}")
    print()
    os.unlink(path)


def main() -> int:
    os.makedirs(CGROUP, exist_ok=True)
    try:
        with open(os.path.join(CGROUP, "pids.max"), "w") as f:
            f.write("8")

        print("=" * 70)
        print("numpy + matmul under pids.max=8 (judge.py sets procLimit: 8)")
        print("=" * 70)
        print()

        # Run the interpreter inside the cgroup by having it join itself.
        def join_and_run(script: str, env: dict | None) -> tuple[int, str]:
            with tempfile.NamedTemporaryFile("w", suffix=".py",
                                             delete=False) as f:
                f.write(
                    "import os, sys, subprocess\n"
                    f"open({os.path.join(CGROUP, 'cgroup.procs')!r}, 'w')"
                    ".write(str(os.getpid()))\n"
                    f"sys.exit(subprocess.call([sys.executable, '-E', '-s', "
                    f"{script!r}], env={{**os.environ}}))\n")
                wrapper = f.name
            try:
                proc = subprocess.run(["python3", wrapper], capture_output=True,
                                      text=True,
                                      env={**os.environ, **(env or {})})
                return proc.returncode, (proc.stdout + proc.stderr).strip()
            finally:
                os.unlink(wrapper)

        for label, env in (
            ("default threads", None),
            ("OPENBLAS_NUM_THREADS=1", {"OPENBLAS_NUM_THREADS": "1"}),
        ):
            print(f"=== {label} ===")
            with tempfile.NamedTemporaryFile("w", suffix=".py",
                                             delete=False) as f:
                f.write(WORK)
                path = f.name
            code, out = join_and_run(path, env)
            os.unlink(path)
            for line in out.splitlines()[-6:]:
                print("   ", line)
            print(f"    exit={code}")
            print()

        print("=== control: no pids limit ===")
        run_in_cgroup("control (host limits)", WORK)
    finally:
        try:
            os.rmdir(CGROUP)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())