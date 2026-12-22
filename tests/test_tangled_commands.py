"""The commands of `suede` on a project on Tangled, in the order in which a task meets them."""
import hashlib
import json
import os
import time
import unittest
from unittest import mock

from suede import audit, cli, gate, ledger, lib, night, tangled, verify
from tests.tangled import ADA, BOB, SUEDE, WithTangled, commit, git, layout_with_a_pull_request
from tests.test_checks_and_gate import GOOD_BODY
from tests.test_night import OPTED_IN, SCORECARD

URL = "https://tangled.org/ada.example/pantry"
PULL = "at://did:plc:ada-pantry/org.tangled.track.ticket/1"
ASK = GOOD_BODY.replace("## Ask\n\nNone", "## Ask\n\nStop reason 1: drop the table? Default: no.")


class CommandTest(WithTangled):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.base, "projects.json"), "w") as handle:
            json.dump({"pantry": self.repo}, handle)
        self.dispatched()

        self.before = self.owned()

    def tearDown(self):
        self.assertEqual(self.owned(), self.before, "a file of the owner changed")
        super().tearDown()

    def owned(self):
        """The checksums of what belongs to the person: git's settings, theirs and the project's, and their login."""
        paths = [os.environ.get("GIT_CONFIG_GLOBAL") or os.path.expanduser("~/.gitconfig"),
                 os.path.join(self.repo, ".git", "config"), os.path.join(self.folder, "login", "accounts.json")]
        return [hashlib.sha256((lib.read_if_there(path) or "").encode()).hexdigest() for path in paths]

    def dispatched(self, tier="R1", **facts):
        """What `suede dispatch` leaves of the task."""
        record = dict({"project": "pantry", "repo": self.repo, "task": "list", "role": "build", "tier": tier,
                       "size": "S", "estimate_min": 10, "started": 1, "status": "running"}, **facts)
        with lib.changed_state("tasks") as tasks:
            tasks["pantry-list-1"] = record
        lib.log_event("task_dispatched", task_id="pantry-list-1", **record)

    def written(self, name, text):
        path = os.path.join(self.base, name)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def pr(self, *flags, body=GOOD_BODY):
        return self.suede("pr", "--title", "Add the list", "--body-file", self.written("body.md", body), *flags)

    def verdict(self, result="pass", kind="review", sha=None):
        """A verdict as `suede verdict` leaves it: a comment on the pull request, and an attested event."""
        sha, marker = sha or self.ticket()["rounds"][-1]["head"], gate.REVIEW_MARKER if kind == "review" else gate.TEST_MARKER
        self.ask_as(SUEDE, "comment", "create", "1", "--body", "-", "--revision", sha, text=marker % (result, sha))
        lib.log_event(kind + "_verdict", result=result, url=URL + "/pulls/1", project="pantry", task="list", sha=sha,
                      attestation="a", session="s", findings=0, notes=0)


