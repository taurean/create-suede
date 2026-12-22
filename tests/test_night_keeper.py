import contextlib
import datetime
import json
import os
import signal
import tempfile
import time
import unittest
from unittest import mock

from suede import agents, cli, github, host, lib, night
from tests.slow import slow
from tests.test_increments import git, output_of
from tests.test_merge_when_behind import write
from tests.test_night import BEGAN, HOUR, MINUTE, OWNER_SESSION
from tests.test_night_session import NightSessionTest

SEVEN_IN_THE_MORNING = BEGAN + 8 * HOUR


class FakeClaude:
    """The `claude` command: it starts sessions, lists them and stops them, and starts none while `refuses` is set."""

    def __init__(self):
        self.starts, self.stopped, self.states, self.refuses = [], [], {}, None

    def __call__(self, command, **_kwargs):
        if command[1] == "agents":
            return 0, json.dumps([{"id": name[:8], "sessionId": name, "state": state}
                                  for name, state in self.states.items()])
        if command[1] == "stop":
            self.stopped.append(command[2])
            return 0, ""
        if self.refuses:
            return 1, self.refuses
        session = "%08d-7b1f-4f0a-9c53-1f6a5f0f4b11" % (len(self.starts) + 1)
        self.starts.append(command)
        self.states[session] = "working"
        return 0, "backgrounded · %s · night\n" % session[:8]

    def newest(self):
        return list(self.states)[-1]


class NightClock:
    """The time, which passes only while the keeper sleeps. What `at` holds happens when its time has come."""

    def __init__(self):
        self.now, self.planned = BEGAN, []

    def __call__(self):
        return self.now

    def at(self, moment, happens):
        self.planned.append((moment, happens))

    def sleep(self, seconds):
        self.now += seconds
        due = [happens for moment, happens in self.planned if moment <= self.now]
        self.planned = [(moment, happens) for moment, happens in self.planned if moment > self.now]
        for happens in due:
            happens()


