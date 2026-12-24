import json
import os
import tempfile
import types
from unittest import mock

from suede import cli, gate, guard, ledger, lib, session
from tests import fake_github
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_guard import transcript
from tests.test_increments import ScratchRepo, ci_check, git, output_of, verdict


def tested(result, sha):
    return {"body": "<!-- suede-test: %s %s -->\n**%s**: drove the scenarios.\n" % (result, sha, result.title())}


class TesterTest(ScratchRepo):
    """Task `list` with an open PR #7; an R0 PR is merged only after its head commit is reviewed and tested."""

    def head(self):
        return git(self.repo, "rev-parse", "refs/remotes/origin/worktree-list")

    def new_commit(self, message):
        self.commit(self.worktree, message)
        self.push()
        return self.head()

    def dispatch_test(self, tier="R0", cloud=False):
        args = types.SimpleNamespace(repo=self.repo, task="list", tier=tier, size="M", brief=self.brief, role="test",
                                     cloud=cloud, force=False, final=False, fixes=None, issue=None, fix_round=False)
        return output_of(cli.cmd_dispatch, args).split("task-id: ")[1].split()[0]

    def refused_test(self, tier="R0", cloud=False):
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch_test(tier, cloud)
        self.assertFalse(os.path.exists(self.claude_log))
        return str(stopped.exception)

    def merge(self, tier="R0", files=("src/list.py",), without_test=False, automatic=False, ci="pass", checks=None):
        """Runs `suede merge` (or `automerge`) against PR #7 with one check in state `ci`, or the rows `checks` gives;
        returns (merged, printed text).

        git runs for real; GitHub commands are recorded, not run, in `self.commands`."""
        pr = dict(self.fake_gh(["pr", "view"]), body=GOOD_BODY + "\n<!-- suede: tier=%s task=list -->\n" % tier,
                  files=[{"path": name} for name in files])

        def gh(args):
            if args[0] == "api":
                return self.fake_api(args)
            return pr if args[1] == "view" else checks or [ci_check(bucket=ci)]

        commands = self.commands = []
        with fake_github.says(gh, commands.append):
            try:
                if automatic:
                    shown = output_of(cli.cmd_automerge, types.SimpleNamespace(pr=7, repo=self.repo))
                else:
                    shown = output_of(cli.cmd_merge, types.SimpleNamespace(pr=7, repo=self.repo,
                                                                           without_test=without_test))
            except SystemExit as stopped:
                self.assertNotIn(["gh", "pr", "merge"], [cmd[:3] for cmd in commands])
                return False, str(stopped)
        self.assertIn(["gh", "pr", "merge"], [cmd[:3] for cmd in commands])
        return True, shown

    def attested(self, *comments, pr=None):
        """Adds each review or hands-on test comment to PR #7, or to `pr` when given, logged as `suede verdict` logs
        a verdict the guard attested."""
        pr = pr or self.pr
        task = pr["headRefName"][len("worktree-"):]
        for comment in comments:
            pr["comments"].append(comment)
            for kind, marker in (("review_verdict", gate.VERDICT_MARKER), ("test_verdict", gate.TEST_RESULT_MARKER)):
                for result, sha in gate.results(marker, [comment["body"]]):
                    lib.log_event(kind, result=result, url=pr["url"], project="demo", task=task, sha=sha,
                                  raised=False if kind == "review_verdict" else None, attestation="a" + sha[:8],
                                  session="s" + sha[:8])

    def passed_review(self, sha):
        """A pass on `sha`, posted and logged as `suede verdict` records it."""
        self.attested(verdict("pass", sha))

    def run_verdict(self, result, cwd, pr=7, raised=False, text=None, repo=None, command=None, caller=None,
                    viewed=None):
        """Runs `suede verdict` in `cwd` from the session started in `caller` (by default `cwd`), and returns what it
        posted.

        That session starts up first, claiming its worktree's task if no session has. The guard then screens
        `command` (by default the plain spelling) and issues the attestation; when the guard refuses, the command
        runs anyway, as a spelling the guard cannot parse would. `self.screened` keeps what the guard said. `viewed`
        is what GitHub says of the PR, when that is not PR #7."""
        posted = []

        def change(cmd):
            posted.append(open(cmd[cmd.index("--body-file") + 1]).read())

        caller = caller or cwd
        output_of(session.start, {"cwd": caller, "session_id": self.session_id(caller), "source": "startup"})
        bound = lib.read_state("tasks").get(lib.find_task("demo", os.path.basename(caller))) or {}
        session_id = bound.get("session") or self.session_id(caller)
        with tempfile.NamedTemporaryFile("w", suffix=".md", dir=cwd) as body, \
                fake_github.says(viewed or self.answer, change), \
                mock.patch.object(os, "getcwd", return_value=cwd):
            body.write(text or "**%s**: drove the scenarios.\n" % result.title())
            body.flush()
            line = command or "/usr/local/suede/bin/suede verdict %s --pr %d --body-file %s%s%s" % (
                result, pr, body.name, " --raise" if raised else "", " --repo " + repo if repo else "")
            with mock.patch.dict(os.environ, {"SUEDE_ACTS_AS": "suede"}):
                self.screened = guard.screen({"tool_name": "Bash", "tool_input": {"command": line}, "cwd": caller,
                                              "session_id": session_id, "transcript_path": transcript(caller)})
            output_of(cli.cmd_verdict, types.SimpleNamespace(result=result, pr=pr, body_file=body.name, repo=repo,
                                                             raised=raised))
        return posted

    @staticmethod
    def session_id(worktree):
        return "session-" + os.path.basename(worktree)

    def record_verdict(self, result, cwd):
        """Runs `suede verdict` from the session in `cwd`; returns the comment it posted on the PR."""
        (comment,) = self.run_verdict(result, cwd)
        return comment

    def add_tester_worktree(self):
        path = os.path.join(self.repo, ".claude", "worktrees", "tester-list")
        git(self.repo, "worktree", "add", "-q", "--detach", path, "worktree-list")
        return path


