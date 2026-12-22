"""Merging a pull request on Tangled, which Suede does with git itself."""
import os
import unittest
from unittest import mock

from suede import host, tangled
from tests.tangled import ADA, SUEDE, WithTangled, commit, git


class MergeTest(WithTangled):
    def setUp(self):
        super().setUp()
        self.ask_as(ADA, "issue", "create", "--title", "No list", "--body", "-", text="There is none.")
        self.head = self.push()
        self.pr = host.open_pull_request(self.worktree, "Add the list", "Adds it.\n\nCloses #1", "worktree-list", "main",
                                         False)
        self.before = self.base_head()

    def refused(self):
        with self.assertRaises(host.Failure) as raised:
            host.merge(self.repo, self.pr)
        self.assertEqual(self.base_head(), self.moved_to or self.before)
        self.assertEqual(self.ticket("2")["state"], "open")
        return str(raised.exception)

    moved_to = None

    def test_the_exact_commit_lands_in_a_merge_commit_of_suede(self):
        host.merge(self.repo, self.pr)
        self.assertEqual(git(self.knot, "rev-parse", "main^1", "main^2").split(), [self.before, self.head])
        self.assertEqual(git(self.knot, "log", "-1", "--format=%an %ae %cn %ce %s", "main"),
                         "Suede %s Suede %s Add the list (#2)" % (SUEDE, SUEDE))
        self.assertEqual((self.ticket("2")["state"], self.ticket("1")["state"]), ("completed", "closed"))
        self.assertNotIn("worktree-list", git(self.knot, "branch", "--list"))
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=no"), "")
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.before)

    def test_a_link_to_an_issue_elsewhere_closes_none_here(self):
        self.change_ticket("2", body="Adds it.\n\nFixes https://github.com/someone/lib/issues/1")
        host.merge(self.repo, self.pr._replace(body=self.ticket("2")["body"]))
        self.assertEqual((self.ticket("2")["state"], self.ticket("1")["state"]), ("completed", "open"))

    def test_a_person_merges_as_themselves(self):
        with self.as_ada():
            host.merge(self.repo, self.pr)
        self.assertEqual(git(self.knot, "log", "-1", "--format=%an %ae", "main"), "Ada ada@example.com")

    def test_a_round_that_arrives_before_the_push_stops_it(self):
        commit(self.worktree, "sneaked.txt")
        later = self.push()
        self.ask_as(ADA, "pull", "resubmit", "2", "--head", later)
        self.assertIn("a new round arrived", self.refused())

    def test_a_label_that_arrives_before_the_push_stops_it(self):
        self.change(labels={"suede-stopped": "suede: stopped"})
        self.change_ticket("2", labels=["suede-stopped"])
        self.assertIn("marked as stopped", self.refused())

    def test_a_base_that_moves_just_before_the_push_refuses_it(self):
        kept = tangled._refuse_when_changed

        def moving(root, pr):
            kept(root, pr)
            self.moved_to = self.base_moves()

        with mock.patch.object(tangled, "_refuse_when_changed", moving):
            self.assertIn("main moved while this ran", self.refused())

    def test_a_conflict_refuses_it(self):
        self.moved_to = self.base_moves("list.txt", "Another list")
        # The same file with other words.
        clone = os.path.join(self.base, "clone-of-list.txt")
        self.moved_to = commit(clone, "list.txt", "other\n")
        git(clone, "push", "-q", "origin", "main")
        self.assertIn("failed", self.refused())

    def test_a_merge_cut_off_after_the_push_is_finished_by_the_next_run(self):
        with mock.patch.object(tangled, "_finish_merge", side_effect=host.Offline("Tangled could not be reached")):
            with self.assertRaises(host.Unfinished) as raised:
                host.merge(self.repo, self.pr)
        self.assertIn("Run the same command again", str(raised.exception))
        landed = self.base_head()
        self.assertTrue(host.landed(self.repo, self.pr))
        host.merge(self.repo, self.pr)
        self.assertEqual(self.base_head(), landed)
        self.assertEqual((self.ticket("2")["state"], self.ticket("1")["state"]), ("completed", "closed"))

    def test_work_pushed_after_the_last_round_keeps_its_branch(self):
        commit(self.worktree, "later.txt")
        self.push()
        host.merge(self.repo, self.pr)
        self.assertIn("worktree-list", git(self.knot, "branch", "--list"))

    def test_the_command_that_takes_it_back_reverts_the_merge_commit(self):
        host.merge(self.repo, self.pr)
        merged = self.base_head()
        self.assertIn("git revert --no-edit -m 1 %s" % merged, host.revert_command(self.repo, self.pr))

    def test_a_revert_names_the_pull_request_it_took_back(self):
        subjects = ['Revert "Add the list (#2)"', 'Revert "Add x (3lzqk22222224)"', "Add y (#2)", 'Revert "Add y"']
        self.assertEqual([host.shown(ident) for ident in host.reverted(self.repo, subjects)], ["#2", "3lzqk22222224"])


if __name__ == "__main__":
    unittest.main()
