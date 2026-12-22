import os
import types
import unittest
from unittest import mock

from suede import cli, lib
from tests import fake_github
from tests.slow import slow
from tests.test_increments import git, output_of, scratch_layout
from tests.test_standard_follow_ups import LiveMainTest, build

CI = ".github/workflows/ci.yml"
FAILING = "https://github.com/o/demo/actions/runs/2"
BEHIND = "behind main"
NEEDS_CURRENT_AS_R0 = "branch is 1 commit(s) behind main, and an R0 PR must contain current main"


def write(path, files, message):
    for name, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(path, name)), exist_ok=True)
        with open(os.path.join(path, name), "w") as handle:
            handle.write(text)
    git(path, "add", "-A", *files)
    git(path, "commit", "-q", "-m", message)


def two_builds_layout(base):
    """`scratch_layout`, then CI and `list.txt` on main, and the tasks `first` and `second` built from there."""
    scratch_layout(base)
    repo = os.path.join(base, "demo")
    write(repo, {CI: "on: push\n", "list.txt": "one\ntwo\nthree\n"}, "add ci")
    git(repo, "push", "-q", "origin", "main")
    build(repo, "first")
    build(repo, "second")


class BehindTest(LiveMainTest):
    """Main has a CI workflow and `list.txt`. R1 PRs #8 (task `first`) and #9 (task `second`) are both open from it."""

    layout = staticmethod(two_builds_layout)

    def setUp(self):
        super().setUp()
        self.pr_opened(8, "first")
        self.pr_opened(9, "second")

    def worktree_of(self, task):
        return os.path.join(self.repo, ".claude", "worktrees", task)

    def build(self, task, files):
        write(self.worktree_of(task), files, "edit for " + task)
        git(self.worktree_of(task), "push", "-q", "origin", "worktree-" + task)

    def main_changes(self, files):
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "merge", "-q", "--ff-only", "origin/main")
        write(self.repo, files, "change main")
        git(self.repo, "push", "-q", "origin", "main")

    def update_branch(self, task):
        output_of(cli.cmd_update_branch, types.SimpleNamespace(repo=self.repo, task=task))

    def refusal(self, number, automatic=False):
        merged, shown = self.run_merge(number, automatic)
        self.assertFalse(merged, shown)
        return shown


class BackToBackTest(BehindTest):
    def test_the_second_of_two_ready_r1_prs_merges_without_taking_the_first_in(self):
        self.merged(8)
        self.assertIn("automatically, R1", self.merged(9))

    def test_an_r2_pr_behind_main_automerges(self):
        self.open_pr(10, "docs", tier="R2", files=("README.md",))
        self.merged(8)
        self.assertIn("automatically, R2", self.merged(10))

    def test_a_repo_with_no_suede_json_follows_the_same_rule(self):
        os.remove(os.path.join(self.repo, "suede.json"))
        self.merged(8, automatic=False)
        self.assertIn("on your say-so", self.merged(9, automatic=False))


class ConflictTest(BehindTest):
    @slow("four merge attempts, each of which fetches from a real origin")
    def test_a_pr_that_edits_the_same_line_as_the_merged_one_is_refused_until_resolved(self):
        self.build("first", {"list.txt": "one\nTWO\nthree\n"})
        self.build("second", {"list.txt": "one\n2\nthree\n"})
        self.merged(8)
        self.review(9)
        for automatic in (False, True):
            self.assertIn("conflicts with main in list.txt", self.refusal(9, automatic))
        second = self.worktree_of("second")
        git(second, "fetch", "-q", "origin")
        git(second, "merge", "-q", "-s", "ours", "--no-edit", "origin/main")
        git(second, "push", "-q", "origin", "worktree-second")
        self.assertIn("merged", self.merged(9))

    def test_a_conflict_is_named_on_an_r2_pr_too(self):
        self.open_pr(10, "docs", tier="R2", files=("README.md",))
        self.build("docs", {"README.md": "docs\n"})
        self.main_changes({"README.md": "main\n"})
        self.assertIn("conflicts with main in README.md", self.refusal(10, automatic=True))

    def test_a_head_git_cannot_read_is_reported_as_a_failure_not_as_a_conflict(self):
        with self.assertRaises(SystemExit) as stopped:
            cli.conflicted_files(self.repo, "main", "deadbeef" * 5)
        self.assertIn("cannot tell whether deadbeef conflicts with main", str(stopped.exception))
        self.assertIn("not something we can merge", str(stopped.exception))