class TesterDispatchTest(TesterTest):
    def test_a_tester_starts_on_sonnet_with_only_the_brief_and_the_pr_number(self):
        self.attested(verdict("pass", self.head()))
        task_id = self.dispatch_test()
        (call,) = self.claude_calls()
        self.assertIn("--worktree tester-list ", call)
        self.assertIn("--model sonnet ", call)
        self.assertIn("--agent suede:tester ", call)
        self.assertIn("--effort high ", call)
        self.assertIn("PR #7", call)
        self.assertIn("# list", call)
        for withheld in ("Adds a list.", "suede-review", "**Pass**", "WHOLE-DIFF"):
            self.assertNotIn(withheld, call)
        record = lib.read_state("tasks")[task_id]
        self.assertEqual((record["role"], record["model"], record["status"]), ("test", "sonnet", "running"))

    def test_an_r1_task_gets_no_tester(self):
        self.attested(verdict("pass", self.head()))
        self.assertIn("R0", self.refused_test(tier="R1"))

    def test_a_task_with_no_open_pr_gets_no_tester(self):
        self.pr["state"] = "CLOSED"
        self.assertIn("no open PR", self.refused_test())

    def test_a_tester_dispatched_before_the_review_passed_is_refused(self):
        self.assertIn("no passing review", self.refused_test())
        self.attested(verdict("fail", self.head()))
        self.assertIn("no passing review", self.refused_test())

    def test_a_review_of_an_earlier_commit_does_not_let_the_tester_run(self):
        self.attested(verdict("pass", self.head()))
        head = self.new_commit("increment two")
        self.assertIn(head[:8], self.refused_test())

    def test_a_tester_does_not_run_in_the_cloud(self):
        self.attested(verdict("pass", self.head()))
        self.assertIn("--cloud", self.refused_test(cloud=True))


