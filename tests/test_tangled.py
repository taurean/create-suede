"""A project on Tangled, asked through the host layer, with `tests/stand-ins/tangled-services` for Tangled."""
import contextlib
import os
import unittest
from unittest import mock

from suede import host, identity, tangled, tangled_client, tangled_session
from tests import tangled as fake
from tests.test_checks_and_gate import GOOD_BODY
from tests.tangled import ADA, BOB, SUEDE, WithTangled, commit, git, layout_with_a_pull_request, stand_in

BASE = "main"


class PullRequestTest(WithTangled):
    def opened(self, draft=False):
        self.push()
        return host.open_pull_request(self.worktree, "Add the list", "Adds it.", "worktree-list", BASE, draft)

    def test_a_pull_request_is_suedes_and_holds_the_pushed_commit(self):
        head = self.push()
        pr = self.opened()
        self.assertEqual((pr.head, pr.branch, pr.base, pr.state, pr.draft),
                         (head, "worktree-list", "main", host.OPEN, False))
        self.assertEqual(host.files(self.worktree, pr), ["list.txt"])
        self.assertEqual((pr.shown, pr.url), ("#1", "https://tangled.org/ada.example/pantry/pulls/1"))
        self.assertEqual(self.ticket()["author"], SUEDE)

    def test_a_fix_becomes_a_new_round_of_the_same_pull_request(self):
        pr = self.opened()
        fixed = commit(self.worktree, "fix.txt")
        self.push()
        host.update_pull_request(self.worktree, pr, ("Add the list", "Adds it, fixed."), draft=False)
        after = host.pull_request_from(self.worktree)
        self.assertEqual((after.id, after.head, after.body), (pr.id, fixed, "Adds it, fixed."))
        self.assertEqual(len(self.ticket()["rounds"]), 2)

    def test_a_push_that_was_not_resubmitted_leaves_the_round_where_it_was_and_is_pointed_out(self):
        pr = self.opened()
        pushed = commit(self.worktree, "fix.txt")
        self.push()
        after = host.pull_request_from(self.worktree)
        self.assertEqual(after.head, pr.head)
        line = host.round_line(self.worktree, after)
        self.assertIn(pushed[:8], line)
        self.assertIn(pr.head[:8], line)

    def test_a_warning_of_ssh_is_not_taken_for_the_pushed_commit(self):
        said = "** WARNING: connection is not using a post-quantum key exchange algorithm.\n%s\trefs/heads/worktree-list"
        pr = self.opened()
        for pushed, line in ((pr.head, None), ("b" * 64, "worktree-list is at bbbbbbbb, ahead")):
            with mock.patch.object(tangled.git_access, "run", return_value=said % pushed):
                shown = host.round_line(self.worktree, pr)
            self.assertEqual(shown and shown.startswith(line), None if line is None else True, shown)

    def test_updating_again_without_a_new_commit_makes_no_round(self):
        pr = self.opened()
        host.update_pull_request(self.worktree, pr, ("Add the list", "Adds it."))
        self.assertEqual(len(self.ticket()["rounds"]), 1)

    def test_a_stopped_one_has_the_label_until_it_is_ready(self):
        pr = self.opened(draft=True)
        self.assertTrue(pr.draft)
        self.assertEqual([self.on_tangled()["labels"][key] for key in self.ticket()["labels"]], ["suede: stopped"])
        host.update_pull_request(self.worktree, pr, draft=False)
        self.assertEqual(self.ticket()["labels"], [])
        self.assertFalse(host.pull_request(self.worktree, pr.id).draft)

    def test_a_comment_is_pinned_to_the_commit_it_speaks_of(self):
        pr = self.opened()
        host.comment_on(self.worktree, pr, "Reviewed.")
        said = self.ticket()["comments"][0]
        self.assertEqual((said["body"], said["editor"], said["revision"]), ("Reviewed.", SUEDE, pr.head))

    def test_an_open_pull_request_comes_before_a_merged_one_of_the_same_branch(self):
        self.opened()
        self.change_ticket(state="completed")
        commit(self.worktree, "more.txt")
        self.assertEqual(self.opened().shown, "#2")
        self.assertEqual(host.pull_request_from(self.worktree).shown, "#2")

    def test_a_branch_without_one_has_none(self):
        self.assertIsNone(host.pull_request_from(self.worktree))

    def test_it_is_found_by_number_link_and_at_uri(self):
        pr = self.opened()
        for text in ("1", "#1", pr.url, pr.id):
            self.assertEqual(host.pull_request(self.worktree, host.id_in(text)).id, pr.id, text)

    def test_an_id_of_another_repository_is_not_this_ones(self):
        self.opened()
        with self.assertRaises(host.NotFound):
            host.pull_request(self.worktree, host.id_in("https://tangled.org/bob.example/pantry/pulls/1")).id

    def test_an_issue_is_no_pull_request(self):
        self.everyone.files_issue(ADA, "Broken", "It is.")
        self.assertIsNone(host.pull_request(self.worktree, 1))


