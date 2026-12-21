import os
import types
import unittest

from suede import cli
from tests.test_increments import ScratchRepo, git, output_of


class UpdateBranchTest(ScratchRepo):
    """Task `list` with open PR #7 on `worktree-list`, whose base `main` has moved on since the branch was pushed."""

    def main_moves_on(self, path="main-work.txt", text="someone else on main\n"):
        with open(os.path.join(self.repo, path), "w") as handle:
            handle.write(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "main edits " + path)
        git(self.repo, "push", "-q", "origin", "main")
        return git(self.repo, "rev-parse", "HEAD")

    def update_branch(self):
        return output_of(cli.cmd_update_branch, types.SimpleNamespace(repo=self.repo, task="list"))

    def refused(self):
        with self.assertRaises(SystemExit) as stopped:
            self.update_branch()
        return str(stopped.exception)

    def remote_head(self):
        return git(self.origin, "rev-parse", "worktree-list")

    def parents(self, sha):
        return git(self.repo, "rev-list", "--parents", "-n", "1", sha).split()[1:]


class CleanUpdateTest(UpdateBranchTest):
    def test_main_is_merged_into_the_task_branch_and_pushed(self):
        reviewed = self.remote_head()
        on_main = self.main_moves_on()
        shown = self.update_branch()
        merged = self.remote_head()
        self.assertEqual(self.parents(merged), [reviewed, on_main])
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), merged)
        self.assertIn("merged origin/main into worktree-list as %s and pushed" % merged[:8], shown)

    def test_a_second_update_merges_main_again(self):
        self.main_moves_on()
        self.update_branch()
        first = self.remote_head()
        on_main = self.main_moves_on("more-work.txt")
        self.update_branch()
        self.assertEqual(self.parents(self.remote_head()), [first, on_main])

    def test_a_branch_that_already_has_main_is_left_alone(self):
        head = self.remote_head()
        self.assertIn("already has origin/main", self.update_branch())
        self.assertEqual(self.remote_head(), head)

    def test_a_missing_worktree_is_recreated_from_the_pushed_branch(self):
        reviewed = self.remote_head()
        git(self.repo, "worktree", "remove", "--force", self.worktree)
        git(self.repo, "branch", "-D", "worktree-list")
        on_main = self.main_moves_on()
        self.update_branch()
        self.assertEqual(self.parents(self.remote_head()), [reviewed, on_main])
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), self.remote_head())


class RefusedUpdateTest(UpdateBranchTest):
    def assert_untouched(self, head):
        self.assertEqual(self.remote_head(), head)
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), head)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "worktrees", "list", "MERGE_HEAD")))

    def test_a_conflict_is_aborted_and_nothing_is_pushed(self):
        with open(os.path.join(self.worktree, "shared.txt"), "w") as handle:
            handle.write("branch line\n")
        git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "-m", "branch edits shared")
        self.push()
        head = self.remote_head()
        self.main_moves_on("shared.txt", "main line\n")
        message = self.refused()
        self.assertIn("shared.txt", message)
        self.assertIn("nothing was pushed", message)
        self.assertIn("dispatch the builder", message)
        self.assert_untouched(head)
        self.assertEqual(git(self.worktree, "status", "--porcelain"), "")

    def test_a_running_build_is_not_updated_under_it(self):
        head = self.remote_head()
        self.main_moves_on()
        self.record("demo-list-1", status="running")
        self.assertIn("demo-list-1 is still running", self.refused())
        self.assert_untouched(head)

    def test_uncommitted_changes_in_the_worktree_are_not_merged_over(self):
        head = self.remote_head()
        self.main_moves_on()
        with open(os.path.join(self.worktree, "half-done.txt"), "w") as handle:
            handle.write("work in progress\n")
        message = self.refused()
        self.assertIn("uncommitted changes", message)
        self.assertIn("half-done.txt", message)
        self.assert_untouched(head)
        self.assertTrue(os.path.exists(os.path.join(self.worktree, "half-done.txt")))

    def test_unpushed_commits_in_the_worktree_are_not_pushed_with_the_merge(self):
        head = self.remote_head()
        self.main_moves_on()
        local = self.commit(self.worktree, "not pushed yet")
        message = self.refused()
        self.assertIn("differs from origin", message)
        self.assertEqual(self.remote_head(), head)
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), local)

    def test_a_task_without_an_open_pr_is_refused(self):
        self.pr["state"] = "MERGED"
        self.main_moves_on()
        self.assertIn("no open PR", self.refused())


if __name__ == "__main__":
    unittest.main()
