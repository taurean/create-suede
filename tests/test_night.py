import datetime
import json
import os
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from suede import guard, host, lib, night, session
from tests import fake_github
from tests.test_increments import output_of

BEGAN = int(datetime.datetime(2026, 12, 17, 23, 0).timestamp())
MINUTE, HOUR = 60, 3600
NIGHT_SESSION = "0d5d2c1e-7b1f-4f0a-9c53-1f6a5f0f4b11"
OWNER_SESSION = "7a0c9f34-2f0d-4c0e-8c8c-b3f1a2d95e77"
TONIGHT = {"id": "2026-12-17-230000", "sessions": [NIGHT_SESSION], "started": BEGAN, "deadline": BEGAN + 8 * HOUR,
           "max_merges": 10}
PR_URL = "https://github.com/owner/demo/pull/%d"
SCORECARD = ("1. yes: one commit, no stored data\n2. yes: a unit test on the date parser\n3. yes: the issue names the "
             "format\n4. yes: `dates.py:40` still drops the zone\n5. yes: size S, one file\n")
OPTED_IN = {"ci_trusted": True, "deploys_on_merge": False, "standard_automerge_since": "2026-12-01"}
TODAY = datetime.date(2026, 12, 17)


def dispatched(task="dates", issue=5, night_id=TONIGHT["id"], role="build", project="demo", tier="R1", **fields):
    return dict({"event": "task_dispatched", "ts": BEGAN + MINUTE, "project": project, "repo": "/repos/" + project,
                 "task": task, "issue": issue, "night": night_id, "role": role, "tier": tier, "size": "S",
                 "task_id": "%s-%s-%s" % (project, task, role)}, **fields)


def opened(number, task="dates", project="demo", draft=False):
    return {"event": "pr_opened", "ts": BEGAN + 20 * MINUTE, "project": project, "task": task,
            "task_id": "%s-%s-build" % (project, task), "url": PR_URL % number, "draft": draft}


def verdict(result, number, kind="review_verdict", **fields):
    return dict({"event": kind, "ts": BEGAN + 30 * MINUTE, "result": result, "url": PR_URL % number}, **fields)


def merged(number, night_id=TONIGHT["id"], tier="R1"):
    return {"event": "merged", "ts": BEGAN + 40 * MINUTE, "url": PR_URL % number, "project": "demo", "tier": tier,
            "night": night_id}


def begin(session_id, now, max_merges=10):
    night.begin(now + 8 * HOUR, max_merges, ["demo"], now)
    night.hand_to(session_id)


def asked(**fields):
    return types.SimpleNamespace(**dict({"task": "dates", "issue": 5, "role": "build", "tier": "R1", "size": "S",
                                         "cloud": False, "force": False, "fixes": None, "fix_round": False}, **fields))


