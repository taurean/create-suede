import json
import os
import shutil
import unittest
from unittest import mock

from suede import checks, cli, gate, ledger, lib
from tests.mac import Mac, add_task, commit, git, write

SECRET = "secret.txt"  # git ignores it in pantry


class FinishTest(Mac):
    def setUp(self):
        super().setUp()
        which = shutil.which
        self.patch(shutil, "which", lambda name: "/bin/claude" if name == "claude" else which(name))

    def merged(self):
        """The task `42-recipe-search`, merged by squash on GitHub."""
        self.merge_on_github(self.open_pr())

    def planned(self, *args):
        said, code = self.suede(*args, "--json")
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def branches(self):
        return git(self.pantry, "branch", "--format=%(refname:short)").splitlines()


class PruneTest(FinishTest):
    def test_a_squash_merged_task_goes_and_its_branch_can_be_brought_back(self):
        self.merged()
        tip = git(self.task, "rev-parse", "HEAD")
        said, code = self.suede("prune", "--yes")
        self.assertIn("\u2713 Removed 1 worktree", said)
        self.assertIn("git branch worktree-42-recipe-search " + tip, said)
        self.assertEqual((code, os.path.exists(self.task), self.branches()), (0, False, ["main"]))
        self.assertEqual(self.suede("prune", "--yes"), ("Nothing to prune.\n", 0))

    def test_only_merged_work_that_holds_nothing_else_goes_without_a_question(self):
        write(self.task, "app/page", "")
        commit(self.task, "Page")
        git(self.task, "push", "-q", "origin", "HEAD")
        self.merged()
        write(self.task, "notes.md", "uncommitted")
        write(self.task, SECRET, "KEY=1")
        write(self.task, "node_modules/x", "rebuildable")
        os.symlink(os.path.join(self.pantry, SECRET), os.path.join(self.task, "app", SECRET))
        candidate, = self.planned("prune")["worktrees"]
        self.assertEqual((candidate["merged"], candidate["files"]), (True, ["notes.md", SECRET]))
        said, code = self.suede("prune", "--yes")
        self.assertIn("notes.md, secret.txt", said)
        self.assertTrue(os.path.exists(self.task))
        for name in ("notes.md", SECRET):
            os.remove(os.path.join(self.task, name))
        commit(self.task, "After the merge")
        candidate, = self.planned("prune")["worktrees"]
        self.assertEqual((candidate["merged"], len(candidate["commits"])), (False, 1))
        self.suede("prune", "--yes")
        self.assertTrue(os.path.exists(self.task))

    def test_offline_only_what_git_can_prove_merged_is_offered(self):
        self.merged()
        other = add_task(self.pantry, "43-shopping-lists")
        commit(other, "Lists")
        git(self.pantry, "pull", "-q", "origin", "main")
        git(self.pantry, "merge", "-q", "--no-edit", "worktree-43-shopping-lists")
        git(self.pantry, "push", "-q", "origin", "main")
        self.github.goes_offline()
        said, _code = self.suede("prune", "--dry-run")
        self.assertRegex(said, r"(?s)Would remove:\n  shopping-lists\n.*recipe-search.*GitHub")
        self.assertTrue(os.path.exists(other))

    def test_a_worktree_in_use_is_never_removed(self):
        self.merged()
        self.record(status="running")
        self.assert_kept("a worker")
        self.record(status="merged")
        self.sessions = [{"cwd": os.path.join(self.task, "src")}]
        self.assert_kept("a session")
        self.sessions = []
        git(self.pantry, "worktree", "lock", self.task)
        self.assert_kept("a lock")

    def assert_kept(self, used_by):
        said, _code = self.suede("prune", "--yes")
        self.assertTrue(os.path.exists(self.task), "%s did not keep it: %s" % (used_by, said))

    def test_a_review_worktree_goes_with_its_task_unless_it_has_commits_of_its_own(self):
        self.merged()
        review, tester = (add_task(self.pantry, prefix + "42-recipe-search") for prefix in ("review-", "tester-"))
        write(review, "verdict.md", "**Pass**")
        commit(tester, "Only here")
        said, _code = self.suede("prune", "--yes")
        self.assertEqual([os.path.exists(path) for path in (self.task, review, tester)], [False, False, True])
        self.assertIn("tester-42-recipe-search", said)

    def test_a_yes_counts_only_for_what_was_shown(self):
        candidate, = self.planned("prune")["worktrees"]
        agreed = "%s=%s" % (candidate["name"], candidate["digest"])
        write(self.task, "new.md", "written since")
        self.assertIn("changed since", self.suede("prune", "--agreed", agreed)[0])
        self.assertTrue(os.path.exists(self.task))
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            candidate, = self.planned("prune")["worktrees"]
            said, code = self.suede("prune", "--agreed", "%s=%s" % (candidate["name"], candidate["digest"]))
        self.assertEqual((code, os.path.exists(self.task)), (1, True), said)

    def test_the_folder_you_are_in_goes_only_when_your_terminal_can_leave_it(self):
        self.merged()
        os.chdir(self.task)
        self.assertIn("you are in it", self.suede("prune", "--yes")[0])
        self.assertTrue(os.path.exists(self.task))
        write(self.base, "move-to", "")
        with mock.patch.dict(os.environ, {"SUEDE_MOVE_TO": os.path.join(self.base, "move-to")}):
            self.suede("prune", "--yes")
        self.assertFalse(os.path.exists(self.task))
        self.assertEqual(lib.read_if_there(os.path.join(self.base, "move-to")), self.pantry)