class KeeperTest(unittest.TestCase):
    """A night from 23:00 to 07:00 whose first session has just started."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        self.claude, self.clock = FakeClaude(), NightClock()
        run = lib.run
        self.awake = mock.Mock()
        for patch in (mock.patch.object(lib, "STATE_DIR", os.path.join(temp.name, "state")),
                      mock.patch.object(lib, "HOME", temp.name),
                      mock.patch.object(lib, "run", side_effect=lambda command, **given: self.claude(command, **given)
                                        if command[0] == "claude" else run(command, **given)),
                      mock.patch.object(cli.subprocess, "Popen", return_value=self.awake),
                      mock.patch.object(time, "time", self.clock), mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop(lib.NIGHT_MARKER, None)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)

    def keep(self):
        """Runs the keeper from the start of the night until it ends; returns the report."""
        tonight = night.begin(SEVEN_IN_THE_MORNING, 10, ["demo"], BEGAN)
        cli.start_night_session(tonight, "the night began")
        output_of(cli.keep_night, night.keepers_place(), self.clock, self.clock.sleep)
        with open(lib.state_path("nights", tonight["id"] + ".md")) as handle:
            return handle.read()

    def says(self, session, text="x", **block):
        """The session writes an answer to its transcript now; `block` is a tool call it makes."""
        folder = os.path.join(self.home, ".claude", "projects", "home")
        os.makedirs(folder, exist_ok=True)
        moment = datetime.datetime.fromtimestamp(self.clock.now, datetime.timezone.utc).isoformat()
        content = [dict(block, type="tool_use") if block else {"type": "text", "text": text}]
        with open(os.path.join(folder, session + ".jsonl"), "a") as handle:
            handle.write(json.dumps({"type": "assistant", "timestamp": moment, "message": {"content": content}}) + "\n")

    def answers_until(self, moment):
        """The first session answers every ten minutes, the last time at `moment`."""
        first = "00000001-7b1f-4f0a-9c53-1f6a5f0f4b11"
        for when in range(BEGAN + 10 * MINUTE, moment + 1, 10 * MINUTE):
            self.clock.at(when, lambda: self.says(first))

    def first(self):
        return list(self.claude.states)[0]

    def stop(self):
        output_of(cli.main, ["night", "stop"])

    def replaced_at(self):
        """When each session after the first one started, in minutes after 23:00."""
        with open(lib.state_path("ledger", "events.jsonl")) as handle:
            events = [json.loads(line) for line in handle]
        return [(event["ts"] - BEGAN) // MINUTE for event in events if event["event"] == "night_session_started"][1:]


class ReplaceTest(KeeperTest):
    def test_a_session_that_died_is_followed_by_a_fresh_one_that_starts_from_the_record(self):
        self.answers_until(BEGAN + 2 * HOUR)
        self.clock.at(BEGAN + 2 * HOUR, lambda: self.claude.states.update({self.first(): "failed"}))
        self.clock.at(BEGAN + 2 * HOUR + 10 * MINUTE, self.stop)
        report = self.keep()
        self.assertEqual(self.replaced_at(), [120])
        first, second = self.claude.starts
        self.assertEqual(first, second)
        self.assertNotIn("--resume", second)
        self.assertIn("suede night report", second[-1])
        self.assertIn("01:00: a new session took over: the one before it failed", report)

    def test_a_session_that_leaves_the_list_for_a_moment_is_kept(self):
        listed = {}
        self.clock.at(BEGAN + 2 * HOUR, lambda: (listed.update(self.claude.states), self.claude.states.clear()))
        self.clock.at(BEGAN + 2 * HOUR + cli.KEEPER_TICK, lambda: self.claude.states.update(listed))
        self.answers_until(BEGAN + 3 * HOUR)
        self.clock.at(BEGAN + 3 * HOUR, self.stop)
        self.keep()
        self.assertEqual(len(self.claude.starts), 1)

    def test_a_session_silent_for_an_hour_is_stopped_and_replaced(self):
        self.answers_until(BEGAN + 2 * HOUR)
        self.clock.at(BEGAN + 3 * HOUR - MINUTE, lambda: self.assertEqual(len(self.claude.starts), 1))
        self.clock.at(BEGAN + 3 * HOUR + 10 * MINUTE, self.stop)
        self.keep()
        self.assertEqual(self.replaced_at(), [180])
        self.assertEqual(self.claude.stopped[0], self.first()[:8])

    def test_a_quiet_session_is_kept_while_a_worker_builds_and_for_an_hour_after(self):
        def worker(status):
            lib.write_state("tasks", {"demo-dates-1": {"night": night.latest()["id"], "role": "build",
                                                       "status": status, "project": "demo", "task": "dates"}})

        self.clock.at(BEGAN + MINUTE, lambda: worker("running"))
        self.clock.at(BEGAN + 4 * HOUR, lambda: worker("pr_open"))
        self.clock.at(BEGAN + 6 * HOUR - MINUTE, self.stop)
        self.keep()
        self.assertEqual(self.replaced_at(), [300])

    def test_a_session_with_a_command_in_the_background_is_given_two_hours(self):
        self.clock.at(BEGAN + HOUR, lambda: self.says(self.first(), id="a", input={"run_in_background": True}))
        self.clock.at(BEGAN + 3 * HOUR + 10 * MINUTE, self.stop)
        self.keep()
        self.assertEqual(self.replaced_at(), [180])

    def test_a_session_is_not_stopped_in_the_middle_of_a_dispatch_or_merge(self):
        merging = night.one_at_a_time()
        self.clock.at(BEGAN + HOUR - MINUTE, merging.__enter__)
        self.clock.at(BEGAN + HOUR + 20 * MINUTE, lambda: merging.__exit__(None, None, None))
        self.clock.at(BEGAN + HOUR + 30 * MINUTE, self.stop)
        self.keep()
        self.assertEqual(self.replaced_at(), [80])

    def test_a_session_that_keeps_dying_is_started_at_most_every_15_minutes(self):
        for minute in range(60):
            self.clock.at(BEGAN + minute * MINUTE, lambda: self.claude.states.update({self.claude.newest(): "failed"}))
        self.clock.at(BEGAN + HOUR - MINUTE, self.stop)
        self.keep()
        self.assertEqual(self.replaced_at(), [15, 30, 45])


class EndTest(KeeperTest):
    def assert_ended_at(self, moment):
        self.assertLessEqual(moment, self.clock.now)
        self.assertLessEqual(self.clock.now, moment + cli.KEEPER_TICK)
        self.awake.terminate.assert_called_once()
        self.assertFalse(night.keeper_lives())

    def test_the_night_ends_when_its_session_says_the_work_is_done(self):
        def done():
            os.environ.update(CLAUDE_CODE_SESSION_ID=self.first(), SUEDE_ACTS_AS="suede")
            self.stop()

        self.answers_until(BEGAN + HOUR)
        self.clock.at(BEGAN + HOUR, done)
        self.assertIn("23:00 to 00:00, all work done", self.keep())
        self.assert_ended_at(BEGAN + HOUR)

    def test_the_owners_stop_at_3_ends_the_session_the_hold_and_the_keeper(self):
        self.answers_until(BEGAN + 4 * HOUR)
        self.clock.at(BEGAN + 4 * HOUR, self.stop)
        self.assertIn("23:00 to 03:00, stopped before 07:00", self.keep())
        self.assert_ended_at(BEGAN + 4 * HOUR)
        self.assertEqual(self.claude.stopped, [self.first()[:8]])

    def test_when_no_session_can_start_it_tries_every_15_minutes_until_two_hours_after_the_deadline(self):
        self.claude.refuses = "You've hit your limit"
        report = self.keep()
        self.assert_ended_at(SEVEN_IN_THE_MORNING + 2 * HOUR)
        self.assertEqual(self.claude.starts, [])
        self.assertIn("no session started; 40 such failures since 23:00, the last one: You've hit your limit", report)

    def test_a_keeper_that_fails_still_lets_go_and_writes_the_report(self):
        self.clock.at(BEGAN + HOUR, lambda: self.fail("a fault nobody foresaw"))
        with self.assertRaises(AssertionError):
            self.keep()
        self.assert_ended_at(BEGAN + HOUR)
        with open(lib.state_path("nights", night.latest()["id"] + ".md")) as handle:
            self.assertIn("the keeper is gone", handle.read())


class FirstSessionTest(KeeperTest):
    def test_it_runs_on_fable_in_this_checkout_under_the_nights_rules_and_outside_a_worktree(self):
        night.begin(SEVEN_IN_THE_MORNING, 10, ["demo"], BEGAN)
        cli.start_night_session(night.latest(), "the night began")
        (command,) = self.claude.starts
        self.assertEqual(command[command.index("--model") + 1], "fable")
        self.assertEqual(lib.run.call_args_list[0][1]["cwd"], cli.home_checkout())
        self.assertEqual(json.loads(command[command.index("--settings") + 1]),
                         {"env": {"SUEDE_NIGHT": "1"}, "worktree": {"bgIsolation": "none"}})

    def test_a_session_whose_id_cannot_be_learned_is_stopped_and_counts_as_not_started(self):
        night.begin(SEVEN_IN_THE_MORNING, 10, ["demo"], BEGAN)
        with mock.patch.object(agents, "listed", return_value=([], "")):
            self.assertIn("lists no session", cli.start_night_session(night.latest(), "the night began"))
        self.assertEqual(self.claude.stopped, [self.first()[:8]])
        self.assertEqual(night.latest()["sessions"], [])


class KeeperProcessTest(unittest.TestCase):
    @slow("it starts a real keeper, kills it and waits for the system to end it")
    def test_the_keeper_outlives_start_bars_a_second_one_and_bars_none_once_it_is_killed(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        held = os.path.join(temp.name, "held")
        with open(os.path.join(temp.name, "caffeinate"), "w") as handle:
            handle.write('#!/bin/sh\necho "$@" > "%s.new"\nmv "%s.new" "%s"\n' % (held, held, held))
        os.chmod(handle.name, 0o755)
        with mock.patch.object(lib, "STATE_DIR", temp.name), mock.patch.dict(os.environ, {
                "SUEDE_STATE_DIR": temp.name, "PATH": temp.name + os.pathsep + os.environ["PATH"]}):
            now = int(time.time())
            cli.start_keeper(night.begin(now + HOUR, 10, ["demo"], now), night.keepers_place())
            self.wait_until(lambda: os.path.exists(held))
            with open(held) as handle:
                flag, wait_for, keeper, *limit = handle.read().split()
            self.addCleanup(self.kill, int(keeper))
            self.assertEqual((flag, wait_for, limit[0]), ("-i", "-w", "-t"))
            self.assertAlmostEqual(int(limit[1]), 3 * HOUR, delta=MINUTE)
            self.assertIsNone(night.keepers_place())
            self.kill(int(keeper))
            self.wait_until(lambda: not night.keeper_lives())

    def kill(self, process):
        with contextlib.suppress(ProcessLookupError):
            os.kill(process, signal.SIGKILL)

    def wait_until(self, happened):
        for _ in range(500):
            if happened():
                return
            time.sleep(0.01)
        self.fail("it did not happen within 5 seconds")


class StartTest(NightSessionTest):
    """The owner runs `suede night start`. `demo` is the only registered project, and it is opted in."""

    def setUp(self):
        super().setUp()
        self.sit_in(OWNER_SESSION)
        night.stop(int(time.time()))
        cli.write_projects({"demo": self.repo})
        self.power = "Now drawing from 'AC Power'\n"
        self.claude, must, run = FakeClaude(), cli.must, lib.run
        for patch in (mock.patch.object(cli, "must", side_effect=lambda command, cwd=None: self.power
                                        if command[0] == "pmset" else must(command, cwd)),
                      mock.patch.object(lib, "run", side_effect=lambda command, **given: self.claude(command, **given)
                                        if command[0] == "claude" else run(command, **given))):
            patch.start()
            self.addCleanup(patch.stop)
        keeper = mock.patch.object(cli, "start_keeper", side_effect=lambda tonight, place: self.kept.append(place))
        self.kept = []
        keeper.start()
        self.addCleanup(keeper.stop)
        self.addCleanup(lambda: [place.close() for place in self.kept])

    def assert_nothing_started(self):
        self.assertEqual((self.kept, self.claude.starts, len(night.nights())), ([], [], 1))
        self.assertFalse(night.keeper_lives())

    def test_it_starts_a_keeper_and_a_session_that_may_dispatch(self):
        shown = self.suede("night", "start", "--until", "06:30", "--max-merges", "2")
        self.assertIn("until 06:30, with at most 2 merges, in demo", shown)
        self.assertEqual(len(self.kept), 1)
        self.sit_in(self.claude.newest())
        self.suede(*self.build_args("dates", 5))

    def test_on_battery_it_is_refused_with_one_line_saying_to_plug_in(self):
        self.power = "Now drawing from 'Battery Power'\n"
        refusal = self.refusal("night", "start")
        self.assertIn("plug it in", refusal)
        self.assertNotIn("\n", refusal)
        self.assert_nothing_started()

    def test_with_no_project_opted_in_it_says_what_each_one_lacks(self):
        write(self.repo, {"suede.json": json.dumps({"ci_trusted": True, "project": "demo"})}, "opt out")
        git(self.repo, "push", "-q", "origin", "main")
        cli.write_projects({"demo": self.repo, "moved": self.repo + "-gone"})
        refusal = self.refusal("night", "start")
        self.assertIn('demo:\n    - the project does not have `"deploys_on_merge": false`', refusal)
        self.assertIn("standard_automerge_since", refusal)
        self.assertIn("moved: ", refusal)
        self.assert_nothing_started()

    def test_a_project_that_cannot_be_read_does_not_hold_up_the_others(self):
        cli.write_projects({"demo": self.repo, "moved": self.repo + "-gone"})
        self.assertIn("in demo\n", self.suede("night", "start"))

    def test_a_project_whose_suede_json_is_broken_on_origin_is_named_instead_of_a_traceback(self):
        write(self.repo, {"suede.json": "{"}, "break it")
        git(self.repo, "push", "-q", "origin", "main")
        self.assertIn("suede.json on origin/main is not valid JSON", self.refusal("night", "start"))
        self.assert_nothing_started()

    def test_while_a_night_is_on_it_is_refused_naming_that_night(self):
        self.suede("night", "start")
        began = night.shown_time(night.latest()["started"])
        self.assertIn("the night that began at %s is still on" % began, self.refusal("night", "start"))
        self.assertEqual(len(self.claude.starts), 1)

    def test_after_the_keeper_was_killed_the_next_start_ends_that_night_and_begins_its_own(self):
        self.suede("night", "start")
        killed, session = night.latest(), self.claude.newest()
        self.kept.pop().close()
        self.assertIn("the keeper is gone", self.suede("night", "report"))
        self.suede("night", "start")
        self.assertNotEqual(night.latest()["sessions"], killed["sessions"])
        self.assertIn(session[:8], self.claude.stopped)
        self.assertTrue(os.path.exists(lib.state_path("nights", killed["id"] + ".md")))
        self.sit_in(session)
        self.assertIn("no longer the current one", self.refusal(*self.build_args("dates", 5)))

    def test_when_the_first_session_does_not_start_it_says_so_and_the_keeper_goes_on_trying(self):
        self.claude.refuses = "You've hit your limit"
        shown = self.suede("night", "start")
        self.assertIn("no session started yet: You've hit your limit\nThe keeper tries again every 15 minutes", shown)
        self.assertEqual(len(self.kept), 1)


class TakeOverTest(NightSessionTest):
    """A fresh session took over from the one that picked issue #5 as task `dates`."""

    def setUp(self):
        super().setUp()
        self.built("dates", 5, 12)
        night.hand_to(OWNER_SESSION)

    def test_the_old_session_can_neither_dispatch_nor_merge_nor_end_the_night(self):
        for argv in (self.build_args("zones", 6), ("automerge", "--repo", self.repo, "--pr", "12"), ("night", "stop")):
            self.assertIn("no longer the current one", self.refusal(*argv))
        self.assertNotIn("stopped", night.latest())

    def test_the_new_session_merges_what_the_old_one_built_and_cannot_build_it_again(self):
        self.sit_in(OWNER_SESSION)
        self.assertIn("already built", self.refusal(*self.build_args("dates", 5)))
        self.assertIn("already task `dates`", self.refusal(*self.build_args("dates-again", 5)))
        merged, shown = self.run_merge(12)
        self.assertTrue(merged, shown)

    def test_the_limits_count_what_the_old_session_did(self):
        self.sit_in(OWNER_SESSION)
        self.assertTrue(self.run_merge(12)[0])
        with mock.patch.object(night, "latest", return_value=dict(night.latest(), max_merges=1)):
            self.assertIn("merge cap, 1", self.refusal(*self.build_args("zones", 6)))
        for command in (("merge", "--repo", self.repo, "--pr", "12"), ("night", "start"), ("night", "keep", "--place",
                                                                                          "9")):
            self.assertIn("the night session cannot run", self.refusal(*command))


class DoneTest(NightSessionTest):
    def test_the_night_session_cannot_end_the_night_while_its_worker_runs_and_the_owner_can(self):
        self.suede(*self.build_args("dates", 5))
        self.assertIn("still running", self.refusal("night", "stop"))
        self.sit_in(OWNER_SESSION)
        self.assertIn("demo #5 · dates: its build is still running", self.suede("night", "stop"))

    def test_without_github_the_report_still_says_what_the_night_merged(self):
        self.built("dates", 5, 12)
        self.assertTrue(self.run_merge(12)[0])
        with mock.patch.object(github, "run_gh", side_effect=host.Offline("GitHub could not be reached")):
            shown = self.suede("night", "report")
        self.assertIn("demo #5 · dates: merged, but no revert command: suede: cannot read %s: GitHub could not be reached"
                      % self.prs[12]["url"], shown)


if __name__ == "__main__":
    unittest.main()
