"""When a finished task is due for a session review, and the record that the reviewer reads."""
import os
import types
from unittest import mock

from suede import cli, lib, session_review, session_review_setting
from tests import test_ledger
from tests.test_goal_clock import dispatched, labelled, turn, worker_started
from tests.test_increments import output_of
from tests.test_ledger import START, at, merged, opened, reviewed, tested, url

TASK_ID, NIGHT = "demo-list-1", "night-session"


def build(minute, status, task="list", project="demo", **fields):
    """The task record that `suede dispatch` keeps of a build."""
    return dict({"project": project, "task": task, "role": "build", "tier": "R1", "size": "S", "repo": "/gone",
                 "estimate_min": 10, "started": START + minute * 60, "status": status}, **fields)


def sent(minute, role="build", task_id=TASK_ID, **fields):
    return dispatched(minute, role, task_id=task_id, estimate_min=10, size="S", **fields)


def prompt(minute, session, kind="permission_request", command="git push --force origin main", **fields):
    return at(minute, kind, session=session, project="demo", task="list", tool="Bash", input=command, **fields)


# One build that passes its first review and merges, 14 minutes after the owner's prompt.
SMALL_TASK = [labelled(1), sent(2), worker_started(2, "builder", TASK_ID), turn(0, 3, pending=1), opened(10),
              sent(11, "review", "demo-list-2"), worker_started(11, "reviewer", "demo-list-2"),
              turn(10, 12, pending=1, owner=False), reviewed(14, "pass", 0), merged(20)]


class SessionReviewTest(test_ledger.LedgerTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: os.path.exists(session_review_setting.path())
                        and os.unlink(session_review_setting.path()))
        self.turned_on(0)

    def turned_on(self, minute):
        with mock.patch("time.time", return_value=START + minute * 60):
            session_review_setting.turn_on()

    def given(self, tasks, events):
        lib.write_state("tasks", tasks)
        self.ledger(events)


class DueTest(SessionReviewTest):
    def due(self, tasks, events=(worker_started(2, "builder", TASK_ID),)):
        self.given(tasks, events)
        return output_of(session_review.print_due).splitlines()

    def test_a_merged_task_and_one_closed_on_the_hosts_page_are_due_until_they_are_reviewed(self):
        line = ["session review due: demo · list"]
        self.assertEqual(self.due({TASK_ID: build(2, "merged")}), line)
        self.assertEqual(self.due({TASK_ID: build(2, "closed")}), line)
        self.assertEqual(self.due({TASK_ID: build(2, "merged")}, [
            worker_started(2, "builder", TASK_ID), at(30, "session_reviewed", project="demo", task="list")]), [])

    def test_a_task_first_dispatched_before_the_setting_was_turned_on_is_not_due(self):
        session_review_setting.turn_off()
        self.turned_on(5)
        self.assertEqual(self.due({TASK_ID: build(2, "continued"), "demo-list-9": build(9, "merged")}), [])

    def test_a_task_is_not_due_while_its_newest_build_runs(self):
        for status in ("running", "pr_open", "ended"):
            self.assertEqual(self.due({TASK_ID: build(2, "closed"), "demo-list-9": build(9, status)}), [], status)

    def test_a_dispatch_that_never_started_a_session_neither_is_due_nor_ends_the_build_before_it(self):
        self.assertEqual(self.due({"demo-list-9": build(9, "closed")}), [])
        self.assertEqual(self.due({TASK_ID: build(2, "pr_open"), "demo-list-9": build(9, "closed")}), [])

    def test_nothing_is_due_while_the_setting_is_off_or_in_a_night_session(self):
        tasks = {TASK_ID: build(2, "merged", night="n")}
        lib.write_state("nights", {"nights": [{"id": "n", "sessions": [NIGHT]}]})
        self.addCleanup(lib.write_state, "nights", {})
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": NIGHT}):
            self.assertEqual(self.due(tasks), [])
        self.assertEqual(len(self.due(tasks)), 1)
        session_review_setting.turn_off()
        self.assertEqual(self.due(tasks), [])

    def test_status_merge_automerge_and_the_night_report_print_what_is_due(self):
        self.given({TASK_ID: build(2, "merged")}, [worker_started(2, "builder", TASK_ID)])
        args = types.SimpleNamespace()
        with mock.patch.object(cli, "merge", return_value=("", None)), mock.patch("suede.finish.after_merge"), \
                mock.patch.object(cli.night, "latest", return_value={"id": "n"}), mock.patch.object(cli, "write_night_report"):
            for command in (cli.cmd_status, cli.cmd_merge, cli.cmd_automerge, cli.cmd_night_report):
                self.assertIn("session review due: demo · list\n", output_of(command, args), command.__name__)


