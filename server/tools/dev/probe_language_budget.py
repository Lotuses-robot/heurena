"""Apply the per-language limit adjustment to a pack's LIMITS.

`checkpack` reads the pack's own `LIMITS` dict and stops there. But the
sandbox does not use that dict: `languages.py` adjusts it per language,
and a compiled player gets `memMb = max(base, 512)`. On `gomoku-reverse`
the two adjusted players alone want 1024 MB inside a 512 MB evaluation.

This prints, per pack and per language, what the *actual* numbers are, and
whether the pack's `totalMemoryMb` can hold them. It is the check
`--check-pack` is missing.
"""

import json
import os
import sys

ROOT = r"D:\Fatalis\Projects\Heurena\server"
sys.path.insert(0, os.path.join(ROOT, "src"))

from heurena_server.core import packs  # noqa: E402

#: Mirrors heurena-sandbox/src/heurena_sandbox/languages.py. Duplicated here
#: deliberately: this script is a *checker*, and a checker that imports the
#: thing it checks cannot report that the thing is wrong.
COMPILED_MEM_FLOOR_MB = 512

JUDGE_ALLOWANCE_MB = 64      # checkpack.JUDGE_MEMORY_ALLOWANCE_MB


def literals(src: str) -> dict:
    """Module-level `NAME = <literal>` assignments, without importing.

    The judge imports `rpc_client`, which only exists inside a sandbox, so
    `exec` is not an option. `ast.literal_eval` reads the values and nothing
    else runs.
    """
    import ast
    found = {}
    for node in ast.parse(src).body:
        if not isinstance(node, ast.Assign):
            continue
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        try:
            found[node.targets[0].id] = ast.literal_eval(node.value)
        except ValueError:
            continue
    return found


def adjusted(base: dict, language: str) -> dict:
    """A pack's LIMITS after `languages.py` has had its say."""
    if language == "python":
        return dict(base)
    return {**base, "memMb": max(base.get("memMb", 0), COMPILED_MEM_FLOOR_MB)}


def main() -> int:
    problems = os.path.join(ROOT, "problems")
    total_bad = 0
    for name in sorted(os.listdir(problems)):
        pack_dir = os.path.join(problems, name)
        meta_path = os.path.join(pack_dir, "meta.json")
        if not os.path.exists(meta_path):
            continue
        pack = packs.load_pack(pack_dir)
        judge_src = open(os.path.join(pack.directory, pack.judge_path),
                         encoding="utf-8").read()
        # LIMITS and MAX_PLAYERS without importing (importing runs main()).
        values = literals(judge_src)
        base = values["LIMITS"]
        players = values.get("MAX_PLAYERS", 2)

        print(f"=== {name}  totalMemoryMb={pack.total_memory_mb} "
              f"players={players} base memMb={base['memMb']} ===")
        for language in ("python", "cpp", "c"):
            lim = adjusted(base, language)
            used = lim["memMb"] * players
            room = pack.total_memory_mb - used
            verdict = "ok" if room > JUDGE_ALLOWANCE_MB else "**BROKEN**"
            if verdict != "ok":
                total_bad += 1
            print(f"  {language:7} per={lim['memMb']:4}  "
                  f"x{players}={used:4}  room for judge={room:5}  {verdict}")
        print()

    print("=" * 62)
    if total_bad:
        print(f"{total_bad} pack/language combination(s) cannot run.")
        print("The pack passes --check-pack anyway, because it reads only the")
        print("undeclared base LIMITS.")
    else:
        print("every pack/language combination fits.")
    return 1 if total_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())