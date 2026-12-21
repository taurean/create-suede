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


class ProjectCheckout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.origin = os.path.join(self.tmp, "origin.git")
        self.checkout = os.path.join(self.tmp, "trail-log")
        self.dev = os.path.join(self.tmp, "dev")
        git(self.tmp, "init", "--quiet", "--bare", "--initial-branch=main", self.origin)
        git(self.tmp, "clone", "--quiet", self.origin, self.dev)
        write(self.dev, PBXPROJ, "team = ORIGINAL\n")
        write(self.dev, "Sources/App.swift", "first\n")
        self.commit(self.dev, "first")
        git(self.dev, "push", "--quiet", "origin", "main")
        git(self.tmp, "clone", "--quiet", self.origin, self.checkout)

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

    def test_a_merge_touching_the_edited_file_is_not_pulled_and_the_edit_survives(self):
        write(self.checkout, PBXPROJ, "team = MINE\n")
        before = self.head(self.checkout)
        self.merge_on_github(PBXPROJ)
        c = self.checkout
        self.assertEqual(self.pull(),
                         "not pulled: %s has local changes that the merge would overwrite: %s\n"
                         "  run: git -C %s stash && git -C %s pull --ff-only && git -C %s stash pop"
                         % (c, PBXPROJ, c, c, c))
        self.assertEqual(self.head(c), before)
        self.assertEqual(read(c, PBXPROJ), "team = MINE\n")
        self.assertEqual(git(c, "stash", "list"), "")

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
        self.assertTrue(shown.startswith("not pulled: `git fetch origin main` failed:\n"), shown)
        self.assertIn("gone.git", shown)
        self.assertEqual(self.head(self.checkout), before)


class MergeInProjectTest(ProjectCheckout):
    """`suede merge` in a project, with GitHub stubbed out and git run for real."""

    def merge(self):
        pr = {"number": 7, "state": "OPEN", "isDraft": False, "body": "", "baseRefName": "main",
              "headRefName": "worktree-x", "headRefOid": "abc", "files": [], "comments": [],
              "url": "https://github.com/o/r/pull/7"}
        args = argparse.Namespace(pr=7, repo=self.checkout, without_test=False)
        real_run = cli.lib.run
        buffer = io.StringIO()
        with mock.patch.object(cli, "gh_json", return_value=pr), \
                mock.patch.object(cli, "ci_checks", return_value=[]), \
                mock.patch.object(cli, "base_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "merge_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "hands_on_blockers", return_value=[]), \
                mock.patch.object(cli, "must", return_value=""), \
                mock.patch.object(cli, "LOCK_SOURCE", os.path.join(self.tmp, "no-lock", "SOURCE")), \
                mock.patch.object(cli.lib, "log_event"), \
                mock.patch.object(cli.os, "getcwd", return_value=self.checkout), \
                mock.patch.object(cli.lib, "run",
                                  side_effect=lambda cmd, **kw: (0, "") if cmd[0] == "gh" else real_run(cmd, **kw)), \
                contextlib.redirect_stdout(buffer):
            cli.cmd_merge(args)
        return buffer.getvalue()

    def test_merging_a_project_pulls_its_main_checkout(self):
        write(self.checkout, PBXPROJ, "team = MINE\n")
        self.merge_on_github("Sources/App.swift")
        self.assertEqual(self.merge(), "merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                       "pulled %s to %s\n" % (self.checkout, self.head(self.dev)[:7]))
        self.assertEqual(read(self.checkout, PBXPROJ), "team = MINE\n")

    def test_a_merge_that_cannot_pull_still_reports_the_merge(self):
        git(self.checkout, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        shown = self.merge()
        self.assertTrue(shown.startswith("merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                         "not pulled: `git fetch origin main` failed:"), shown)


if __name__ == "__main__":
    unittest.main()
