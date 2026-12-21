import json
import os
import tempfile
import types
from unittest import mock

from suede import cli, gate, ledger, lib
from tests.test_carried import CarriedTest
from tests.test_increments import git, output_of, verdict

SWITCHED_ON = {"ci_trusted": True, "standard_automerge_since": "2026-12-02"}


class StandardTest(CarriedTest):
    """PR #7 on task `list` in repo `demo`, dispatched at `tier`, in a repo whose suede.json the test writes."""
    tier = "R1"

    def setUp(self):
        super().setUp()
        self.contract(SWITCHED_ON)
        self.dispatched(self.tier)

    def contract(self, values):
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump(dict({"auto_merge_paths": ["README.md"]}, **values), handle)

    def dispatched(self, tier):
        """A build of `list` was dispatched at `tier`, and its session opened or updated PR #7 and ended."""
        self.record_dispatch("demo-list-%d" % (len(lib.read_state("tasks")) + 1), tier=tier, pr_url=self.pr["url"])

    def session(self, name, dispatched=True):
        """The worktree `name` in `demo`; when `dispatched`, `suede dispatch` recorded it as the task its name says."""
        path = os.path.join(self.repo, ".claude", "worktrees", name)
        if not os.path.isdir(path):
            git(self.repo, "worktree", "add", "-q", "--detach", path, "worktree-list")
        if dispatched:
            role, task = name.split("-", 1)
            self.record("demo-%s-%s" % (task, role), task=task, role={"tester": "test"}.get(role, role),
                        status="running", pr_url=None)
        return path

    def verdict(self, result, raised=False, cwd=None, pr=None, text=None, repo=None, command=None, caller=None):
        """Runs `suede verdict` from the session in `cwd` (a review session by default) against PR #7, or against
        `pr` when given, and adds the comment it posts to PR #7's comments."""
        viewed = dict(self.fake_gh(["pr", "view"]), **(pr or {}))
        with mock.patch.object(cli, "gh_json", return_value=viewed):
            (comment,) = self.run_verdict(result, cwd or self.session("review-list"), pr=viewed["number"], raised=raised,
                                          text=text or "**%s**: reviewed %s.\n" % (result.title(),
                                                                                  viewed["headRefOid"][:8]), repo=repo,
                                          command=command, caller=caller)
        if not pr:
            self.pr["comments"].append({"body": comment})
        return comment

    def refused_verdict(self, result, **kwargs):
        with self.assertRaises(SystemExit) as stopped:
            self.verdict(result, **kwargs)
        return str(stopped.exception)

    def logged(self, kind):
        return [event for event in ledger.read_events() if event["event"] == kind]

    def automerge(self, tier="R1", files=("src/list.py",), ci="pass"):
        """Runs `suede automerge` on PR #7; GitHub names its merge commit once it merges."""
        self.pr["mergeCommit"] = {"oid": "5e1ec7ed" * 5}
        return self.merge(tier=tier, files=files, automatic=True, ci=ci)

    def assert_refused(self, expected, **kwargs):
        merged, shown = self.automerge(**kwargs)
        self.assertFalse(merged, shown)
        self.assertIn(expected, shown)
        return shown


class RecordedVerdictTest(StandardTest):
    def test_a_raise_is_posted_and_logged_on_a_pass_or_a_fail(self):
        for result in ("pass", "fail"):
            self.assertIn(gate.RAISE_MARKER, self.verdict(result, raised=True))
            event = self.logged("review_verdict")[-1]
            self.assertEqual((event["result"], event["sha"], event["raised"]), (result, self.head(), True))

    def test_a_tester_cannot_raise(self):
        self.assertIn("--raise", self.refused_verdict("pass", raised=True, cwd=self.session("tester-list")))

    def test_a_verdict_from_the_builder_worktree_or_main_checkout_is_refused(self):
        for cwd in (self.worktree, self.repo):
            for result in ("pass", "fail"):
                self.assertIn("review- worktree", self.refused_verdict(result, cwd=cwd))
        self.assertEqual(self.logged("review_verdict"), [])
        self.assertEqual(self.pr["comments"], [])

    def test_a_verdict_already_recorded_on_another_pr_is_refused_and_named(self):
        text = "**Pass**: the export keeps its columns.\n"
        other = {"number": 13, "url": "https://github.com/o/demo/pull/13", "headRefName": "worktree-export"}
        self.verdict("pass", pr=other, text=text, cwd=self.session("review-export"))
        refusal = self.refused_verdict("pass", text=text)
        self.assertIn("already recorded as a verdict on PR #13", refusal)
        self.assertEqual(self.pr["comments"], [])
        self.verdict("pass", text="**Pass**: the list renders.\n")

    def test_the_same_text_may_be_recorded_again_on_the_same_pr(self):
        text = "**Fail**: one scenario has no test.\n\n1. `a.py:3` one\n"
        self.verdict("fail", text=text)
        self.verdict("fail", text=text)
        first, second = self.logged("review_verdict")
        self.assertEqual(first["text_hash"], second["text_hash"])

    def test_a_hands_on_test_result_records_its_commit_and_text_hash(self):
        self.verdict("pass", cwd=self.session("tester-list"))
        (event,) = self.logged("test_verdict")
        self.assertEqual(event["sha"], self.head())
        self.assertTrue(event["text_hash"])


