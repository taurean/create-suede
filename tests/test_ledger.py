import json
import os
import subprocess
import tempfile
import time
import types
import unittest
from unittest import mock

from suede import attestation, cli, lib
from tests.test_increments import ScratchRepo, output_of

START = int(time.time()) - 86400


def url(number, project="demo"):
    return "https://github.com/o/%s/pull/%d" % (project, number)


def at(minute, kind, **fields):
    return dict(ts=START + int(minute * 60), event=kind, **fields)


def dispatched(minute, role="build", task="list", project="demo", tier="R1", **fields):
    return at(minute, "task_dispatched", project=project, task=task, role=role, tier=tier, **fields)


def opened(minute, number=7, task="list", project="demo", tier="R1", **fields):
    fields.setdefault("url", url(number, project))
    return at(minute, "pr_opened", project=project, task=task, tier=tier, **fields)


def reviewed(minute, result, findings=None, number=7, notes=None):
    return at(minute, "review_verdict", result=result, url=url(number), project="demo", task="list",
              findings=findings, notes=notes)


def tested(minute, result, findings=0, number=7):
    return at(minute, "test_verdict", result=result, url=url(number), project="demo", task="list",
              findings=findings)


def merged(minute, number=7, tier="R1"):
    return at(minute, "merged", url=url(number), project="demo", tier=tier, automatic=False)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.events_file = lib.state_path("ledger", "events.jsonl")
        self.addCleanup(lambda: os.path.exists(self.events_file) and os.unlink(self.events_file))
        lib.write_state("tasks", {})
        self.addCleanup(lib.write_state, "tasks", {})

    def ledger(self, events, days=30):
        with open(self.events_file, "w") as handle:
            for event in events:
                handle.write((event if isinstance(event, str) else json.dumps(
                    {key: value for key, value in event.items() if value is not None})) + "\n")
        return output_of(cli.cmd_ledger, types.SimpleNamespace(days=days))

    def block(self, output, number, project="demo"):
        """The lines of the PR block for #number: its heading and the two lines under it."""
        lines = output.splitlines()
        for index, line in enumerate(lines):
            if line.strip().startswith(project + " ·") and line.rstrip().endswith("#%d" % number):
                return "\n".join(lines[index:index + 3])
        self.fail("no block for %s #%d in:\n%s" % (project, number, output))


class PullRequestBlockTest(LedgerTest):
    def test_an_r1_pr_that_passed_its_first_review_and_was_merged(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"),
                                        reviewed(13, "pass", 0), merged(40)]), 7)
        self.assertIn("demo · list · R1 · #7", block)
        self.assertIn("build 10.0m · review 2.0m · test - · fix - · merge wait 27.0m", block)
        self.assertIn("review rounds 1 (0 failed) · findings 0 · notes ? · follow-ups 0", block)

    def test_a_failed_review_then_a_fix_build_then_a_pass(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(13, "fail", 3),
                                        dispatched(14), opened(20), dispatched(21, "review"),
                                        reviewed(22, "pass", 0)]), 7)
        self.assertIn("build 10.0m · review 3.0m · test - · fix 6.0m · merge wait not recorded", block)
        self.assertIn("review rounds 2 (1 failed) · findings 3, 0", block)

    def test_an_r0_test_fail_is_a_fix_round_and_both_tester_runs_count(self):
        block = self.block(self.ledger([dispatched(0), opened(10, tier="R0"), dispatched(11, "review"),
                                        reviewed(12, "pass", 0), dispatched(13, "test"), tested(20, "fail", 2),
                                        dispatched(21), opened(25, tier="R0"), dispatched(26, "review"),
                                        reviewed(27, "pass", 0), dispatched(28, "test"), tested(33, "pass"),
                                        merged(50, tier="R0")]), 7)
        self.assertIn("demo · list · R0 · #7", block)
        self.assertIn("build 10.0m · review 2.0m · test 12.0m · fix 4.0m · merge wait 17.0m", block)
        self.assertIn("review rounds 2 (0 failed) · findings 0, 0", block)

    def test_a_blocked_tester_then_a_merge_without_the_test(self):
        block = self.block(self.ledger([dispatched(0), opened(10, tier="R0"), dispatched(11, "review"),
                                        reviewed(12, "pass", 0), dispatched(13, "test"), tested(20, "blocked"),
                                        merged(30, tier="R0")]), 7)
        self.assertIn("test 7.0m · fix - · merge wait 10.0m", block)

    def test_a_planned_increment_after_a_passing_review_is_build_time(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(12, "pass", 0),
                                        dispatched(13, increment=2), opened(20), dispatched(21, "review"),
                                        reviewed(22, "pass", 1)]), 7)
        self.assertIn("build 17.0m · review 2.0m · test - · fix -", block)

    def test_a_builder_redispatched_after_a_draft_stop_is_build_time(self):
        block = self.block(self.ledger([dispatched(0), opened(10, draft=True), dispatched(30, increment=2),
                                        opened(35, draft=False)]), 7)
        self.assertIn("build 15.0m · review - · test - · fix -", block)

    def test_a_pr_merged_on_github_or_still_open_has_no_merge_wait(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"),
                                        reviewed(12, "pass", 0)]), 7)
        self.assertIn("merge wait not recorded", block)

    def test_a_dispatch_after_the_merge_belongs_to_the_next_pr_of_the_slug(self):
        output = self.ledger([dispatched(0), opened(10), merged(20), dispatched(30), opened(32, number=8)])
        self.assertIn("build 10.0m", self.block(output, 7))
        self.assertIn("build 2.0m", self.block(output, 8))

    def test_prs_with_no_event_in_the_window_are_left_out(self):
        output = self.ledger([dispatched(-3 * 1440), opened(-3 * 1440 + 10, number=6),
                              merged(-3 * 1440 + 20, number=6), dispatched(0), opened(5)],
                             days=2)
        self.assertIn("#7", output)
        self.assertNotIn("#6", output)