class TestVerdictTest(TesterTest):
    def test_a_tester_records_a_test_result_and_finishes_its_task(self):
        self.record("demo-list-3", role="test", tier="R0", status="running", pr_url=None)
        comment = self.record_verdict("pass", self.add_tester_worktree())
        self.assertEqual(comment.splitlines()[0], "<!-- suede-test: pass %s -->" % self.head())
        self.assertNotIn("suede-review", comment)
        record = lib.read_state("tasks")["demo-list-3"]
        self.assertEqual((record["status"], record["verdict"]), ("tested", "pass"))

    def test_a_tester_can_record_blocked(self):
        self.record("demo-list-3", role="test", tier="R0", status="running", pr_url=None)
        comment = self.record_verdict("blocked", self.add_tester_worktree())
        self.assertEqual(comment.splitlines()[0], "<!-- suede-test: blocked %s -->" % self.head())

    def test_a_pass_that_says_nothing_was_driven_is_refused(self):
        self.record("demo-list-3", role="test", tier="R0", status="running", pr_url=None)
        tester = self.add_tester_worktree()
        for text in ("**Pass**: nothing blocked, but nothing was driven; all nine scenarios are marked not "
                     "hands-on.\n",
                     "**Pass**: I drove nothing; I read the README.\n",
                     "**Pass**: every scenario is not hands-on.\n",
                     "**Pass**: all nine scenarios are marked not hands-on.\n"):
            with self.assertRaises(SystemExit) as stopped:
                self.run_verdict("pass", tester, text=text)
            self.assertIn("Record `blocked` with the reason", str(stopped.exception))
        self.assertEqual(lib.read_state("tasks")["demo-list-3"]["status"], "running")

    def test_a_pass_that_drove_its_scenarios_is_recorded(self):
        self.record("demo-list-3", role="test", tier="R0", status="running", pr_url=None)
        tester = self.add_tester_worktree()
        for text in ("**Pass**: every scenario did what the brief says.\n\nNot hands-on: real data on the owner's "
                     "iPhone.\n\n<details><summary>Agent context</summary>\nNothing was driven against live Health "
                     "data.\n</details>\n",
                     "**Pass**: every scenario worked except the iPhone one, which is not hands-on.\n",
                     "**Pass**: every scenario I could drive worked, and the Health one is not hands-on.\n"):
            (comment,) = self.run_verdict("pass", tester, text=text)
            self.assertTrue(comment.startswith("<!-- suede-test: pass "))

    def test_blocked_that_says_nothing_was_driven_is_recorded(self):
        self.record("demo-list-3", role="test", tier="R0", status="running", pr_url=None)
        (comment,) = self.run_verdict("blocked", self.add_tester_worktree(),
                                      text="**Blocked**: nothing was driven; every scenario needs the iPhone.\n")
        self.assertTrue(comment.startswith("<!-- suede-test: blocked "))

    def test_blocked_from_any_other_session_is_refused(self):
        review = os.path.join(self.repo, ".claude", "worktrees", "review-list")
        git(self.repo, "worktree", "add", "-q", "--detach", review, "worktree-list")
        for cwd in (review, self.worktree, self.repo):
            with self.assertRaises(SystemExit) as stopped:
                self.record_verdict("blocked", cwd)
            self.assertIn("tester", str(stopped.exception))

    def test_a_reviewer_posts_what_it_posted_before(self):
        review = os.path.join(self.repo, ".claude", "worktrees", "review-list")
        git(self.repo, "worktree", "add", "-q", "--detach", review, "worktree-list")
        self.record("demo-list-2", role="review", status="running", pr_url=None)
        comment = self.record_verdict("fail", review)
        self.assertEqual(comment, "<!-- suede-review: fail %s -->\n**Fail**: drove the scenarios.\n" % self.head())
        record = lib.read_state("tasks")["demo-list-2"]
        self.assertEqual((record["status"], record["verdict"]), ("reviewed", "fail"))


