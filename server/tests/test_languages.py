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
        """The server names the dispatch file; the driver names the source file.

        These are two different names and they are allowed to be. What must
        not drift is the *language set*: the server writes `player_a.cpp` and
        the driver writes `main.cpp`, and both have to agree that `cpp` is a
        thing that exists. See `test_the_supported_sets_are_identical`.
        """
        for name in self.sandbox.LANGUAGES:
            self.assertIn(name, SUFFIX,
                          f"{name}: the sandbox runs it but the server has no "
                          f"dispatch suffix for it")
            # A driver-side source name is for the sandbox's directory, not
            # for the wire; check only that it is a plain file name.
            self.assertNotIn("/", self.sandbox.LANGUAGES[name].source_name)

    def test_the_default_is_a_supported_language(self):
        self.assertIn(server_languages.DEFAULT, server_languages.SUPPORTED)

    def test_the_default_is_the_one_the_database_assumes(self):
        """The migration's DEFAULT 'python' and this module must agree, or a
        row written by the migration would name a language the server rejects."""
        self.assertEqual(server_languages.DEFAULT, "python")


class TestBuildCommands(unittest.TestCase):
    """Every language's build must actually work, not merely exist.

    The C entry shipped with `-lm` *before* the source for one revision, which
    fails to link `sqrt` -- and nothing caught it until a real C program was
    run. These are the assertions that would have.

    **Rewritten for the isolate migration.** The old table handed a pack a
    `command()` that named `runner.py` and split its arguments on `--`. Both
    are gone: the driver builds and runs in two separate `isolate --run`
    phases, so a language now exposes `build(out)` and `run()`. The invariants
    below are the same ones, restated against the new shape.
    """

    def setUp(self):
        try:
            self.table = judge_loader.languages()
        except unittest.SkipTest as exc:
            self.skipTest(str(exc))

    def test_a_link_argument_comes_after_the_source(self):
        """Linker libraries follow the object that needs them.

        `gcc -lm main.c` fails to link `sqrt`; `gcc main.c -o prog -lm` works.
        That ordering was the bug this test was born from, and it survives the
        rewrite as a positional claim about the real argv.
        """
        for name, language in self.table.LANGUAGES.items():
            if language.build is None:
                continue                    # interpreted: nothing to link
            argv = language.build("prog")
            source_at = next(
                (i for i, part in enumerate(argv)
                 if part.endswith((".c", ".cpp", ".cc"))), None)
            self.assertIsNotNone(source_at, f"{name}: no source in {argv!r}")
            for i, part in enumerate(argv):
                if part in ("-lm", "-lpthread", "-ldl"):
                    self.assertGreater(
                        i, source_at,
                        f"{name}: {part} comes before the source in {argv!r}; "
                        f"the linker will not resolve it")

    def test_every_compiled_language_names_a_real_compiler(self):
        """An absolute path, because isolate does `execve` without `PATH`."""
        for name, language in self.table.LANGUAGES.items():
            if language.build is None:
                continue
            compiler = language.build("prog")[0]
            self.assertTrue(
                compiler.startswith("/"),
                f"{name}: {compiler!r} is not an absolute path; isolate does "
                f"not search PATH, so a bare name cannot start")
            self.assertIn(
                compiler.rsplit("/", 1)[-1], ("gcc", "g++", "clang", "clang++"),
                f"{name}: unexpected compiler {compiler!r}")

    def test_every_run_command_is_an_absolute_path(self):
        """Same reason as the compiler: no PATH lookup inside a box."""
        for name, language in self.table.LANGUAGES.items():
            argv = language.run()
            self.assertTrue(argv, f"{name}: empty run command")
            first = argv[0]
            self.assertTrue(
                first.startswith("/") or first.startswith("./"),
                f"{name}: {first!r} is neither absolute nor a local artifact; "
                f"isolate cannot resolve it without PATH")

    def test_a_compiled_language_builds_to_the_name_it_is_asked_for(self):
        """The driver picks a staging name, then renames on success.

        A compiler must not be assumed to write to the artifact name itself:
        the driver's second check is that the artifact exists.
        """
        for name, language in self.table.LANGUAGES.items():
            if language.build is None:
                continue
            argv = language.build("staging.tmp")
            self.assertIn("staging.tmp", argv,
                          f"{name}: the requested output name is not in "
                          f"{argv!r}")

    def test_the_memory_ceilings_match_checkpack(self):
        """**Obsolete since the isolate migration, and kept as a tombstone.**

        This test existed because `checkpack` had its own copy of the sandbox's
        per-language memory ceiling (`DEFAULT_LANGUAGE_MEM_MB`). With
        `playerMemMb` in `meta.json` there is one number per pack and no
        per-language adjustment left to compare: the driver applies
        `limits.playerMemMb` to every player's box, whatever it is written in.

        It now asserts the absence, so the old mechanism cannot come back by
        accident -- a pack's `playerMemMb` **is** the box's limit.
        """
        from heurena_server.core import checkpack

        self.assertFalse(
            hasattr(checkpack, "DEFAULT_LANGUAGE_MEM_MB"),
            "checkpack must not carry a per-language memory table any more: "
            "meta.json's limits.playerMemMb is the only per-player number")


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