class TestOutcomeTest(LedgerTest):
    def test_an_r0_pr_blocked_twice_then_passed_lists_each_run_in_order(self):
        block = self.block(self.ledger([dispatched(0), opened(10, tier="R0"), dispatched(11, "review"),
                                        reviewed(12, "pass", 0), dispatched(13, "test"), tested(20, "blocked"),
                                        dispatched(21, "test"), tested(25, "blocked"), dispatched(26),
                                        opened(30, tier="R0"), dispatched(31, "review"), reviewed(32, "pass", 0),
                                        dispatched(33, "test"), tested(40, "pass"), merged(50, tier="R0")]), 7)
        self.assertIn("test 18.0m", block)
        self.assertTrue(block.endswith("follow-ups 0 · tests blocked, blocked, pass"), block)

    def test_a_pr_merged_without_the_test_after_one_blocked_run(self):
        block = self.block(self.ledger([dispatched(0), opened(10, tier="R0"), dispatched(11, "review"),
                                        reviewed(12, "pass", 0), dispatched(13, "test"), tested(20, "blocked"),
                                        merged(30, tier="R0")]), 7)
        self.assertTrue(block.endswith(" · tests blocked"), block)

    def test_an_r1_pr_with_no_tester_shows_no_tests_in_its_block_and_tier(self):
        output = self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(13, "fail", 3),
                              dispatched(14), opened(20), dispatched(21, "review"), reviewed(22, "pass", 0)])
        self.assertTrue(self.block(output, 7).endswith("follow-ups 0 · tests -"), self.block(output, 7))
        self.assertIn("follow-ups 0 · tests -", output.split("by tier:")[1])

    def test_a_tier_counts_every_run_across_its_prs_in_pass_fail_blocked_order(self):
        output = self.ledger([opened(0, tier="R0"), tested(1, "blocked"), tested(2, "blocked"), tested(3, "pass"),
                              opened(0, number=8, task="other", tier="R0"),
                              opened(0, number=9, task="third", tier="R0"),
                              at(1, "test_verdict", result="fail", url=url(9), project="demo", task="third")])
        self.assertIn("follow-ups 0 · tests 4: 1 pass, 1 fail, 2 blocked", output.split("by tier:")[1])
        self.assertTrue(self.block(output, 8).endswith("tests -"), self.block(output, 8))

    def test_outcomes_with_a_count_of_zero_are_left_out(self):
        output = self.ledger([opened(0, tier="R0"), tested(1, "blocked"), tested(2, "pass"), tested(3, "blocked")])
        self.assertIn("· tests 3: 1 pass, 2 blocked", output.split("by tier:")[1])

    def test_an_unexpected_or_missing_result_is_counted_as_itself(self):
        output = self.ledger([opened(0, tier="R0"), tested(1, "skipped"), tested(2, None), tested(3, "pass")])
        self.assertTrue(self.block(output, 7).endswith("tests skipped, ?, pass"), self.block(output, 7))
        self.assertIn("· tests 3: 1 pass, 1 skipped, 1 ?", output.split("by tier:")[1])