class DispatchTest(unittest.TestCase):
    """What the night's own record holds against a dispatch."""

    def blockers(self, events=(), running=0, now=BEGAN + HOUR, tonight=TONIGHT, **fields):
        return night.dispatch_blockers(tonight, asked(**fields), "demo", list(events), running, now)

    def assert_refused(self, expected, **kwargs):
        self.assertIn(expected, "\n".join(self.blockers(**kwargs)))

    def test_a_small_r1_build_for_an_issue_is_allowed(self):
        self.assertEqual(self.blockers(), [])
        self.assertEqual(self.blockers(tier="R2", size="M", running=2), [])

    def test_every_dispatch_names_its_issue(self):
        for role in ("build", "review", "test"):
            self.assert_refused("--issue N", issue=None, role=role)

    def test_an_r0_a_large_or_a_specially_flagged_build_is_refused(self):
        for fields, expected in (({"tier": "R0"}, "R0"), ({"size": "L"}, "size L"), ({"cloud": True}, "--cloud"),
                                 ({"force": True}, "--force"), ({"fixes": 3}, "--fixes")):
            self.assert_refused(expected, **fields)

    def test_a_fourth_worker_waits_for_one_of_the_three_to_finish(self):
        self.assert_refused("3 night workers are running", running=3)

    def test_after_the_tenth_merge_no_build_starts(self):
        ten = [merged(number) for number in range(1, 11)]
        self.assertEqual(self.blockers(events=ten[:9]), [])
        self.assert_refused("merge cap, 10", events=ten)

    def test_merges_of_an_earlier_night_do_not_count(self):
        self.assertEqual(self.blockers(events=[merged(number, night_id="earlier") for number in range(1, 11)]), [])

    def test_nothing_new_starts_once_the_deadline_has_passed(self):
        self.assert_refused("the deadline, 07:00, has passed", now=TONIGHT["deadline"])

    def test_started_work_gets_its_review_and_fixes_for_two_hours_after_the_deadline(self):
        for fields in ({"role": "review"}, {"fix_round": True}):
            allowed = dict(fields, events=[dispatched()])
            self.assertEqual(self.blockers(now=TONIGHT["deadline"] + 119 * MINUTE, **allowed), [])
            self.assert_refused("09:00", now=TONIGHT["deadline"] + 2 * HOUR, **allowed)

    def test_after_stop_not_even_a_review_starts(self):
        stopped = dict(TONIGHT, stopped=BEGAN + 4 * HOUR)
        for fields in ({}, {"role": "review"}, {"fix_round": True}):
            self.assert_refused("stopped at 03:00", tonight=stopped, events=[dispatched()], **fields)

    def test_a_review_or_fix_round_is_only_for_what_this_night_built_for_that_issue(self):
        for fields in ({"role": "review"}, {"role": "test"}, {"fix_round": True}):
            self.assert_refused("not built for issue #5 tonight", **fields)
            self.assert_refused("not built for issue #5 tonight", events=[dispatched(issue=6)], **fields)
            self.assert_refused("not built for issue #5 tonight", events=[dispatched(night_id="earlier")], **fields)

    def test_an_issue_keeps_the_task_it_was_picked_with(self):
        self.assert_refused("issue #5 is already task `dates`", events=[dispatched()], task="dates-again")
        self.assert_refused("`dates` is already the task of issue #5", events=[dispatched()], issue=6)
        self.assertEqual(self.blockers(events=[dispatched(project="other")], task="dates-again"), [])

    def test_two_failed_reviews_or_tests_end_the_builds_of_that_pr(self):
        one = [dispatched(), opened(7), verdict("fail", 7), verdict("pass", 7)]
        two = one + [verdict("fail", 7, kind="test_verdict")]
        self.assertEqual(self.blockers(events=one, fix_round=True), [])
        self.assert_refused("failed 2 reviews or tests", events=two, fix_round=True)
        self.assert_refused("failed 2 reviews or tests", events=two)
        self.assertEqual(self.blockers(events=two, role="review"), [])


    def test_a_build_that_stopped_to_ask_the_owner_is_not_started_again(self):
        asking = [dispatched(), opened(7, draft=True)]
        self.assert_refused("only the owner answers", events=asking)
        self.assertEqual(self.blockers(events=asking + [opened(7)], fix_round=True), [])

    def test_an_issue_whose_pr_is_open_is_not_built_a_second_time(self):
        self.assert_refused("issue #5 is already built, as " + PR_URL % 7, events=[dispatched(), opened(7)])
        self.assertEqual(self.blockers(events=[dispatched()]), [])


class ProjectTest(unittest.TestCase):
    def blockers(self, contract, tier="R1", suspended=None, red=()):
        return "\n".join(night.project_blockers(contract, tier, suspended, list(red), "main", TODAY))

    def test_an_opted_in_project_is_allowed(self):
        self.assertEqual(self.blockers(OPTED_IN), "")

    def test_each_thing_an_opted_out_project_lacks_is_named(self):
        shown = self.blockers({})
        for lacking in ("ci_trusted", '"deploys_on_merge": false', "standard_automerge_since"):
            self.assertIn(lacking, shown)

    def test_only_an_explicit_false_says_a_merge_does_not_deploy(self):
        for value in (True, None, "false", 0):
            self.assertIn("deploys_on_merge", self.blockers(dict(OPTED_IN, deploys_on_merge=value)))

    def test_r1_needs_a_switch_date_that_has_come_and_r2_does_not(self):
        for date in ("2026-12-18", "soon"):
            contract = dict(OPTED_IN, standard_automerge_since=date)
            self.assertIn("standard_automerge_since", self.blockers(contract))
            self.assertEqual(self.blockers(contract, tier="R2"), "")

    def test_no_tier_is_built_where_r1_merging_is_suspended(self):
        for tier in ("R1", "R2"):
            self.assertIn("suspended since #7", self.blockers(OPTED_IN, tier=tier, suspended="suspended since #7"))

    def test_nothing_is_built_on_a_red_main(self):
        self.assertIn("CI on main is red (https://run/2)", self.blockers(OPTED_IN, red=["https://run/2"]))


