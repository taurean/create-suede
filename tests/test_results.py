import os
import types
from unittest import mock

from suede import cli, lib
from tests.test_increments import PR_URL, ScratchRepo, ci_check, git, output_of, verdict
from tests.test_tester import tested

RUN_LINK = "https://github.com/o/demo/actions/runs/41/job/%d"


def check(bucket, name, job=1, workflow="suede-ci"):
    return ci_check(name, bucket, workflow, RUN_LINK % job)


class ResultsTest(ScratchRepo):
    """PR #7 on task `list`; `gh` on PATH serves failed-step logs of 100 numbered lines, except for job 999."""

    def setUp(self):
        super().setUp()
        self.checks = []
        self.gh_log = os.path.join(os.path.dirname(self.repo), "gh.log")
        gh = os.path.join(os.path.dirname(self.repo), "bin", "gh")
        with open(gh, "w") as handle:
            handle.write('#!/bin/sh\necho "$*" >> "%s"\n'
                         'if [ "$4" = 999 ]; then echo "failed to get run log: HTTP 410" >&2; exit 1; fi\n'
                         'i=1; while [ $i -le 100 ]; do echo "job $4 line $i"; i=$((i+1)); done\n' % self.gh_log)
        self.gh_calls = mock.patch.object(cli, "gh_json", side_effect=self.fake_results_gh)
        self.gh_json = self.gh_calls.start()
        self.addCleanup(self.gh_calls.stop)

    def fake_results_gh(self, args, cwd=None):
        if args[:2] == ["pr", "checks"]:
            return self.checks or None
        return self.fake_gh(args, cwd)

    def head(self):
        return git(self.repo, "rev-parse", "refs/remotes/origin/worktree-list")

    def results(self, cwd=None, log=False, pr=7):
        with mock.patch.object(os, "getcwd", return_value=cwd or self.repo):
            return output_of(cli.cmd_results, types.SimpleNamespace(pr=pr, repo=self.repo, log=log))

    def worktree_for(self, name):
        path = os.path.join(self.repo, ".claude", "worktrees", name)
        git(self.repo, "worktree", "add", "-q", "--detach", path, "worktree-list")
        return path


class ResultsReportTest(ResultsTest):
    def test_the_header_names_the_pr_and_its_head(self):
        self.pr["isDraft"] = True
        shown = self.results().splitlines()
        self.assertEqual(shown[:3], ["#7 Add list [OPEN, draft]", "https://github.com/o/demo/pull/7",
                                     "head " + self.head()[:8]])

    def test_a_failed_test_on_the_head_shows_its_whole_report_while_ci_is_pending(self):
        head = self.head()
        report = ("**Fail**: scenario 2 broke.\n\nThe list kept the deleted item.\n\n"
                  "<details><summary>Agent context</summary>\n\nClicked delete twice.\n</details>")
        self.pr["comments"] = [verdict("pass", head),
                               {"body": "<!-- suede-test: fail %s -->\n%s\n" % (head, report)}]
        self.checks = [check("pass", "lint"), check("pending", "test")]
        shown = self.results()
        self.assertIn("Review: pass on %s (head)\n**Pass**: reviewed.\n" % head[:8], shown)
        self.assertIn("Hands-on test: fail on %s (head)\n%s\n" % (head[:8], report), shown)
        self.assertNotIn("suede-test", shown)
        self.assertNotIn("suede-review", shown)
        self.assertIn("CI: pending\n  pass     lint\n  pending  test\n", shown)

    def test_a_test_older_than_the_reviewed_fix_says_so(self):
        first = self.head()
        self.pr["comments"] = [verdict("pass", first), tested("pass", first)]
        self.commit(self.worktree, "fix B")
        self.push()
        fix = self.head()
        self.pr["comments"].append(verdict("pass", fix))
        self.checks = [check("pass", "test"), check("skipping", "deploy")]
        shown = self.results()
        self.assertIn("Review: pass on %s (head)" % fix[:8], shown)
        self.assertIn("Hands-on test: pass on %s (older than head %s)" % (first[:8], fix[:8]), shown)
        self.assertIn("CI: passing\n", shown)

    def test_only_the_later_of_two_test_runs_on_the_head_is_shown(self):
        head = self.head()
        self.pr["comments"] = [verdict("pass", head), tested("blocked", head), tested("pass", head)]
        shown = self.results()
        self.assertIn("Hands-on test: pass on %s (head)" % head[:8], shown)
        self.assertNotIn("Blocked", shown)

    def test_a_t1_pr_with_only_reviews_and_no_checks(self):
        head = self.head()
        self.pr["comments"] = [verdict("fail", head), verdict("pass", head)]
        shown = self.results()
        self.assertIn("Review: pass on %s (head)" % head[:8], shown)
        self.assertNotIn("**Fail**", shown)
        self.assertIn("Hands-on test: none recorded", shown)
        self.assertIn("CI: no checks reported", shown)

    def test_a_pr_with_no_verdicts(self):
        self.assertIn("Review: none recorded", self.results())

    def test_a_failed_or_cancelled_check_makes_ci_failing(self):
        self.checks = [check("pending", "lint"), check("cancel", "test")]
        self.assertIn("CI: failing\n", self.results())

    def test_an_unknown_pr_fails(self):
        with mock.patch.object(cli, "gh_json", return_value=None), self.assertRaises(SystemExit) as stopped:
            self.results(pr=70)
        self.assertIn("no PR found for 70", str(stopped.exception))


