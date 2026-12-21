import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import copies

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(".suede", "carry-over.py")
CARRIED_FROM = os.path.join(".suede", "carried-from")
NAMES = "harbour-log=field-notes\nharbour=meadow\n"
HOME = {
    "templates/pre-push": "#!/bin/sh\n",
    "plugin/scripts/cli.py": "# used by harbour-log\n",
    "plugin/scripts/suede/guard.py": "# the harbour guard\n",
    "tests/test_update.py": "# updates from a checkout\n",
    "policy/tiers.md": "Ask the harbour master.\n",
    "machine/user-claude.md": "I will not remember it.\n",
    "IMPOSSIBLE.md": "Nothing yet.\n",
    "CLAUDE.md": "orchestrator rules\n",
    "docs/how.html": "<p>how</p>\n",
}


def write(root, path, text):
    full = os.path.join(root, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as handle:
        handle.write(text)


def git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), cwd=root, check=True)


def commit(root):
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "work")


def merge(home):
    """Commits what lies in the suede-home checkout, as if it had merged on GitHub and been fetched."""
    commit(home)
    git(home, "update-ref", "refs/remotes/origin/main", "HEAD")


def head(root):
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, universal_newlines=True).strip()


def build(base):
    """A suede-home checkout, and a project that has just carried it over."""
    home, project = os.path.join(base, "home"), os.path.join(base, "project")
    for root in (home, project):
        git(base, "init", "--quiet", "--initial-branch=main", root)
    for path, text in HOME.items():
        write(home, path, text)
    os.chmod(os.path.join(home, "templates", "pre-push"), 0o755)
    merge(home)
    write(base, "names.txt", NAMES)
    write(project, "machine/user-claude.md", "State the position.\n")
    write(project, "plugin/scripts/suede/guard.py", "# the guard of the package\n")
    write(project, "plugin/scripts/suede/installation.py", "# only here\n")
    write(project, "templates/at-home/suede.md", "neutral orchestrator rules\n")
    write(project, CARRIED_FROM, head(home) + "\n")
    shutil.copy(os.path.join(ROOT, SCRIPT), os.path.join(project, SCRIPT))
    carry_over(base)
    commit(project)


