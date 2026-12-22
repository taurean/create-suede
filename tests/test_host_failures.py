"""What each command says when GitHub does not answer, while PR #7 of the task `list` is open."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from suede import cli, lib
from tests import fake_github
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_increments import PR_URL, ScratchRepo, git

SIGNED_OUT = "To get started with GitHub CLI, please run:  gh auth login"
OFFLINE = "error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"
NO_ACCESS = "GraphQL: Could not resolve to a Repository with the name 'o/demo'. (repository)"
REASONS = {SIGNED_OUT: "GitHub was not asked: `gh` is not signed in. Run `gh auth login`",
           OFFLINE: "GitHub could not be reached",
           NO_ACCESS: "Could not resolve to a Repository with the name 'o/demo'. (repository). Your account on GitHub "
                      "has no access to it, or it is not there"}


class HostFailureTest(ScratchRepo):
    def setUp(self):
        super().setUp()
        self.record("demo-list-1")

    def gh_fails(self, said):
        """`gh` on PATH prints `said` and exits as it does when it gets no answer."""
        with open(os.path.join(os.path.dirname(self.claude_log), "bin", "gh"), "w") as handle:
            handle.write("#!/bin/sh\ncat >&2 <<'END'\n%s\nEND\nexit 1\n" % said)
        asking = fake_github.says(fake_github.FROM_THE_PROGRAM)
        asking.start()
        self.addCleanup(asking.stop)

    def suede(self, *argv, cwd=None):
        """Runs the command; returns its exit message, or None when it did not fail, and what it printed."""
        printed, stopped = io.StringIO(), None
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed), \
                mock.patch.object(os, "getcwd", return_value=cwd or self.repo):
            try:
                cli.main(list(argv))
            except SystemExit as error:
                stopped = str(error)
        return stopped, printed.getvalue()

    def assert_each_reason(self, *argv, cwd=None):
        for said, reason in REASONS.items():
            self.gh_fails(said)
            stopped, printed = self.suede(*argv, cwd=cwd)
            with self.subTest(reason=reason):
                self.assertIn(reason, stopped or "")
                self.assertNotRegex(stopped + printed, r"(?i)no pr\b|no open pr|no checks|none recorded")


class OpenPullRequestTest(HostFailureTest):
    def test_results(self):
        self.assert_each_reason("results", "--repo", self.repo, "--pr", "7")

    def test_merge(self):
        self.assert_each_reason("merge", "--repo", self.repo, "--pr", "7")

    def test_show(self):
        self.assert_each_reason("show", "--repo", self.repo, "--task", "list")

    def test_update_branch(self):
        self.assert_each_reason("update-branch", "--repo", self.repo, "--task", "list")

    def test_a_dispatch_of_any_role_starts_no_session(self):
        for role in (("build",), ("build", "--fix-round"), ("review",), ("test",)):
            with self.subTest(role=role):
                self.assert_each_reason("dispatch", "--repo", self.repo, "--task", "list", "--tier", "R0", "--size",
                                        "S", "--brief", self.brief, "--role", *role)
        self.assertFalse(os.path.exists(self.claude_log))

    def test_pr_pushes_nothing(self):
        self.commit(self.worktree, "increment two")
        before = git(self.origin, "rev-parse", "worktree-list")
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
            body.write(GOOD_BODY)
            body.flush()
            self.assert_each_reason("pr", "--title", "Add list", "--body-file", body.name, cwd=self.worktree)
        self.assertEqual(git(self.origin, "rev-parse", "worktree-list"), before)
        self.assertEqual(lib.read_state("tasks")["demo-list-1"]["pr_url"], PR_URL)

    def test_checks_that_cannot_be_read_are_not_a_pr_without_checks(self):
        for command in ("results", "merge"):
            for said, reason in REASONS.items():
                self.gh_fails(said)
                asking = fake_github.says(lambda args: self.answer(args) if args[1] == "view"
                                          else fake_github.FROM_THE_PROGRAM)
                with asking, self.subTest(command=command, reason=reason):
                    stopped, printed = self.suede(command, "--repo", self.repo, "--pr", "7")
                    self.assertIn("cannot read the CI checks of #7", stopped or "")
                    self.assertIn(reason, stopped)
                    self.assertNotIn("no checks", stopped + printed)


class StatusTest(HostFailureTest):
    def test_it_says_once_that_github_did_not_answer_and_lists_what_this_mac_knows(self):
        self.record("demo-other-1", task="other", pr_url=PR_URL.replace("7", "8"))
        for said in (SIGNED_OUT, OFFLINE):
            self.gh_fails(said)
            stopped, printed = self.suede("status")
            self.assertIsNone(stopped)
            self.assertEqual(printed.count(REASONS[said]), 1, printed)
            self.assertIn("demo · list", printed)
            self.assertIn("demo · other", printed)

    def test_a_pr_it_may_not_read_is_named(self):
        self.gh_fails(NO_ACCESS)
        self.assertIn("cannot read %s: GraphQL: %s" % (PR_URL, REASONS[NO_ACCESS]), self.suede("status")[1])


if __name__ == "__main__":
    unittest.main()