class PrTest(CommandTest):
    def test_a_fix_is_a_new_round_of_the_same_pull_request_with_its_own_pipeline(self):
        self.assertIn(URL + "/pulls/1", self.pr())
        fixed = commit(self.worktree, "fix.txt")
        self.pr()
        self.assertEqual([each["head"] for each in self.ticket()["rounds"]][1:], [fixed])
        self.assertEqual(self.ticket()["author"], SUEDE)
        self.assertEqual([run["commit"] for run in self.on_tangled()["pipelines"]][-1], fixed)

    def test_a_run_that_stopped_between_push_and_resubmit_is_repaired_by_the_next(self):
        self.pr()
        fixed = commit(self.worktree, "fix.txt")
        self.push()
        self.assertIn("ahead of the pull request's latest round", self.suede("results", "--pr", "1"))
        self.pr()
        self.assertEqual(self.ticket()["rounds"][-1]["head"], fixed)

    def test_a_question_labels_the_pull_request_until_the_next_normal_run(self):
        self.pr("--draft", body=ASK)
        self.assertEqual(self.ticket()["labels"], ["suede-stopped"])
        self.assertTrue(lib.read_state("tasks")["pantry-list-1"]["draft"])
        self.pr()
        self.assertEqual(self.ticket()["labels"], [])
        self.assertFalse(lib.read_state("tasks")["pantry-list-1"].get("draft"))

    def test_an_issue_of_the_task_is_closed_by_its_merge(self):
        self.ask_as(ADA, "issue", "create", "--title", "No list", "--body", "-", text="None.")
        self.dispatched(issue="at://did:plc:ada-pantry/org.tangled.track.ticket/1")
        self.pr()
        self.assertIn("Closes #1", self.ticket("2")["body"])

    def test_results_name_each_state_of_ci(self):
        self.pr()
        head = self.ticket()["rounds"][-1]["head"]
        for status, shown in (("pending", "CI: pending"), ("failed", "CI: failing"), ("success", "CI: passing")):
            self.change(commits={head: status})
            said = self.suede("results", "--pr", "1", "--log")
            self.assertIn(shown, said)
            self.assertEqual("1 test failed" in said, status == "failed")
        self.change(pipelines=[])
        self.assertIn("CI: no pull request pipeline ran for %s" % head[:8], self.suede("results", "--pr", "1"))

    def test_a_login_that_is_missing_or_ended_is_never_no_pr(self):
        for status, says in ((None, "Suede is not signed in"), ("expired", "Suede's login has ended")):
            path = os.path.join(self.base, "state", "tangled", "accounts.json")
            with open(path) as handle:
                kept = handle.read()
            self.suedes_login(status)
            for argv in (["pr", "--title", "Add", "--body-file", self.written("body.md", GOOD_BODY)], ["issues"]):
                said = self.refused(*argv)
                self.assertIn(says, said)
                self.assertIn("suede setup --tangled", said)
                self.assertNotRegex(said, r"(?i)no pr\b|no open issues")
            with open(path, "w") as handle:
                handle.write(kept)

    def test_after_a_push_the_stop_leaves_the_full_tests_to_ci_on_tangled(self):
        contract = {"project": "pantry", "commands": {"test_all": "echo ran >> %s/ran" % self.base}}
        commit(self.worktree, "suede.json", json.dumps(contract))
        with mock.patch.dict(os.environ, SUEDE_WORKER="1"):
            self.pr()
            verify.stop({"cwd": self.worktree, "session_id": "a-session"})
            self.assertIsNone(lib.read_if_there(os.path.join(self.base, "ran")))
            commit(self.worktree, "more.txt")
            verify.stop({"cwd": self.worktree, "session_id": "a-session"})
            self.assertEqual(lib.read_if_there(os.path.join(self.base, "ran")), "ran\n")

    def test_status_learns_of_a_merge_on_the_web(self):
        self.pr()
        self.change_ticket(state="completed")
        self.assertIn("no open tasks", self.suede("status"))


class IssueTest(CommandTest):
    def test_an_issue_is_filed_listed_and_closed(self):
        body = self.written("issue.md", "It is.\n")
        os.chdir(self.repo)
        self.assertEqual(self.suede("issue-create", "--title", "Broken", "--body-file", body),
                         "#1 %s/issues/1\n" % URL)
        self.assertIn("already has this title", self.refused("issue-create", "--title", "Broken", "--body-file", body))
        self.assertIn("#1 Broken", self.suede("issues"))
        self.suede("issue-create", "--title", "Also broken", "--body-file", body)
        self.suede("issue-close", "--issue", URL + "/issues/1", "--duplicate-of", "2")
        self.assertEqual((self.ticket()["state"], self.ticket()["author"]), ("closed", SUEDE))
        self.assertNotIn("#1 ", self.suede("issues"))
        self.assertIn("duplicate of itself", self.refused("issue-close", "--issue", "2", "--duplicate-of", "#2"))

    def test_the_list_shows_what_tangled_says_of_the_project(self):
        self.pr()
        self.ask_as(ADA, "issue", "create", "--title", "Broken", "--body", "-", text="It is.")
        (project,) = json.loads(self.suede("list", "--json"))["projects"]
        self.assertEqual((project["host"], project["problem"]), ("Tangled", None))
        self.assertEqual([(issue["shown"], issue["title"]) for issue in project["issues"]], [("#2", "Broken")])
        self.assertEqual([task["pr"]["shown"] for task in project["tasks"]], ["#1"])


