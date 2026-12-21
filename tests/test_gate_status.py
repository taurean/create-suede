import os
import tempfile
import types
import unittest
from unittest import mock

from suede import cli
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_increments import PR_URL, ci_check, output_of, verdict
from tests.test_standard_automerge import StandardTest
from tests.test_tester import TesterTest, tested
from tests.test_update_branch import UpdateBranchTest


def gate_statuses(commands):
    """The (commit, state) of each `suede/gate` status the recorded commands set, in order."""
    found = []
    for cmd in commands:
        if cmd[:4] == ["gh", "api", "-X", "POST"] and "context=suede/gate" in cmd:
            state = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("state="))
            found.append((cmd[4].rsplit("/", 1)[1], state))
    return found


class PendingOnPushTest(UpdateBranchTest):
    """`suede pr` and `suede update-branch` mark each head they push as waiting for `suede merge`."""

    def run_recording_gh(self, function, args, cwd, pr_view):
        """Runs `function` with git for real and every `gh` command recorded; returns the recorded commands."""
        commands = []
        real_must = cli.must

        def must(cmd, cwd=None):
            return real_must(cmd, cwd) if cmd[0] == "git" else commands.append(cmd) or ""

        with mock.patch.object(cli, "must", side_effect=must), mock.patch.object(cli, "gh_json", return_value=pr_view), \
                mock.patch.object(os, "getcwd", return_value=cwd):
            output_of(function, args)
        return commands

    def suede_pr(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body:
            body.write(GOOD_BODY)
            body.flush()
            return self.run_recording_gh(cli.cmd_pr, types.SimpleNamespace(title="Add list", body_file=body.name,
                                                                           tier=None, draft=False),
                                         self.worktree, {"number": 7, "url": PR_URL, "isDraft": False})

    def test_opening_a_pr_marks_its_head_pending_with_how_to_merge(self):
        commands = self.suede_pr()
        self.assertEqual(gate_statuses(commands), [(self.remote_head(), "pending")])
        (status,) = [cmd for cmd in commands if "context=suede/gate" in cmd]
        self.assertIn("suede merge", next(arg for arg in status if arg.startswith("description=")))

    def test_a_fix_round_push_marks_the_new_head_pending(self):
        first = self.remote_head()
        self.suede_pr()
        self.commit(self.worktree, "fix round")
        commands = self.suede_pr()
        self.assertNotEqual(self.remote_head(), first)
        self.assertEqual(gate_statuses(commands), [(self.remote_head(), "pending")])

    def test_update_branch_marks_the_merge_it_pushed_pending(self):
        self.main_moves_on()
        commands = self.run_recording_gh(cli.cmd_update_branch, types.SimpleNamespace(repo=self.repo, task="list"),
                                         self.repo, {"url": PR_URL, "state": "OPEN", "baseRefName": "main"})
        self.assertEqual(gate_statuses(commands), [(self.remote_head(), "pending")])

    def test_update_branch_with_nothing_to_merge_sets_no_status(self):
        commands = self.run_recording_gh(cli.cmd_update_branch, types.SimpleNamespace(repo=self.repo, task="list"),
                                         self.repo, {"url": PR_URL, "state": "OPEN", "baseRefName": "main"})
        self.assertEqual(gate_statuses(commands), [])


class MergeMarksTheGateTest(TesterTest):
    """`suede merge` on PR #7: `suede/gate` turns success on the head only once every blocker check passed."""

    def test_a_passing_merge_marks_the_head_success_before_merging_it(self):
        head = self.head()
        self.pr["comments"] = [verdict("pass", head), tested("pass", head)]
        self.attested_all()
        merged, shown = self.merge()
        self.assertTrue(merged, shown)
        self.assertEqual(gate_statuses(self.commands), [(head, "success")])
        order = [cmd[:3] for cmd in self.commands]
        self.assertLess(order.index(["gh", "api", "-X"]), order.index(["gh", "pr", "merge"]))

    def test_a_refused_merge_leaves_the_gate_pending(self):
        head = self.head()
        for comments, ci in (([verdict("pass", head)], "pass"),
                             ([verdict("pass", head), tested("pass", head)], "fail")):
            self.pr["comments"] = comments
            self.attested_all()
            merged, shown = self.merge(ci=ci)
            self.assertFalse(merged, shown)
            self.assertEqual(gate_statuses(self.commands), [])

    def test_a_pending_gate_status_is_not_ci_and_does_not_block_the_merge(self):
        head = self.head()
        self.pr["comments"] = [verdict("pass", head), tested("pass", head)]
        self.attested_all()
        merged, shown = self.merge(checks=[ci_check("checks"),
                                           ci_check("suede/gate", "pending", "")])
        self.assertTrue(merged, shown)

    def test_a_pending_gate_status_alone_is_still_no_ci(self):
        head = self.head()
        self.pr["comments"] = [verdict("pass", head), tested("pass", head)]
        self.attested_all()
        merged, shown = self.merge(checks=[ci_check("suede/gate", "pending", "")])
        self.assertFalse(merged)
        self.assertIn("no CI checks ran on this PR", shown)

    def attested_all(self):
        comments, self.pr["comments"] = self.pr["comments"], []
        self.attested(*comments)


class AutomergeMarksTheGateTest(StandardTest):
    tier = "R2"

    def test_a_passing_automerge_marks_the_head_success(self):
        self.contract({"ci_trusted": True})
        self.passed_review(self.head())
        merged, shown = self.merge(tier="R2", files=("README.md",), automatic=True)
        self.assertTrue(merged, shown)
        self.assertEqual(gate_statuses(self.commands), [(self.head(), "success")])

    def test_a_refused_automerge_sets_no_status(self):
        self.contract({})
        self.passed_review(self.head())
        merged, shown = self.merge(tier="R2", files=("README.md",), automatic=True)
        self.assertFalse(merged, shown)
        self.assertIn("ci_trusted", shown)
        self.assertEqual(gate_statuses(self.commands), [])

    def test_a_pending_gate_status_does_not_hold_an_automerge(self):
        self.contract({"ci_trusted": True})
        self.passed_review(self.head())
        merged, shown = self.merge(tier="R2", files=("README.md",), automatic=True,
                                   checks=[ci_check("checks"),
                                           ci_check("suede/gate", "pending", "")])
        self.assertTrue(merged, shown)


class MainHoldsTheGateTest(StandardTest):
    """PR #7 has green CI and every result its tier needs, then main moves on: what main holds against the PR is all
    that is left between its head and `suede/gate` success."""

    def setUp(self):
        super().setUp()
        self.attested(verdict("pass", self.head()), tested("pass", self.head()))

    def assert_held_pending(self, reason, **merge):
        merged, shown = self.merge(**merge)
        self.assertFalse(merged, shown)
        (blocker,) = shown.split("\n  - ")[1:]
        self.assertIn(reason, blocker)
        self.assertEqual(gate_statuses(self.commands), [])

    def test_an_r0_pr_behind_main_stays_pending(self):
        self.main_moves_on()
        self.assert_held_pending("behind main, and an R0 PR must contain current main", tier="R0")

    def test_a_pr_that_conflicts_with_main_stays_pending(self):
        self.main_moves_on("increment-one.txt", "another increment one\n")
        for automatic in (False, True):
            self.assert_held_pending("conflicts with main in increment-one.txt", tier="R1", automatic=automatic)

    def test_a_pr_behind_a_red_main_stays_pending(self):
        os.makedirs(os.path.join(self.repo, ".github", "workflows"))
        self.main_moves_on(".github/workflows/ci.yml", "on: push\n")
        failing = "https://github.com/o/demo/actions/runs/2"
        self.main_runs = [{"path": ".github/workflows/ci.yml", "conclusion": "failure", "html_url": failing,
                           "created_at": "2026-12-14T10:00:00Z"}]
        for automatic in (False, True):
            self.assert_held_pending("CI on main is red (%s)" % failing, tier="R1", automatic=automatic)

    def test_an_r1_pr_behind_main_is_marked_success_then_merged(self):
        self.main_moves_on()
        for merge in (self.merge, self.automerge):
            merged, shown = merge(tier="R1")
            self.assertTrue(merged, shown)
            self.assertEqual(gate_statuses(self.commands), [(self.head(), "success")])
            order = [cmd[:3] for cmd in self.commands]
            self.assertLess(order.index(["gh", "api", "-X"]), order.index(["gh", "pr", "merge"]))


if __name__ == "__main__":
    unittest.main()
