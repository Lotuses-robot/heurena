"""Shim edge cases: the paths the end-to-end run does not reach.

    sudo python3 -m unittest tests.test_shim -v

run_shim_e2e.py covers the happy path and the four failures a caller is
likely to hit. This file goes after the rest: malformed specs, impossible
commands, and the one bug that could actually hurt -- the shim blocking
forever on a pipe the caller never closes, as root, before it joins any
cgroup.

Each test starts a real shim and reads the real error fd. Nothing is stubbed.
"""

import json
import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unisolate import config, cgroup  # noqa: E402

UID = GID = 60001


def clean_leaves(prefix="shimtest-"):
    if not os.path.isdir(config.CGROUP_ROOT):
        return
    for name in os.listdir(config.CGROUP_ROOT):
        if name.startswith(prefix):
            leaf = os.path.join(config.CGROUP_ROOT, name)
            cgroup.kill(leaf)
            cgroup.remove(leaf)


def run_shim(payload, command=("python3", "-c", "pass"), *, cgroup_dir=None,
             uid=UID, gid=GID, write_payload=True, close_write=True,
             timeout=40):
    """Start a real shim and return (rc, stdout, stderr, error-fd JSON or None).

    payload is bytes or str and goes through the spec pipe. write_payload=False
    closes the pipe without writing anything; close_write=False leaves it open
    to simulate a caller that died before sending.
    """
    cgroup.ensure_root()
    leaf = cgroup.create_leaf(config.CGROUP_ROOT, "shimtest-x")
    spec_r, spec_w = os.pipe()
    err_r, err_w = os.pipe()
    proc = subprocess.Popen(
        [sys.executable, "-S", "-B", config.SHIM_PATH,
         str(spec_r), str(err_w), str(uid), str(gid), cgroup_dir or leaf, "--"] + list(command),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        pass_fds=(spec_r, err_w), close_fds=True)
    os.close(spec_r)
    os.close(err_w)

    if write_payload:
        data = payload if isinstance(payload, bytes) else payload.encode()
        os.write(spec_w, data)
    if close_write:
        os.close(spec_w)

    try:
        raw = os.read(err_r, 65536)
    finally:
        os.close(err_r)

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        cgroup.kill(leaf)
        proc.kill()
        out, err = proc.communicate()

    if not close_write:
        os.close(spec_w)
    cgroup.kill(leaf)
    cgroup.remove(leaf)

    return proc.returncode, out, err, (json.loads(raw) if raw.strip() else None)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class ShimTest(unittest.TestCase):
    def setUp(self):
        clean_leaves()

    def tearDown(self):
        clean_leaves()

    def good_spec(self, files=None, **extra):
        spec = {"files": files if files is not None else {"m.py": "print(1)\n"},
                "workDir": config.WORK_DIR}
        spec.update(extra)
        return json.dumps(spec)


class TestSpecValidation(ShimTest):
    """A malformed spec must be named, not reported as an internal crash."""

    def test_not_json(self):
        rc, _, _, e = run_shim(b"not json at all")
        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "read-spec")
        self.assertIn("not valid JSON", e["detail"])

    def test_empty(self):
        rc, _, _, e = run_shim(b"", write_payload=False)
        self.assertEqual(e["step"], "read-spec")
        self.assertIn("without any data", e["detail"])

    def test_json_but_not_an_object(self):
        rc, _, _, e = run_shim(b"[1,2,3]")
        self.assertEqual(e["step"], "validate-spec")
        self.assertIn("must be a JSON object, got list", e["detail"])

    def test_files_is_not_an_object(self):
        rc, _, _, e = run_shim(b'{"files": ["a.py"]}')
        self.assertEqual(e["step"], "validate-spec")
        self.assertIn("files must be an object", e["detail"])

    def test_file_content_is_not_a_string(self):
        rc, _, _, e = run_shim(b'{"files": {"a.py": 123}}')
        self.assertEqual(e["step"], "validate-spec")
        self.assertIn("must be a string, got int", e["detail"])

    def test_work_dir_is_not_a_string(self):
        rc, _, _, e = run_shim(b'{"files": {}, "workDir": 5}')
        self.assertEqual(e["step"], "validate-spec")
        self.assertIn("workDir must be a string", e["detail"])

    def test_minimal_spec_is_accepted(self):
        """files and workDir both default; an empty object is legal."""
        rc, out, _, e = run_shim(b"{}")
        self.assertEqual(rc, 0, e)