class SessionTest(StandardTest):
    """Only a review or tester session that `suede dispatch` started for PR #7's task records its result."""

    def assert_nothing_recorded(self, refusal, expected):
        self.assertIn(expected, refusal)
        self.assertEqual(self.pr["comments"], [])
        self.assertEqual(self.logged("review_verdict") + self.logged("test_verdict"), [])
        self.assert_refused("no passing fresh-session review for the current head commit")

    def folder_in_the_builder_worktree(self, name):
        return os.path.join(self.worktree, "x", ".claude", "worktrees", name)

    def test_a_git_init_named_like_a_session_inside_the_builder_worktree_cannot_record(self):
        for name in ("review-anything", "tester-anything"):
            fake = self.folder_in_the_builder_worktree(name)
            os.makedirs(fake)
            git(fake, "init", "-q")
            refusal = self.refused_verdict("pass", cwd=fake, repo=self.worktree)
            self.assert_nothing_recorded(refusal, "not a worktree of %s" % self.repo)

    def test_a_clone_named_as_the_dispatched_session_cannot_record(self):
        for name in ("review-list", "tester-list"):
            self.session(name)
            clone = self.folder_in_the_builder_worktree(name)
            git(self.worktree, "clone", "-q", self.origin, clone)
            refusal = self.refused_verdict("pass", cwd=clone, repo=self.worktree)
            self.assert_nothing_recorded(refusal, "not a worktree of %s" % self.repo)

    def test_a_worktree_named_for_the_task_that_no_dispatch_recorded_cannot_record(self):
        for name in ("review-list", "tester-list"):
            refusal = self.refused_verdict("pass", cwd=self.session(name, dispatched=False))
            self.assert_nothing_recorded(refusal, "no `suede dispatch --role %s` of task `list` started %s"
                                         % ({"tester": "test"}.get(name.split("-")[0], "review"), name))

    def test_a_worktree_of_the_dispatched_name_somewhere_else_in_the_repo_cannot_record(self):
        for name in ("review-list", "tester-list"):
            self.session(name)
            elsewhere = self.folder_in_the_builder_worktree(name)
            git(self.repo, "worktree", "add", "-q", "--detach", elsewhere, "worktree-list")
            refusal = self.refused_verdict("pass", cwd=elsewhere)
            self.assert_nothing_recorded(refusal, "is not the worktree `suede dispatch` started")

    def test_a_dispatched_session_of_one_role_cannot_record_as_the_other(self):
        self.session("review-list")
        refusal = self.refused_verdict("pass", cwd=self.session("tester-list", dispatched=False))
        self.assert_nothing_recorded(refusal, "no `suede dispatch --role test` of task `list` started tester-list")

    def test_a_dispatched_session_for_another_task_cannot_record_on_this_pr(self):
        for name in ("review-other", "tester-other"):
            refusal = self.refused_verdict("pass", cwd=self.session(name))
            self.assert_nothing_recorded(refusal, "PR #7 is task `list`; this session is %s" % name)

    def test_the_dispatched_reviewer_and_tester_record(self):
        self.verdict("pass")
        self.verdict("pass", cwd=self.session("tester-list"))
        self.assertEqual([event["result"] for event in self.logged("review_verdict") + self.logged("test_verdict")],
                         ["pass", "pass"])
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)


class AdmissionTest(StandardTest):
    def test_a_reviewed_r1_pr_merges_automatically_in_a_switched_on_repo(self):
        self.verdict("pass")
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)
        self.assertIn("automatically, R1", shown)
        (event,) = self.logged("merged")
        self.assertEqual((event["tier"], event["automatic"]), ("R1", True))

    def test_each_failing_condition_prints_its_own_line(self):
        self.verdict("pass")
        self.new_commit("one more")
        shown = self.assert_refused("CI is not green", ci="fail")
        self.assertIn("no passing fresh-session review for the current head commit", shown)

    def test_a_new_commit_after_the_review_needs_a_new_review(self):
        self.passed_review(self.head())
        self.new_commit("one more")
        self.assert_refused("no passing fresh-session review for the current head commit")
        self.verdict("pass")
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)

    def test_an_r1_task_with_no_dispatch_in_the_ledger_is_not_admitted(self):
        with open(lib.state_path("ledger", "events.jsonl"), "w"):
            pass
        self.verdict("pass")
        self.assert_refused("no dispatch of task `list` is in the ledger")

    def test_a_switch_date_that_is_not_a_date_does_not_switch_it_on(self):
        self.contract(dict(SWITCHED_ON, standard_automerge_since="soon"))
        self.verdict("pass")
        shown = self.assert_refused('`standard_automerge_since` in suede.json is "soon", not a YYYY-MM-DD date')
        self.assertIn("changed files put this at R1; only R2 merges without the user", shown)


