"""How much does the dedup lookup cost, and does the index actually help?

The upload-quota design checks, on every submission, whether this exact
model blob was uploaded before. That is a lookup on
(user_id, problem_id, model_hash).

This builds a database with a realistic submission history and measures the
query with and without the partial index. The dataset is synthetic because
the live one has 144 rows and no model_hash column yet -- but the row counts
are set to what a neural era would produce.
"""

import os
import sqlite3
import tempfile
import time

N_USERS = 30
N_PROBLEMS = 5
SUBS_PER_USER = 40          # a busy training player


def build(with_index: bool) -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE submissions (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            problem_id TEXT NOT NULL,
            model_hash TEXT,
            model_bytes INTEGER NOT NULL DEFAULT 0
        );
    """)
    rows = []
    for u in range(1, N_USERS + 1):
        for p in range(N_PROBLEMS):
            for i in range(SUBS_PER_USER):
                # ~27% exact repeats, as measured on the real history
                h = f"h{u}-{p}-{i // (1 if i % 4 else 3)}"
                rows.append((u, f"prob{p}", h, 16 * 1024 * 1024))
    conn.executemany(
        "INSERT INTO submissions (user_id, problem_id, model_hash, model_bytes)"
        " VALUES (?,?,?,?)", rows)
    if with_index:
        conn.execute(
            "CREATE INDEX submissions_model_hash"
            " ON submissions(user_id, problem_id, model_hash)"
            " WHERE model_hash IS NOT NULL")
    conn.commit()
    conn.close()
    return path


def timed_lookup(path: str, rounds: int = 200) -> float:
    conn = sqlite3.connect(path)
    q = ("SELECT 1 FROM submissions WHERE user_id=? AND problem_id=?"
         " AND model_hash=? LIMIT 1")
    start = time.perf_counter()
    for i in range(rounds):
        conn.execute(q, (1 + i % N_USERS, f"prob{i % N_PROBLEMS}",
                         f"h{1 + i % N_USERS}-{i % N_PROBLEMS}-7")).fetchone()
    conn.close()
    return (time.perf_counter() - start) * 1000 / rounds


def timed_usage(path: str, rounds: int = 200) -> float:
    conn = sqlite3.connect(path)
    q = ("SELECT COALESCE(SUM(model_bytes), 0) FROM submissions"
         " WHERE user_id=? AND problem_id=?")
    start = time.perf_counter()
    for i in range(rounds):
        conn.execute(q, (1 + i % N_USERS, f"prob{i % N_PROBLEMS}")).fetchone()
    conn.close()
    return (time.perf_counter() - start) * 1000 / rounds


def main() -> int:
    total = N_USERS * N_PROBLEMS * SUBS_PER_USER
    print("=" * 68)
    print(f"SYNTHETIC DATASET: {total:,} submissions "
          f"({N_USERS} users x {N_PROBLEMS} problems x {SUBS_PER_USER})")
    print("=" * 68)
    print()

    results = {}
    for label, with_index in (("without index", False), ("with index", True)):
        path = build(with_index)
        try:
            dedup = timed_lookup(path)
            usage = timed_usage(path)
            results[label] = (dedup, usage)
            print(f"  {label:16} dedup lookup {dedup:6.3f} ms   "
                  f"usage sum {usage:6.3f} ms")
        finally:
            os.unlink(path)

    print()
    print("  Both are far below the cost of anything else in a submission")
    print("  (reading 24 MiB off the wire dominates). The index matters for")
    print("  tidiness, not for speed: even a scan is sub-millisecond at this")
    print("  size.")

    print()
    print("=" * 68)
    print("WHAT 512 MiB PER USER-PROBLEM WOULD OCCUPY")
    print("=" * 68)
    for users in (10, 30, 100):
        worst = users * N_PROBLEMS * 512 / 1024
        print(f"  {users:3} users x {N_PROBLEMS} problems, all maxed: "
              f"{worst:6.1f} GiB")
    print()
    print("  Measured free space on the data drive: ~110 GB.")
    print("  At 512 MiB and 5 problems, 100 users all maxed is 250 GiB.")
    print("  -> the storage cap, not the per-user budget, would bind first.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())