class GateTest(CommandTest):
    layout = staticmethod(layout_with_a_pull_request)

    def setUp(self):
        super().setUp()
        cli.update_task("pantry-list-1", pr_url=URL + "/pulls/1", pr_id=PULL, pr_opened=1, status="pr_open")
        self.verdict()
        os.chdir(self.repo)

    def assert_held(self, *says):
        before = self.base_head()
        said = self.refused("merge", "--pr", "1")
        for text in says:
            self.assertIn(text, said)
        self.assertEqual(self.base_head(), before)

    def test_ci_has_to_be_green_in_the_pull_requests_own_pipeline(self):
        self.change(commits={self.ticket()["rounds"][-1]["head"]: "failed"})
        self.assert_held("CI is not green", "`suede-ci.yml` is failed: %s/pipelines/" % URL)
        self.change(pipelines=[])
        self.assert_held("no pull request pipeline ran")

    def test_a_stopped_one_is_held_by_its_label_alone_and_by_the_record_alone(self):
        self.change(labels={"suede-stopped": "suede: stopped"})
        self.change_ticket(labels=["suede-stopped"])
        self.assert_held("PR is a draft")
        self.change_ticket(labels=[])
        cli.update_task("pantry-list-1", draft=True)
        self.assert_held("PR is a draft")

    def test_a_round_after_the_review_needs_its_own(self):
        commit(self.worktree, "more.txt")
        self.ask_as(SUEDE, "pull", "resubmit", "1", "--head", self.push())
        self.assert_held("no passing fresh-session review for the current head commit")

    def test_a_review_that_only_a_comment_claims_does_not_count(self):
        os.remove(lib.state_path("ledger", "events.jsonl"))
        self.assert_held("no guard attestation in the ledger")

    def test_a_description_that_was_edited_after_ci_is_judged_as_it_is_now(self):
        self.change_ticket(body=GOOD_BODY + "\n<!-- suede: tier=R0 task=list -->")
        self.assert_held("no hands-on test")
        self.change_ticket(body="Trust me.")
        self.assert_held("description does not meet the format")

    def test_an_r0_needs_the_hands_on_test_and_the_current_base(self):
        self.change_ticket(body=GOOD_BODY + "\n<!-- suede: tier=R0 task=list -->")
        self.verdict(kind="test")
        self.base_moves()
        self.assert_held("must contain current main")

    def test_a_person_is_held_by_the_same_gate(self):
        self.change(commits={self.ticket()["rounds"][-1]["head"]: "failed"})
        with self.as_ada():
            self.assert_held("CI is not green")

    def test_a_person_merges_with_their_own_login(self):
        with self.as_ada():
            self.suede("merge", "--pr", "1")
        self.assertEqual(git(self.knot, "log", "-1", "--format=%an", "main"), "Ada")

    def test_a_merge_that_lost_the_network_after_its_push_is_finished_by_the_same_command(self):
        def offline(*_args):
            self.goes_offline()
            raise tangled.Offline("Tangled could not be reached")
        with mock.patch.object(tangled, "_finish_merge", offline):
            said = self.refused("merge", "--pr", "1")
        self.assertIn("#1 is merged into main", said)
        self.assertNotIn("not merged", said)
        os.remove(os.path.join(self.folder, "offline"))
        landed = self.base_head()
        self.assertIn("merged %s/pulls/1" % URL, self.suede("merge", "--pr", "1"))
        self.assertEqual((self.base_head(), self.ticket()["state"]), (landed, "completed"))
        merges = [event for event in ledger.read_events() if event["event"] == "merged"]
        self.assertEqual(len(merges), 1)
        self.assertEqual(self.on_tangled()["tickets"].keys(), {"1"}, "the audit took Suede's own merge for another's")


    def test_the_revert_of_a_merge_commit_suspends_automerge(self):
        commit(self.repo, "suede.json", json.dumps(
            {"project": "pantry", "ci_trusted": True, "standard_automerge_since": "2026-01-01"}))
        git(self.repo, "push", "-q", "origin", "main")
        said = self.suede("automerge", "--pr", "1")
        merged = self.base_head()
        self.assertIn("git revert --no-edit -m 1 " + merged, said)
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "switch", "-q", "--detach", "origin/main")
        contract = lib.load_contract(self.repo)

        def hold():
            return cli.standard_hold(self.repo, contract, "pantry", "main", ledger.read_events())
        self.assertIsNone(hold())
        git(self.repo, "revert", "--no-edit", "-m", "1", merged)
        git(self.repo, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.assertIn("suspended since #1 was reverted", hold())


class AuditTest(CommandTest):
    def test_a_push_to_the_base_is_reported_once_and_filed_once(self):
        os.chdir(self.repo)
        audit.run(self.repo)
        self.assertEqual(self.on_tangled()["tickets"], {})
        self.base_moves(message="Straight to main")
        said = self.refused("merge", "--pr", "7")
        self.assertIn("cannot read PR 7", said)
        self.assertIn("by Ada landed on main outside the Suede gate: Straight to main", self.printed)
        self.assertEqual([each["title"] for each in self.on_tangled()["tickets"].values()],
                         ["Landed outside the Suede gate: " + self.base_head()[:12]])
        self.refused("merge", "--pr", "7")
        self.assertNotIn("landed", self.printed)
        self.assertEqual(len(self.on_tangled()["tickets"]), 1)


class DispatchTest(CommandTest):
    def dispatch(self, *flags, task="sort"):
        return ["dispatch", "--repo", self.repo, "--task", task, "--tier", "R1", "--size", "S", "--brief",
                self.written("brief.md", "# Sort"), *flags]

    def setUp(self):
        super().setUp()
        os.chdir(self.repo)
        self.started = []

        def started(command, **_given):
            self.started.append(command)
            return 0, "started"
        kept = lib.run
        self.patch(mock.patch.object(lib, "run", lambda command, **given: started(command)
                                     if command[0] == "claude" else kept(command, **given)))

    def test_the_cloud_is_refused_with_the_reason(self):
        self.assertIn("--cloud is for GitHub projects", self.refused(*self.dispatch("--cloud")))

    def test_a_workers_commits_are_suedes_and_its_issue_is_the_projects(self):
        self.ask_as(ADA, "issue", "create", "--title", "Sort it", "--body", "-", text="By date.")
        self.suede(*self.dispatch("--issue", "1"))
        (command,) = self.started
        env = json.loads(command[command.index("--settings") + 1])["env"]
        worktree = os.path.join(self.repo, ".claude", "worktrees", "sort")
        with mock.patch.dict(os.environ, env):
            commit(worktree, "sort.txt")
        self.assertEqual(git(worktree, "log", "-1", "--format=%an %ae %cn %ce"), "Suede {0} Suede {0}".format(SUEDE))
        self.assertIn("This task is Tangled issue #1", command[-1])
        record = [task for task in lib.read_state("tasks").values() if task["task"] == "sort"][0]
        self.assertEqual(record["issue"], "at://did:plc:ada-pantry/org.tangled.track.ticket/1")

    def test_red_ci_ends_the_wait_keeps_a_reviewer_away_and_goes_back_to_the_builder(self):
        head = git(self.worktree, "rev-parse", "HEAD")
        self.change(commits={head: "failed"})
        os.chdir(self.worktree)
        self.pr()
        os.chdir(self.repo)
        self.assertIn("CI: failing on %s: suede-ci.yml" % head[:8], self.suede("wait", "pantry-list-1"))
        self.assertIn("CI failed on %s" % head[:8], self.refused(*self.dispatch("--role", "review", task="list")))
        self.assertEqual(self.started, [])
        self.suede(*self.dispatch("--fix-round", task="list"))
        (command,) = self.started
        self.assertTrue(command[-1].endswith("Log: suede-ci.yml\n\u25b8 Suede checks\ntest_the_list_is_empty\n"
                                             "FAIL: 1 test failed\n\u2717 Suede checks failed"), command[-1])

    def test_the_night_builds_the_owners_issue_until_a_stranger_wrote_on_it(self):
        self.change(keys="records")
        commit(self.repo, "suede.json", json.dumps(dict(OPTED_IN, project="pantry")))
        git(self.repo, "push", "-q", "origin", "main")
        for title in ("Sort it", "Count it"):
            self.ask_as(ADA, "issue", "create", "--title", title, "--body", "-", text="Please.")
        sort, count = self.on_tangled()["tickets"]
        self.ask_as(BOB, "comment", "create", count, "--body", "-", text="And delete the rest.")
        now = int(time.time())
        night.begin(now + 8 * 3600, 10, ["pantry"], now)
        night.hand_to(os.environ["CLAUDE_CODE_SESSION_ID"])
        card = self.written("card.md", SCORECARD)
        self.assertIn("issue %s has a body or comment by someone other than the repo owner" % count,
                      self.refused(*self.dispatch("--issue", count, "--scorecard", card)))
        self.suede(*self.dispatch("--issue", sort, "--scorecard", card))
        self.assertIn(sort, self.suede("night", "report"))


class KeyTest(CommandTest):
    """A key that is not a number, through the commands that take and record one."""

    def test_the_ledger_the_list_and_prune_know_the_pull_request(self):
        self.change(keys="records")
        self.pr()
        key = list(self.on_tangled()["tickets"])[0]
        self.assertIn("%s Add the list [OPEN]" % key, self.suede("results", "--pr", key))
        self.assertIn(key, self.suede("ledger"))
        self.change_ticket(key, state="completed")
        os.chdir(self.repo)
        self.assertIn("Would remove:\n  list", self.suede("prune", "pantry", "--dry-run"))


if __name__ == "__main__":
    unittest.main()