class SensitiveTest(StandardTest):
    def test_a_migration_is_r0_by_its_path_whatever_the_body_says(self):
        self.verdict("pass")
        self.assert_refused("changed files put this at R0; only R2 and R1 merge without the user",
                            files=("db/migrations/0042.sql",))

    def test_a_pr_declared_r0_never_merges_automatically(self):
        self.verdict("pass")
        self.assert_refused("PR is declared R0, not R2 or R1", tier="R0")

    def test_a_task_dispatched_as_r0_stays_r0_when_its_body_says_r1(self):
        self.dispatched("R0")
        self.verdict("pass")
        self.assert_refused("task `list` was dispatched as R0; only R2 and R1 merge without the user")

    def test_a_task_dispatched_as_r0_needs_a_hands_on_test_whatever_its_body_says(self):
        self.dispatched("R0")
        self.verdict("pass")
        merged, shown = self.merge(tier="R1")
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)


class RaisedTest(StandardTest):
    def test_a_raised_pass_never_merges_automatically(self):
        self.verdict("pass", raised=True)
        self.assert_refused("raised to R0 by review")

    def test_a_later_unraised_pass_on_a_new_commit_is_still_r0(self):
        self.verdict("fail", raised=True)
        self.new_commit("fix after review")
        self.verdict("pass")
        self.assertFalse(self.logged("review_verdict")[-1]["raised"])
        self.assert_refused("raised to R0 by review")

    def test_suede_merge_asks_for_the_hands_on_test_of_a_raised_pr(self):
        self.verdict("pass", raised=True)
        merged, shown = self.merge(tier="R1")
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)
        self.attested({"body": gate.TEST_MARKER % ("pass", self.head()) + "\n**Pass**: drove it.\n"})
        merged, shown = self.merge(tier="R1")
        self.assertTrue(merged, shown)
        self.assertEqual(self.logged("merged")[-1]["tier"], "R0")

    def test_a_raise_posted_as_a_raw_comment_still_counts(self):
        self.verdict("pass")
        self.pr["comments"].append({"body": gate.RAISE_MARKER + "\nThis deletes accounts.\n"})
        self.assert_refused("raised to R0 by review")


class UnswitchedTest(StandardTest):
    def test_an_r1_pr_waits_for_the_owner_exactly_as_today(self):
        self.contract({"ci_trusted": True})
        self.verdict("pass")
        merged, shown = self.automerge()
        self.assertFalse(merged)
        self.assertEqual(shown.splitlines()[1:], ["  - changed files put this at R1; only R2 merges without the user",
                                                 "  - PR is declared R1, not R2"])

    def test_an_untrusted_ci_keeps_r1_waiting_even_when_switched_on(self):
        self.contract(dict(SWITCHED_ON, ci_trusted=False))
        self.verdict("pass")
        self.assert_refused("this repo is not marked `ci_trusted` in suede.json")


class RoutineTest(StandardTest):
    tier = "R2"

    def test_a_docs_pr_with_a_recorded_pass_merges_automatically(self):
        self.contract({"ci_trusted": True})
        self.verdict("pass")
        merged, shown = self.automerge(tier="R2", files=("README.md",))
        self.assertTrue(merged, shown)
        self.assertIn("automatically, R2", shown)

    def test_a_docs_pr_with_only_a_comment_pass_does_not(self):
        self.contract({"ci_trusted": True})
        self.pr["comments"] = [verdict("pass", self.head())]
        self.assert_refused("has no guard attestation in the ledger",
                            tier="R2", files=("README.md",))

    def test_a_docs_pr_of_a_task_dispatched_as_r1_waits_for_the_user(self):
        self.contract({"ci_trusted": True})
        self.dispatched("R1")
        self.verdict("pass")
        self.assert_refused("task `list` was dispatched as R1; only R2 merges without the user",
                            tier="R2", files=("README.md",))


class ForgeryTest(StandardTest):
    def test_a_pass_posted_with_gh_pr_comment_is_not_accepted(self):
        self.pr["comments"] = [verdict("pass", self.head())]
        self.assert_refused("has no guard attestation in the ledger")

    def test_a_comment_pass_after_a_recorded_fail_is_not_accepted(self):
        self.verdict("fail")
        self.pr["comments"].append(verdict("pass", self.head()))
        self.assert_refused("has no guard attestation in the ledger")


class CarriedLedgerPassTest(StandardTest):
    def test_a_recorded_pass_carries_over_a_clean_update_from_main(self):
        self.verdict("pass")
        self.main_moves_on()
        self.update_branch()
        merged, shown = self.automerge()
        self.assertTrue(merged, shown)
        self.assertIn(self.carried_line("Review", "pass", "1 clean merge"), shown)

    def test_a_recorded_pass_does_not_carry_over_a_merge_with_an_edit(self):
        self.verdict("pass")
        self.main_moves_on()
        self.builder_merges("origin/main", edit=("increment-one.txt", "changed in the merge\n"))
        self.pr["comments"].append(verdict("pass", self.head()))
        self.assert_refused("has no guard attestation in the ledger")