class ResultsTimeTest(ResultsTest):
    def time_line(self):
        lines = [line for line in self.results().splitlines() if line.startswith("Time: ")]
        self.assertEqual(len(lines), 1, lines)
        return lines[0]

    def test_the_goal_and_each_step_that_ran_are_on_one_line(self):
        self.checks = [ci_check("lint", started="2026-12-16T10:00:00Z", completed="2026-12-16T10:01:00Z"),
                       ci_check("test", started="2026-12-16T10:00:30Z", completed="2026-12-16T10:03:00Z"),
                       ci_check("deploy", "skipping", started="0001-01-01T00:00:00Z", completed="0001-01-01T00:00:00Z")]
        slug = dict(project="demo", task="list")
        for minute, kind, fields in (
                (1, "goal_started", dict(slug, session="o")),
                (5, "task_dispatched", dict(slug, role="build", tier="R1", task_id="b1", orchestrator="o")),
                (5, "session_start", dict(session="w", task_id="b1", source="startup")),
                (6, "turn_ended", dict(session="o", pending=1, began=0, owner=True)),
                (14, "pr_opened", dict(slug, tier="R1", url=PR_URL)),
                (15, "turn_ended", dict(session="w", task_id="b1", pending=0, began=300, owner=True, claude_seconds=180)),
                (16, "task_dispatched", dict(slug, role="review", tier="R1", orchestrator="o")),
                (20, "review_verdict", dict(slug, result="pass", url=PR_URL))):
            with mock.patch.object(lib.time, "time", return_value=minute * 60):
                lib.log_event(kind, **fields)
        self.assertEqual(self.time_line(), "Time: goal 20.0m · plan 5.0m · build 9.0m (Claude 3.0m, commands 6.0m) · "
                                           "review 4.0m · CI 3.0m · gaps 2.0m")

    def test_ci_that_is_still_running_has_no_time_yet(self):
        self.checks = [ci_check("lint", started="2026-12-16T10:00:00Z", completed="2026-12-16T10:01:00Z"),
                       ci_check("test", "pending", started="2026-12-16T10:00:30Z", completed="0001-01-01T00:00:00Z")]
        self.assertEqual(self.time_line(), "Time: goal not recorded: no start")


class ResultsLogTest(ResultsTest):
    def test_log_prints_the_last_80_lines_of_each_failing_check(self):
        self.checks = [check("pass", "lint", job=1), check("fail", "unit tests", job=2)]
        shown = self.results(log=True)
        tail = shown.split("Log: unit tests\n")[1].splitlines()
        self.assertEqual(tail[0], "job 2 line 21")
        self.assertEqual(tail[79], "job 2 line 100")
        self.assertNotIn("job 1 line", shown)
        self.assertNotIn("Log: lint", shown)

    def test_log_with_nothing_failing_prints_nothing_extra(self):
        self.checks = [check("pass", "lint")]
        self.assertEqual(self.results(log=True), self.results())
        self.assertFalse(os.path.exists(self.gh_log))

    def test_an_unreadable_log_is_reported_and_the_rest_still_print(self):
        self.checks = [check("fail", "build", job=999), check("fail", "test", job=3),
                       ci_check("external", "fail", "", "https://ci.example.com/7")]
        shown = self.results(log=True)
        self.assertIn("Log: build\ncannot read the log: failed to get run log: HTTP 410\n", shown)
        self.assertIn("job 3 line 100", shown)
        self.assertIn("Log: external\ncannot read the log: https://ci.example.com/7 is not a GitHub Actions job\n",
                      shown)


