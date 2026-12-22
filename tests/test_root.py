"""`suede --root <dir>`: a folder stands in for the disk."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from suede import lib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def refusal(function, *args):
    try:
        function(*args)
    except SystemExit as stopped:
        return str(stopped.code)
    return ""


class ScratchRootTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.disk = os.path.join(self.tmp, "disk")

    def test_a_new_or_an_empty_folder_becomes_a_disk_and_can_be_used_again(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for folder in (self.disk, empty):
            self.assertEqual(lib.scratch_root(folder), folder)
            open(os.path.join(folder, "home", "notes.txt"), "w").close()
            self.assertEqual(lib.scratch_root(folder), folder)
            self.assertEqual(os.listdir(os.path.join(folder, "home")), ["notes.txt"])

    def test_the_real_disk_is_refused_by_any_name(self):
        link = os.path.join(self.tmp, "link")
        os.symlink("/", link)
        for name in ("/", "//", "/usr/..", link):
            self.assertIn("a folder that stands in for the disk", refusal(lib.scratch_root, name), name)

    def test_a_missing_name_is_refused(self):
        self.assertIn("an empty name", refusal(lib.enter_root, ["--root"]))
        self.assertIn("an empty name", refusal(lib.enter_root, ["--root", "", "update"]))

    def test_a_sign_in_does_not_reach_a_scratch_disk(self):
        tokens = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
                  "TANGLED_STATE_DIR", "TANGLED_USER", "TANGLED_PASSWORD")
        program = "import os, sys; from suede import lib; lib.enter_root(sys.argv[1:]); print(sorted(os.environ))"
        for root, kept in (["--root", self.disk], []), ([], list(tokens)):
            said = subprocess.run([sys.executable, "-c", program] + root, stdout=subprocess.PIPE, universal_newlines=True,
                                  env=dict(os.environ, PYTHONPATH=lib.SCRIPTS, **dict.fromkeys(tokens, "made-up"))).stdout
            self.assertEqual([name for name in tokens if "'%s'" % name in said], kept)

    def test_a_folder_that_holds_someones_files_is_refused_and_untouched(self):
        project = os.path.join(self.tmp, "project")
        os.mkdir(project)
        open(os.path.join(project, "package.json"), "w").close()
        for name in (project, os.path.join(project, "package.json")):
            self.assertIn("Nothing was changed", refusal(lib.scratch_root, name))
        self.assertEqual(os.listdir(project), ["package.json"])


class LockedCopyRootTest(unittest.TestCase):
    def test_it_acts_only_where_it_lies(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        locked_copy, other = os.path.join(tmp.name, "usr/local/suede"), os.path.join(tmp.name, "other")
        shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(locked_copy, "bin"))
        shutil.copytree(os.path.join(ROOT, "plugin", "scripts"), os.path.join(locked_copy, "scripts"))
        proc = subprocess.run([sys.executable, os.path.join(locked_copy, "bin/suede"), "--root", other, "doctor"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertIn("acts only where it lies", proc.stdout)
        self.assertEqual((proc.returncode, os.path.exists(other)), (1, False))


if __name__ == "__main__":
    unittest.main()
