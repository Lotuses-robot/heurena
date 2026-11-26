"""The server's command line: the flags a deployment depends on.

Why these are tests and not just docs: `--models-dir` exists because a
non-root server cannot write `/srv/heurena/models` (root:root 755), and the
symptom was a 500 on every submission that carried a model. A flag that
quietly disappears in a refactor would bring that back, and nothing else
would notice -- the default path works fine for a server running as root.

The parse tests do not start a server; they check the parser contract.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from heurena_server.__main__ import build_parser  # noqa: E402


class TestTheModelsDirectoryIsConfigurable(unittest.TestCase):
    def test_models_dir_is_accepted(self):
        args = build_parser().parse_args(
            ["--db", "/tmp/x.db", "--models-dir", "/var/lib/heurena/models"])
        self.assertEqual(args.models_dir, "/var/lib/heurena/models")

    def test_models_dir_defaults_to_none_so_the_config_decides(self):
        """None means "use `Config.models_dir`".

        Keeping the default here rather than duplicating the path means a
        deployment that changes the config does not also have to remember a
        flag, and there is one place the default lives.
        """
        args = build_parser().parse_args(["--db", "/tmp/x.db"])
        self.assertIsNone(args.models_dir)


class TestTheDriverSpellingIsSeparate(unittest.TestCase):
    """`--driver-models-dir` exists because one directory can have two names.

    The deployment this was written for: a Windows server writing
    `C:/Users/robot/heurena-data/models` and a WSL driver reading
    `/mnt/c/Users/robot/heurena-data/models`. Sending the server's spelling
    made the driver reject every evaluation carrying a model, because
    `os.path.isabs("C:/...")` is False on Linux. That was a live outage, so the
    flag gets a test that fails if it is dropped.
    """

    def test_driver_models_dir_is_accepted(self):
        args = build_parser().parse_args(
            ["--db", "/tmp/x.db",
             "--models-dir", "C:/data/models",
             "--driver-models-dir", "/mnt/c/data/models"])
        self.assertEqual(args.driver_models_dir, "/mnt/c/data/models")

    def test_it_defaults_to_none_meaning_the_same_spelling(self):
        args = build_parser().parse_args(["--db", "/tmp/x.db"])
        self.assertIsNone(args.driver_models_dir)


class TestTheDangerousDefaultsAreStillRefused(unittest.TestCase):
    def test_a_database_on_mnt_is_refused_by_the_server(self):
        """Not the parser's job -- this records why the check exists.

        SQLite locking is unreliable over 9p, and the repository lives on
        `/mnt/d`. The check is in `main()`, which starts a server and cannot be
        run in a unit test; this asserts the condition it looks for so the
        path convention stays visible.
        """
        from heurena_server import __main__ as entry

        source = open(entry.__file__, encoding="utf-8").read()
        self.assertIn('startswith("/mnt/")', source,
                      "the /mnt database guard disappeared from main()")


if __name__ == "__main__":
    unittest.main()