class ResultsRefusalTest(ResultsTest):
    def test_testers_are_refused_by_their_worktree_before_github_is_called(self):
        with self.assertRaises(SystemExit) as stopped:
            self.results(cwd=self.worktree_for("tester-list"))
        self.assertIn("tester-list", str(stopped.exception))
        self.gh_json.assert_not_called()

    def test_a_reviewer_sees_the_review_and_ci_but_not_the_hands_on_test(self):
        head = self.head()
        self.pr["comments"] = [verdict("pass", head), tested("fail", head)]
        self.checks = [check("pass", "test")]
        shown = self.results(cwd=self.worktree_for("review-list"))
        self.assertTrue(shown.startswith("#7 Add list"), shown)
        self.assertIn("Review: pass on %s (head)" % head[:8], shown)
        self.assertIn("CI: passing\n", shown)
        self.assertNotIn("Hands-on test", shown)
        self.assertNotIn("Fail", shown)

    def test_the_builder_and_the_orchestrator_get_results(self):
        for cwd in (self.worktree, self.repo):
            self.assertTrue(self.results(cwd=cwd).startswith("#7 Add list"))


class ResultsAfterAWebMergeTest(ResultsTest):
    """PR #7 merged in the web UI. Its head's checks are its CI, the `suede/gate` status still pending, and the
    `suede-gate` workflow's own job, which GitHub attaches to the same commit and which failed."""

    OWN_CHECKS = [check("pending", "suede/gate", workflow=""), check("fail", "gate", job=9, workflow="suede-gate")]

    def setUp(self):
        super().setUp()
        self.pr["state"] = "MERGED"
        self.statuses = [{"context": "suede/gate", "state": "pending"}]
        self.checks = [check("pass", "checks")] + self.OWN_CHECKS

    def fake_results_gh(self, args, cwd=None):
        if args[:1] == ["api"]:
            self.assertEqual(args, ["api", "repos/{owner}/{repo}/commits/%s/status" % self.head()])
            return {"statuses": self.statuses}
        return super().fake_results_gh(args, cwd)

    def outside_line(self):
        lines = [line for line in self.results().splitlines() if line.startswith("Merged outside the Suede gate")]
        return lines[0] if lines else ""

    def test_a_web_merge_before_any_review_names_the_missing_review(self):
        self.assertEqual(self.outside_line(), "Merged outside the Suede gate: head %s has no suede/gate success; "
                                              "missing on that commit: review" % self.head()[:8])

    def test_an_r0_merged_without_its_test_and_with_failing_ci_names_both(self):
        self.pr["body"] = "Adds a list.\n\n<!-- suede: tier=R0 task=list -->\n"
        self.pr["comments"] = [verdict("pass", self.head())]
        self.checks = [check("fail", "checks")] + self.OWN_CHECKS
        self.assertTrue(self.outside_line().endswith("missing on that commit: hands-on test, CI"))

    def test_a_web_merge_after_everything_passed_still_says_it_skipped_the_gate(self):
        self.pr["comments"] = [verdict("pass", self.head())]
        self.assertTrue(self.outside_line().endswith("review and CI had passed on that commit"))

    def test_ci_that_passed_reads_passing_though_the_gates_own_job_failed(self):
        self.assertTrue(self.results(log=True).endswith("CI: passing\n  pass     checks\n"))

    def test_a_merge_through_the_gate_says_nothing_more(self):
        self.statuses = [{"context": "suede/gate", "state": "success"}]
        self.assertEqual(self.outside_line(), "")

    def test_a_pr_suede_merge_merged_before_the_gate_status_existed_is_not_reported(self):
        self.statuses = []
        lib.log_event("merged", url=PR_URL, project="demo", tier="R1", automatic=False, base_sha=None)
        self.assertEqual(self.outside_line(), "")

    def test_an_open_pr_reads_no_status(self):
        self.pr["state"] = "OPEN"
        self.assertEqual(self.outside_line(), "")
