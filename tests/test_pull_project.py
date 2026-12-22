"""After a merge in a project other than suede-home: fast-forwarding the project's main checkout.

Each test runs against a throwaway `origin` bare repository, a clone of it as the owner's main checkout, and a
second clone that pushes the merges.
"""
import argparse
import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import cli
from tests import fake_github
from tests.copies import built, copy_into

WORKFLOW = ".tangled/workflows/suede-ci.yml"
CHECKS = ".suede/checks.py"
LINES = "one\ntwo\nthree\nfour\n"
AUTHOR = {"GIT_%s_%s" % (who, what): "t" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
PBXPROJ = "App.xcodeproj/project.pbxproj"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), cwd=cwd,
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True).stdout.strip()


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
    with open(os.path.join(root, path), "w") as handle:
        handle.write(text)


def read(root, path):
    with open(os.path.join(root, path)) as handle:
        return handle.read()


def layout(base):
    """An `origin`, the person's main checkout of it, and a second clone that pushes the merges."""
    origin, dev = os.path.join(base, "origin.git"), os.path.join(base, "dev")
    git(base, "init", "--quiet", "--bare", "--initial-branch=main", origin)
    git(base, "clone", "--quiet", origin, dev)
    for path, text in ((PBXPROJ, "team = ORIGINAL\n"), ("Sources/App.swift", "first\n"), (CHECKS, LINES)):
        write(dev, path, text)
    git(dev, "add", "-A")
    git(dev, "commit", "--quiet", "-m", "first")
    git(dev, "push", "--quiet", "origin", "main")
    git(base, "clone", "--quiet", origin, os.path.join(base, "trail-log"))


class ProjectCheckout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(layout)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        copy_into(self.tmp, layout)
        self.checkout = os.path.join(self.tmp, "trail-log")
        self.dev = os.path.join(self.tmp, "dev")

    def commit(self, repo, message):
        git(repo, "add", "-A")
        git(repo, "commit", "--quiet", "-m", message)

    def merge_on_github(self, path):
        write(self.dev, path, "changed in a merge\n")
        self.commit(self.dev, "merge touching " + path)
        git(self.dev, "push", "--quiet", "origin", "main")

    def head(self, repo):
        return git(repo, "rev-parse", "HEAD")

    def pull(self):
        return cli.pull_project(self.checkout, "main")