class TestCommandResolution(ShimTest):
    def test_bare_name_found_in_fixed_path(self):
        rc, out, _, _ = run_shim(self.good_spec(), ["python3", "-c", "print('ok')"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), b"ok")

    def test_bare_name_missing(self):
        rc, _, _, e = run_shim(self.good_spec(), ["definitely-not-a-program"])
        self.assertEqual(e["step"], "resolve-command")
        self.assertIn("not found in", e["detail"])

    def test_no_path_search_outside_fixed_path(self):
        """A program the CALLER can see but the child cannot is not runnable."""
        with open("/root/shimtest-prog", "w") as f:
            f.write("#!/bin/sh\necho hi\n")
        os.chmod("/root/shimtest-prog", 0o755)
        try:
            rc, _, _, e = run_shim(self.good_spec(), ["shimtest-prog"])
            self.assertEqual(e["step"], "resolve-command")
        finally:
            os.remove("/root/shimtest-prog")

    def test_absolute_path_that_does_not_exist(self):
        rc, _, _, e = run_shim(self.good_spec(), ["/work/nope"])
        self.assertEqual(e["step"], "resolve-command")
        self.assertIn("no such file", e["detail"])

    def test_absolute_path_is_a_directory(self):
        rc, _, _, e = run_shim(self.good_spec(), ["/work"])
        self.assertEqual(e["step"], "resolve-command")
        self.assertIn("is a directory", e["detail"])

    def test_code_file_is_not_executable_and_says_why(self):
        """0444 is correct for a file an interpreter reads; the message must
        explain the distinction rather than just say 'permission denied'."""
        rc, _, _, e = run_shim(self.good_spec(), ["/work/m.py"])
        self.assertEqual(e["step"], "resolve-command")
        self.assertIn("not executable", e["detail"])
        self.assertIn("0444", e["detail"])

    def test_exec_format_error_is_reported(self):
        """Passes resolution (it IS executable) and fails at execve."""
        with open("/usr/local/bin/shimtest-badfmt", "w") as f:
            f.write("not an executable format\n")
        os.chmod("/usr/local/bin/shimtest-badfmt", 0o755)
        try:
            rc, _, _, e = run_shim(self.good_spec(), ["shimtest-badfmt"])
            self.assertEqual(e["step"], "exec")
            self.assertIn("Exec format", e["detail"])
        finally:
            os.remove("/usr/local/bin/shimtest-badfmt")


class TestFileNames(ShimTest):
    def test_flat_names_are_accepted(self):
        for name in ("ok.py", "a-b_c.py", "dot.name", "= odd"):
            with self.subTest(name=name):
                rc, _, _, e = run_shim(self.good_spec({name: "x = 1\n"}))
                self.assertEqual(rc, 0, e)

    def test_traversal_is_refused(self):
        for name in ("a/b.py", "..", "."):
            with self.subTest(name=name):
                rc, _, _, e = run_shim(self.good_spec({name: "x = 1\n"}))
                self.assertEqual(e["step"], "write-files")
                self.assertIn("bad file name", e["detail"])


class TestContent(ShimTest):
    def test_empty_file(self):
        rc, _, _, e = run_shim(self.good_spec({"empty.py": ""}),
                               ["python3", "-u", "-I", "empty.py"])
        self.assertEqual(rc, 0, e)

    def test_utf8_source_and_output(self):
        rc, out, _, e = run_shim(self.good_spec({"u.py": "# 中文\nprint('中文输出')\n"}),
                                 ["python3", "-u", "-I", "u.py"])
        self.assertEqual(rc, 0, e)
        self.assertEqual(out.decode().strip(), "中文输出")

    def test_large_spec_arrives_intact(self):
        """Twelve hundred kilobytes, so the pipe hands it over in several reads."""
        body = "x = 1\n" * 200_000
        rc, _, _, e = run_shim(self.good_spec({"big.py": body}),
                               ["python3", "-u", "-I", "big.py"])
        self.assertEqual(rc, 0, e)