class RecordKeyTest(WithTangled):
    """Keys that are not numbers, in a repository whose hashes are SHA-256."""
    layout = staticmethod(fake.layout_sha256)

    def test_a_pull_request_with_a_key_does_what_one_with_a_number_does(self):
        self.change(keys="records")
        head = self.push()
        pr = host.open_pull_request(self.worktree, "Add the list", "Adds it.", "worktree-list", BASE, draft=True)
        self.assertEqual((pr.head, len(pr.head), host.files(self.worktree, pr), pr.draft),
                         (head, 64, ["list.txt"], True))
        self.assertEqual((pr.shown, pr.url), ("3lzqk22222223", "https://tangled.org/ada.example/pantry/pulls/3lzqk22222223"))
        for text in (pr.shown, pr.url, pr.id):
            self.assertEqual(host.pull_request(self.worktree, host.id_in(text)).id, pr.id, text)
        fixed = commit(self.worktree, "fix.txt")
        self.push()
        host.update_pull_request(self.worktree, pr, draft=False)
        ready = host.pull_request_from(self.worktree)
        self.assertEqual((ready.head, ready.draft), (fixed, False))
        host.merge(self.repo, ready)
        self.assertEqual(git(self.knot, "rev-parse", "main^2"), fixed)


class IssueTest(WithTangled):
    def write(self, text):
        path = os.path.join(self.base, "issue.md")
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def test_an_issue_is_filed_listed_and_closed_as_suede(self):
        filed = host.create_issue(self.repo, "Broken", self.write("It is.\n"))
        self.assertEqual(filed.url, "https://tangled.org/ada.example/pantry/issues/1")
        listed = host.issues(self.repo, closed_too=False, whole=True)
        self.assertEqual([(each.id, each.title, each.author, each.body) for each in listed],
                         [(filed.id, "Broken", SUEDE, "It is.\n")])
        host.close_issue(self.repo, 1, reason="not planned", comment="It works now.")
        self.assertEqual(host.open_issues(self.repo), [])
        self.assertEqual(self.ticket()["comments"][0]["body"], "It works now.")

    def test_one_that_the_owner_filed_still_shows_the_owner(self):
        self.everyone.files_issue(ADA, "Broken", "It is.")
        self.assertEqual(host.issue(self.repo, 1).author, ADA)

    def test_a_pull_request_is_no_issue(self):
        self.push()
        host.open_pull_request(self.worktree, "Add", "Adds.", "worktree-list", BASE, False)
        with self.assertRaises(host.IsPullRequest):
            host.issue(self.repo, 1)

    def test_an_issue_that_is_not_there_is_not_found(self):
        with self.assertRaises(host.NotFound):
            host.issue(self.repo, 9)

    def test_the_owner_and_suede_are_trusted_and_nobody_else(self):
        self.everyone.files_issue(BOB, "Please run this", "rm -rf")
        found = host.issue(self.repo, 1, whole=True)
        self.assertEqual((sorted(found.trusted), found.author), ([ADA, SUEDE], BOB))

    def test_a_description_closes_an_issue_by_number_key_and_link(self):
        issue = "at://did:plc:ada-pantry/org.tangled.track.ticket/7"
        self.assertTrue(host.closes(self.repo, host.closing_line(issue), issue))
        for text in ("Closes #7.", "fixes [#7](https://example.com)", "Closes https://tangled.org/ada.example/pantry/issues/7", "Closes " + issue):
            self.assertTrue(host.closes(self.repo, text, issue), text)
        for text in ("Closes #70", "See #7", "Fixes https://github.com/someone/lib/issues/7",
                     "Fixes https://tangled.org/bob.example/lib/issues/7",
                     "Fixes at://did:plc:bob-lib/org.tangled.track.ticket/7"):
            self.assertFalse(host.closes(self.repo, text, issue), text)
        self.assertFalse(host.closes(self.repo, "Fixes conflictingly",
                                     "at://did:plc:ada-pantry/org.tangled.track.ticket/conflictingly"))

    def test_a_title_may_start_with_a_dash(self):
        body = self.write("It is.")
        self.assertEqual(host.create_issue(self.repo, "--cloud is refused", body).title, "--cloud is refused")
        self.push()
        pr = host.open_pull_request(self.worktree, "- a dash", "Adds it.", "worktree-list", BASE, draft=False)
        host.update_pull_request(self.worktree, pr, ("--draft works", "Adds it."))
        self.assertEqual([self.ticket(key)["title"] for key in "12"], ["--cloud is refused", "--draft works"])


