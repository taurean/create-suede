import os
import subprocess
import types
import unittest
from unittest import mock

from suede import cli
from tests import fake_github
from tests.slow import slow
from tests.test_increments import ci_check, git, output_of, verdict
from tests.test_tester import TesterTest, tested
from tests.test_update_branch import UpdateBranchTest


class CarriedTest(TesterTest, UpdateBranchTest):
    """PR #7 on `worktree-list`, reviewed on its head; then main moves on and the branch takes it in."""

    def setUp(self):
        super().setUp()
        self.reviewed = self.head()

    def carried_line(self, label, result, merges):
        return "%s: %s on %s, carried to head %s over %s from main" % (
            label, result, self.reviewed[:8], self.head()[:8], merges)

    def results(self):
        with mock.patch.object(os, "getcwd", return_value=self.repo), \
                fake_github.says(lambda args: [ci_check()] if args[1] == "checks" else self.fake_gh(args)):
            return output_of(cli.cmd_results, types.SimpleNamespace(pr=7, repo=self.repo, log=False))

    def builder_merges(self, ref, edit=None):
        """The builder merges `ref` by hand, writing `edit` (a path and text) before committing, and pushes."""
        git(self.worktree, "fetch", "-q", "origin")
        subprocess.run(["git", "merge", "-q", "--no-commit", ref], cwd=self.worktree,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if edit:
            with open(os.path.join(self.worktree, edit[0]), "w") as handle:
                handle.write(edit[1])
            git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "--no-edit")
        self.push()
        return self.head()

    def assert_new_review_needed(self, tier="R1"):
        merged, shown = self.merge(tier=tier)
        self.assertFalse(merged)
        self.assertIn("no passing fresh-session review for the current head commit", shown)
        self.assertNotIn("carried", shown)