def issue(number=5, author="owner", comments=(), state="OPEN"):
    return {"number": number, "title": "Dates lose their zone", "state": state, "author": {"login": author},
            "url": "https://github.com/Owner/demo/issues/%d" % number,
            "comments": [{"author": {"login": login}, "createdAt": "2026-12-02T10:00:00Z", "body": "x"}
                         for login in comments]}


class IssueTest(unittest.TestCase):
    def blockers(self, given, created=BEGAN - HOUR, events=()):
        raw = dict(given, createdAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created)), body="", labels=[],
                   milestone=None)
        with fake_github.says(raw):
            found = host.issue(".", 5, whole=True)
        return "\n".join(night.issue_blockers(found, TONIGHT, "demo", list(events)))

    def test_the_owners_open_issue_is_allowed(self):
        self.assertEqual(self.blockers(issue(comments=["owner", "OWNER"])), "")

    def test_a_closed_issue_is_refused(self):
        self.assertIn("closed", self.blockers(issue(state="CLOSED")))

    def test_a_strangers_issue_or_comment_is_refused(self):
        for given in (issue(author="stranger"), issue(comments=["owner", "stranger"]), issue(comments=[""])):
            self.assertIn("someone other than the repo owner", self.blockers(given))

    def test_an_issue_the_night_filed_itself_waits_for_another_night(self):
        for created in (BEGAN, BEGAN + HOUR):
            self.assertIn("after the night began", self.blockers(issue(), created=created))

    def test_an_issue_picked_on_an_earlier_night_is_not_picked_again(self):
        earlier = dispatched(night_id="2026-12-16-230000")
        self.assertIn("earlier night", self.blockers(issue(), events=[earlier]))
        self.assertEqual(self.blockers(issue(), events=[dispatched(), dict(earlier, project="other"),
                                                        dict(earlier, issue=6)]), "")

    def test_an_issue_the_owner_dispatched_by_day_can_be_picked(self):
        by_day = {key: value for key, value in dispatched().items() if key != "night"}
        self.assertEqual(self.blockers(issue(), events=[by_day]), "")


class ScorecardTest(unittest.TestCase):
    def blockers(self, text):
        return "\n".join(night.scorecard_blockers(text))

    def test_five_yeses_with_evidence_are_allowed(self):
        self.assertEqual(self.blockers("# dates\n\n" + SCORECARD), "")

    def test_a_missing_answer_names_its_question(self):
        self.assertIn("3 (It needs no product or taste decision)",
                      self.blockers(SCORECARD.replace("3. yes", "Third: yes")))

    def test_any_answer_but_yes_is_refused(self):
        for word in ("no", "maybe", "yes-ish"):
            refusal = self.blockers(SCORECARD.replace("4. yes", "4. " + word))
            self.assertIn("answer 4", refusal)
            self.assertIn("`4. %s: " % word, refusal)

    def test_another_numbered_line_is_refused_beside_a_yes_for_the_same_number(self):
        for line in ("3. no", "3. no: on second thought", "3.no", "3) no", "3: no", "3 no", "  - 3. no", "**3.** no",
                     "3. yes", "3. yes:", "3. yes, mostly: it does", "6. yes: one more"):
            self.assertIn("`%s`" % line.strip(), self.blockers(SCORECARD + line + "\n"))
            self.assertIn("`%s`" % line.strip(), self.blockers(line + "\n" + SCORECARD))

    def test_a_yes_without_evidence_is_refused(self):
        self.assertIn("answer 5", self.blockers(SCORECARD.replace("5. yes: size S, one file", "5. yes:")))