class TestGateTest(TesterTest):
    def test_an_r0_pr_reviewed_and_tested_on_the_same_head_merges(self):
        self.attested(verdict("pass", self.head()), tested("pass", self.head()))
        merged, shown = self.merge()
        self.assertTrue(merged, shown)

    def test_a_failed_job_of_the_two_that_run_the_tests_blocks_the_merge(self):
        self.attested(verdict("pass", self.head()), tested("pass", self.head()))
        merged, shown = self.merge(checks=[ci_check("checks"), ci_check("javascript", "fail")])
        self.assertFalse(merged, shown)
        self.assertIn("CI is not green (0 pending, 1 not passing)", shown)

    def test_a_merge_records_how_long_ci_took_from_the_first_start_to_the_last_finish(self):
        self.attested(verdict("pass", self.head()), tested("pass", self.head()))
        self.merge(checks=[ci_check("lint", started="2026-12-16T10:00:00Z", completed="2026-12-16T10:01:00Z"),
                           ci_check("test", started="2026-12-16T10:00:30Z", completed="2026-12-16T10:03:00Z")])
        (event,) = [event for event in ledger.read_events() if event["event"] == "merged"]
        self.assertEqual((event["ci_started"], event["ci_seconds"]), (1797415200, 180))

    def test_a_failed_test_blocks_until_the_fix_is_reviewed_and_tested_again(self):
        first = self.head()
        self.attested(verdict("pass", first), tested("fail", first))
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("hands-on test failed", shown)

        self.new_commit("fix for the tester")
        scope = self.show().splitlines()[0]
        self.assertEqual(scope, "Scope: 1 commit since the pass verdict on %s; commits merged in from main are "
                                "left out." % first[:8])
        self.assertIn("no passing review", self.refused_test())

        self.attested(verdict("pass", self.head()))
        self.dispatch_test()
        self.attested(tested("pass", self.head()))
        merged, shown = self.merge()
        self.assertTrue(merged, shown)

    def test_a_blocked_test_needs_without_test(self):
        self.attested(verdict("pass", self.head()), tested("blocked", self.head()))
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("blocked", shown)
        self.assertIn("--without-test", shown)
        merged, shown = self.merge(without_test=True)
        self.assertTrue(merged, shown)
        self.assertIn("without a hands-on test", shown)

    def test_a_commit_after_the_test_passed_needs_a_new_review_and_test(self):
        first = self.head()
        self.attested(verdict("pass", first), tested("pass", first))
        self.new_commit("late change")
        merged, shown = self.merge()
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)
        self.assertIn("no passing fresh-session review", shown)

    def test_an_r1_pr_raised_to_r0_by_its_files_needs_a_tester(self):
        self.attested(verdict("pass", self.head()))
        merged, shown = self.merge(tier="R1", files=("src/list.py", "suede.json"))
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)

    def test_a_reviewed_pr_merges_at_r1_and_needs_a_tester_at_r0(self):
        self.attested(verdict("pass", self.head()))
        merged, shown = self.merge(tier="R1")
        self.assertTrue(merged, shown)
        merged, shown = self.merge(tier="R0")
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)

    def test_without_test_is_refused_unless_the_test_was_blocked(self):
        self.attested(verdict("pass", self.head()))
        merged, shown = self.merge(without_test=True)
        self.assertFalse(merged)
        self.assertIn("--without-test", shown)
        self.attested(tested("fail", self.head()))
        merged, shown = self.merge(without_test=True)
        self.assertFalse(merged)
        self.assertIn("--without-test", shown)
        self.assertIn("failed", shown)

    def test_automerge_of_an_r2_pr_needs_no_tester(self):
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"auto_merge_paths": ["README.md"], "ci_trusted": True}, handle)
        self.passed_review(self.head())
        merged, shown = self.merge(tier="R2", files=("README.md",), automatic=True)
        self.assertTrue(merged, shown)

    def test_a_pr_marked_t2_before_the_rename_needs_a_hands_on_test_on_its_head(self):
        self.attested(verdict("pass", self.head()))
        merged, shown = self.merge(tier="T2")
        self.assertFalse(merged)
        self.assertIn("no hands-on test", shown)
        self.attested(tested("pass", self.head()))
        merged, shown = self.merge(tier="T2")
        self.assertTrue(merged, shown)

    def test_a_pr_marked_t2_before_the_rename_never_automerges(self):
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"auto_merge_paths": ["README.md"], "ci_trusted": True}, handle)
        self.attested(verdict("pass", self.head()), tested("pass", self.head()))
        merged, shown = self.merge(tier="T2", files=("README.md",), automatic=True)
        self.assertFalse(merged)
        self.assertIn("PR is declared R0, not R2", shown)

    def test_a_docs_pr_marked_t0_before_the_rename_automerges_only_in_a_ci_trusted_repo(self):
        self.passed_review(self.head())
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"auto_merge_paths": ["README.md"]}, handle)
        merged, shown = self.merge(tier="T0", files=("README.md",), automatic=True)
        self.assertFalse(merged)
        self.assertIn("not marked `ci_trusted`", shown)
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"auto_merge_paths": ["README.md"], "ci_trusted": True}, handle)
        merged, shown = self.merge(tier="T0", files=("README.md",), automatic=True)
        self.assertTrue(merged, shown)
        self.assertIn("automatically, R2", shown)

    def test_the_final_review_lists_review_verdicts_and_not_test_results(self):
        self.attested(verdict("pass", self.head()), tested("fail", self.head()))
        shown = self.show(final=True)
        self.assertIn("**Pass**: reviewed.", shown)
        self.assertNotIn("suede-test", shown)
        self.assertNotIn("drove the scenarios", shown)
