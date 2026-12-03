"""Loading an engineering pack: the rules only this kind has.

`core/packs.py` validates both kinds against opposite rules (a versus pack may
not declare `seeds`, an engineering pack must). This file covers the
engineering side, plus the exactly-one-track rule (X20) that lives in the
loader rather than `checkpack` -- a server that started with a two-track
engineering pack would have to answer "which one is the score" at every read.

The shipped `problems/sum-engineering` pack is loaded too: it is the worked
example the author guide points at, and a rule that rejected it would be a
rule that rejects a correct pack.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from heurena_server.core import packs


def write(root, name, content):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, name), "w", encoding="utf-8") as f:
        f.write(content)


def meta(**overrides):
    base = {
        "title": "工程题",
        "kind": "engineering",
        "statement": "statement.md",
        "judge": "judge.py",
        "startsAt": "2026-01-01T00:00:00Z",
        "endsAt": "2027-01-01T00:00:00Z",
        "limits": {"cpuMs": 2000, "wallMs": 4000,
                   "playerMemMb": 128, "procLimit": 4},
        "seeds": ["0", "1"],
    }
    base.update(overrides)
    return base


class PackCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.pack = os.path.join(self.root, "eng")
        write(self.pack, "statement.md", "# 题面")
        write(self.pack, "judge.py", "print('j')\n")

    def tearDown(self):
        self._tmp.cleanup()

    def write_meta(self, **overrides):
        write(self.pack, "meta.json", json.dumps(meta(**overrides),
                                                 ensure_ascii=False))


class TestEngineeringRules(PackCase):
    def test_a_valid_pack_loads(self):
        self.write_meta()
        pack = packs.load_pack(self.pack)
        self.assertEqual(pack.kind, "engineering")
        self.assertEqual(pack.seeds, ("0", "1"))
        self.assertIsNone(pack.system_test)

    def test_seeds_are_required(self):
        data = meta()
        del data["seeds"]
        write(self.pack, "meta.json", json.dumps(data))
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_seeds_must_not_be_empty(self):
        self.write_meta(seeds=[])
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_system_test_seeds_must_not_be_empty(self):
        self.write_meta(systemTest={"seeds": []})
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_system_test_is_optional(self):
        self.write_meta()
        self.assertIsNone(packs.load_pack(self.pack).system_test)

    def test_a_system_test_timeout_is_kept(self):
        self.write_meta(systemTest={"seeds": ["9"], "timeoutMs": 60000})
        st = packs.load_pack(self.pack).system_test
        self.assertEqual(st, (("9",), 60000))

    def test_many_tracks_load(self):
        """X20 (revised 2026-11-29): 1..MAX_TRACKS tracks, all sharing seeds.

        Two tracks used to be refused. They are now the point: an honour-system
        split ("unaided" and "AI-assisted") is two rankings of the same
        instances, which is what a second track expresses.
        """
        self.write_meta(tracks=[{"id": "main", "name": "正式"},
                                {"id": "fun", "name": "娱乐"}])
        pack = packs.load_pack(self.pack)
        self.assertEqual([t["id"] for t in pack.tracks], ["main", "fun"])
        # Both tracks score against the same list -- that is the shared-seed
        # rule the loader now documents instead of forbidding.
        self.assertTrue(pack.seeds)

    def test_no_tracks_is_refused(self):
        self.write_meta(tracks=[])
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_too_many_tracks_is_refused(self):
        self.write_meta(tracks=[{"id": f"t{i}"} for i in
                                range(packs.MAX_TRACKS + 1)])
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)

    def test_one_track_loads(self):
        self.write_meta(tracks=[{"id": "main", "name": "正式"}])
        self.assertEqual(len(packs.load_pack(self.pack).tracks), 1)

    def test_a_versus_pack_may_not_declare_seeds(self):
        self.write_meta(kind="versus")
        with self.assertRaises(packs.LoadError):
            packs.load_pack(self.pack)


class TestShippedPack(unittest.TestCase):
    def test_the_example_pack_loads(self):
        directory = os.path.join(
            os.path.dirname(__file__), "..", "problems", "sum-engineering")
        pack = packs.load_pack(os.path.normpath(directory))
        self.assertEqual(pack.kind, "engineering")
        self.assertTrue(pack.seeds)
        self.assertIsNotNone(pack.system_test)
        self.assertEqual(len(pack.tracks), 1)


if __name__ == "__main__":
    unittest.main()