class SensitiveTest(BehindTest):
    def test_an_r0_pr_is_refused_as_behind_until_it_takes_main_in(self):
        self.open_pr(10, "login", tier="R0")
        self.main_changes({"README.md": "words\n"})
        self.assertIn(NEEDS_CURRENT_AS_R0, self.refusal(10))
        self.assertIn(NEEDS_CURRENT_AS_R0, self.refusal(10, automatic=True))
        self.update_branch("login")
        self.assertNotIn(BEHIND, self.refusal(10))

    def test_a_pr_its_reviewer_raised_to_r0_is_refused_as_behind(self):
        self.merged(8)
        self.verdict("pass", raised=True, pr=self.fake_gh(["pr", "view", "9"]), cwd=self.session("review-second"))
        self.assertIn(NEEDS_CURRENT_AS_R0, self.refusal(9))


class RedMainTest(BehindTest):
    """Main has moved on since both PRs were opened, and its CI has failed. `RedRunsTest` has the runs that decide."""

    def setUp(self):
        super().setUp()
        self.main_changes({"README.md": "words\n"})
        self.review(9)
        self.main_runs = [{"path": CI, "conclusion": "failure", "html_url": FAILING, "created_at": "2026-12-14T10:00:00Z"}]

    def test_a_pr_behind_is_held_with_the_failing_run_until_main_passes(self):
        for automatic in (False, True):
            self.assertIn("branch is 1 commit(s) behind main, and CI on main is red (%s); until it passes, only a PR that "
                          "contains main and passes CI may merge" % FAILING, self.refusal(9, automatic))
        self.main_runs[0]["conclusion"] = "success"
        merged, shown = self.run_merge(9)
        self.assertTrue(merged, shown)

    def test_a_warning_git_prints_does_not_hide_the_red_workflow(self):
        real_run = lib.run

        def warning_run(cmd, **kwargs):
            code, output = real_run(cmd, **kwargs)
            return code, ("warning: cache is read-only\n" if "ls-tree" in cmd else "") + output

        with mock.patch.object(lib, "run", side_effect=warning_run):
            self.assertIn("CI on main is red", self.refusal(9))

    @slow("builds a third PR, updates a branch and tries two merges against a real origin")
    def test_the_fix_started_from_red_main_merges_and_an_unrelated_pr_stays_refused(self):
        self.open_pr(10, "fix")
        self.update_branch("second")
        self.ci[9] = "fail"
        shown = self.refusal(9)
        self.assertIn("CI is not green", shown)
        self.assertNotIn(BEHIND, shown)
        self.assertIn("merged", self.merged(10))

    def test_a_red_workflow_deleted_from_main_no_longer_holds(self):
        git(self.repo, "rm", "-q", CI)
        git(self.repo, "commit", "-q", "-m", "drop ci")
        git(self.repo, "push", "-q", "origin", "main")
        merged, shown = self.run_merge(9)
        self.assertTrue(merged, shown)


class UnreadableTest(BehindTest):
    """`gh` itself runs, as a stand-in that answers one of the two calls the way GitHub answers an error."""

    def refusal_when(self, path, printed, code, number=8):
        tool = os.path.join(os.path.dirname(self.claude_log), "bin", "gh")
        with open(tool, "w") as handle:
            handle.write("#!/bin/sh\ncase \"$2\" in\n  *%s*) echo '%s'; %s exit %d;;\n"
                         "  */compare/*) echo '{\"behind_by\": 0}';;\n  *) echo '{\"workflow_runs\": []}';;\nesac\n"
                         % (path, printed, 'echo "gh: Not Found (HTTP 404)" >&2;' if code else "", code))
        with mock.patch.object(self, "fake_api", return_value=fake_github.FROM_THE_PROGRAM):
            return self.refusal(number)

    def test_a_failed_read_refuses_the_merge_with_github_s_reason(self):
        self.open_pr(10, "login", tier="R0")
        body = '{"message": "Not Found", "status": "404"}'
        for path, subject in (("/actions/runs", "cannot read CI runs on main"),
                              ("/compare/", "cannot compare the branch with main")):
            self.assertIn("not merged: %s: gh: Not Found (HTTP 404)" % subject,
                          self.refusal_when(path, body, 1, number=10))

    def test_an_answer_without_the_field_is_not_read_as_green_or_current(self):
        body = '{"message": "Server Error"}'
        for path, field in (("/actions/runs", "workflow_runs"), ("/compare/", "behind_by")):
            self.assertIn("GitHub's answer has no `%s`: Server Error" % field, self.refusal_when(path, body, 0))


if __name__ == "__main__":
    unittest.main()
