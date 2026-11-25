"""Resource files: a list, then one file at a time.

The original endpoint returned every resource's content in one response. That
is fine for a pack with a template and a helper, and wasteful for anything
larger -- and it means the browser holds every file whether the reader opens
it or not. Splitting the list from the content also makes the permission check
per file, which matters because the same directory holds the judge and the
statement, neither of which is a resource.
"""

import os
import sqlite3
import unittest

from heurena_server.core import db, packs
from heurena_server.core.api import configure, get_resource, get_resources
from heurena_server.core.errors import ApiError
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA

NOW = "2026-11-19T12:00:00Z"


class ResourcesCase(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.pack = os.path.join(self.root, "demo")
        os.makedirs(self.pack)

        self.write("meta.json", """{
          "title": "Demo", "kind": "versus",
          "statement": "statement.md", "judge": "judge.py",
          "startsAt": "2026-01-01T00:00:00Z", "endsAt": "2027-01-01T00:00:00Z",
          "estimatedDurationMs": 60000,
          "limits": {"cpuMs": 10000, "wallMs": 60000,
                     "playerMemMb": 512, "procLimit": 8},
          "resources": ["template.py", "helper.py"]
        }""")
        self.write("statement.md", "# Demo\n")
        self.write("judge.py", "print('judge')\n")
        self.write("template.py", "print('template')\n")
        self.write("helper.py", "print('helper')\n")
        self.write("secret.txt", "not a resource\n")

        configure(problems_dir=self.root)

        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        db.create_schema(self.conn, (CORE_SCHEMA,))
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('demo','Demo','versus',"
            " 'statement.md','judge.py','2026-01-01T00:00:00Z',"
            " '2027-01-01T00:00:00Z',60000,512,'fp',?)", (NOW,))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def write(self, name, content):
        with open(os.path.join(self.pack, name), "w", encoding="utf-8") as f:
            f.write(content)


class TestTheList(ResourcesCase):
    def test_it_names_the_resources(self):
        result = get_resources(self.cur, problem_id="demo")
        self.assertEqual([f["name"] for f in result["files"]],
                         ["template.py", "helper.py"])

    def test_it_carries_a_size_so_the_list_is_useful_on_its_own(self):
        result = get_resources(self.cur, problem_id="demo")
        self.assertEqual(result["files"][0]["sizeBytes"],
                         len("print('template')\n"))

    def test_it_does_not_carry_content(self):
        """The point of the split: the list is cheap."""
        result = get_resources(self.cur, problem_id="demo")
        for entry in result["files"]:
            self.assertNotIn("content", entry)

    def test_the_judge_and_statement_are_not_listed(self):
        result = get_resources(self.cur, problem_id="demo")
        names = {f["name"] for f in result["files"]}
        self.assertNotIn("judge.py", names)
        self.assertNotIn("statement.md", names)
        self.assertNotIn("meta.json", names)

    def test_a_missing_problem_is_a_404(self):
        with self.assertRaises(ApiError) as caught:
            get_resources(self.cur, problem_id="ghost")
        self.assertEqual(caught.exception.code, "problem_not_found")


class TestOneFile(ResourcesCase):
    def test_it_returns_the_content(self):
        result = get_resource(self.cur, problem_id="demo", name="template.py")
        self.assertEqual(result["name"], "template.py")
        self.assertEqual(result["content"], "print('template')\n")
        self.assertEqual(result["sizeBytes"], len("print('template')\n"))

    def test_the_second_resource_works_too(self):
        result = get_resource(self.cur, problem_id="demo", name="helper.py")
        self.assertEqual(result["content"], "print('helper')\n")

    def test_a_file_that_is_not_a_resource_is_a_404(self):
        """The judge lives in the same directory and is not readable."""
        with self.assertRaises(ApiError) as caught:
            get_resource(self.cur, problem_id="demo", name="judge.py")
        self.assertEqual(caught.exception.code, "resource_not_found")

    def test_a_file_that_exists_but_is_not_listed_is_a_404(self):
        with self.assertRaises(ApiError) as caught:
            get_resource(self.cur, problem_id="demo", name="secret.txt")
        self.assertEqual(caught.exception.code, "resource_not_found")

    def test_a_traversal_attempt_is_a_404(self):
        for name in ("../meta.json", "..%2Fmeta.json", "..", ".", ""):
            with self.subTest(name=name):
                with self.assertRaises(ApiError) as caught:
                    get_resource(self.cur, problem_id="demo", name=name)
                self.assertEqual(caught.exception.code, "resource_not_found")

    def test_a_missing_problem_is_a_404(self):
        with self.assertRaises(ApiError) as caught:
            get_resource(self.cur, problem_id="ghost", name="template.py")
        self.assertEqual(caught.exception.code, "problem_not_found")


if __name__ == "__main__":
    unittest.main()