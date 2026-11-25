"""The two language lists must agree.

The server keeps its own `SUPPORTED` set (it cannot import the sandbox
package: different repository, different machine), and the sandbox keeps
`LANGUAGES` (it holds the compile commands). If the server accepts a language
the sandbox does not know, the submission is stored, a match is created, and
every game in it fails -- the judge cannot run the file.

There is no shared import to make that impossible, so this test is the only
thing keeping the two lists honest.
"""

import os
import sys
import unittest

from heurena_server.versus.advance import SUFFIX
from heurena_server.versus.rules import languages as server_languages

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader  # noqa: E402


class TestServerAndSandboxAgree(unittest.TestCase):
    def setUp(self):
        try:
            self.sandbox = judge_loader.languages()
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))

    def test_the_supported_sets_are_identical(self):
        sandbox_names = set(self.sandbox.LANGUAGES)
        self.assertEqual(
            set(server_languages.SUPPORTED), sandbox_names,
            "the server and the sandbox disagree about which languages exist; "
            "a submission the server accepts would fail every game it plays")

    def test_every_supported_language_has_a_filename_suffix(self):
        """The suffix is how the language reaches the judge (§3.2)."""
        self.assertEqual(set(SUFFIX), set(server_languages.SUPPORTED))

    def test_the_suffixes_match_the_sandbox(self):
        for name, language in self.sandbox.LANGUAGES.items():
            self.assertEqual(
                SUFFIX[name], language.suffix,
                f"{name}: the server names the file {SUFFIX[name]!r} but the "
                f"sandbox expects {language.suffix!r}")

    def test_the_default_is_a_supported_language(self):
        self.assertIn(server_languages.DEFAULT, server_languages.SUPPORTED)

    def test_the_default_is_the_one_the_database_assumes(self):
        """The migration's DEFAULT 'python' and this module must agree, or a
        row written by the migration would name a language the server rejects."""
        self.assertEqual(server_languages.DEFAULT, "python")


class TestCompileCommands(unittest.TestCase):
    """Every language's command must actually work, not merely exist.

    The C entry shipped with `-lm` *before* the source for one revision, which
    fails to link `sqrt` -- and nothing caught it until a real C program was
    run. These are the assertions that would have.
    """

    def setUp(self):
        try:
            self.table = judge_loader.languages()
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))

    def test_a_compiled_language_puts_link_args_after_the_source(self):
        """Linker libraries follow the object that needs them.

        `runner.py` builds `<compiler> ... -o <out> <source> [link-args]`, so a
        library that must come last goes after `--`.
        """
        for name, language in self.table.LANGUAGES.items():
            command = language.command()
            if "--" not in command:
                continue
            split = command.index("--")
            trailing = command[split + 1:]
            self.assertTrue(trailing, f"{name}: `--` with nothing after it")
            for flag in trailing:
                self.assertTrue(flag.startswith("-"),
                                f"{name}: {flag!r} after `--` is not a flag")

    def test_every_compiled_language_names_a_real_compiler(self):
        for name, language in self.table.LANGUAGES.items():
            command = language.command()
            if "runner.py" not in command:
                continue                    # interpreted, no compiler
            compiler = command[command.index("runner.py") + 3]
            self.assertIn(compiler, ("gcc", "g++"),
                          f"{name}: unexpected compiler {compiler!r}")

    def test_the_runner_understands_the_separator(self):
        runner = self.table.RUNNER_SOURCE
        self.assertIn('"--"', runner,
                      "the runner must split on `--`, or link args end up "
                      "before the source")
        self.assertIn("*link_args", runner)

    def test_the_memory_ceilings_match_checkpack(self):
        """The same cross-repository number, in a third place.

        `languages.py` raises a compiled player to 512; `checkpack` has to
        check the budget against that number but cannot import the sandbox.
        The two are kept in step by a comment on each side and this test --
        a silent drift makes `--check-pack` pass a pack that OOMs in
        production, which is exactly what M3 was.
        """
        from heurena_server.core import checkpack

        for name, language in self.table.LANGUAGES.items():
            base = {"memMb": 1}             # the smallest a pack could declare
            raised = language.limits(base)["memMb"]
            if raised <= base["memMb"]:
                self.assertNotIn(
                    name, checkpack.DEFAULT_LANGUAGE_MEM_MB,
                    f"{name} does not raise the ceiling, but checkpack has a "
                    f"default for it")
                continue
            self.assertEqual(
                checkpack.DEFAULT_LANGUAGE_MEM_MB.get(name), raised,
                f"{name}: the sandbox raises a player to {raised} MB but "
                f"checkpack's default is "
                f"{checkpack.DEFAULT_LANGUAGE_MEM_MB.get(name)!r}; the budget "
                f"check would use the wrong number")


class TestValidation(unittest.TestCase):
    def test_none_means_python(self):
        """The pre-v9 contract: a client that sends no language is Python."""
        self.assertEqual(server_languages.validate(None), "python")

    def test_a_known_language_passes_through(self):
        self.assertEqual(server_languages.validate("cpp"), "cpp")

    def test_an_unknown_language_is_a_400(self):
        from heurena_server.core.errors import ApiError
        with self.assertRaises(ApiError) as caught:
            server_languages.validate("rust")
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.code, "unknown_language")

    def test_a_non_string_is_a_400(self):
        from heurena_server.core.errors import ApiError
        with self.assertRaises(ApiError) as caught:
            server_languages.validate(7)
        self.assertEqual(caught.exception.status, 400)


class TestFilenames(unittest.TestCase):
    def test_a_python_player_is_named_dot_py(self):
        from heurena_server.versus.advance import _player_filename
        self.assertEqual(_player_filename("a", "python"), "player_a.py")

    def test_a_cpp_player_is_named_dot_cpp(self):
        from heurena_server.versus.advance import _player_filename
        self.assertEqual(_player_filename("b", "cpp"), "player_b.cpp")

    def test_an_unknown_language_raises_rather_than_guessing(self):
        """A wrong suffix runs the file through the wrong interpreter, and the
        player gets a page of syntax errors about the wrong language."""
        from heurena_server.versus.advance import _player_filename
        with self.assertRaises(KeyError):
            _player_filename("a", "rust")


if __name__ == "__main__":
    unittest.main()