def carry_over(base, *options, names="names.txt"):
    return subprocess.run(
        [sys.executable, os.path.join(base, "project", SCRIPT), os.path.join(base, "home"),
         "--names", os.path.join(base, names)] + list(options),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


class CarryOverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        copies.built(build)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = os.path.realpath(scratch.name)
        copies.copy_into(self.base, build)
        self.home, self.project = os.path.join(self.base, "home"), os.path.join(self.base, "project")

    def here(self, path):
        with open(os.path.join(self.project, path)) as handle:
            return handle.read()

    def files_here(self):
        return sorted(os.path.relpath(os.path.join(folder, name), self.project)
                      for folder, folders, files in os.walk(self.project) for name in files
                      if ".git" not in folder.split(os.sep))

    def assert_check(self, *named):
        """`--check` names exactly these paths and exits 1, or names none and exits 0."""
        before = self.files_here()
        proc = carry_over(self.base, "--check")
        self.assertEqual(proc.stdout.splitlines()[:-1], list(named))
        self.assertEqual(proc.returncode, 1 if named else 0, proc.stderr)
        self.assertEqual(self.files_here(), before)

    def test_the_copy_holds_suedes_own_files_with_names_replaced_in_order(self):
        self.assertEqual(self.files_here(), [
            CARRIED_FROM, SCRIPT, "IMPOSSIBLE.md", "machine/user-claude.md", "plugin/scripts/cli.py",
            "plugin/scripts/suede/guard.py", "plugin/scripts/suede/installation.py", "policy/tiers.md", "templates/at-home/suede.md",
            "templates/pre-push"])
        self.assertEqual(self.here("plugin/scripts/cli.py"), "# used by field-notes\n")
        self.assertEqual(self.here("policy/tiers.md"), "Ask the meadow master.\n")
        self.assertTrue(os.access(os.path.join(self.project, "templates", "pre-push"), os.X_OK))
        self.assert_check()

    def test_the_owners_personal_text_is_neither_copied_nor_reported(self):
        self.assertEqual(self.here("machine/user-claude.md"), "State the position.\n")

    def test_a_fix_merged_in_suede_home_is_named_until_it_is_carried_over(self):
        write(self.home, "policy/tiers.md", "Ask the harbour master twice.\n")
        merge(self.home)
        self.assert_check("differs  policy/tiers.md")
        self.assertEqual(self.here("policy/tiers.md"), "Ask the meadow master.\n")
        self.assertEqual(carry_over(self.base).returncode, 0)
        self.assertEqual(self.here("policy/tiers.md"), "Ask the meadow master twice.\n")
        self.assert_check()

    def test_the_instructions_are_named_when_the_file_they_were_made_from_changes(self):
        write(self.home, "CLAUDE.md", "better orchestrator rules\n")
        merge(self.home)
        self.assert_check("by hand  templates/at-home/suede.md")
        carry_over(self.base)
        self.assertEqual(self.here("templates/at-home/suede.md"), "neutral orchestrator rules\n")
        self.assert_check()

    def test_a_file_added_or_deleted_in_suede_home_is_named_until_it_is_carried_over(self):
        write(self.home, "templates/harbour.md", "new\n")
        os.remove(os.path.join(self.home, "IMPOSSIBLE.md"))
        merge(self.home)
        self.assert_check("extra    IMPOSSIBLE.md", "missing  templates/meadow.md")
        self.assertEqual(carry_over(self.base).returncode, 0)
        self.assertNotIn("IMPOSSIBLE.md", self.files_here())
        self.assertEqual(self.here("templates/meadow.md"), "new\n")

    def test_a_file_changed_here_is_never_overwritten_and_its_fix_is_named_until_the_carry_over(self):
        write(self.home, "plugin/scripts/suede/guard.py", "# the harbour guard, fixed\n")
        os.remove(os.path.join(self.home, "tests", "test_update.py"))
        write(self.home, "policy/tiers.md", "Ask the harbour master twice.\n")
        merge(self.home)
        by_hand = ["by hand  plugin/scripts/suede/guard.py", "by hand  tests/test_update.py"]
        self.assert_check("differs  policy/tiers.md", *by_hand)
        proc = carry_over(self.base)
        self.assertEqual((proc.returncode, proc.stdout.splitlines()[:-1]), (1, ["copied   policy/tiers.md"] + by_hand))
        self.assertEqual(self.here("plugin/scripts/suede/guard.py"), "# the guard of the package\n")
        self.assertEqual(self.here("plugin/scripts/suede/installation.py"), "# only here\n")
        self.assertEqual(self.here(CARRIED_FROM), head(self.home) + "\n")
        self.assert_check()

    def test_a_script_that_lost_its_executable_bit_is_named(self):
        os.chmod(os.path.join(self.project, "templates", "pre-push"), 0o644)
        self.assert_check("differs  templates/pre-push")

    def test_an_extra_file_git_does_not_track_is_named_and_kept(self):
        write(self.project, "tests/test_draft.py", "unsaved work\n")
        self.assertEqual(carry_over(self.base).returncode, 1)
        self.assert_check("extra    tests/test_draft.py")

    def test_files_lying_in_the_suede_home_checkout_stay_there(self):
        write(self.home, "briefs/harbour-log.md", "a brief\n")
        write(self.home, "projects.json", "{}\n")
        write(self.home, "templates/draft.md", "a draft\n")
        write(self.home, "policy/tiers.md", "an edit nobody merged\n")
        self.assert_check()
        before = self.files_here()
        self.assertEqual(carry_over(self.base).returncode, 0)
        self.assertEqual(self.files_here(), before)
        self.assertEqual(self.here("policy/tiers.md"), "Ask the meadow master.\n")

    def test_without_names_it_stops_with_one_line_and_copies_nothing(self):
        write(self.home, "policy/tiers.md", "Ask the harbour master twice.\n")
        merge(self.home)
        write(self.base, "empty.txt", "\n")
        for names, complaint in (("no-such-file.txt", "cannot read the names file"), ("empty.txt", "is empty")):
            with self.subTest(names=names):
                proc = carry_over(self.base, names=names)
                self.assertEqual((proc.returncode, proc.stdout), (1, ""))
                self.assertIn(complaint, proc.stderr)
                self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
                self.assertEqual(self.here("policy/tiers.md"), "Ask the meadow master.\n")

    def test_a_broken_line_in_the_names_file_is_named_by_number_and_never_shown(self):
        for line in ("lighthouse", "=lighthouse"):
            with self.subTest(line=line):
                write(self.base, "broken.txt", NAMES + line + "\n")
                proc = carry_over(self.base, "--check", names="broken.txt")
                self.assertEqual(proc.returncode, 1)
                self.assertIn("line 3", proc.stderr)
                self.assertNotIn("lighthouse", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
