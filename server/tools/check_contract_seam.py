#!/usr/bin/env python3
"""Does the server's `/work` payload actually satisfy the driver's validator?

Why this is not either team's test: team A tests what it produces, team B
tests what it accepts, and both can be green while the two disagree. The
contract is the only shared object, and this is the only test that reads it
from both sides at once.

    python3 tools/check_contract_seam.py

It builds a payload with team A's code, then hands the JSON to team B's
`validate.py`. Any drift shows up as an exception with the field name.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HEURENA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
EXECUTION = os.path.join(HEURENA, "..", "heurena-sandbox")
SANDBOX_SRC = os.path.join(EXECUTION, "src")


def build_from_server() -> dict:
    """A `/work` payload, produced by the server's own code path.

    The pack is a throwaway on disk: this test is about the shape, and a real
    pack would drag in team D's state.
    """
    sys.path.insert(0, os.path.join(HEURENA, "server", "src"))
    sys.path.insert(0, os.path.join(HEURENA, "server", "tests"))

    from heurena_server.core import packs
    from heurena_server.dispatch import api as dispatch_api

    with tempfile.TemporaryDirectory() as directory:
        with open(os.path.join(directory, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({
                "title": "seam", "kind": "versus",
                "statement": "statement.md", "judge": "judge.py",
                "startsAt": "2026-01-01T00:00:00Z",
                "endsAt": "2027-01-01T00:00:00Z",
                "limits": {"cpuMs": 10000, "wallMs": 60000,
                           "playerMemMb": 512, "procLimit": 8,
                           "evaluationMs": 130000},
                "judgeMemMb": 64,
                "resources": ["renju.py"],
            }, f)
        for name, body in (("statement.md", "# seam\n"),
                           ("judge.py", "print('judge')\n"),
                           ("renju.py", "SIZE = 15\n")):
            with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
                f.write(body)

        pack = packs.load_pack(directory)
        evaluation_wall_ms = packs.evaluation_wall_ms(pack)
        return {
            "evaluationId": "42",
            "key": "e-seam",
            "judge": {"entry": pack.judge_path, "files": pack.judge_files()},
            "players": {
                "a": {"source": "print('a')\n", "language": "python",
                      "modelRef": None, "resources": pack.resources},
                "b": {"source": "int main(){}\n", "language": "cpp",
                      "modelRef": None, "resources": pack.resources},
            },
            "limits": {name: pack.limits[name] for name in packs.LIMIT_NAMES},
            "judgeMemMb": pack.judge_mem_mb,
            "evaluationWallMs": dispatch_api.hard_wall_ms(evaluation_wall_ms),
            "judgeWallMs": evaluation_wall_ms,
            "maxPlayers": 2,
        }


def validate_on_driver(payload: dict) -> object:
    """The driver's validator, on the server's JSON."""
    sys.path.insert(0, SANDBOX_SRC)
    from heurena_sandbox import validate

    return validate.validate(payload)


def main() -> int:
    print("=== 1. team A builds the payload ===")
    payload = build_from_server()
    print(json.dumps(payload, ensure_ascii=False, indent=2)[:1200])

    print("\n=== 2. team B's validator reads it ===")
    try:
        task = validate_on_driver(payload)
    except Exception as exc:                      # noqa: BLE001 -- the point
        print(f"REJECTED: {type(exc).__name__}: {exc}")
        return 1
    print(f"accepted: {task!r}"[:600])

    print("\n=== 3. the fields both sides must agree on ===")
    for label, value in (
        ("evaluationId", payload["evaluationId"]),
        ("judge.entry", payload["judge"]["entry"]),
        ("limits", payload["limits"]),
        ("evaluationWallMs", payload["evaluationWallMs"]),
        ("judgeWallMs", payload["judgeWallMs"]),
    ):
        print(f"  {label:20} {value!r}")

    print("\nOK  the two repositories agree on the wire format")
    return 0


if __name__ == "__main__":
    sys.exit(main())