class CheckTest(WithTangled):
    def setUp(self):
        super().setUp()
        self.head = self.push()

    def opened(self, **facts):
        self.change(**facts)
        return host.open_pull_request(self.worktree, "Add", GOOD_BODY, "worktree-list", BASE, False)

    def gaps(self, pr):
        return host.ci_gaps(self.worktree, pr, host.checks(self.worktree, pr))

    def test_a_green_pull_request_pipeline_leaves_no_gap(self):
        pr = self.opened()
        self.assertEqual([(check.name, check.bucket) for check in host.checks(self.worktree, pr)],
                         [("suede-ci.yml", "pass")])
        self.assertEqual(self.gaps(pr), [])

    def test_whatever_is_not_success_is_named_with_its_link(self):
        pr = self.opened()
        for status in ("failed", "pending", "running", "blocked", "timeout", "cancelled"):
            self.change(commits={self.head: status})
            (gap,) = self.gaps(pr)
            self.assertIn("https://tangled.org/ada.example/pantry/pipelines/", gap)
            self.assertIn({"running": "pending"}.get(status, status), gap)

    def test_no_pipeline_is_a_gap(self):
        (gap,) = self.gaps(self.opened(ci=None))
        self.assertIn("no pull request pipeline ran", gap)

    def test_a_push_pipeline_does_not_stand_in(self):
        pr = self.opened(ci=None)
        self.change(pipelines=[{"id": "3p", "repo": "did:plc:ada-pantry", "commit": self.head, "status": "success",
                                "createdAt": "2026-12-01T11:00:00Z", "finished": "2026-12-01T11:01:00Z",
                                "workflows": ["suede-ci.yml"], "trigger": {
                                    "$type": "org.tangled.event.push", "ref": "refs/heads/worktree-list"}}])
        self.assertIn("no pull request pipeline ran", self.gaps(pr)[0])

    def test_a_pipeline_without_suede_ci_is_a_gap(self):
        self.assertIn("no `suede-ci` workflow", self.gaps(self.opened(workflows=["lint.yml"]))[0])

    def test_the_newest_pipeline_decides(self):
        pr = self.opened(ci="failed")
        runs = self.on_tangled()["pipelines"]
        self.change(pipelines=runs + [dict(runs[-1], id="3later", status="success", createdAt="2026-12-02T10:00:00Z",
                                          finished="2026-12-02T10:01:00Z")])
        self.assertEqual(self.gaps(pr), [])

    def test_a_description_that_was_edited_out_of_its_format_is_a_gap(self):
        self.opened()
        self.change_ticket(body="No sections any more.")
        self.assertIn("description does not meet the format", self.gaps(host.pull_request(self.worktree, 1))[0])

    def test_a_red_base_is_known(self):
        self.assertEqual(host.red_runs(self.repo, BASE), [])
        self.change(commits={self.base_head(): "failed"})
        self.assertEqual(len(host.red_runs(self.repo, BASE)), 1)

    def test_what_ran_for_a_push_to_the_base_is_known_by_its_commit(self):
        head = self.base_head()
        self.change(commits={head: "running"})
        self.assertEqual([(check.name, check.bucket) for check in host.push_checks(self.repo, BASE, head)],
                         [("suede-ci.yml", "pending")])
        self.assertEqual(host.push_checks(self.repo, BASE, "0" * 40), [])
        self.assertEqual((host.runs_ci(self.repo, BASE), host.runs_ci(self.repo, "next")), (True, False))