class CloseTest(FinishTest):
    def on_github_now(self, number):
        with self.on_github() as pantry:
            return pantry["issues"]["42"], pantry["prs"][str(number)]["state"]

    def test_the_issue_its_pr_and_its_worktree_go_and_unpushed_commits_are_named(self):
        number = self.open_pr()
        commit(self.task, "Not pushed")
        plan = self.planned("close", "pantry", "42")
        self.assertEqual((plan["title"], plan["prs"], plan["worktrees"][0]["commits"][0].split(" ", 1)[1]),
                         ("Add recipe search", [{"id": number, "shown": "#%d" % number}], "Not pushed"))
        said, code = self.suede("close", "pantry", "42", "--reason", "not planned", "--yes")
        issue, pr = self.on_github_now(number)
        self.assertEqual((code, issue["state"], issue["stateReason"], pr), (0, "CLOSED", "not planned", "CLOSED"), said)
        self.assertIn("\u2713 Closed #42 as not planned\n", said)
        self.assertIn("\u2713 Removed the recipe-search worktree\n", said)
        self.assertRegex(said, "git branch worktree-42-recipe-search [0-9a-f]{40}")

    def test_yes_does_not_cover_files_and_claude_may_not_close(self):
        write(self.task, SECRET, "KEY=1")
        for environment in ({}, {"CLAUDECODE": "1"}):
            with mock.patch.dict(os.environ, environment):
                said, code = self.suede("close", "pantry", "42", "--yes")
            self.assertEqual((code, os.path.exists(self.task)), (1, True), said)
        with self.on_github() as pantry:
            self.assertEqual(pantry["issues"]["42"]["state"], "OPEN")

    def test_a_task_id_still_marks_a_dead_worker_closed(self):
        self.record()
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(self.suede("close", "pantry-42-recipe-search"), ("", 0))
        self.assertEqual(cli.load_tasks()["pantry-42-recipe-search"]["status"], "closed")

    def test_a_preview_of_a_task_is_json_and_leaves_it_in_the_status_with_and_without_its_project(self):
        self.record()
        self.record("gone", project="gone", repo="/no/such/project")
        for task, project in (("pantry-42-recipe-search", "pantry"), ("pantry-gone", "gone")):
            self.assertEqual(self.planned("close", task), {"task": task, "project": project, "status": "running",
                                                           "becomes": "closed"})
            self.assertIn("[%s]" % task, self.suede("status")[0])
            self.suede("close", task)
            self.assertNotIn("[%s]" % task, self.suede("status")[0])


