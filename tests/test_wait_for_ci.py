"""`suede wait` on a builder whose pull request is open, and what a reviewer needs of CI before it starts."""
import os
import time
import types
import unittest
from unittest import mock

from suede import cli, github, lib
from tests.test_increments import PR_URL, ScratchRepo, ci_check, git, output_of


class WaitForCiTest(ScratchRepo):
    """The task `list` has just pushed its head commit. Each pause of `suede wait` brings on the next of `later`."""

    def setUp(self):
        super().setUp()
        self.before = git(self.worktree, "rev-parse", "HEAD")
        os.makedirs(os.path.join(self.worktree, ".github", "workflows"))
        open(os.path.join(self.worktree, ".github", "workflows", "suede-ci.yml"), "w").close()
        self.head = self.commit(self.worktree, "increment two")
        self.checks, self.shown_head, self.later, self.pauses = None, self.head, [], 0
        self.now = time.time()
        # Only the clock of `cli`: Python's own wait for a `git` that lingers sleeps too, and is no pause of `suede wait`.
        clock = mock.patch.object(cli, "time", mock.Mock(wraps=time, sleep=self.pause, time=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.record("demo-list-1", pr_head=self.head, pr_opened=int(self.now), started=int(self.now))

    def fake_gh(self, args):
        if args[:2] == ["pr", "checks"]:
            return self.checks
        return dict(super().fake_gh(args), headRefOid=self.shown_head)

    def pause(self, seconds):
        self.pauses += 1
        self.now += seconds
        if self.later:
            self.later.pop(0)()

    def turns(self, *checks, head=None):
        def happen():
            self.checks, self.shown_head = list(checks), head or self.head
        return happen

    def wait(self, timeout=60):
        return output_of(cli.cmd_wait, types.SimpleNamespace(task_id="demo-list-1", timeout=timeout)).splitlines()

    def test_it_returns_once_every_check_has_answered_and_says_how(self):
        self.later = [self.turns(ci_check(bucket="pending")), self.turns(ci_check(), ci_check("lint", "pending")),
                      self.turns(ci_check(), ci_check("lint"))]
        self.assertEqual(self.wait(), ["demo · list is pr_open %s" % PR_URL, "CI: passing on %s" % self.head[:8]])
        self.assertEqual(self.pauses, 3)

    def test_red_names_what_failed_and_how_to_send_it_back(self):
        self.turns(ci_check(), ci_check("lint", "fail"))()
        shown = self.wait()
        self.assertEqual(shown[1], "CI: failing on %s: lint" % self.head[:8])
        self.assertIn("--fix-round", shown[2])

    def test_either_job_of_the_tests_that_fails_or_is_cancelled_is_named_and_one_that_runs_is_waited_for(self):
        def jobs(checks="pass", javascript="pass"):
            return self.turns(ci_check("checks", checks), ci_check("javascript", javascript))

        self.later = [jobs(javascript="pending"), jobs(checks="pending"), jobs()]
        self.assertEqual(self.wait()[1], "CI: passing on %s" % self.head[:8])
        self.assertEqual(self.pauses, 3)
        for name in ("checks", "javascript"):
            for bucket in ("fail", "cancel"):
                jobs(**{name: bucket})()
                self.assertEqual(self.wait()[1], "CI: failing on %s: %s" % (self.head[:8], name))

    def test_green_on_the_commit_before_the_push_is_no_answer(self):
        """The host may show a push a few seconds late, with the checks of the commit before it."""
        self.turns(ci_check(), head=self.before)()
        self.later = [self.turns(ci_check(bucket="fail"))]
        self.assertEqual(self.wait()[1], "CI: failing on %s: test" % self.head[:8])

    def test_a_commit_pushed_on_top_since_is_the_one_that_counts(self):
        after = self.commit(self.worktree, "on top")
        self.turns(ci_check(), head=after)()
        self.assertEqual(self.wait()[1], "CI: passing on %s" % after[:8])

    def test_it_does_not_wait_for_ci_that_never_starts(self):
        self.now += 290
        self.assertEqual(self.wait()[1], "CI: none started on %s in 5 minutes" % self.head[:8])
        self.assertEqual(self.pauses, 1)

    def test_a_project_without_suedes_ci_has_none_to_wait_for(self):
        self.record("demo-list-1", pr_head=self.before, pr_opened=int(self.now))
        self.shown_head = self.before
        self.assertIn("CI: none ran on %s" % self.before[:8], self.wait()[1])
        self.assertEqual(self.pauses, 0)

    def test_a_network_that_drops_is_waited_out_and_any_other_trouble_is_said(self):
        self.turns(ci_check())()
        answers = iter([github.Offline("no network"), github.Failure("rate limited")])
        with mock.patch.object(github, "checks", side_effect=answers):
            self.assertEqual(self.wait()[1], "CI: cannot be read: rate limited")
        self.assertEqual(self.pauses, 1)

    def test_out_of_time_it_says_that_ci_is_what_has_not_answered(self):
        self.turns(ci_check(bucket="pending"))()
        with self.assertRaises(SystemExit) as stopped:
            self.wait(timeout=1)
        self.assertIn("CI has not answered on the pull request of demo-list-1 after 1 minutes", str(stopped.exception))


class ReviewOnRedTest(ScratchRepo):
    checks = None

    def fake_gh(self, args):
        return self.checks if args[:2] == ["pr", "checks"] else super().fake_gh(args)

    def test_no_reviewer_starts_on_a_commit_that_ci_has_failed(self):
        self.record("demo-list-1")
        self.checks = [ci_check("lint", "fail"), ci_check()]
        for final in (False, True):
            with self.assertRaises(SystemExit) as stopped:
                self.dispatch(role="review", final=final)
            self.assertIn("(lint)", str(stopped.exception))
            self.assertIn("--fix-round", str(stopped.exception))
        self.assertEqual(list(lib.read_state("tasks")), ["demo-list-1"])

    def test_one_starts_while_ci_still_runs(self):
        self.record("demo-list-1")
        self.checks = [ci_check(bucket="pending")]
        self.dispatch(role="review")
        self.assertIn("--worktree review-list ", self.claude_calls()[0])


if __name__ == "__main__":
    unittest.main()