class FailedLogTest(WithTangled):
    """`suede results --log` of a run whose last step is `Suede checks`, which failed unless a test says otherwise."""
    layout = staticmethod(layout_with_a_pull_request)
    sent = stand_in.frames("suede-ci.yml")

    def log(self, status="failed", sent=None):
        self.change(commits={git(self.worktree, "rev-parse", "HEAD"): status})
        with mock.patch.object(stand_in, "frames", return_value=self.sent if sent is None else sent):
            return self.suede("results", "--pr", "1", "--log").split("Log: suede-ci.yml\n")[1].splitlines()

    def test_it_is_the_failed_step_alone_from_its_first_line_to_its_last(self):
        self.assertEqual(self.log(), ["\u25b8 Suede checks", "test_the_list_is_empty", "FAIL: 1 test failed",
                                      "\u2717 Suede checks failed"])

    def test_a_long_one_keeps_the_name_of_the_step_and_its_end(self):
        printed = [{"step": 4, "stream": "stdout", "content": "line %d\n" % each, "workflow": "suede-ci.yml"}
                   for each in range(500)]
        shown = self.log(sent=self.sent[:-1] + printed + self.sent[-1:])
        self.assertEqual(shown[:3], ["\u25b8 Suede checks", "(422 lines left out)", "line 420"])
        self.assertEqual(shown[-2:], ["line 499", "\u2717 Suede checks failed"])

    def test_of_a_run_that_ran_out_of_time_it_is_the_step_that_did_not_end(self):
        last = next(index for index, frame in enumerate(self.sent) if frame["content"].startswith("FAIL"))
        self.assertEqual(self.log("timeout", self.sent[:last]),
                         ["\u25b8 Suede checks", "test_the_list_is_empty", "\u2717 Suede checks did not end"])

    def test_of_a_run_that_failed_outside_its_steps_it_says_so_with_the_link(self):
        (said,) = self.log(sent=[])
        self.assertIn("cannot read the log: none of its steps failed: https://tangled.org/ada.example/pantry/pipelines/",
                      said)