class PullRequestTest(FinishTest):
    def test_without_flags_the_title_and_body_come_from_the_issue_and_the_commits(self):
        os.chdir(self.task)
        said, code = self.suede("pr")
        self.assertEqual(code, 0, said)
        with self.on_github() as pantry:
            pr, = pantry["prs"].values()
        self.assertEqual((pr["title"], checks.lint_pr_body(pr["body"])), ("Add recipe search", []))
        self.assertIn("- Search recipes\nCloses #42\n", pr["body"])
        self.assertIn("\u2713 Opened the pull request", said)
        self.assertIn("already has a pull request. Try suede merge.", self.suede("pr")[0])
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertIn("--title", self.suede("pr")[0])


class MergeTest(FinishTest):
    def setUp(self):
        super().setUp()
        self.number = self.open_pr(body="Search\n")
        self.patch(cli, "at_a_terminal", lambda: True)

    def merge(self, *flags):
        return self.suede("merge", "--project", "pantry", "--pr", str(self.number), *flags)

    def test_your_own_work_without_a_review_merges_on_a_yes(self):
        said, code = self.merge()
        self.assertEqual(code, cli.NEEDS_A_YES, said)
        self.assertRegex(said.splitlines()[-1], "no review")
        said, code = self.merge("--without-review")
        self.assertEqual(code, 0, said)
        for line in ("Merged recipe-search", "Closed issue #42", "Removed the worktree"):
            self.assertIn("\u2713 " + line, said)
        self.assertFalse(os.path.exists(self.task))
        self.assertNotIn("publish", said)

    def test_a_merge_into_a_project_that_publishes_says_that_it_is_not_out_yet(self):
        commit(self.pantry, "Say how to publish", **{"suede.json": '{"commands": {"publish": "./out"}}'})
        git(self.pantry, "push", "-q", "origin", "main")
        git(self.pantry, "switch", "-q", "-c", "elsewhere", "1.0.0")
        said, code = self.merge("--without-review")
        self.assertEqual(code, 0, said)
        self.assertIn("Not out yet: `suede publish pantry` releases and publishes what has merged.\n", said)

    def test_the_merge_of_a_branch_of_your_own_is_recorded_under_its_name(self):
        git(self.task, "push", "-q", "origin", "HEAD:refs/heads/faster-search")
        self.number = self.open_pr(branch="faster-search", body="Search\n")
        said, code = self.merge("--without-review")
        self.assertEqual(code, 0, said)
        self.assertEqual([event["task"] for event in ledger.read_events() if event["event"] == "merged"],
                         ["faster-search"])

    def test_a_merge_leaves_a_worktree_that_holds_anything_uncommitted(self):
        write(self.task, "notes.md", "mine")
        said, code = self.merge("--without-review")
        self.assertEqual((code, os.path.exists(self.task)), (0, True), said)
        self.assertIn("notes.md", said)

    def test_nothing_else_merges_without_a_review(self):
        def refused(why):
            said, code = self.merge("--without-review")
            self.assertEqual(code, 1, said)
            self.assertIn(why, said)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            refused("for the person only")
        with mock.patch.object(cli, "at_a_terminal", lambda: False):
            refused("terminal")
        with self.on_github() as pantry:
            pantry["checks"] = "FAILURE"
        refused("CI is not green")
        with self.on_github() as pantry:
            pantry["checks"] = "SUCCESS"
            pantry["prs"][str(self.number)]["comments"] = [
                {"body": gate.REVIEW_MARKER % ("fail", git(self.task, "rev-parse", "HEAD"))}]
        refused("no passing fresh-session review")
        with self.on_github() as pantry:
            pantry["prs"][str(self.number)]["comments"] = []
        self.record(status="pr_open")
        refused("no passing fresh-session review")


class TestTest(FinishTest):
    def test_it_runs_the_quick_tests_or_all_there_are(self):
        os.chdir(self.task)
        self.assertIn("no tests", self.suede("test")[0])
        write(self.task, "suede.json", json.dumps({"commands": {
            "test_scoped": "echo quick > ran", "test_all": "echo all >> ran"}}))
        said, code = self.suede("test")
        self.assertIn("\u2713 Quick tests passed\nsuede test --all runs the slow ones too.\n", said)
        self.assertEqual((code, lib.read_if_there(os.path.join(self.task, "ran"))), (0, "quick\n"))
        self.assertIn("\u2713 All tests passed", self.suede("test", "--all")[0])


if __name__ == "__main__":
    unittest.main()