class OlderEventsTest(LedgerTest):
    def test_rounds_recorded_before_findings_existed_show_a_question_mark(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(12, "fail"),
                                        dispatched(13), opened(15), dispatched(16, "review"),
                                        reviewed(17, "pass", 0)]), 7)
        self.assertIn("review rounds 2 (1 failed) · findings ?, 0", block)

    def test_a_pr_whose_build_was_never_dispatched_and_a_warning_in_place_of_a_url(self):
        output = self.ledger([at(0, "session_start", project="demo"), "not json",
                              opened(5, task="agent-x", url="  - Event subscriptions are in preview"),
                              opened(6, number=9, task="agent-x")])
        block = self.block(output, 9)
        self.assertIn("build not recorded · review - · test - · fix - · merge wait not recorded", block)
        self.assertNotIn("Event subscriptions", output)


class NotesTest(LedgerTest):
    def test_a_fail_with_findings_then_a_pass_with_notes_shows_both_per_round(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"),
                                        reviewed(13, "fail", 3, notes=2), dispatched(14), opened(20),
                                        dispatched(21, "review"), reviewed(22, "pass", 0, notes=1)]), 7)
        self.assertIn("review rounds 2 (1 failed) · findings 3, 0 · notes 2, 1 · follow-ups 0", block)

    def test_rounds_recorded_before_notes_existed_show_a_question_mark(self):
        block = self.block(self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(12, "fail", 4),
                                        dispatched(13), opened(15), dispatched(16, "review"),
                                        reviewed(17, "pass", 0, notes=2)]), 7)
        self.assertIn("findings 4, 0 · notes ?, 2 · follow-ups 0", block)

    def test_the_tier_summary_does_not_count_notes(self):
        output = self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(12, "pass", 0, notes=3)])
        self.assertNotIn("notes", output.split("by tier:")[1])


class TierSummaryTest(LedgerTest):
    def test_medians_count_only_the_prs_that_recorded_the_stage(self):
        output = self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(13, "fail", 3),
                              dispatched(14), opened(20), dispatched(21, "review"), reviewed(22, "pass", 0),
                              merged(30),
                              dispatched(0, task="other"), opened(4, number=8, task="other"),
                              dispatched(5, "review", task="other"), reviewed(9, "fail", 1, number=8),
                              opened(40, number=9, task="agent-x")])
        summary = output.split("by tier:")[1]
        self.assertIn("R1 · 3 PRs", summary)
        self.assertIn("median build 7.0m (2) · review 3.5m (2) · test - · fix 6.0m (1) · merge wait 8.0m (1)",
                      summary)
        self.assertIn("review rounds 3 (2 failed) · 2.0 findings per failed round · follow-ups 0", summary)

    def test_failed_rounds_with_no_findings_recorded_show_a_question_mark(self):
        output = self.ledger([dispatched(0), opened(10), dispatched(11, "review"), reviewed(12, "fail")])
        self.assertIn("review rounds 1 (1 failed) · ? findings per failed round", output.split("by tier:")[1])