class TestSetupFailures(ShimTest):
    def test_work_dir_must_be_an_absolute_path(self):
        rc, _, _, e = run_shim(self.good_spec(workDir="relative/path"))
        self.assertEqual(e["step"], "validate-spec")
        self.assertIn("absolute", e["detail"])

    def test_work_dir_root_is_refused(self):
        """Mounting a tmpfs over / replaces the whole filesystem view.

        It happened to "work" once because the command had already been
        resolved to an absolute path, which is luck rather than correctness.
        """
        rc, _, _, e = run_shim(self.good_spec(workDir="/"))
        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "validate-spec")

    def test_work_dir_traversal_is_refused(self):
        rc, _, _, e = run_shim(self.good_spec(workDir="/work/../etc"))
        self.assertEqual(e["step"], "validate-spec")

    def test_empty_command_name(self):
        rc, _, _, e = run_shim(self.good_spec(), [""])
        self.assertEqual(e["step"], "resolve-command")
        self.assertIn("empty command name", e["detail"])

    def test_negative_uid_is_refused_as_an_argument_error(self):
        """setuid(-1) fails deep in step 6 and reads like a system fault."""
        rc, _, _, e = run_shim(self.good_spec(), uid=-1, gid=-1)
        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "validate")
        self.assertIn("positive", e["detail"])

    def test_cgroup_dir_missing_fails_after_the_mounts(self):
        """Steps 1-4 have already run when step 5 fails; the child never starts."""
        rc, out, _, e = run_shim(self.good_spec(),
                                 ["python3", "-c", "print('never')"],
                                 cgroup_dir="/sys/fs/cgroup/unisolate/nonexistent")
        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "cgroup")
        self.assertEqual(out.strip(), b"")

    def test_work_dir_missing(self):
        rc, _, _, e = run_shim(self.good_spec(workDir="/no/such/dir"))
        self.assertEqual(e["step"], "mount-work")
        self.assertIn("does not exist", e["detail"])

    def test_uid_zero_is_refused(self):
        rc, out, _, e = run_shim(self.good_spec(), uid=0, gid=0)
        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "validate")
        self.assertEqual(out.strip(), b"")

    def test_gid_zero_is_refused(self):
        rc, _, _, e = run_shim(self.good_spec(), uid=UID, gid=0)
        self.assertEqual(e["step"], "validate")

    def test_argv_without_separator(self):
        p = subprocess.run([sys.executable, "-S", "-B", config.SHIM_PATH,
                            "1", "2", "3", "4"],
                           capture_output=True, timeout=20)
        self.assertEqual(p.returncode, config.EXIT_SETUP_FAILED)
        self.assertIn(b"bad argv", p.stderr)

    def test_argv_with_empty_command(self):
        p = subprocess.run([sys.executable, "-S", "-B", config.SHIM_PATH,
                            "1", "2", "3", "4", "5", "--"],
                           capture_output=True, timeout=20)
        self.assertEqual(p.returncode, config.EXIT_SETUP_FAILED)
        self.assertIn(b"empty command", p.stderr)


class TestNoRootHang(ShimTest):
    """The shim runs as root and, before step 5, in no cgroup.

    Nothing can kill it, so it must not be able to wait forever.
    """

    def test_a_caller_that_never_sends_is_not_waited_on_indefinitely(self):
        started = time.monotonic()
        rc, _, _, e = run_shim(b"", write_payload=False, close_write=False, timeout=60)
        elapsed = time.monotonic() - started

        self.assertEqual(rc, config.EXIT_SETUP_FAILED)
        self.assertEqual(e["step"], "read-spec")
        self.assertIn("no spec data", e["detail"])
        self.assertLess(elapsed, config_ceiling(),
                        f"shim took {elapsed:.1f}s to give up")

    def test_a_slow_but_alive_writer_keeps_the_clock_resetting(self):
        """The timeout is idle, not total: dribbling data must not trip it."""
        cgroup.ensure_root()
        leaf = cgroup.create_leaf(config.CGROUP_ROOT, "shimtest-slow")
        spec_r, spec_w = os.pipe()
        err_r, err_w = os.pipe()
        proc = subprocess.Popen(
            [sys.executable, "-S", "-B", config.SHIM_PATH,
             str(spec_r), str(err_w), str(UID), str(GID), leaf, "--",
             "python3", "-c", "print('done')"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            pass_fds=(spec_r, err_w), close_fds=True)
        os.close(spec_r)
        os.close(err_w)

        payload = json.dumps({"files": {"m.py": "print('done')\n"},
                              "workDir": config.WORK_DIR}).encode()
        try:
            # Five chunks, 1 s apart: total 5 s, well inside the idle timeout
            # but longer than the old per-read budget would have allowed if it
            # had been a total timeout.
            step = max(1, len(payload) // 5)
            for i in range(0, len(payload), step):
                os.write(spec_w, payload[i:i + step])
                time.sleep(1.0)
            os.close(spec_w)
            out, err = proc.communicate(timeout=60)
            raw = os.read(err_r, 65536)
        finally:
            os.close(err_r)
            cgroup.kill(leaf)
            cgroup.remove(leaf)
            if proc.poll() is None:
                proc.kill()

        self.assertEqual(proc.returncode, 0, raw)
        self.assertEqual(out.strip(), b"done")


def config_ceiling():
    """A little over the shim's own idle timeout, so the test is not the clock."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("shim_probe", config.SHIM_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SPEC_IDLE_TIMEOUT_S + 10


if __name__ == "__main__":
    unittest.main()