class CarriedReviewTest(CarriedTest):
    def test_a_pass_carries_over_a_clean_update_from_main(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.merge(tier="R1")
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge"), shown)

    @slow("updates the branch twice and merges it, each against a real origin")
    def test_a_pass_carries_over_two_clean_updates_in_a_row(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        self.main_moves_on("more-work.txt")
        self.update_branch()
        merged, shown = self.merge(tier="R1")
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Review", "pass", "2 clean merges"), shown)

    def test_a_clean_update_carries_a_pass_to_automerge(self):
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            handle.write('{"auto_merge_paths": ["README.md"], "ci_trusted": true}')
        self.passed_review(self.reviewed)
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.merge(tier="R2", files=("README.md",), automatic=True)
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge"), shown)

    def test_failing_ci_on_the_clean_update_blocks_and_still_shows_the_carried_review(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.merge(tier="R1", ci="fail")
        self.assertFalse(merged)
        self.assertIn("CI is not green", shown)
        self.assertNotIn("no passing fresh-session review", shown)
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge"), shown)

    def test_a_fail_recorded_after_the_pass_is_what_carries(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        failed = self.head()
        self.attested(verdict("fail", failed))
        self.main_moves_on("more-work.txt")
        self.update_branch()
        merged, shown = self.merge(tier="R1")
        self.assertFalse(merged)
        self.assertIn("no passing fresh-session review", shown)
        self.assertIn("Review: fail on %s, carried to head %s over 1 clean merge from main"
                      % (failed[:8], self.head()[:8]), shown)

    def test_a_tester_can_be_dispatched_on_a_carried_review_pass(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        self.dispatch_test()
        self.assertEqual(len(self.claude_calls()), 1)


class NothingRidesOnAnEarlierPassTest(CarriedTest):
    """Every way a commit can change a file after the pass; each needs a new review."""

    def test_a_conflict_resolved_by_hand_needs_a_new_review(self):
        with open(os.path.join(self.worktree, "shared.txt"), "w") as handle:
            handle.write("branch line\n")
        git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "-m", "branch edits shared")
        self.push()
        self.reviewed = self.head()
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on("shared.txt", "main line\n")
        self.refused()
        self.assertEqual(self.head(), self.reviewed)
        self.builder_merges("origin/main", edit=("shared.txt", "main line\n"))
        self.assert_new_review_needed()

    def test_an_edit_made_inside_a_clean_merge_needs_a_new_review(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.builder_merges("origin/main", edit=("increment-one.txt", "increment one, edited in the merge\n"))
        self.assert_new_review_needed()

    def test_a_fix_on_top_of_a_clean_merge_needs_a_new_review(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        self.new_commit("one line fix")
        self.assert_new_review_needed()

    def test_a_clean_merge_from_another_feature_branch_needs_a_new_review(self):
        self.attested(verdict("pass", self.reviewed))
        git(self.repo, "checkout", "-q", "-b", "worktree-other")
        self.commit(self.repo, "other feature")
        git(self.repo, "push", "-q", "origin", "worktree-other")
        git(self.repo, "checkout", "-q", "main")
        self.builder_merges("origin/worktree-other")
        self.assert_new_review_needed()

    def test_a_rebase_onto_main_and_force_push_needs_a_new_review(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        git(self.worktree, "fetch", "-q", "origin")
        git(self.worktree, "rebase", "-q", "origin/main")
        self.push()
        self.assert_new_review_needed()

    def test_a_reviewed_commit_merged_into_a_fresh_branch_from_main_needs_a_new_review(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        git(self.worktree, "fetch", "-q", "origin")
        git(self.worktree, "reset", "-q", "--hard", "origin/main")
        self.builder_merges(self.reviewed)
        self.assert_new_review_needed()


class CarriedHandsOnTestTest(CarriedTest):
    def test_an_r0_review_and_hands_on_test_both_carry_over_a_clean_update(self):
        self.attested(verdict("pass", self.reviewed), tested("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.merge()
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge"), shown)
        self.assertIn(self.carried_line("Hands-on test", "pass", "1 clean merge"), shown)

    def test_a_blocked_hands_on_test_carries_and_still_needs_without_test(self):
        self.attested(verdict("pass", self.reviewed), tested("blocked", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("--without-test", shown)
        merged, shown = self.merge(without_test=True)
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Hands-on test", "blocked", "1 clean merge"), shown)

    def test_a_hands_on_pass_does_not_carry_over_a_fix(self):
        self.attested(verdict("pass", self.reviewed), tested("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        self.new_commit("one line fix")
        self.attested(verdict("pass", self.head()))
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)


class CarriedResultsTest(CarriedTest):
    def test_results_name_the_reviewed_commit_and_the_head_it_carries_to(self):
        self.attested(verdict("pass", self.reviewed), tested("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        shown = self.results()
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge") + "\n**Pass**: reviewed.", shown)
        self.assertIn(self.carried_line("Hands-on test", "pass", "1 clean merge"), shown)

    def test_results_show_a_pass_that_does_not_carry_as_older_than_head(self):
        self.attested(verdict("pass", self.reviewed))
        self.main_moves_on()
        self.builder_merges("origin/main", edit=("increment-one.txt", "edited in the merge\n"))
        self.assertIn("Review: pass on %s (older than head %s)" % (self.reviewed[:8], self.head()[:8]),
                      self.results())


class MergedPrTest(CarriedTest):
    """PR #7 was merged after a clean update from main, and `suede merge` deleted its branch on origin."""

    def setUp(self):
        super().setUp()
        self.attested(verdict("pass", self.reviewed), tested("pass", self.reviewed))
        self.main_moves_on()
        self.update_branch()
        self.pr["state"] = "MERGED"
        git(self.origin, "branch", "-q", "-D", "worktree-list")

    def fake_gh(self, args):
        if args[:1] == ["api"]:
            return {"statuses": [{"context": "suede/gate", "state": "success"}]}
        return super().fake_gh(args)

    def test_results_on_a_merged_pr_still_show_the_review_test_and_ci(self):
        shown = self.results()
        older = "on %s (older than head %s)" % (self.reviewed[:8], self.head()[:8])
        self.assertIn("Review: pass " + older, shown)
        self.assertIn("Hands-on test: pass " + older, shown)
        self.assertIn("CI: passing", shown)

    def test_merging_an_already_merged_pr_says_it_is_merged(self):
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("PR is merged, not open", shown)


if __name__ == "__main__":
    unittest.main()