class FormerTierLabelTest(LedgerTest):
    """Events and tasks recorded before the rename say T0, T1 or T2."""

    def test_old_and_new_labels_print_as_r_and_group_under_r(self):
        output = self.ledger([dispatched(0, tier="T1"), opened(10, tier="T1"), merged(20, tier="T1"),
                              dispatched(0, task="auth", tier="T2"), opened(10, number=8, task="auth", tier="T2"),
                              dispatched(0, task="table", tier="R1"), opened(10, number=9, task="table")])
        self.assertIn("demo · list · R1 · #7", output)
        self.assertIn("demo · auth · R0 · #8", output)
        self.assertIn("demo · table · R1 · #9", output)
        groups = [line.strip() for line in output.split("by tier:")[1].splitlines() if line.startswith("  R")]
        self.assertEqual(groups, ["R0 · 1 PRs", "R1 · 2 PRs"])
        self.assertNotRegex(output, r"\bT[0-2]\b")

    def test_an_increment_first_dispatched_as_t2_is_one_r0_pr(self):
        output = self.ledger([dispatched(0, tier="T2"), opened(10, tier="T2"), dispatched(11, "review", tier="T2"),
                              reviewed(12, "pass", 0), dispatched(20, tier="R0"), opened(30, tier="R0"),
                              merged(40, tier="R0")])
        self.assertIn("demo · list · R0 · #7", output)
        self.assertEqual(output.split("by tier:")[1].count(" PRs"), 1)
        self.assertIn("R0 · 1 PRs", output)

    def test_an_old_task_record_prints_its_r_tier(self):
        lib.write_state("tasks", {"demo-list-1": {"project": "demo", "repo": "/nowhere", "task": "list", "tier": "T1",
                                                  "size": "M", "estimate_min": 8, "started": START,
                                                  "pr_opened": START + 600}})
        self.assertIn("task demo · list R1/M: estimated 8m, took 10m", self.ledger([]))


class FollowUpTest(LedgerTest):
    def test_a_later_dispatch_with_fixes_on_the_same_project_is_a_follow_up(self):
        output = self.ledger([dispatched(0), opened(10, number=9), merged(20, number=9),
                              dispatched(30, task="repair", fixes=9)])
        self.assertIn("follow-ups 1", self.block(output, 9))
        self.assertIn("follow-ups 1", output.split("by tier:")[1])

    def test_fixes_naming_a_pr_on_another_project_is_not_a_follow_up(self):
        output = self.ledger([dispatched(0), opened(10, number=9), merged(20, number=9),
                              dispatched(30, task="repair", project="elsewhere", fixes=9)])
        self.assertIn("follow-ups 0", self.block(output, 9))


class RevertTest(ScratchRepo, LedgerTest):
    def setUp(self):
        ScratchRepo.setUp(self)
        LedgerTest.setUp(self)

    def test_a_revert_of_the_pr_on_local_main_is_a_follow_up(self):
        for subject in ('Add list (#7)', 'Revert "Add list (#7)"', 'Revert "Add table (#70)" (#71)'):
            subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", subject], cwd=self.repo, check=True)
        lib.write_state("tasks", {"demo-list-1": {"project": "demo", "repo": self.repo, "task": "list",
                                                  "tier": "R1", "size": "M", "estimate_min": 8, "started": START}})
        output = self.ledger([dispatched(0), opened(10), merged(20), opened(30, number=70, task="table")])
        self.assertIn("follow-ups 1", self.block(output, 7))
        self.assertIn("follow-ups 1", self.block(output, 70))


class ExistingLinesTest(LedgerTest):
    def test_sessions_prompts_and_estimates_still_print(self):
        lib.write_state("tasks", {"demo-list-1": {"project": "demo", "repo": "/nowhere", "task": "list", "tier": "R1",
                                                  "size": "M", "estimate_min": 8, "started": START,
                                                  "pr_opened": START + 600}})
        output = self.ledger([at(0, "session_start"), at(1, "permission_request", tool="Bash", input="ls -la x"),
                              dispatched(0), opened(10)])
        self.assertIn("last 30 days: 1 sessions, 1 approval prompts (1.0 per session)", output)
        self.assertIn("most frequent prompts:", output)
        self.assertIn("task demo · list R1/M: estimated 8m, took 10m", output)


