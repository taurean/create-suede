import json
import os
import types

from suede import cli, gate, lib
from tests.test_increments import FINDINGS, SESSION, ScratchRepo, git, output_of


class OriginMovesOn(ScratchRepo):
    """A pull request merged on GitHub after the local checkout last pulled `main`."""

    def setUp(self):
        super().setUp()
        self.fresh = os.path.join(self.repo, ".claude", "worktrees", "fresh")
        self.local_main = git(self.repo, "rev-parse", "main")
        other = os.path.join(os.path.dirname(self.repo), "elsewhere")
        git(os.path.dirname(self.repo), "clone", "-q", self.origin, other)
        git(other, "config", "user.email", "test@example.com")
        git(other, "config", "user.name", "Test")
        self.merged = self.commit(other, "merged pr twenty")
        git(other, "push", "-q", "origin", "main")

    def fake_gh(self, args):
        if args[:3] == ["pr", "view", "worktree-fresh"]:
            return None
        return super().fake_gh(args)

    def dispatch_fresh(self, force=False):
        args = types.SimpleNamespace(repo=self.repo, task="fresh", tier="R1", size="S", brief=self.brief,
                                     role="build", cloud=False, force=force, final=False, fixes=None,
                                     issue=None, fix_round=False)
        return output_of(cli.cmd_dispatch, args)


class NewBuildTest(OriginMovesOn):
    def test_a_new_task_starts_from_what_merged_on_github_not_the_stale_local_main(self):
        self.dispatch_fresh()
        self.assertTrue(os.path.exists(os.path.join(self.fresh, "merged-pr-twenty.txt")))
        self.assertEqual(git(self.fresh, "branch", "--show-current"), "worktree-fresh")
        self.assertEqual(git(self.fresh, "rev-parse", "HEAD"), self.merged)
        (call,) = self.claude_calls()
        self.assertIn("--worktree fresh ", call)

    def test_the_base_is_the_first_protected_branch(self):
        with open(os.path.join(self.repo, lib.CONTRACT_FILE), "w") as contract:
            json.dump({"protected_branches": ["trunk", "main"]}, contract)
        trunk = self.commit(self.repo, "trunk only")
        git(self.repo, "push", "-q", "origin", "HEAD:trunk")
        self.dispatch_fresh()
        self.assertEqual(git(self.fresh, "rev-parse", "HEAD"), trunk)

    def test_the_local_checkout_keeps_its_branch_edits_and_untracked_files(self):
        git(self.repo, "checkout", "-q", "-b", "my-experiment")
        with open(os.path.join(self.repo, "init.txt"), "w") as handle:
            handle.write("half-done edit\n")
        with open(os.path.join(self.repo, "scratch.txt"), "w") as handle:
            handle.write("untracked\n")
        status = git(self.repo, "status", "--porcelain")
        self.dispatch_fresh()
        self.assertEqual(git(self.repo, "branch", "--show-current"), "my-experiment")
        self.assertEqual(git(self.repo, "status", "--porcelain"), status)
        with open(os.path.join(self.repo, "init.txt")) as handle:
            self.assertEqual(handle.read(), "half-done edit\n")
        self.assertEqual(git(self.repo, "rev-parse", "main"), self.local_main)

    def test_an_unreachable_origin_starts_no_worker_and_leaves_no_worktree(self):
        git(self.repo, "remote", "set-url", "origin", os.path.join(os.path.dirname(self.repo), "gone.git"))
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch_fresh()
        message = str(stopped.exception)
        self.assertIn("no session started: `git ls-remote` failed with origin", message)
        self.assertIn("gone.git", message)
        self.assertFalse(os.path.exists(self.claude_log), "a session was started")
        self.assertFalse(os.path.exists(self.fresh))
        self.assertNotIn("worktree-fresh", git(self.repo, "branch", "--list", "worktree-fresh"))
        self.assertEqual(lib.read_state("tasks"), {})


class ContinuedBuildKeepsItsBranchTest(OriginMovesOn):
    def test_a_later_increment_continues_on_its_own_branch(self):
        head = git(self.worktree, "rev-parse", "HEAD")
        self.record("demo-list-1")
        self.dispatch()
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), head)
        self.assertFalse(os.path.exists(os.path.join(self.worktree, "merged-pr-twenty.txt")))


    def test_a_fix_round_resumes_on_its_own_branch_not_reset_to_origin_main(self):
        with open(lib.state_path("ledger", "events.jsonl"), "w") as events:
            events.write(json.dumps({"ts": 1, "event": "session_start", "session": SESSION,
                                     "task_id": "demo-list-1"}) + "\n")
        self.record("demo-list-1")
        head = git(self.worktree, "rev-parse", "HEAD")
        self.pr["comments"] = [{"body": "%s\n%s\n" % (gate.REVIEW_MARKER % ("fail", head), FINDINGS)}]
        self.dispatch(fix_round=True)
        (call,) = self.claude_calls()
        self.assertIn("--resume %s " % SESSION, call)
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.worktree, "branch", "--show-current"), "worktree-list")