class PullProjectTest(ProjectCheckout):
    def test_a_merge_fast_forwards_the_checkout_and_keeps_an_uncommitted_edit(self):
        write(self.checkout, PBXPROJ, "team = MINE\n")
        self.merge_on_github("Sources/App.swift")
        self.assertEqual(self.pull(), "pulled %s to %s" % (self.checkout, self.head(self.dev)[:7]))
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        self.assertEqual(read(self.checkout, PBXPROJ), "team = MINE\n")

    def test_a_checkout_on_another_branch_is_not_pulled(self):
        git(self.checkout, "switch", "--quiet", "-c", "signing")
        before = self.head(self.checkout)
        self.merge_on_github("Sources/App.swift")
        c = self.checkout
        self.assertEqual(self.pull(), "not pulled: %s is on signing, not main\n"
                                      "  run: git -C %s switch main && git -C %s pull --ff-only" % (c, c, c))
        self.assertEqual(self.head(c), before)
        self.assertEqual(git(c, "branch", "--show-current"), "signing")

    def test_a_local_commit_on_main_is_reported_as_diverged(self):
        write(self.checkout, "NOTES.md", "local\n")
        self.commit(self.checkout, "local")
        before = self.head(self.checkout)
        self.merge_on_github("Sources/App.swift")
        c = self.checkout
        self.assertEqual(self.pull(), "not pulled: %s has diverged from origin/main\n"
                                      "  run: git -C %s pull --rebase" % (c, c))
        self.assertEqual(self.head(c), before)

    def test_an_unreachable_origin_shows_the_error_and_changes_nothing(self):
        before = self.head(self.checkout)
        git(self.checkout, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        shown = self.pull()
        self.assertTrue(shown.startswith("not pulled: `git fetch` failed with origin ("), shown)
        self.assertIn("gone.git", shown)
        self.assertEqual(self.head(self.checkout), before)


class InTheWayTest(ProjectCheckout):
    """The merge brings files that the checkout already has, uncommitted."""

    def setUp(self):
        super().setUp()
        self.checkout = os.path.join(self.tmp, "trail log")
        os.rename(os.path.join(self.tmp, "trail-log"), self.checkout)

    def merged(self, files, executable=()):
        for path, text in files.items():
            write(self.dev, path, text)
        for path in executable:
            os.chmod(os.path.join(self.dev, path), 0o755)
        git(self.dev, "add", "-A", "-f")
        git(self.dev, "commit", "--quiet", "-m", "merge")
        git(self.dev, "push", "--quiet", "origin", "main")

    def here(self, files):
        for path, text in files.items():
            write(self.checkout, path, text)

    def status(self):
        return git(self.checkout, "status", "--porcelain", "--untracked-files=all").splitlines()

    def assert_pulled(self, *status):
        self.assertEqual(self.pull(), "pulled %s to %s" % (self.checkout, self.head(self.dev)[:7]))
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        self.assertEqual((self.status(), git(self.checkout, "stash", "list")), (list(status), ""))

    def refused(self, *named):
        """The message, once it is known that it names these files and that nothing changed."""
        def state():
            return self.head(self.checkout), self.status(), git(self.checkout, "diff"), git(self.checkout, "diff", "--cached")
        before = state()
        said = self.pull()
        self.assertEqual(said.splitlines()[0], "not pulled: %s has local changes that the merge would overwrite: %s"
                         % (self.checkout, ", ".join(named)))
        self.assertEqual(state(), before)
        return said

    def run_printed(self, said):
        """The exit code of the command, run as it is printed."""
        command = next(line for line in said.splitlines() if line.startswith("  run: "))[len("  run: "):]
        code = subprocess.run(["sh", "-c", command], cwd=self.tmp, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=dict(os.environ, **AUTHOR)).returncode
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        return code

    def kept(self, path):
        """The person's copy of a new file, which the command moved out of the way."""
        return read(self.checkout, "%s.before-%s" % (path, self.head(self.dev)[:7]))

    def test_files_that_are_what_the_merge_brings_are_taken_as_they_are(self):
        self.merged({WORKFLOW: "when: []\n", CHECKS: "new checks\n"})
        self.here({WORKFLOW: "when: []\n", CHECKS: "new checks\n", "Sources/App.swift": "mine\n", "todo.txt": "mine\n"})
        self.assert_pulled("M Sources/App.swift", "?? todo.txt")
        self.assertEqual(read(self.checkout, "Sources/App.swift"), "mine\n")

    def test_when_git_still_refuses_the_same_files_the_checkout_is_as_it_was(self):
        self.merged({WORKFLOW: "when: []\n", CHECKS: "new checks\n"})
        self.here({WORKFLOW: "when: []\n", CHECKS: "new checks\n"})
        before = self.status()
        with mock.patch.object(cli, "fast_forward", return_value=(1, "fatal: no space left on device")):
            self.assertIn("no space left on device", self.pull())
        self.assertEqual(self.status(), before)

    def test_a_new_file_that_differs_is_named_and_the_command_keeps_both(self):
        self.merged({WORKFLOW: "theirs\n"})
        self.here({WORKFLOW: "mine\n", "todo.txt": "mine\n"})
        self.assertEqual(self.run_printed(self.refused(WORKFLOW)), 0)
        self.assertEqual((read(self.checkout, WORKFLOW), self.kept(WORKFLOW)), ("theirs\n", "mine\n"))
        self.assertEqual(read(self.checkout, "todo.txt"), "mine\n")

    def test_beside_an_edited_file_both_are_named_and_the_command_keeps_the_edit_too(self):
        self.merged({WORKFLOW: "theirs\n", CHECKS: "top\n" + LINES})
        self.here({WORKFLOW: "mine\n", CHECKS: LINES + "bottom\n"})
        self.assertEqual(self.run_printed(self.refused(CHECKS, WORKFLOW)), 0)
        self.assertEqual((read(self.checkout, WORKFLOW), self.kept(WORKFLOW)), ("theirs\n", "mine\n"))
        self.assertEqual(read(self.checkout, CHECKS), "top\n" + LINES + "bottom\n")
        self.assertEqual(git(self.checkout, "stash", "list"), "")

    def test_one_that_differs_keeps_an_identical_one_from_being_taken(self):
        self.merged({WORKFLOW: "theirs\n", CHECKS: "new checks\n"})
        self.here({WORKFLOW: "mine\n", CHECKS: "new checks\n"})
        self.assertEqual(self.run_printed(self.refused(CHECKS, WORKFLOW)), 0)
        self.assertEqual((read(self.checkout, CHECKS), self.kept(WORKFLOW)), ("new checks\n", "mine\n"))

    def test_an_edit_that_conflicts_stays_in_the_stash_and_the_message_says_what_to_do(self):
        self.merged({CHECKS: "theirs\n"})
        self.here({CHECKS: "mine\n"})
        said = self.refused(CHECKS)
        self.assertIn("still in the stash", said)
        self.assertNotEqual(self.run_printed(said), 0)
        self.assertEqual(git(self.checkout, "show", "stash@{0}:" + CHECKS), "mine")
        self.assertIn("unmerged files", self.pull())

    def test_what_is_staged_and_then_edited_again_loses_neither_version(self):
        self.merged({CHECKS: "top\n" + LINES})
        self.here({CHECKS: LINES + "staged\n"})
        git(self.checkout, "add", CHECKS)
        self.here({CHECKS: LINES + "edited\n"})
        self.assertEqual(self.run_printed(self.refused(CHECKS)), 0)
        self.assertEqual(read(self.checkout, CHECKS), "top\n" + LINES + "edited\n")
        self.assertEqual(git(self.checkout, "show", "stash@{0}^2:" + CHECKS), LINES + "staged")

    def test_a_file_that_git_ignores_is_in_the_way_as_well(self):
        write(self.checkout, ".git/info/exclude", "*.cache\n")
        self.merged({"map.cache": "theirs\n"})
        self.here({"map.cache": "mine\n"})
        self.assertEqual(self.run_printed(self.refused("map.cache")), 0)
        self.assertEqual((read(self.checkout, "map.cache"), self.kept("map.cache")), ("theirs\n", "mine\n"))

    def test_a_file_where_the_merge_has_a_folder_and_the_reverse(self):
        self.merged({"docs/index.md": "theirs\n", "notes": "theirs\n"})
        self.here({"docs": "mine\n", "notes/today.md": "mine\n"})
        self.assertEqual(self.run_printed(self.refused("docs", "notes")), 0)
        self.assertEqual((self.kept("docs"), read(self.checkout, "docs/index.md")), ("mine\n", "theirs\n"))
        self.assertEqual(read(self.checkout, "notes.before-%s/today.md" % self.head(self.dev)[:7]), "mine\n")

    def test_a_file_announced_with_git_add_n_does_not_stop_the_command(self):
        self.merged({"list.txt": "theirs\n", CHECKS: "top\n" + LINES})
        self.here({"list.txt": "mine\n", CHECKS: LINES + "bottom\n"})
        git(self.checkout, "add", "--intent-to-add", "list.txt")
        self.assertEqual(self.run_printed(self.refused(CHECKS, "list.txt")), 0)
        self.assertEqual((self.kept("list.txt"), read(self.checkout, CHECKS)), ("mine\n", "top\n" + LINES + "bottom\n"))

    def test_the_same_text_without_the_merges_executable_bit_is_not_the_same_file(self):
        self.merged({"run.sh": "true\n"}, executable=["run.sh"])
        self.here({"run.sh": "true\n"})
        self.assertEqual(self.run_printed(self.refused("run.sh")), 0)
        self.assertTrue(os.access(os.path.join(self.checkout, "run.sh"), os.X_OK))


class MergeInProjectTest(ProjectCheckout):
    """`suede merge` in a project, with GitHub stubbed out and git run for real."""

    def merge(self):
        pr = {"number": 7, "state": "OPEN", "isDraft": False, "body": "", "baseRefName": "main",
              "headRefName": "worktree-x", "headRefOid": "abc", "files": [], "comments": [],
              "url": "https://github.com/o/r/pull/7"}
        args = argparse.Namespace(pr=7, repo=self.checkout, without_test=False)
        buffer = io.StringIO()
        with fake_github.says(pr, lambda cmd: None), \
                mock.patch.object(cli, "ci_checks", return_value=[]), \
                mock.patch.object(cli, "base_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "merge_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "hands_on_blockers", return_value=[]), \
                mock.patch.object(cli, "must", return_value=""), \
                mock.patch.object(cli.lib, "log_event"), \
                mock.patch.object(cli.os, "getcwd", return_value=self.checkout), \
                contextlib.redirect_stdout(buffer):
            cli.cmd_merge(args)
        return buffer.getvalue()

    def test_merging_a_project_pulls_its_main_checkout(self):
        write(self.checkout, PBXPROJ, "team = MINE\n")
        self.merge_on_github("Sources/App.swift")
        self.assertEqual(self.merge(), "merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                       "pulled %s to %s\n\u2713 Merged x\n" % (self.checkout, self.head(self.dev)[:7]))
        self.assertEqual(read(self.checkout, PBXPROJ), "team = MINE\n")

    def test_a_merge_that_cannot_pull_still_reports_the_merge(self):
        git(self.checkout, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        shown = self.merge()
        self.assertTrue(shown.startswith("merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                         "not pulled: `git fetch` failed with origin ("), shown)


if __name__ == "__main__":
    unittest.main()