class RecordTest(SessionReviewTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(lib.STATE_DIR)  # the orchestrator's folder is no task worktree

    def record(self, events, status="merged"):
        self.given({TASK_ID: build(2, status)}, events)
        return self.review().splitlines()

    def review(self):
        return output_of(session_review.cmd_session_review, types.SimpleNamespace(project="demo", task="list"))

    def reviews_logged(self):
        return [event for event in cli.ledger.read_events() if event["event"] == "session_reviewed"]

    def test_a_small_task_that_passed_its_first_review_is_clean_and_then_no_longer_due(self):
        record = self.record(SMALL_TASK)
        self.assertEqual(record[0], "clean")
        self.assertIn("PR: " + url(7), record)
        self.assertIn("goal 14.0m", record)
        self.assertEqual(output_of(session_review.print_due), "")
        self.assertEqual(self.review().splitlines(), record)

    def test_a_task_that_went_wrong_names_each_reason(self):
        record = self.record([
            labelled(1), sent(2), worker_started(2, "builder", TASK_ID), turn(0, 3, pending=1), opened(32),
            sent(33, "review", "r1"), reviewed(35, "fail", 4), sent(36, task_id="b2", increment=2, fix_round=True),
            worker_started(36, "builder", "b2", "resume"), opened(50), sent(51, "test", "t1"), tested(55, "blocked"),
            sent(56, task_id="b3", increment=3), worker_started(56, "second", "b3"), opened(70),
            sent(71, "review", "r2"), reviewed(75, "pass", 0, notes=2), merged(80)])
        self.assertEqual(record[0], "not clean: 1 fix round; 1 failed verdict; 1 blocked verdict; first build took "
                                    "30.0m, estimated 10m; goal took 75.0m, over 45m")
        text = "\n".join(record)
        self.assertIn("build · R1/S · estimated 10m, took 30.0m", text)
        self.assertIn("build, fix round · R1/S · estimated 10m, took 14.0m", text)
        self.assertIn("build, increment 3 · R1/S · estimated 10m, took 14.0m", text)
        self.assertIn("review fail · findings 4 · notes ?", text)
        self.assertIn("review pass · findings 0 · notes 2", text)
        self.assertIn("test blocked", text)
        self.assertIn("build 44.0m · review 6.0m · test 4.0m · fix 14.0m · merge wait 5.0m", text)

    def test_a_task_closed_without_a_pull_request_says_so(self):
        first = self.record([sent(2), worker_started(2, "builder", TASK_ID)], "closed")[0]
        self.assertEqual(first, "not clean: not merged; first build opened no pull request; goal not recorded: no start")

    def test_a_denial_logged_without_a_task_id_counts_for_the_task_whose_session_it_was(self):
        record = self.record(SMALL_TASK + [
            prompt(5, "builder", "permission_denied"), prompt(6, "reviewer", denied_for_worker=True),
            prompt(7, "builder", command="pnpm install left-pad now"), prompt(8, "another", "permission_denied")])
        self.assertEqual(record[0], "not clean: 2 denials")
        self.assertIn("prompts and denials: 1 prompt, 2 denials", record)
        self.assertTrue(any(line.endswith(" prompt Bash: pnpm install left-pad") for line in record), record)

    def test_each_sessions_transcript_is_named_and_one_that_is_gone_is_not_recorded(self):
        def kept(session):
            return "/transcripts/%s.jsonl" % session if session != "reviewer" else None
        with mock.patch("suede.session.transcript_of", kept):
            record = self.record(SMALL_TASK + [sent(16, "review", "demo-list-3", orchestrator=None)])
        self.assertEqual(record[record.index("transcripts:"):], [
            "transcripts:", "  build: /transcripts/builder.jsonl", "  review: not recorded", "  review: not recorded",
            "  orchestrator: /transcripts/orchestrator-1.jsonl", "  orchestrator: not recorded"])

    def refused(self, tasks, events=()):
        self.given(tasks, events)
        with self.assertRaises(SystemExit) as stopped:
            self.review()
        self.assertEqual(self.reviews_logged(), [])
        return str(stopped.exception)

    def test_while_off_it_refuses_naming_the_setting(self):
        session_review_setting.turn_off()
        said = self.refused({TASK_ID: build(2, "merged")}, SMALL_TASK)
        self.assertIn("suede config session-review on", said)
        self.assertNotIn("\n", said)

    def test_a_task_that_still_runs_or_that_no_one_dispatched_uses_up_no_review(self):
        self.assertIn("demo · list is not finished", self.refused(
            {TASK_ID: build(2, "running")}, [worker_started(2, "builder", TASK_ID)]))
        self.assertIn("no build of demo · list", self.refused({}))


class SettingTest(SessionReviewTest):
    def test_turning_it_on_again_keeps_the_time_it_was_first_turned_on(self):
        self.turned_on(50)
        self.assertEqual(session_review_setting.on_since(), START)
        session_review_setting.turn_off()
        self.turned_on(60)
        self.assertEqual(session_review_setting.on_since(), START + 3600)

    def test_the_doctor_notes_it_only_while_it_is_on(self):
        with mock.patch("suede.installation.cmd_doctor"):
            self.assertRegex(output_of(cli.cmd_doctor, None), "^note session review is on")
            session_review_setting.turn_off()
            self.assertEqual(output_of(cli.cmd_doctor, None), "")