class RecordingTest(ScratchRepo):
    def record_verdict(self, result, text, cwd=None):
        """Records it from a dispatched session in `cwd`, the scratch repo's review session by default, whatever
        worktree the suite runs from."""
        if not cwd:
            cwd = os.path.join(self.repo, ".claude", "worktrees", "review-list")
            subprocess.run(["git", "worktree", "add", "-q", "--detach", cwd, "worktree-list"], cwd=self.repo,
                           check=True)
        session = os.path.basename(cwd)
        self.record("demo-" + session, role="test" if session.startswith("tester-") else "review", status="running",
                    pr_url=None, session="s")
        with tempfile.NamedTemporaryFile("w", suffix=".md", dir=cwd) as body, \
                mock.patch.object(cli, "must", return_value=""), \
                mock.patch.object(os, "getcwd", return_value=cwd), \
                mock.patch.object(lib, "log_event") as log:
            body.write(text)
            body.flush()
            attestation.issue("s", "demo-" + session, 7, result, False, attestation.body_digest(body.name))
            output_of(cli.cmd_verdict, types.SimpleNamespace(result=result, pr=7, body_file=body.name,
                                                             repo=self.repo, raised=False))
        return log.call_args

    def test_a_failed_review_records_how_many_findings_it_listed(self):
        call = self.record_verdict("fail", "**Fail**: three problems.\n\n1. one\n2. two\n3. three\n\n"
                                           "<details><summary>Agent context</summary>\n\n1. hidden\n</details>\n")
        self.assertEqual((call.args[0], call.kwargs["findings"]), ("review_verdict", 3))

    def test_a_pass_with_no_list_records_zero_findings(self):
        call = self.record_verdict("pass", "**Pass**: does what the brief says.\n")
        self.assertEqual(call.kwargs["findings"], 0)

    def test_a_fail_with_findings_and_notes_records_both(self):
        call = self.record_verdict("fail", "**Fail**: one scenario has no test.\n\n1. `a.py:3` one (no-observed-run)\n"
                                           "2. two\n3. three\n\nNotes:\n- `a.py:9` narrates. Drop it. (narrating-comment)\n"
                                           "- `b.py:2` helper unused. Delete it. (orphaned-code)\n")
        self.assertEqual((call.kwargs["findings"], call.kwargs["notes"]), (3, 2))

    def test_a_pass_with_notes_records_them_and_no_findings(self):
        call = self.record_verdict("pass", "**Pass**: does what the brief says.\n\nNotes:\n"
                                           "- `a.py:9` narrates. Drop it. (narrating-comment)\n")
        self.assertEqual((call.kwargs["findings"], call.kwargs["notes"]), (0, 1))

    def test_a_verdict_in_the_old_format_records_zero_notes(self):
        call = self.record_verdict("fail", "**Fail**: two problems.\n\n1. one\n2. two\n")
        self.assertEqual((call.kwargs["findings"], call.kwargs["notes"]), (2, 0))

    def test_bullets_hidden_in_agent_context_or_before_notes_are_not_counted(self):
        call = self.record_verdict("pass", "**Pass**: fine.\n\n- checked the save path\n\nNotes:\n- `a.py:1` one\n\n"
                                           "<details><summary>Agent context</summary>\n\nNotes:\n- hidden\n"
                                           "- hidden too\n</details>\n")
        self.assertEqual(call.kwargs["notes"], 1)

    def test_a_hands_on_test_result_records_notes(self):
        tester = os.path.join(self.repo, ".claude", "worktrees", "tester-list")
        subprocess.run(["git", "worktree", "add", "-q", "--detach", tester, "worktree-list"], cwd=self.repo,
                       check=True)
        call = self.record_verdict("pass", "**Pass**: every scenario ran.\n\nNotes:\n- slow first load\n", tester)
        self.assertEqual((call.args[0], call.kwargs["notes"]), ("test_verdict", 1))

    def test_dispatch_records_the_pr_it_fixes(self):
        args = types.SimpleNamespace(repo=self.repo, task="repair", tier="R1", size="S", brief=self.brief,
                                     role="build", cloud=False, force=False, final=False, fixes=9, issue=None, fix_round=False)
        with mock.patch.object(lib, "log_event") as log, mock.patch.object(cli, "gh_json", return_value=None):
            output_of(cli.cmd_dispatch, args)
        self.assertEqual(log.call_args.kwargs["fixes"], 9)

    def test_dispatch_parses_fixes_as_a_pr_number(self):
        args = cli.build_parser().parse_args(["dispatch", "--repo", ".", "--task", "t", "--tier", "R1", "--size", "S",
                                              "--brief", "b", "--fixes", "9"])
        self.assertEqual(args.fixes, 9)