class AutomergeTest(unittest.TestCase):
    BUILT = [dispatched(), opened(7)]

    def blockers(self, events=BUILT, now=BEGAN + HOUR, tonight=TONIGHT, number=7):
        return "\n".join(night.automerge_blockers(tonight, PR_URL % number, list(events), now))

    def test_a_pr_this_night_built_may_merge_until_two_hours_after_the_deadline(self):
        self.assertEqual(self.blockers(), "")
        self.assertEqual(self.blockers(now=TONIGHT["deadline"] + 119 * MINUTE), "")
        self.assertIn("09:00", self.blockers(now=TONIGHT["deadline"] + 2 * HOUR))

    def test_a_pr_this_night_did_not_build_is_refused(self):
        self.assertIn("this night did not build it", self.blockers(number=8))
        self.assertIn("this night did not build it", self.blockers(events=[dispatched(night_id="earlier"), opened(7)]))

    def test_the_eleventh_merge_is_refused_naming_the_cap(self):
        self.assertIn("merge cap, 10",
                      self.blockers(events=self.BUILT + [merged(number) for number in range(11, 21)]))

    def test_nothing_merges_after_stop(self):
        self.assertIn("stopped at 03:00", self.blockers(tonight=dict(TONIGHT, stopped=BEGAN + 4 * HOUR)))


class NightStateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = mock.patch.object(lib, "STATE_DIR", temp.name)
        state.start()
        self.addCleanup(state.stop)
        self.marked(False)

    def marked(self, on):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(lib.NIGHT_MARKER, None)
        if on:
            os.environ[lib.NIGHT_MARKER] = "1"


class WhichSessionTest(NightStateTest):
    def test_only_the_session_that_was_handed_the_night_runs_it(self):
        begin(NIGHT_SESSION, BEGAN)
        self.assertEqual(night.current(NIGHT_SESSION)["started"], BEGAN)
        self.assertFalse(night.is_night_session(OWNER_SESSION))
        self.assertFalse(night.is_night_session(None))

    def test_last_nights_session_is_still_a_night_session_but_not_the_current_one(self):
        begin(NIGHT_SESSION, BEGAN)
        begin(OWNER_SESSION, BEGAN + 24 * HOUR)
        self.assertTrue(night.is_night_session(NIGHT_SESSION))
        self.assertIsNone(night.current(NIGHT_SESSION))

    def test_a_session_that_was_replaced_is_still_a_night_session_but_not_the_current_one(self):
        begin(NIGHT_SESSION, BEGAN)
        night.hand_to(OWNER_SESSION)
        self.assertTrue(night.is_night_session(NIGHT_SESSION))
        self.assertIsNone(night.current(NIGHT_SESSION))
        self.assertEqual(night.current(OWNER_SESSION)["started"], BEGAN)

    def test_a_night_whose_session_has_not_started_is_nobodys(self):
        night.begin(TONIGHT["deadline"], 10, ["demo"], BEGAN)
        self.assertFalse(night.is_night_session(None))
        self.assertIsNone(night.current(None))

    def test_a_marked_session_that_no_night_names_is_a_night_session_but_not_the_current_one(self):
        self.marked(True)
        self.assertTrue(night.is_night_session(OWNER_SESSION))
        self.assertIsNone(night.current(OWNER_SESSION))

    def test_until_is_the_next_time_the_clock_shows_it(self):
        seven = datetime.time(7, 0)
        self.assertEqual(night.next_at(seven, BEGAN), BEGAN + 8 * HOUR)
        self.assertEqual(night.next_at(seven, BEGAN + 2 * HOUR), BEGAN + 8 * HOUR)
        self.assertEqual(night.next_at(seven, BEGAN + 8 * HOUR), BEGAN + 32 * HOUR)


class TurnTest(NightStateTest):
    def test_two_dispatches_at_once_take_turns_so_both_cannot_take_the_last_place(self):
        entered = threading.Event()

        def second():
            with night.one_at_a_time():
                entered.set()

        other = threading.Thread(target=second)
        with night.one_at_a_time():
            other.start()
            self.assertFalse(entered.wait(0.05))
        other.join(5)
        self.assertTrue(entered.is_set())


class PromptTest(NightStateTest):
    """What the PermissionRequest hook answers. Claude Code sends a question to the owner there too."""

    def ask(self, session_id, tool="Bash", tool_input=None):
        event = {"session_id": session_id, "cwd": lib.STATE_DIR, "tool_name": tool,
                 "tool_input": tool_input or {"command": "rm notes"}}
        return output_of(session.permission_request, event)

    def logged(self):
        with open(lib.state_path("ledger", "events.jsonl")) as handle:
            return [json.loads(line) for line in handle]

    def test_a_prompt_or_question_in_the_night_session_is_denied_and_logged(self):
        begin(NIGHT_SESSION, BEGAN)
        for tool, tool_input in (("Bash", {"command": "rm notes"}), ("AskUserQuestion", {"questions": []})):
            decision = json.loads(self.ask(NIGHT_SESSION, tool, tool_input))["hookSpecificOutput"]["decision"]
            self.assertEqual(decision["behavior"], "deny")
            self.assertIn("suede night skip", decision["message"])
            self.assertTrue(self.logged()[-1]["denied_for_night"])

    def test_the_owners_own_session_still_gets_its_prompt_during_a_night(self):
        begin(NIGHT_SESSION, BEGAN)
        self.assertEqual(self.ask(OWNER_SESSION), "")
        self.assertNotIn("denied_for_night", self.logged()[-1])


