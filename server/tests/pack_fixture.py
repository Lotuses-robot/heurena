"""Temporary copies of the shipped packs with `limits.evaluationMs` injected.

The shipped packs under `problems/` are updated in a later batch; tests that
need the new contract read a temp copy with the required field added so they
exercise the current server code without editing the shipped directories.
"""

import atexit
import json
import os
import shutil
import tempfile

SOURCE_PACKS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "problems")

EVALUATION_MS = {
    "gomoku": 155000,
    "gomoku-reverse": 100000,
    "gt3-racing": 120000,
    "ohjing": 60000,
    "sum-engineering": 45000,
}

_root = None


def packs_dir() -> str:
    global _root
    if _root is None:
        _root = tempfile.mkdtemp(prefix="heurena-packs-")
        atexit.register(shutil.rmtree, _root, True)
        for name in os.listdir(SOURCE_PACKS):
            source = os.path.join(SOURCE_PACKS, name)
            if not os.path.isdir(source):
                continue
            target = os.path.join(_root, name)
            shutil.copytree(
                source, target,
                ignore=shutil.ignore_patterns("__pycache__"))
            meta_path = os.path.join(target, "meta.json")
            if not os.path.isfile(meta_path):
                continue
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            limits = meta.get("limits")
            if isinstance(limits, dict):
                limits.setdefault(
                    "evaluationMs", EVALUATION_MS.get(name, 60000))
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
    return _root


def pack_dir(name: str) -> str:
    return os.path.join(packs_dir(), name)
