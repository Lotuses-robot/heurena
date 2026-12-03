"""Does a C++ submission break the *reverse* pack? A real end-to-end run.

The arithmetic says it can: `languages.py` raises a compiled player's `memMb`
to 512, the reverse pack gives the whole evaluation 512 MB, and two players
asking for 512 each is 1024 MB inside a 512 MB cgroup. The sandbox reports
that as `mem_killed` -- a failed evaluation that blames nobody.

`--check-pack` cannot see it, because it reads only the pack's own `LIMITS`
dict and never applies the per-language adjustment. The existing
`tools/integration/languages.py` cannot see it either, because it only plays
`gomoku` (1000 MB), which has room.

This runs the same C++ program on both packs against the real server, the real
sandbox and real g++, so the difference is attributable to the pack and not to
the harness. It prints what the platform actually recorded.

    # with a server + sandbox already up (tools/integration/server.py)
    python tools/integration/reverse_memory.py --base http://127.0.0.1:8809 \
        --invites '{"a":"...","b":"...","c":"...","d":"..."}'
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import languages  # noqa: E402  (the existing harness, reused deliberately)

Client = languages.Client

#: A C++ player that allocates `MB_placeholder` megabytes before its first
#: move and keeps them. This is what the pack's per-player `memMb` actually
#: promises a player it may use: on the reverse pack that promise is 512 MB,
#: inside an evaluation that has 512 MB in total.
#:
#: Built by concatenation rather than `%`-formatting, because a format string
#: turns the `\n` in a C string literal into a real newline before g++ ever
#: sees it -- which shows up as a mysterious `compile_failed`.
HOG = (
    '#include <cstdio>\n'
    '#include <cstdlib>\n'
    '#include <cstring>\n'
    '\n'
    'static const char NL = '
    + repr(chr(10)) +
    ';\n'
    '\n'
    'int main() {\n'
    '    const size_t MB = MB_placeholder;\n'
    '    char *block = (char *)malloc(MB * 1024 * 1024);\n'
    '    if (!block) { fprintf(stderr, "malloc failed"); return 4; }\n'
    '    memset(block, 1, MB * 1024 * 1024);\n'
    '\n'
    '    char line[128];\n'
    '    if (!fgets(line, sizeof line, stdin)) return 0;\n'
    '    while (fgets(line, sizeof line, stdin)) {\n'
    '        if (strncmp(line, "end", 3) == 0) return 0;\n'
    '        if (strncmp(line, "move", 4) == 0) {\n'
    '            printf("move 7 7%c", NL);\n'
    '            fflush(stdout);\n'
    '        }\n'
    '    }\n'
    '    return 0;\n'
    '}\n'
)


def hog(mb: int) -> str:
    """The hog program, sized. `MB_placeholder` keeps the text inspectable."""
    return HOG.replace("MB_placeholder", str(mb))


def sql(db_path: str, query: str, params: tuple = ()) -> list:
    conn = sqlite3.connect(db_path)
    try:
        return list(conn.execute(query, params))
    finally:
        conn.close()


def play_match(base: str, problem: str, invites: list[str],
               db_path: str, code: str) -> None:
    """C++ vs C++ on `problem`, to the end of one match."""
    tag = os.urandom(3).hex()
    cookies = []
    for side, invite in zip("ab", invites):
        client = Client(base)
        name = f"rm{tag}{side}"
        languages.register(client, invite, name)
        status, body = client.call(
            "PUT", f"/api/problem/{problem}/tracks/ai/mysubmission",
            {"code": code, "language": "cpp"})
        if status != 200:
            print(f"  submit {name}: {status} {body}")
            return
        cookies.append((name, client))

    name, first = cookies[0]
    status, body = first.call(
        "POST", f"/api/problem/{problem}/tracks/ai/match", {})
    print(f"  {name} starts a match: {status} {body}")

    deadline = time.time() + 300
    while time.time() < deadline:
        _, view = first.call(
            "GET", f"/api/problem/{problem}/tracks/ai/match")
        if view.get("match") is None:
            break
        time.sleep(1.0)

    names = ",".join(f"'{n}'" for n, _ in cookies)
    match = sql(db_path,
                "SELECT m.id, m.status, m.end_reason FROM matches m"
                "  JOIN users u ON u.id = m.user_id"
                f" WHERE u.username IN ({names}) ORDER BY m.id DESC LIMIT 1")
    print(f"  match row: {match}")
    rows = sql(db_path,
               "SELECT r.id, r.state, v.verdict, v.reason"
               "  FROM records r"
               "  LEFT JOIN versus_records v ON v.record_id = r.id"
               f" WHERE r.id IN (SELECT v2.record_id FROM versus_records v2"
               "                JOIN matches m ON m.id = v2.match_id"
               "                JOIN users u ON u.id = m.user_id"
               f"                WHERE u.username IN ({names}))"
               " ORDER BY r.id DESC LIMIT 4")
    print(f"  records ({len(rows)}):")
    for rid, state, verdict, reason in rows:
        print(f"    rec {rid}: state={state} verdict={verdict} reason={reason}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8809")
    parser.add_argument("--invites", required=True,
                        help="JSON object; at least four codes")
    parser.add_argument("--db", required=True,
                        help="the running server's database path")
    parser.add_argument("--alloc-mb", type=int, default=0,
                        help="allocate this many MB per player before playing")
    args = parser.parse_args()

    invites = list(json.loads(args.invites).values())
    if len(invites) < 4:
        print(f"need at least four invites, got {len(invites)}", file=sys.stderr)
        return 2

    code = languages.CPP_PLAYER
    if os.environ.get("HEAVY_PLAYER"):
        heavy = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "..", "dev", "heavy_player.cpp")
        code = open(heavy, encoding="utf-8").read()
        print("using the heavy-STL player (the worst compile case)")
    if args.alloc_mb:
        code = hog(args.alloc_mb)

    print("=" * 74)
    print("C++ vs C++: gomoku (1024 MB, the control) then gomoku-reverse (512)")
    if args.alloc_mb:
        print(f"each player allocates {args.alloc_mb} MB before playing")
    print("=" * 74)
    for problem, pair in (("gomoku", invites[0:2]),
                          ("gomoku-reverse", invites[2:4])):
        print()
        print(f"--- {problem} ---")
        play_match(args.base, problem, pair, args.db, code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())