class GuardTest(NightStateTest):
    """A variable set before `suede` could give it another session id, and so hide the night session from its rules."""

    def screened(self, session_id, command):
        with mock.patch.dict(os.environ, {"SUEDE_ACTS_AS": "suede"}):
            return guard.check({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": lib.STATE_DIR,
                                "session_id": session_id})

    def test_the_night_session_runs_suede_with_nothing_in_front_of_it(self):
        begin(NIGHT_SESSION, BEGAN)
        plain = "/usr/local/suede/bin/suede automerge --project demo --pr 7"
        self.assertIsNone(self.screened(NIGHT_SESSION, plain))
        for prefix in ("CLAUDE_CODE_SESSION_ID=other ", "env -u SUEDE_NIGHT ", "timeout 60 "):
            self.assertIn("nothing in front", self.screened(NIGHT_SESSION, prefix + plain))
            self.assertIsNone(self.screened(OWNER_SESSION, prefix + plain))

    def test_the_night_session_cannot_hand_a_goal_over(self):
        begin(NIGHT_SESSION, BEGAN)
        command = "/usr/local/suede/bin/suede delegate demo --from goal.md"
        self.assertIn("the night session cannot run `suede delegate`", self.screened(NIGHT_SESSION, command))
        self.assertIsNone(self.screened(OWNER_SESSION, command))

    def test_a_worker_cannot_run_any_night_command(self):
        scope = guard.Scope(lib.STATE_DIR, worker=True)
        for action in ("start --session x", "stop", "skip", "report"):
            self.assertIn("orchestrator's", guard.check_command("suede night " + action, scope))


class WaitingTest(unittest.TestCase):
    """Why a PR or task of the night is left for the owner."""
    OPEN = host.PullRequest(7, "#7", state="OPEN", draft=False,
                            body="## What\nx\n\n## Ask\nNone\n\n## Verified\nx\n")

    def because(self, *events, pr=OPEN, role="review", shown="reviewed", message="", tonight=TONIGHT):
        pick = night.picks([dispatched(), opened(7)], TONIGHT["id"])[0]
        return night.waiting_because(tonight, pick, pr, list(events), {"role": role}, shown, message)

    def test_a_stopped_build_shows_what_it_asks(self):
        draft = self.OPEN._replace(draft=True, body=self.OPEN.body.replace("None", "Drop `notes`? Default: no."))
        self.assertIn("Drop `notes`? Default: no.", self.because(pr=draft, role="build", shown="draft"))

    def test_a_raised_pr_needs_the_owner(self):
        self.assertIn("raised it to R0", self.because(verdict("pass", 7, raised=True)))

    def test_a_build_that_left_no_pr_shows_its_last_message(self):
        self.assertIn("I could not push",
                      self.because(pr=None, role="build", shown="ended", message="I could not push"))

    def test_work_still_running_is_named(self):
        self.assertIn("its review is still running", self.because(shown="running"))

    def test_two_failures_and_a_refused_merge_are_named(self):
        self.assertIn("failed 2", self.because(verdict("fail", 7), verdict("fail", 7)))
        refused = {"event": "night_merge_refused", "url": PR_URL % 7, "blockers": ["CI is not green"]}
        self.assertIn("CI is not green", self.because(verdict("pass", 7), refused))

    def test_a_reviewed_pr_the_stop_left_open_says_so(self):
        stopped = dict(TONIGHT, stopped=BEGAN + 4 * HOUR)
        self.assertIn("stopped at 03:00", self.because(verdict("pass", 7), tonight=stopped))

    def test_an_unreviewed_or_closed_pr_says_so(self):
        self.assertIn("no review", self.because())
        self.assertIn("closed", self.because(pr=self.OPEN._replace(state="CLOSED")))


if __name__ == "__main__":
    unittest.main()
