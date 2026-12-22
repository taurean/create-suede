"""A private project on Tangled through the commands, and what happens when its knot, its network or its index gives out."""
import json
import os
import unittest
from unittest import mock

from suede import gate, git_access, host, lib, tangled_client
from tests.tangled import ADA, SUEDE, commit, stand_in
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_tangled_commands import CommandTest

URL = "https://tangled.org/ada.example/pantry"
WAY_IN = ("ada.example/pantry is private or does not exist. If it is private, its owner lets Suede, which is @suede.example, "
          "in at %s/settings/access" % URL)


class PrivateTest(CommandTest):
    """`pantry` is private, and Suede's account is its collaborator."""

    def setUp(self):
        super().setUp()
        self.change(visibility="private", declared=True, leased=True)

    def test_an_issue_a_pull_request_red_ci_with_its_log_and_a_fix(self):
        body = self.written("issue.md", "It is.\n")
        os.chdir(self.repo)
        self.assertEqual(self.suede("issue-create", "--title", "Broken", "--body-file", body), "#1 %s/issues/1\n" % URL)
        self.assertIn("#1 Broken", self.suede("issues"))
        os.chdir(self.worktree)
        self.assertIn(URL + "/pulls/2", self.pr())
        self.change(commits={self.ticket("2")["rounds"][-1]["head"]: "failed"})
        said = self.suede("results", "--pr", "2", "--log")
        self.assertIn("CI: failing", said)
        self.assertIn("FAIL: 1 test failed\n\u2717 Suede checks failed", said)

        fixed = commit(self.worktree, "fix.txt")
        self.pr()
        self.change(commits={fixed: "success"})
        self.assertIn("CI: passing", self.suede("results", "--pr", "2"))
        self.assert_the_person_asked_nothing()

    def test_the_merge_of_a_reviewed_pull_request_closes_its_issue(self):
        self.everyone.files_issue(SUEDE, "Broken", "It is.")
        self.dispatched(issue="at://did:plc:ada-pantry/%s/1" % stand_in.TICKET)
        self.pr()
        head = self.ticket("2")["rounds"][-1]["head"]
        self.change(commits={head: "success"})
        os.chdir(self.repo)
        self.everyone.comments(SUEDE, "2", gate.REVIEW_MARKER % ("pass", head))
        lib.log_event("review_verdict", result="pass", url=URL + "/pulls/2", project="pantry", task="list", sha=head,
                      attestation="a", session="s", findings=0, notes=0)
        self.assertIn("merged %s/pulls/2" % URL, self.suede("merge", "--pr", "2"))
        self.assertEqual([self.ticket(key)["state"] for key in ("1", "2")], ["closed", "completed"])
        self.assert_the_person_asked_nothing()

    def assert_the_person_asked_nothing(self):
        self.assertFalse([each for each in self.requests() if each.startswith(ADA + " ")])

    def test_after_a_week_without_suede_the_issues_are_still_there(self):
        self.everyone.files_issue(ADA, "Broken", "It is.")
        self.suede("issues")
        self.change(leased=False)
        self.assertIn("#1 Broken", self.suede("issues"))
        self.change(leased=False)
        (project,) = json.loads(self.suede("list", "--json"))["projects"]
        self.assertEqual(([issue["title"] for issue in project["issues"]], project["problem"]), (["Broken"], None))

    def test_a_suede_that_is_not_let_in_is_told_how_and_never_that_there_are_no_issues(self):
        self.change(collaborators=[])
        for command in (["issues"], ["pr", "--title", "Add", "--body-file", self.written("body.md", GOOD_BODY)]):
            self.assertIn(WAY_IN, self.refused(*command))
        (project,) = json.loads(self.suede("list", "--json"))["projects"]
        self.assertIn(WAY_IN, project["problem"])


class CutOffTest(CommandTest):
    def pr_is_refused(self):
        return self.refused("pr", "--title", "Add the list", "--body-file", self.written("body.md", GOOD_BODY))

    def test_offline_after_the_push_the_same_command_finishes_without_a_second_pull_request(self):
        run = git_access.run

        def pushed_and_cut_off(args, *more, **how):
            said = run(args, *more, **how)
            if args[0] == "push":
                self.goes_offline()
            return said
        with mock.patch.object(git_access, "run", pushed_and_cut_off):
            self.assertIn("Tangled could not be reached", self.pr_is_refused())
        self.assertEqual(self.tickets(), {})
        self.comes_back()
        self.assertIn(URL + "/pulls/1", self.pr())
        self.assertEqual(list(self.tickets()), ["1"])

    def test_offline_between_the_pull_request_and_its_first_round_it_is_taken_up_again(self):
        def cut_off(*_args):
            self.goes_offline()
            raise host.Offline("Tangled could not be reached")
        with mock.patch.object(tangled_client.Client, "submit", cut_off):
            self.assertIn("Tangled could not be reached", self.pr_is_refused())
        self.assertEqual([len(each.get("rounds", [])) for each in self.tickets().values()], [0])
        self.comes_back()
        self.pr()
        self.assertEqual([len(each["rounds"]) for each in self.tickets().values()], [1])

    def test_a_pull_request_whose_first_round_the_knot_refuses_leaves_none_open(self):
        with mock.patch.object(tangled_client.Client, "submit", side_effect=host.NoAccess("knot.example refused it")):
            self.assertIn("knot.example refused it", self.pr_is_refused())
        self.assertEqual(self.tickets(), {})

    def test_an_issue_that_someone_changes_at_the_same_moment_stays_as_they_left_it(self):
        for title in ("Broken", "Broken again"):
            self.everyone.files_issue(ADA, title, "It is.")
        os.chdir(self.repo)
        read = tangled_client.Client.record

        def and_then_ada_writes(client, *args):
            found = read(client, *args)
            self.change_ticket(body=self.ticket()["body"] + " It is not.")
            return found
        with mock.patch.object(tangled_client.Client, "record", and_then_ada_writes):
            self.assertIn("someone changed it on Tangled at the same moment, so nothing was written. Run this again",
                          self.refused("issue-close", "--issue", "1", "--duplicate-of", "2"))
        self.assertEqual(self.ticket()["state"], "open")
        self.assertTrue(self.ticket()["body"].endswith("It is not."))


if __name__ == "__main__":
    unittest.main()
