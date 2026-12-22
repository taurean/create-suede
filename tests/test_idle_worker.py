import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from unittest import mock

import hook
from suede import cli, lib
from tests import fake_github
from tests.copies import built, copy_into

CONTRACT = {"project": "demo", "commands": {"test_all": "test ! -f FAIL_TESTS"}}
INCIDENT_MESSAGE = ("I stopped without changing anything (stop reason 3). The bug doesn't reproduce: on current main "
                    "every ring already starts at 12 o'clock and fills clockwise, so I made no change and opened no PR.")


def git(cwd, *args):
    subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def iso(seconds_ago):
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (moment.microsecond // 1000)


def assistant(seconds_ago, *content):
    return {"type": "assistant", "isSidechain": False, "timestamp": iso(seconds_ago),
            "message": {"role": "assistant", "content": list(content)}}


def text(words):
    return {"type": "text", "text": words}


def background(tool_id, name="Bash"):
    return {"type": "tool_use", "id": tool_id, "name": name,
            "input": {"command": "python3 -m unittest", "run_in_background": True}}


def subagent_call(tool_id, name="Agent", **result):
    """A call that leaves a subagent working, with no `run_in_background`, and the result Claude Code gives it."""
    return [assistant(50, {"type": "tool_use", "id": tool_id, "name": name, "input": {"prompt": "Edit src/a.py."}}),
            {"type": "user", "isSidechain": False, "timestamp": iso(49), "toolUseResult": result,
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}]


def notification(tool_id):
    return ("<task-notification>\n<task-id>b1</task-id>\n<tool-use-id>%s</tool-use-id>\n<status>completed</status>\n"
            "<summary>Background command completed (exit code 0)</summary>\n</task-notification>" % tool_id)


def queued(seconds_ago, tool_id):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(seconds_ago),
            "content": notification(tool_id)}


def queued_attachment(seconds_ago, tool_id):
    return {"type": "attachment", "isSidechain": False, "timestamp": iso(seconds_ago),
            "attachment": {"type": "queued_command", "prompt": notification(tool_id),
                           "commandMode": "task-notification"}}


def user(seconds_ago, words):
    return {"type": "user", "isSidechain": False, "timestamp": iso(seconds_ago),
            "message": {"role": "user", "content": words}}


def incident_turn(seconds_ago=30):
    """How the ring-start-top transcripts end: a thinking entry, then the closing text, then no SessionEnd."""
    return [user(seconds_ago + 40, "You are the builder for task `add-list` (tier R1) in demo."),
            assistant(seconds_ago + 5, {"type": "thinking", "thinking": "", "signature": "x"}),
            assistant(seconds_ago, text(INCIDENT_MESSAGE))]


def after_stop(seconds_ago=0):
    """What Claude Code writes once the Stop hook has passed: neither is a new turn."""
    return [{"type": "system", "subtype": "stop_hook_summary", "timestamp": iso(seconds_ago), "hookErrors": []},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso(seconds_ago), "durationMs": 41738}]


def demo_layout(repo):
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    with open(os.path.join(repo, "suede.json"), "w") as handle:
        json.dump(CONTRACT, handle)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")


class IdleWorkerBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(demo_layout)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.realpath(self.tmp.name)
        copy_into(self.repo, demo_layout)
        self.transcript = os.path.join(self.repo, "session.jsonl")
        lib.write_state("tasks", {})
        self.addCleanup(lib.write_state, "tasks", {})
        open(lib.state_path("ledger", "events.jsonl"), "w").close()

    def on_branch(self, task, role="build"):
        git(self.repo, "checkout", "-q", "-b", "worktree-" + ("" if role == "build" else role + "-") + task)

    def dispatched(self, task_id, task="add-list", role="build", session="session-1", source="startup", **fields):
        """Records the dispatch, then the start of the session it launched, as the SessionStart hook logs it."""
        tasks = lib.read_state("tasks")
        tasks[task_id] = dict({"project": "demo", "repo": self.repo, "task": task, "role": role, "tier": "R1", "status": "running",
                               "started": int(time.time()), "estimate_min": 8}, **fields)
        lib.write_state("tasks", tasks)
        lib.log_event("session_start", source=source, session=session, task_id=task_id)

    def write_transcript(self, entries, raw_tail=""):
        with open(self.transcript, "w") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")
            handle.write(raw_tail)

    def append(self, entries):
        with open(self.transcript, "a") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")

    def hook(self, name, **event):
        """Runs the hook in this process; test_hooks.py starts it the way Claude Code does."""
        event = dict({"cwd": self.repo, "session_id": "session-1", "transcript_path": self.transcript}, **event)
        out, err, code = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(sys, "argv", ["hook.py", name]), contextlib.redirect_stdout(out), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stderr(err):
            try:
                hook.main()
            except SystemExit as stopped:
                code = stopped.code
        return subprocess.CompletedProcess(name, code, out.getvalue(), err.getvalue())

    def stop(self, **event):
        return self.hook("stop", **event).returncode

    def redispatched_for_increment_2(self):
        """Increment 1's session opened the PR, and a second session now builds increment 2 in the same worktree."""
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1", session="increment-1", status="continued")
        self.dispatched("demo-add-list-2", session="increment-2", increment=2)

    def wait(self, task_id, timeout=0.05):
        """The project has no CI, so nothing is waited for once a pull request is open."""
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), mock.patch.object(cli.time, "sleep"), \
                fake_github.says(lambda args: {} if args[1] == "view" else None):
            cli.cmd_wait(Namespace(task_id=task_id, timeout=timeout))
        return buffer.getvalue()

    def still_waiting(self, task_id):
        """Whether `suede wait` times out on the task instead of reporting it."""
        with mock.patch.object(cli.time, "sleep"), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as exit_:
            cli.cmd_wait(Namespace(task_id=task_id, timeout=0.0001))
        return "still running" in str(exit_.exception.code)

    def status(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), fake_github.says({"state": "OPEN"}):
            cli.cmd_status(None)
        return buffer.getvalue()


