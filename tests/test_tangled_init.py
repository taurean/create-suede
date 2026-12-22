"""`suede init` on a project that is on Tangled."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from suede import cli, gate, host_choice, lib
from tests.tangled import git

TEMPLATES = os.path.join(lib.SOURCE_ROOT, "templates")


class InitTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = os.path.join(os.path.realpath(temp.name), "pantry")
        git(temp.name, "init", "-q", "-b", "main", self.root)

    def init(self, **chosen):
        said = io.StringIO()
        flags = dict({"cloud": False, "keep_existing": False, "hooks_only": False}, **chosen)
        with mock.patch.object(cli, "register_project"), contextlib.redirect_stdout(said):
            cli.cmd_init(types.SimpleNamespace(path=self.root, **flags))
        return said.getvalue()

    def read(self, *path):
        return lib.read_if_there(os.path.join(self.root, *path))

    def write(self, name, text):
        with open(os.path.join(self.root, name), "w") as handle:
            handle.write(text)

    def test_a_project_without_a_remote_starts_on_tangled(self):
        before = self.read(".git", "config")
        said = self.init()
        self.assertEqual(json.loads(self.read("suede.json"))["host"], "tangled")
        self.assertTrue(host_choice.is_tangled(self.root))
        self.assertIn("5 minutes", said)
        self.assertIn(".suede/setup.sh", said)
        self.assertIsNotNone(self.read(".tangled", "workflows", "suede-ci.yml"))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".github")))
        self.assertEqual(self.read(".git", "config"), before)

    def test_a_project_with_a_remote_follows_it_and_its_suede_json_does_not_say_so(self):
        for address, folder in (("git@github.com:o/pantry.git", ".github"), ("https://gitlab.com/o/pantry", ".github"),
                                ("git@tangled.org:ada.example/pantry", ".tangled"),
                                ("https://tangled.org/ada.example/pantry", ".tangled")):
            with self.subTest(address=address):
                self.setUp()
                git(self.root, "remote", "add", "origin", address)
                self.init()
                self.assertNotIn("host", json.loads(self.read("suede.json")))
                self.assertIsNotNone(self.read(folder, "workflows", "suede-ci.yml"))

    def test_a_knot_of_ones_own_is_tangled_when_suede_json_says_so(self):
        git(self.root, "remote", "add", "origin", "git@knot.example:ada.example/pantry")
        self.write("suede.json", '{"project": "pantry", "host": "tangled", "protected_branches": ["trunk"]}')
        self.init()
        self.assertIn('branch: "trunk"\n', self.read(".tangled", "workflows", "suede-ci.yml"))

    def test_cloud_sessions_are_refused_before_anything_is_written(self):
        with self.assertRaisesRegex(SystemExit, "--cloud is for GitHub projects"):
            self.init(cloud=True)
        self.assertEqual(os.listdir(self.root), [".git"])

    def test_a_host_that_there_is_not_is_refused(self):
        self.write("suede.json", '{"host": "gitlab"}')
        with self.assertRaisesRegex(SystemExit, "'gitlab', and can be 'github' or 'tangled'"):
            self.init()

    def test_a_change_to_ci_is_sensitive_on_either_host(self):
        for path in (".tangled/workflows/suede-ci.yml", ".github/workflows/suede-ci.yml"):
            self.assertEqual(gate.tier_floor([path], {}), gate.SENSITIVE)


class PushHookTest(unittest.TestCase):
    """The hook lets the first push of a new base branch through, however long the repository's hashes are."""

    def test_only_a_base_that_origin_has_is_blocked(self):
        for length in (40, 64):
            for held, allowed in (("0" * length, True), ("a0" * (length // 2), False)):
                pushed = "refs/heads/main %s refs/heads/main %s\n" % ("b" * length, held)
                hook = subprocess.run(["sh", os.path.join(TEMPLATES, "pre-push")], input=pushed, cwd=TEMPLATES,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
                self.assertEqual(hook.returncode == 0, allowed, (length, held, hook.stderr))


if __name__ == "__main__":
    unittest.main()