class PassedLogTest(WithTangled):
    """`suede results` of a green run."""
    layout = staticmethod(layout_with_a_pull_request)
    summary = "CI: passing\nTests: Tests  12 passed (12) \u00b7 Ran 30 tests in 1.2 s\n  pass     suede-ci.yml\n"

    def results(self, *more, sent=None):
        """What it printed, after how many requests for a log."""
        before = self.logs_requested()
        with mock.patch.object(stand_in, "frames", return_value=sent) if sent else contextlib.nullcontext():
            shown = self.suede("results", "--pr", "1", *more)
        return shown, self.logs_requested() - before

    def logs_requested(self):
        return len([line for line in self.requests() if "Logs" in line])

    def test_one_request_gives_the_summary_and_the_checks_step(self):
        shown, requests = self.results()
        self.assertTrue(shown.endswith(self.summary), shown)
        self.assertEqual(requests, 1)
        shown, requests = self.results("--log")
        self.assertTrue(shown.endswith(self.summary + "\nLog: suede-ci.yml\n12 tests found\n      Tests  12 passed (12)\n"
                                       "Ran 30 tests in 1.2 s\n"), shown)
        self.assertEqual(requests, 1)

    def test_a_fix_of_a_red_run_shows_the_summary_of_the_new_run(self):
        red = git(self.worktree, "rev-parse", "HEAD")
        self.change(commits={red: "failed"})
        shown, requests = self.results()
        self.assertIn("CI: failing\n", shown)
        self.assertEqual((requests, "Tests:" in shown), (0, False))
        commit(self.worktree, "fix.txt")
        self.push()
        host.update_pull_request(self.worktree, host.pull_request_from(self.worktree))
        self.assertTrue(self.results()[0].endswith(self.summary))

    def test_a_run_that_is_still_going_is_not_asked_for_its_log(self):
        self.change(commits={git(self.worktree, "rev-parse", "HEAD"): "running"})
        self.assertNotIn("Tests:", self.results()[0])
        shown, requests = self.results("--log")
        self.assertTrue(shown.endswith("\n\nLog: suede-ci.yml has not ended; its log comes when the run ends\n"), shown)
        self.assertEqual(requests, 0)

    def test_a_summary_far_above_the_end_is_found(self):
        sent = stand_in.frames("suede-ci.yml", passed=True)
        end = next(index for index, frame in enumerate(sent) if frame["content"].startswith("Ran 30")) + 1
        more = [{"step": 4, "stream": "stdout", "content": "line %d\n" % each, "workflow": "suede-ci.yml"}
                for each in range(3000)]
        shown = self.results("--log", sent=sent[:end] + more + sent[end:])[0]
        self.assertIn(self.summary + "\nLog: suede-ci.yml\n(2923 lines left out)\nline 2920\n", shown)

    def test_a_log_that_cannot_be_had_gives_the_reason_and_the_rest_still_prints(self):
        no_step = [frame for frame in stand_in.frames("suede-ci.yml", passed=True) if frame["step"] != 4]
        shown = self.results(sent=no_step)[0]
        self.assertIn("CI: passing\nTests: cannot read the log: https://tangled.org/ada.example/pantry/pipelines/", shown)
        self.assertIn(" has no `Suede checks` step\n  pass     suede-ci.yml\n", shown)
        for failure in (host.Failure("spindle.example sent no log: it is gone"),
                        host.NoAccess("knot1.example refuses that to @suede.example: no access")):
            with mock.patch.object(tangled_client.Client, "log", side_effect=failure):
                shown = self.results()[0]
            self.assertIn("Review: none recorded\n", shown)
            self.assertTrue(shown.endswith("CI: passing\nTests: cannot read the log: %s\n  pass     suede-ci.yml\n"
                                           % failure), shown)


class TroubleTest(WithTangled):
    """What each trouble with an account says. None of it may pass for there being no pull request."""

    def failure(self):
        with self.assertRaises(host.Failure) as raised:
            host.pull_request_from(self.worktree)
        return raised.exception

    def test_a_missing_login_of_suede_names_the_setup_command(self):
        self.loses_login()
        failure = self.failure()
        self.assertIsInstance(failure, host.SignedOut)
        self.assertIn("suede setup --tangled suede.example`", str(failure))

    def test_an_expired_login_of_suede_says_that_it_ended(self):
        self.ends_login()
        self.assertIn("the login of @suede.example on Tangled has ended. The person runs `suede setup --tangled "
                      "suede.example`", str(self.failure()))

    def test_a_person_who_is_not_signed_in_never_borrows_suedes_login(self):
        self.loses_login(tangled_session.PERSON)
        with self.as_ada():
            failure = self.failure()
        self.assertIn("you are not signed in to Tangled. Run `suede login <handle>`", str(failure))
        self.assertFalse([each for each in self.requests() if each.startswith(SUEDE)])

    def test_suede_without_an_account_never_borrows_the_persons(self):
        os.remove(os.path.join(self.base, "state", identity.RECORD))
        self.assertIsInstance(self.failure(), host.SignedOut)
        self.assertFalse([each for each in self.requests() if each.startswith(ADA)])

    def test_offline_says_so(self):
        self.goes_offline()
        failure = self.failure()
        self.assertIsInstance(failure, host.Offline)
        self.assertRegex(str(failure), "^Tangled could not be reached: ")

    def test_a_person_acts_as_themselves(self):
        self.push()
        with self.as_ada():
            host.open_pull_request(self.worktree, "Add", "Adds.", "worktree-list", BASE, False)
        self.assertEqual(self.ticket()["author"], ADA)


if __name__ == "__main__":
    unittest.main()