class IdleWorkerTest(IdleWorkerBase):
    def test_the_incident_builder_that_ends_its_turn_without_a_pr_is_reported_idle_with_its_message(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        self.assertEqual(self.stop(), 0)
        self.append(after_stop())
        shown = self.wait("demo-add-list-1")
        self.assertEqual(shown.splitlines()[0], "demo · add-list is idle, no PR")
        self.assertIn(INCIDENT_MESSAGE, shown)
        status = self.status()
        self.assertIn("idle, no PR", status)
        self.assertIn("I stopped without changing anything (stop reason 3).", status)
        self.assertEqual(lib.read_state("tasks")["demo-add-list-1"]["status"], "running")

    def test_a_long_message_is_cut_to_a_fixed_limit_and_status_keeps_one_line(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        long_message = "First line of the report.\n\n" + "word " * 2000
        self.write_transcript([assistant(10, text(long_message))])
        self.stop()
        shown = self.wait("demo-add-list-1")
        self.assertLess(len(shown), len(long_message))
        self.assertIn("First line of the report.", shown)
        row = [line for line in self.status().splitlines() if "First line" in line]
        self.assertEqual(len(row), 1)
        self.assertLess(len(row[0]), 200)

    def test_the_stop_events_own_last_message_wins_over_the_transcript(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        self.stop(last_assistant_message="Stop reason 2: I need lib/export.py.")
        shown = self.wait("demo-add-list-1")
        self.assertIn("Stop reason 2: I need lib/export.py.", shown)
        self.assertNotIn(INCIDENT_MESSAGE, shown)

    def test_a_turn_that_ends_with_a_background_command_pending_stays_running(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn(60) + [
            assistant(50, background("toolu_tests")),
            assistant(40, text("The full suite is running in the background; I will wait for it."))])
        self.assertEqual(self.stop(), 0)
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.assertTrue(self.status().startswith("running"))

        self.append([queued(5, "toolu_tests"), user(5, notification("toolu_tests")),
                     assistant(3, text("Tests pass. Opening the PR."))])
        tasks = lib.read_state("tasks")
        tasks["demo-add-list-1"].update(status="pr_open", pr_url="https://github.com/o/demo/pull/9")
        lib.write_state("tasks", tasks)
        self.assertEqual(self.wait("demo-add-list-1").splitlines()[0],
                         "demo · add-list is pr_open https://github.com/o/demo/pull/9")

    def test_a_background_subagent_keeps_the_task_running_until_its_notification_and_a_later_turn_end(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript([assistant(60, background("toolu_agent", name="Agent")),
                               assistant(55, text("The subagent is drafting; I will wait for it."))])
        self.stop()
        self.assertTrue(self.still_waiting("demo-add-list-1"))

        self.append([queued_attachment(20, "toolu_agent"), user(20, notification("toolu_agent"))])
        self.assertTrue(self.still_waiting("demo-add-list-1"))

        self.append([assistant(10, text("The subagent found nothing to change, so there is no PR."))])
        self.stop()
        self.assertIn("The subagent found nothing to change", self.wait("demo-add-list-1"))

    def building_with_a_half_edited_tree(self, *entries):
        """The task's tests fail, so a stop that runs the checks is refused with exit code 2."""
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(list(entries) + [assistant(40, text("I will wait."))])
        open(os.path.join(self.repo, "FAIL_TESTS"), "w").close()

    def test_a_stop_checks_nothing_until_the_last_subagent_has_finished(self):
        self.building_with_a_half_edited_tree(*subagent_call("toolu_a", isAsync=True, status="async_launched"),
                                              *subagent_call("toolu_b", isAsync=True, status="async_launched"))
        self.assertEqual(self.stop(), 0)
        self.assertTrue(self.still_waiting("demo-add-list-1"))

        self.append([user(20, notification("toolu_a")), assistant(19, text("One part is done."))])
        self.assertEqual(self.stop(), 0)
        self.assertTrue(self.still_waiting("demo-add-list-1"))

        self.append([user(10, notification("toolu_b")), assistant(9, text("Both parts are done."))])
        self.assertEqual(self.stop(), 2)
        os.remove(os.path.join(self.repo, "FAIL_TESTS"))
        self.assertEqual(self.stop(), 0)
        self.assertIn("Both parts are done.", self.wait("demo-add-list-1"))

    def test_a_finished_subagent_sent_back_to_work_holds_the_checks_again(self):
        self.building_with_a_half_edited_tree(*subagent_call("toolu_a", isAsync=True, status="async_launched"),
                                              user(45, notification("toolu_a")),
                                              *subagent_call("toolu_again", name="SendMessage", resumedAgentId="a1"))
        self.assertEqual(self.stop(), 0)
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.append([user(10, notification("toolu_again")), assistant(9, text("Done."))])
        self.assertEqual(self.stop(), 2)

    def test_a_dev_server_left_in_the_background_does_not_hold_back_the_checks(self):
        self.building_with_a_half_edited_tree(assistant(50, background("toolu_server")))
        self.assertEqual(self.stop(), 2)

    def test_a_subagent_that_never_started_does_not_hold_back_the_checks(self):
        refused = {"type": "user", "timestamp": iso(49), "toolUseResult": "Error: Blocked by Suede guard",
                   "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_a",
                                                            "is_error": True, "content": "Blocked by Suede guard"}]}}
        self.building_with_a_half_edited_tree(assistant(50, background("toolu_a", name="Agent")), refused)
        self.assertEqual(self.stop(), 2)

    def test_a_new_turn_after_the_idle_stamp_puts_the_task_back_to_running(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        self.stop()
        self.append(after_stop())
        self.assertIn("idle, no PR", self.wait("demo-add-list-1"))
        time.sleep(0.01)
        self.append([user(-1, "Attached: please open a draft PR with your findings.")])
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.assertTrue(self.status().startswith("running"))

    def test_a_blocked_stop_records_nothing(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        with open(os.path.join(self.repo, "FAIL_TESTS"), "w"):
            pass
        self.assertEqual(self.stop(), 2)
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.assertNotIn("idle", self.status())

    def test_a_draft_pr_is_reported_as_draft_not_idle(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        tasks = lib.read_state("tasks")
        tasks["demo-add-list-1"].update(status="pr_open", draft=True, pr_url="https://github.com/o/demo/pull/9")
        lib.write_state("tasks", tasks)
        self.stop()
        self.assertEqual(self.wait("demo-add-list-1").strip(),
                         "demo · add-list is draft https://github.com/o/demo/pull/9")

    def test_a_reviewer_that_never_records_a_verdict_is_idle_with_no_verdict(self):
        self.on_branch("add-list", role="review")
        self.dispatched("demo-add-list-2", role="review")
        self.write_transcript([assistant(10, text("Findings: 1. The migration drops a column. Fail."))])
        self.stop()
        shown = self.wait("demo-add-list-2")
        self.assertEqual(shown.splitlines()[0], "demo · add-list is idle, no verdict")
        self.assertIn("The migration drops a column", shown)
        self.assertIn("idle, no verdict", self.status())

    def test_a_fix_round_marks_only_the_resumed_sessions_new_task_idle(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1", status="pr_open", pr_url="https://github.com/o/demo/pull/9")
        self.dispatched("demo-add-list-2")
        before = lib.read_state("tasks")["demo-add-list-1"]
        self.write_transcript(incident_turn())
        self.stop()
        self.assertIn("idle, no PR", self.wait("demo-add-list-2"))
        self.assertEqual(lib.read_state("tasks")["demo-add-list-1"], before)

    def test_without_a_transcript_the_task_is_idle_with_its_message_unavailable(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.assertEqual(self.stop(transcript_path=None), 0)
        shown = self.wait("demo-add-list-1")
        self.assertEqual(shown.splitlines(), ["demo · add-list is idle, no PR", "last message unavailable"])

    def test_an_unreadable_transcript_is_idle_with_its_message_unavailable(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript([], raw_tail="not json at all\n{\"type\": \"assistant\", \"message\": \n")
        self.assertEqual(self.stop(), 0)
        self.assertIn("last message unavailable", self.wait("demo-add-list-1"))

    def test_two_workers_show_one_idle_and_one_running(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.dispatched("demo-other-1", task="other")
        self.write_transcript(incident_turn())
        self.stop()
        rows = self.status().splitlines()
        self.assertTrue(any(row.startswith("idle, no PR") and "demo · add-list" in row for row in rows), rows)
        self.assertTrue(any(row.startswith("running") and "demo · other" in row for row in rows), rows)

    def test_once_the_session_ends_wait_prints_its_last_message(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1")
        self.write_transcript(incident_turn())
        proc = self.hook("session-end", reason="other")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        shown = self.wait("demo-add-list-1")
        self.assertEqual(shown.splitlines()[0].strip(), "demo · add-list is ended")
        self.assertIn(INCIDENT_MESSAGE, shown)

    def test_increment_1s_stop_hook_finishing_late_leaves_increment_2_running(self):
        self.redispatched_for_increment_2()
        self.write_transcript([assistant(30, text("Increment 1 is done and its PR is open."))])
        self.assertEqual(self.stop(session_id="increment-1"), 0)
        self.assertTrue(self.still_waiting("demo-add-list-2"))
        self.assertTrue(self.status().startswith("running"))

    def test_the_orchestrator_ending_a_turn_inside_the_worktree_leaves_the_builder_running(self):
        self.redispatched_for_increment_2()
        self.write_transcript([assistant(0, text("Increment 2 is building; I will wait for it."))])
        self.assertEqual(self.stop(session_id="orchestrator"), 0)
        self.assertTrue(self.still_waiting("demo-add-list-2"))

    def test_increment_1s_session_compacting_then_stopping_and_closing_leaves_increment_2_running(self):
        self.redispatched_for_increment_2()
        self.write_transcript([assistant(0, text("Increment 1 is done and its PR is open."))])
        self.assertEqual(self.hook("session-start", session_id="increment-1", source="compact").returncode, 0)
        self.assertEqual(self.stop(session_id="increment-1"), 0)
        self.assertTrue(self.still_waiting("demo-add-list-2"))
        self.assertEqual(self.hook("session-end", session_id="increment-1", reason="other").returncode, 0)
        self.assertTrue(self.still_waiting("demo-add-list-2"))

    def test_the_orchestrator_compacting_or_clearing_inside_the_worktree_leaves_the_builder_running(self):
        self.on_branch("add-list")
        for source in ("compact", "clear"):
            with self.subTest(source=source):
                self.dispatched("demo-add-list-2", session="increment-2", increment=2)
                self.write_transcript([assistant(0, text("Increment 2 is building; I will wait for it."))])
                orchestrator = "orchestrator-" + source
                self.assertEqual(self.hook("session-start", session_id=orchestrator, source=source).returncode, 0)
                self.assertEqual(self.stop(session_id=orchestrator), 0)
                self.assertTrue(self.still_waiting("demo-add-list-2"))
                self.assertEqual(self.hook("session-end", session_id=orchestrator, reason="other").returncode, 0)
                self.assertTrue(self.still_waiting("demo-add-list-2"))

    def test_increment_1s_session_closing_leaves_increment_2_running(self):
        self.redispatched_for_increment_2()
        self.write_transcript([assistant(30, text("Increment 1 is done and its PR is open."))])
        self.assertEqual(self.hook("session-end", session_id="increment-1", reason="other").returncode, 0)
        self.assertTrue(self.still_waiting("demo-add-list-2"))
        self.assertTrue(self.status().startswith("running"))

    def test_increment_2_going_idle_is_reported_with_its_own_message_even_after_a_late_increment_1_stop(self):
        self.redispatched_for_increment_2()
        self.write_transcript([assistant(5, text("Stop reason 2: increment 2 needs lib/export.py."))])
        self.stop(session_id="increment-2")
        self.stop(session_id="increment-1", last_assistant_message="Increment 1 is done and its PR is open.")
        self.assertEqual(self.wait("demo-add-list-2").splitlines(),
                         ["demo · add-list is idle, no PR", "Stop reason 2: increment 2 needs lib/export.py."])

    def test_a_fix_round_in_the_resumed_session_is_reported_idle_when_its_turn_ends_without_a_pr(self):
        self.on_branch("add-list")
        self.dispatched("demo-add-list-1", session="builder", status="continued")
        self.dispatched("demo-add-list-2", session="builder", source="resume", fix_round=True)
        self.write_transcript(incident_turn(600) + [
            user(5, "The PR's latest verdict is a fail."),
            assistant(0, text("The finding is wrong, so I changed nothing."))])
        self.stop(session_id="builder")
        self.assertEqual(self.wait("demo-add-list-2").splitlines(),
                         ["demo · add-list is idle, no PR", "The finding is wrong, so I changed nothing."])


def prompt(seconds_ago, index, origin="human", **fields):
    return dict(user(seconds_ago, "Next."), turnPosition={"promptIndex": 1, "turnIndex": index}, turnOrigin=origin,
                **fields)


def tool_result(seconds_ago, tool_id="toolu_1"):
    return {"type": "user", "isSidechain": False, "timestamp": iso(seconds_ago),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}


class RecordedTurnTest(IdleWorkerBase):
    """What the Stop hook records about the turn that ended, from Claude Code's transcript."""

    def recorded(self, *entries, **event):
        self.write_transcript(entries)
        self.assertEqual(self.stop(**event), 0)
        with open(lib.state_path("ledger", "events.jsonl")) as handle:
            return [json.loads(line) for line in handle if '"turn_ended"' in line][-1]

    def assert_began(self, event, seconds_ago):
        self.assertAlmostEqual(event["began"], time.time() - seconds_ago, delta=2)

    def test_a_turn_records_when_it_began_and_whether_the_owner_started_it(self):
        for origin, owner in (("human", True), ("task_notification", False), ("peer", False), ("system", False)):
            with self.subTest(origin=origin):
                event = self.recorded(prompt(900, 1), assistant(890, text("Done.")), prompt(300, 2, origin),
                                      assistant(290, text("Done.")))
                self.assert_began(event, 300)
                self.assertIs(event["owner"], owner)

    def test_a_turn_split_over_several_entries_began_with_the_first(self):
        self.assert_began(self.recorded(prompt(300, 2), prompt(280, 2), assistant(270, text("Done."))), 300)

    def test_a_continuation_after_compacting_does_not_move_the_start(self):
        for index, seconds_ago in ((2, 200), (2, 700), (1, 700)):
            with self.subTest(index=index, seconds_ago=seconds_ago):
                event = self.recorded(prompt(900, 1), prompt(600, 2, "peer"), assistant(590, text("Working.")),
                                      prompt(seconds_ago, index, isCompactSummary=True), assistant(100, text("Done.")))
                self.assert_began(event, 600)
                self.assertIs(event["owner"], False)

    def test_a_transcript_that_does_not_say_leaves_the_fields_out(self):
        no_origin = prompt(300, 1)
        del no_origin["turnOrigin"]
        cases = {"no turn fields": [user(300, "Next.")],
                 "no origin": [no_origin],
                 "only the continuation of the turn is left": [prompt(300, 4, isCompactSummary=True)]}
        for case, entries in cases.items():
            with self.subTest(case):
                event = self.recorded(*entries, assistant(290, text("Done.")))
                self.assertFalse({"began", "owner", "claude_seconds"} & set(event), event)
        self.assertNotIn("began", self.recorded(transcript_path=None))

    def test_claudes_time_is_the_turns_time_without_its_commands(self):
        event = self.recorded(
            prompt(2000, 1), assistant(1000, text("An earlier turn.")),
            prompt(540, 2), assistant(440, {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}),
            tool_result(80), assistant(0, text("Done.")))
        self.assertAlmostEqual(event["claude_seconds"], 180, delta=2)


class GoalWarningTest(IdleWorkerBase):
    """`suede wait` on a goal whose orchestrator session is `orchestrator`."""

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="orchestrator")
        env.start()
        self.addCleanup(env.stop)

    def log(self, minutes_ago, kind, **fields):
        with mock.patch.object(lib.time, "time", return_value=time.time() - minutes_ago * 60):
            lib.log_event(kind, project="demo", **fields)

    def goal(self, minutes_ago, task="add-list", pending=1):
        self.log(minutes_ago - 1, "goal_started", task=task, session="orchestrator")
        self.log(minutes_ago - 2, "task_dispatched", task=task, role="build", tier="R1", orchestrator="orchestrator")
        self.turn(minutes_ago, minutes_ago - 3, pending)
        self.dispatched("demo-%s-1" % task, task=task, started=int(time.time() - (minutes_ago - 2) * 60),
                        estimate_min=21)

    def turn(self, began, ended, pending, owner=True):
        self.log(ended, "turn_ended", task="main", session="orchestrator", pending=pending, owner=owner,
                 began=int(time.time() - began * 60))

    def test_a_build_past_30_minutes_ends_the_wait_once_with_what_to_do(self):
        self.goal(31)
        shown = self.wait("demo-add-list-1")
        self.assertIn("demo · add-list: the goal is at 31 minutes", shown)
        self.assertIn("build has run 29 minutes, estimated 21", shown)
        self.assertIn("Tell the owner what is holding it up and what you recommend", shown)
        self.assertIn("suede wait demo-add-list-1", shown)
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.dispatched("demo-add-list-2", role="review")
        self.assertTrue(self.still_waiting("demo-add-list-2"))

    def test_a_goal_under_30_minutes_is_not_warned_about(self):
        self.goal(28)
        self.assertTrue(self.still_waiting("demo-add-list-1"))

    def test_the_owners_three_hours_do_not_warn_before_or_after_the_answering_turn_ends(self):
        self.goal(200, pending=0)
        self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.turn(5, 0, pending=1)
        self.assertTrue(self.still_waiting("demo-add-list-1"))

    def test_two_goals_in_one_session_each_get_their_own_warning(self):
        self.goal(40)
        self.goal(35, task="other")
        self.assertIn("add-list: the goal is at 40 minutes", self.wait("demo-add-list-1"))
        self.assertIn("other: the goal is at 35 minutes", self.wait("demo-other-1"))
        self.assertTrue(self.still_waiting("demo-other-1"))

    def test_a_worker_that_already_finished_is_reported_without_a_warning(self):
        self.goal(40)
        tasks = lib.read_state("tasks")
        tasks["demo-add-list-1"].update(status="pr_open", pr_url="https://github.com/o/demo/pull/9")
        lib.write_state("tasks", tasks)
        shown = self.wait("demo-add-list-1")
        self.assertEqual(shown.splitlines()[0], "demo · add-list is pr_open https://github.com/o/demo/pull/9")
        self.assertNotIn("the goal is at", shown)

    def test_a_goal_handed_to_another_session_is_not_warned_about(self):
        self.goal(40)
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID="orchestrator-2"):
            self.assertTrue(self.still_waiting("demo-add-list-1"))
        self.log(1, "task_dispatched", task="add-list", role="review", tier="R1", orchestrator="orchestrator-2")
        self.assertTrue(self.still_waiting("demo-add-list-1"))

    def test_a_goal_that_is_ready_is_not_warned_about(self):
        self.goal(40)
        url = "https://github.com/o/demo/pull/9"
        self.log(20, "pr_opened", task="add-list", tier="R1", url=url)
        self.log(15, "review_verdict", task="add-list", result="pass", url=url)
        self.assertTrue(self.still_waiting("demo-add-list-1"))


if __name__ == "__main__":
    unittest.main()
