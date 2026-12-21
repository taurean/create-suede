import contextlib
import fcntl
import io
import json
import multiprocessing
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import hook
from suede import cli, ledger, lib, turn, verify
from tests import fake_github
from tests.copies import built, copy_into
from tests.slow import slow
from tests.test_checks_and_gate import GOOD_BODY

# A run waits while the test holds the gate, then does what the test ordered for `during` the run. It opens the gate
# before it is logged, so that `let_new_runs_through` never frees a run the test has already counted.
WAIT_AT_THE_GATE = 'exec 3< "$ORDERS/gate"; echo "${*:-all}" >> "$ORDERS/%s"; read _ <&3 || true'
TEST_SCOPED = """#!/bin/sh
%s
if [ -f "$ORDERS/during" ]; then . "$ORDERS/during"; fi
if [ -f FAIL_SCOPED ]; then echo "expected 2, got 3"; exit 1; fi
""" % (WAIT_AT_THE_GATE % "runs")
# Starts a process that waits at the gate, and keeps `alive` open for as long as any part of the run is left.
LEAVES_A_PROCESS = '(echo started; cat "$ORDERS/gate") > "$ORDERS/alive"; true'
FAKE_GH = """#!/bin/sh
echo "$1 $2" >> "$ORDERS/gh"
case "$1 $2" in
  "pr create") echo '%s' > "$ORDERS/pr.json";;
  "pr view") cat "$ORDERS/pr.json" 2>/dev/null || { echo 'no pull requests found for branch "x"' >&2; exit 1; };;
esac
""" % json.dumps(fake_github.PULL_REQUEST)
DEADLINE_SECONDS = 10
CI_WORKFLOW = ".github/workflows/suede-ci.yml"


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()


def write(folder, name, text, mode=None):
    path = os.path.join(folder, name)
    with open(path, "w") as handle:
        handle.write(text)
    if mode:
        os.chmod(path, mode)


def write_contract(folder, commands):
    write(folder, "suede.json", json.dumps({"project": "demo", "commands": commands}))


def commit(folder, message):
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", message)


def add_worktree(repo, name):
    path = os.path.join(repo, ".claude", "worktrees", name)
    git(repo, "worktree", "add", "-q", path, "-b", "worktree-" + name)
    return path


def scratch_layout(base):
    """A repository `demo` with a bare origin and the worktree of a builder on task `list`, which changed `app.js`."""
    repo, origin, tools, orders = (os.path.join(base, name) for name in ("demo", "origin.git", "bin", "orders"))
    for folder in (repo, tools, orders):
        os.mkdir(folder)
    write(tools, "gh", FAKE_GH, 0o755)
    write(tools, "test-scoped", TEST_SCOPED, 0o755)
    write(orders, "gate", "")
    write(base, "body.md", GOOD_BODY)
    git(base, "init", "-q", "--bare", "-b", "main", origin)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "remote", "add", "origin", origin)
    write(repo, ".gitignore", ".claude/worktrees/\n*.log\n")
    write(repo, "app.js", "const a = 1;\n")
    write(repo, "old.js", "const old = 1;\n")
    write_contract(repo, {"test_scoped": "test-scoped {files}", "test_all": WAIT_AT_THE_GATE % "all",
                          "build": "echo build >> $ORDERS/all"})
    os.makedirs(os.path.join(repo, os.path.dirname(CI_WORKFLOW)))
    write(repo, CI_WORKFLOW, "name: suede-ci\n")
    commit(repo, "init")
    git(repo, "push", "-q", "-u", "origin", "main")
    worktree = add_worktree(repo, "list")
    write(worktree, "app.js", "const a = 2;\n")
    commit(worktree, "Change a")


class ScratchTask(unittest.TestCase):
    """Runs `suede` and the hooks in a copy of `scratch_layout`, as they run for its builder, with a fake `gh`."""

    @classmethod
    def setUpClass(cls):
        built(scratch_layout)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        copy_into(self.base, scratch_layout)
        self.orders, self.state, self.repo, self.origin, self.body = (
            os.path.join(self.base, name) for name in ("orders", "state", "demo", "origin.git", "body.md"))
        self.gate = os.path.join(self.orders, "gate")
        self.worktree = os.path.join(self.repo, ".claude", "worktrees", "list")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.worktree)
        path = os.path.join(self.base, "bin") + os.pathsep + os.environ["PATH"]
        for patch in (mock.patch.dict(os.environ, ORDERS=self.orders, PATH=path),
                      mock.patch.object(lib, "STATE_DIR", self.state)):
            patch.start()
            self.addCleanup(patch.stop)

    def logged(self, name):
        path = os.path.join(self.orders, name)
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return handle.read().splitlines()

    def runs(self):
        return len(self.logged("runs"))

    def wait_for_a_run(self, name="runs"):
        deadline = time.time() + DEADLINE_SECONDS
        while not self.logged(name):
            self.assertLess(time.time(), deadline, "no run was logged in `%s`" % name)
            time.sleep(0.005)

    def hold_runs(self):
        """Runs that start from now on last until the returned function is called."""
        os.remove(self.gate)
        os.mkfifo(self.gate)
        held = os.open(self.gate, os.O_RDWR)
        self.addCleanup(os.close, held)
        return lambda: os.write(held, b"go\n")

    def let_new_runs_through(self):
        os.remove(self.gate)
        write(self.orders, "gate", "")

    def during_a_run(self, script):
        write(self.orders, "during", script)

    def call(self, main, *args):
        """The exit code and output of `main`, which ends as it would in a process of its own."""
        output, code = io.StringIO(), 0
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                main(*args)
            except SystemExit as ended:
                code = ended.code or 0
                if isinstance(code, str):
                    print(code)
                    code = 1
        return code, output.getvalue()

    def in_background(self, run, *args):
        """Starts `run`, such as `self.check`, in a process forked from this one; `finish` gives what it returned."""
        output = tempfile.NamedTemporaryFile("w+", dir=self.base)
        self.addCleanup(output.close)

        def forked():
            # A suite started in the background ignores Ctrl-C, and its children would inherit that.
            signal.signal(signal.SIGINT, signal.default_int_handler)
            try:
                code, text = run(*args)
            except KeyboardInterrupt:
                os._exit(128 + signal.SIGINT)
            output.write(text)
            output.flush()
            os._exit(code)

        proc = multiprocessing.get_context("fork").Process(target=forked)
        proc.start()
        self.addCleanup(proc.kill)
        return proc, output

    def finish(self, background):
        proc, output = background
        proc.join(DEADLINE_SECONDS)
        self.assertIsNotNone(proc.exitcode, "the command in the background never ended")
        output.seek(0)
        return proc.exitcode, output.read()

    def pr(self, *flags):
        return self.call(cli.main, ["pr", "--title", "Change a", "--body-file", self.body, *flags])

    def check(self):
        return self.call(cli.main, ["check"])

    def hook(self, name, cwd=None, session="s"):
        event = {"cwd": cwd or self.worktree, "session_id": session, "task_subject": "Add list"}
        with mock.patch.object(sys, "argv", ["hook.py", name]), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))):
            return self.call(hook.main)

    def tick(self):
        code, output = self.hook("task-tests")
        self.assertEqual(code, 0, output)

    def pushed(self):
        """The commit of the task branch on origin, or None before its first push."""
        return git(self.origin, "for-each-ref", "--format=%(objectname)", "refs/heads/worktree-list") or None

    def head(self):
        return git(self.worktree, "rev-parse", "HEAD")

    def assert_opened(self, result):
        code, output = result
        self.assertEqual(code, 0, output)
        self.assertIn("https://github.com/o/demo/pull/7", output)
        self.assertEqual(self.pushed(), self.head())

    def watch_the_run(self):
        """What `LEAVES_A_PROCESS` writes to: it reads as ended once every process of the run has."""
        alive = os.path.join(self.orders, "alive")
        os.mkfifo(alive)
        reading = os.open(alive, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reading)
        return reading

    def wait_for_output(self, alive):
        """Waits for the first run only: once that has ended, Linux always reports `alive` as readable."""
        self.assertTrue(select.select([alive], [], [], DEADLINE_SECONDS)[0], "the run never started")

    def assert_all_ended(self, alive):
        """One run started since the last call, and nothing of it is left."""
        output, deadline = b"", time.time() + DEADLINE_SECONDS
        while True:
            try:
                read = os.read(alive, 100)
            except BlockingIOError:  # nothing to read, and a process can still write
                self.assertLess(time.time(), deadline, "a process of the run is still there")
                time.sleep(0.005)
                continue
            if not read:
                break
            output += read
        self.assertEqual(output, b"started\n")

    def recorded_seconds(self):
        path = os.path.join(self.state, "state", lib.root_key(self.repo) + ".json")
        if not os.path.exists(path):
            return None
        with open(path) as handle:
            return json.load(handle).get("scoped_seconds")

    def last_run_took(self, seconds):
        """Has an earlier task's `suede pr` in this project on record, whose scoped tests took `seconds`."""
        os.makedirs(os.path.join(self.state, "state"), exist_ok=True)
        write(os.path.join(self.state, "state"), lib.root_key(self.repo) + ".json",
              json.dumps({"scoped_seconds": seconds}))


class SuedePrTest(ScratchTask):
    def test_the_tests_run_once_on_the_changed_files_and_the_pr_opens(self):
        self.assert_opened(self.pr())
        self.assertEqual(self.logged("runs"), ["app.js"])

    def test_a_failure_pushes_nothing_and_the_pr_opens_after_the_fix(self):
        write(self.worktree, "FAIL_SCOPED", "")
        commit(self.worktree, "Break it")
        code, output = self.pr()
        self.assertNotEqual(code, 0)
        self.assertIn("test-scoped FAIL_SCOPED app.js", output)
        self.assertIn("expected 2, got 3", output)
        self.assertIsNone(self.pushed())
        self.assertEqual(self.logged("gh"), ["pr view"])
        os.unlink(os.path.join(self.worktree, "FAIL_SCOPED"))
        commit(self.worktree, "Fix it")
        self.assert_opened(self.pr())

    def test_a_bad_description_or_a_branch_without_commits_is_refused_before_any_test_runs(self):
        write(self.base, "body.md", "no sections\n")
        self.assertIn("PR description does not meet the format", self.pr()[1])
        write(self.base, "body.md", GOOD_BODY)
        git(self.worktree, "reset", "-q", "--hard", "origin/main")
        self.assertIn("nothing to review", self.pr()[1])
        self.assertEqual(self.runs(), 0)

    def test_uncommitted_changes_to_tracked_files_are_named_and_refused(self):
        write(self.worktree, "app.js", "const a = 3;\n")
        write(self.worktree, "new.js", "const b = 1;\n")
        git(self.worktree, "add", "new.js")
        os.unlink(os.path.join(self.worktree, "old.js"))
        code, output = self.pr()
        self.assertNotEqual(code, 0)
        for name in ("app.js", "new.js", "old.js"):
            self.assertIn(name, output)
        self.assertEqual((self.runs(), self.pushed()), (0, None))

    def test_untracked_files_are_listed_and_ignored_ones_are_not(self):
        write(self.worktree, "notes.txt", "")
        write(self.worktree, "debug.log", "")
        result = self.pr()
        self.assert_opened(result)
        self.assertIn("notes.txt", result[1])
        self.assertNotIn("debug.log", result[1])

    def test_a_draft_opens_without_a_test_run_even_with_unfinished_work(self):
        write(self.worktree, "app.js", "const a = \n")
        self.assert_opened(self.pr("--draft"))
        self.assertEqual(self.runs(), 0)

    def test_a_description_only_update_runs_no_tests(self):
        self.assert_opened(self.pr())
        write(self.base, "body.md", GOOD_BODY + "\n<!-- reworded -->\n")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 1)
        self.assertIn("pr edit", self.logged("gh"))

    def test_a_pass_saved_without_its_time_is_run_once_more_and_the_pr_opens(self):
        with lib.changed_state(lib.root_key(self.worktree)) as state:
            state["scoped_green"] = lib.fingerprint(self.worktree)
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 1)
        self.assertIsNotNone(self.recorded_seconds())

    def test_a_fix_on_an_open_pr_is_tested_again_before_its_push(self):
        self.assert_opened(self.pr())
        reviewed = self.head()
        write(self.worktree, "FAIL_SCOPED", "")
        commit(self.worktree, "Fix the review finding, badly")
        self.assertNotEqual(self.pr()[0], 0)
        self.assertEqual((self.runs(), self.pushed()), (2, reviewed))
        os.unlink(os.path.join(self.worktree, "FAIL_SCOPED"))
        write(self.worktree, "app.js", "const a = 4;\n")
        commit(self.worktree, "Fix the review finding")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 3)

    def test_merging_main_into_an_open_pr_runs_the_tests_again(self):
        self.assert_opened(self.pr())
        write(self.repo, "other.js", "const c = 1;\n")
        commit(self.repo, "Another task")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.worktree, "merge", "-q", "--no-edit", "origin/main")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 2)

    def test_a_commit_made_while_the_tests_run_is_not_pushed_untested(self):
        self.during_a_run("echo 'const a = 5;' > app.js; git commit -qam 'Late change'")
        code, output = self.pr()
        self.assertNotEqual(code, 0)
        self.assertIn("while the tests ran", output)
        self.assertIsNone(self.pushed())

    def test_sigterm_stops_the_tests_too_and_a_retry_starts_the_only_run(self):
        write_contract(self.worktree, {"test_scoped": LEAVES_A_PROCESS})
        commit(self.worktree, "Change the scoped tests")
        alive = self.watch_the_run()
        self.hold_runs()
        ended = self.in_background(self.pr)
        self.wait_for_output(alive)
        ended[0].terminate()
        self.assertEqual(self.finish(ended)[0], 128 + signal.SIGTERM)
        self.assert_all_ended(alive)
        self.assertIsNone(self.pushed())
        self.let_new_runs_through()
        self.assert_opened(self.pr())
        self.assert_all_ended(alive)

    def test_a_project_without_scoped_tests_opens_its_pr_and_says_that_none_ran(self):
        write_contract(self.worktree, {"test_all": "true"})
        commit(self.worktree, "Drop the scoped tests")
        result = self.pr()
        self.assert_opened(result)
        self.assertIn("no scoped tests", result[1])

    def test_a_broken_contract_stops_the_pr_instead_of_skipping_its_tests(self):
        write(self.worktree, "suede.json", "{")
        commit(self.worktree, "Break the contract")
        code, output = self.pr()
        self.assertNotEqual(code, 0)
        self.assertIn("suede.json", output)
        self.assertIsNone(self.pushed())


class SuedeCheckTest(ScratchTask):
    def test_a_pass_counts_for_suede_pr_after_the_commit(self):
        write(self.worktree, "app.js", "const a = 3;\n")
        write(self.worktree, "new.js", "const b = 1;\n")
        self.assertEqual(self.check()[0], 0)
        commit(self.worktree, "Change a again")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 1)

    def test_a_failure_exits_non_zero_with_the_command_and_its_output(self):
        write(self.worktree, "FAIL_SCOPED", "")
        code, output = self.check()
        self.assertNotEqual(code, 0)
        self.assertIn("test-scoped FAIL_SCOPED app.js", output)
        self.assertIn("expected 2, got 3", output)

    def test_markers_are_refused_before_any_test_runs(self):
        write(self.worktree, "app.js", "const a = 2; // FIXME\n")
        self.assertIn("markers", self.check()[1])
        self.assertEqual(self.runs(), 0)

    def test_each_kind_of_edit_after_a_pass_runs_the_tests_again(self):
        write(self.worktree, "notes.txt", "one\n")
        self.assertEqual(self.check()[0], 0)
        for count, edit in enumerate((lambda: write(self.worktree, "notes.txt", "two\n"),
                                      lambda: os.unlink(os.path.join(self.worktree, "old.js")),
                                      lambda: os.chmod(os.path.join(self.worktree, "app.js"), 0o755)), start=2):
            edit()
            self.assertEqual(self.check()[0], 0)
            self.assertEqual(self.runs(), count)

    def test_an_edit_made_during_the_run_is_reported_and_leaves_both_contents_untested(self):
        self.during_a_run("echo 'const a = 5;' > app.js")
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertIn("not recorded", output)
        self.assertIn("still need a run", output)
        os.unlink(os.path.join(self.orders, "during"))
        write(self.worktree, "app.js", "const a = 2;\n")
        self.assert_opened(self.pr())
        write(self.worktree, "app.js", "const a = 5;\n")
        commit(self.worktree, "Keep the edit")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 3)

    def check_and_pr_at_once(self):
        """Their results. The run that `suede check` started ends only once `suede pr` is waiting for it."""
        release = self.hold_runs()
        check = self.in_background(self.check)
        self.wait_for_a_run()
        self.let_new_runs_through()
        flock = fcntl.flock

        def release_once_waiting(lock, how):
            try:
                flock(lock, how)
            except BlockingIOError:
                release()
                raise

        with mock.patch.object(fcntl, "flock", release_once_waiting):
            pr = self.pr()
        return self.finish(check), pr

    def test_check_and_pr_at_once_share_a_passing_run(self):
        check, pr = self.check_and_pr_at_once()
        self.assertEqual(check[0], 0, check[1])
        self.assert_opened(pr)
        self.assertEqual(self.runs(), 1)

    def test_check_and_pr_at_once_share_a_failing_run(self):
        write(self.worktree, "FAIL_SCOPED", "")
        commit(self.worktree, "Break it")
        for code, output in self.check_and_pr_at_once():
            self.assertNotEqual(code, 0)
            self.assertIn("expected 2, got 3", output)
        self.assertEqual((self.runs(), self.pushed()), (1, None))

    def test_a_run_over_the_limit_is_stopped_with_everything_it_started(self):
        write_contract(self.worktree, {"test_scoped": LEAVES_A_PROCESS})
        alive = self.watch_the_run()
        self.hold_runs()
        communicate = subprocess.Popen.communicate

        def reach_the_limit_once_started(proc, input=None, timeout=None):
            if timeout == verify.CALL_TEST_SECONDS:
                self.wait_for_output(alive)
                timeout = 0
            return communicate(proc, input, timeout)

        with mock.patch.object(subprocess.Popen, "communicate", reach_the_limit_once_started):
            code, output = self.check()
        self.assertNotEqual(code, 0)
        self.assertIn("Stopped at 570 s: the scoped tests have outgrown one call", output)
        self.assert_all_ended(alive)

    @slow("stops a real run, and Python itself waits 0.25 s for what it started after a Ctrl-C")
    def test_ctrl_c_stops_the_tests_too(self):
        write_contract(self.worktree, {"test_scoped": LEAVES_A_PROCESS})
        alive = self.watch_the_run()
        self.hold_runs()
        check = self.in_background(self.check)
        self.wait_for_output(alive)
        os.kill(check[0].pid, signal.SIGINT)
        self.assertNotEqual(self.finish(check)[0], 0)
        self.assert_all_ended(alive)

    def check_signalled_while_starting_the_tests(self, signum):
        """Checks that no test is left when the signal arrives before `Popen` has returned."""
        write_contract(self.worktree, {"test_scoped": LEAVES_A_PROCESS})
        alive = self.watch_the_run()
        self.hold_runs()
        popen = subprocess.Popen

        def signalled_before_it_returns(*args, **kwargs):
            proc = popen(*args, **kwargs)
            if kwargs.get("start_new_session"):
                self.wait_for_output(alive)
                os.kill(os.getpid(), signum)
            return proc

        with mock.patch.object(subprocess, "Popen", signalled_before_it_returns):
            self.assertNotEqual(self.finish(self.in_background(self.check))[0], 0)
        self.assert_all_ended(alive)

    def test_ctrl_c_while_the_tests_are_starting_stops_them_too(self):
        self.check_signalled_while_starting_the_tests(signal.SIGINT)

    def test_sigterm_while_the_tests_are_starting_stops_them_too(self):
        self.check_signalled_while_starting_the_tests(signal.SIGTERM)


class TickedTaskTest(ScratchTask):
    def test_ticking_returns_at_once_when_the_last_run_was_slow_and_suede_pr_runs_the_tests_once(self):
        self.last_run_took(180)
        for count in range(6):
            write(self.worktree, "app.js", "const a = %d;\n" % (count + 10))
            self.tick()
        self.assertEqual(self.runs(), 0)
        commit(self.worktree, "Six tasks")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 1)

    def test_slow_tests_stop_running_at_ticks_once_suede_pr_has_reused_the_pass_of_the_last_one(self):
        write(self.worktree, "app.js", "const a = 3;\n")
        with mock.patch.object(verify.time, "monotonic", side_effect=[100, 280]):
            self.tick()
        commit(self.worktree, "Change a again")
        self.assert_opened(self.pr())
        self.assertEqual(self.runs(), 1)
        write(self.worktree, "app.js", "const a = 4;\n")
        self.tick()
        second = add_worktree(self.repo, "second")
        write(second, "app.js", "const a = 5;\n")
        code, output = self.hook("task-tests", cwd=second)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.runs(), 1)

    def test_tests_that_take_seconds_still_run_at_every_ticked_task(self):
        self.last_run_took(20)
        for count in range(3):
            write(self.worktree, "app.js", "const a = %d;\n" % (count + 10))
            self.tick()
        self.assertEqual(self.runs(), 3)

    def test_without_a_recorded_time_every_ticked_task_runs_the_tests_and_records_none(self):
        for count in range(2):
            write(self.worktree, "app.js", "const a = %d;\n" % (count + 10))
            self.tick()
        self.assertEqual(self.runs(), 2)
        self.assertIsNone(self.recorded_seconds())

    def test_check_and_pr_record_how_long_the_tests_took_for_the_whole_project(self):
        with mock.patch.object(verify.time, "monotonic", side_effect=[100, 130]):
            self.check()
        self.assertEqual(self.recorded_seconds(), 30)
        write(self.worktree, "app.js", "const a = 3;\n")
        commit(self.worktree, "Change a again")
        with mock.patch.object(verify.time, "monotonic", side_effect=[200, 204]):
            self.assert_opened(self.pr())
        self.assertEqual(self.recorded_seconds(), 4)

    def test_a_quick_failure_does_not_make_slow_tests_look_quick(self):
        self.last_run_took(180)
        write(self.worktree, "FAIL_SCOPED", "")
        self.assertNotEqual(self.check()[0], 0)
        self.assertEqual(self.recorded_seconds(), 180)


class TurnTest(ScratchTask):
    def setUp(self):
        super().setUp()
        del os.environ[turn.HELD_MARKER]

    def other_project_runs(self):
        """Another project's heavy run has the turn until the returned function is called."""
        lock = open(lib.state_path("locks", "test-turn.lock"), "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lambda: fcntl.flock(lock, fcntl.LOCK_UN)  # a forked process shares the lock, so closing is not enough

    @contextlib.contextmanager
    def once_waiting(self, then):
        """Calls `then` each time this process is refused a lock."""
        flock = fcntl.flock

        def watched(lock, how):
            try:
                flock(lock, how)
            except BlockingIOError:
                then()
                raise

        with mock.patch.object(fcntl, "flock", watched):
            yield

    def test_heavy_scoped_tests_wait_for_another_projects_run(self):
        for seconds in (None, 21):
            with self.subTest(recorded=seconds):
                write(self.worktree, "app.js", "const a = %s;\n" % (seconds or 0))
                if seconds:
                    self.last_run_took(seconds)
                end, before = self.other_project_runs(), self.runs()
                seen = []
                with self.once_waiting(lambda: (seen.append(self.runs()), end())):
                    code, output = self.check()
                self.assertEqual(code, 0, output)
                self.assertEqual((seen[0], self.runs()), (before, before + 1))
                self.assertRegex(output, r"suede: waited \d+ s for other test runs, then got the turn")

    def test_scoped_tests_that_take_seconds_run_at_once_during_a_heavy_run(self):
        self.last_run_took(20)
        self.other_project_runs()
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertNotIn("waited", output)

    def test_suede_pr_behind_a_run_that_hangs_starts_at_the_limit_and_opens_the_pr(self):
        self.other_project_runs()
        with mock.patch.object(turn, "CALL_WAIT_SECONDS", 0.05):
            result = self.pr()
        self.assert_opened(result)
        self.assertIn("then gave up and started without the turn", result[1])

    def logged_runs(self):
        return [event for event in ledger.read_events() if event.get("event") == "check_run"]

    def test_a_run_that_waited_is_logged_with_both_times_apart(self):
        self.other_project_runs()
        with mock.patch.object(turn, "CALL_WAIT_SECONDS", 0.3), \
                mock.patch.object(verify, "run_tests", return_value=(0, "")):
            self.check()
        (run,) = self.logged_runs()
        self.assertEqual((run["project"], run["task"], run["command"]), ("demo", "list", "test_scoped"))
        self.assertGreaterEqual(run["waited"], 0.3)
        self.assertLess(run["seconds"], 0.3)

    def test_a_failed_run_is_logged_and_a_reused_pass_is_not(self):
        write(self.worktree, "FAIL_SCOPED", "")
        self.check()
        self.assertEqual(len(self.logged_runs()), 1)
        os.remove(os.path.join(self.worktree, "FAIL_SCOPED"))
        self.check()
        self.check()
        self.assertEqual(len(self.logged_runs()), 2)

    def test_a_stop_logs_its_suite_and_its_build_and_counts_the_wait_once(self):
        write_contract(self.worktree, {"test_all": "true", "build": "true"})
        end = self.other_project_runs()
        with self.once_waiting(end):
            self.hook("stop")
        runs = self.logged_runs()
        self.assertEqual([run["command"] for run in runs], ["test_all", "build"])
        self.assertEqual(runs[1]["waited"], 0)
        self.assertGreater(runs[0]["waited"], 0)

    def test_the_recorded_time_leaves_out_the_wait(self):
        self.other_project_runs()
        with mock.patch.object(turn, "CALL_WAIT_SECONDS", 0.3):
            self.check()
        self.assertLess(self.recorded_seconds(), 0.3)

    def test_the_wait_and_the_run_share_the_time_of_one_call(self):
        write_contract(self.worktree, {"test_scoped": "sleep 30"})
        self.other_project_runs()
        with mock.patch.object(turn, "CALL_WAIT_SECONDS", 0.1), mock.patch.object(verify, "CALL_TEST_SECONDS", 0.2):
            started = time.monotonic()
            code, output = self.check()
        self.assertLess(time.monotonic() - started, 10)
        self.assertNotEqual(code, 0)
        self.assertRegex(output, r"Stopped at 0 s, after waiting 0 s for other test runs")
        self.assertNotIn("outgrown", output)

    def test_a_call_gives_up_on_a_run_of_the_same_content_that_outlasts_it(self):
        release = self.hold_runs()
        first = self.in_background(self.check)
        self.wait_for_a_run()
        with mock.patch.object(verify, "CALL_TEST_SECONDS", 0.05):
            code, output = self.check()
        release()
        self.assertNotEqual(code, 0)
        self.assertIn("another run of these tests on the same content", output)
        self.assertEqual(self.finish(first)[0], 0)
        self.assertEqual(self.runs(), 1)

    def test_two_callers_on_the_same_content_behind_another_run_share_one_run(self):
        end = self.other_project_runs()
        waiting = os.path.join(self.orders, "waiting")
        with self.once_waiting(lambda: open(waiting, "w").close()):
            tick = self.in_background(self.hook, "task-tests")
        deadline = time.time() + DEADLINE_SECONDS
        while not os.path.exists(waiting):
            self.assertLess(time.time(), deadline, "the hook never waited for the turn")
            time.sleep(0.005)
        with self.once_waiting(end):
            code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertEqual(self.finish(tick)[0], 0)
        self.assertEqual(self.runs(), 1)

    def test_a_stop_holds_one_turn_for_the_suite_and_the_build(self):
        try_the_turn = ("%s -c 'import fcntl; fcntl.flock(open(\"%s\"), fcntl.LOCK_EX | fcntl.LOCK_NB)' 2> /dev/null"
                        " && echo free >> $ORDERS/all || echo $SUEDE_TEST_TURN-held >> $ORDERS/all"
                        % (sys.executable, os.path.join(self.state, "locks", "test-turn.lock")))
        write_contract(self.worktree, {"test_all": try_the_turn, "build": try_the_turn})
        end = self.other_project_runs()
        with self.once_waiting(end):
            code, output = self.hook("stop")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.logged("all"), ["1-held", "1-held"])
        self.assertEqual(output.count("then got the turn"), 1)

    def test_a_stop_with_nothing_to_run_does_not_wait(self):
        write_contract(self.worktree, {})
        self.other_project_runs()
        with mock.patch.object(turn, "WAIT_SECONDS", 0.05):
            code, output = self.hook("stop")
        self.assertEqual(code, 0, output)
        self.assertNotIn("waited", output)


class StopTest(ScratchTask):
    def test_a_reviewer_or_tester_that_stops_starts_no_suite(self):
        for name in ("review-list", "tester-list"):
            worktree = add_worktree(self.repo, name)
            self.assertEqual(self.hook("session-start", cwd=worktree)[0], 0)
            git(worktree, "merge", "-q", "--ff-only", "worktree-list")
            write(worktree, "verdict.txt", "pass\n")
            code, output = self.hook("stop", cwd=worktree)
            self.assertEqual(code, 0, output)
        self.assertEqual(self.logged("all"), [])

    def test_a_builder_that_stops_runs_the_whole_suite_and_the_build(self):
        self.assertEqual(self.hook("stop")[0], 0)
        self.assertEqual(self.logged("all"), ["all", "build"])

    def test_a_long_run_keeps_what_another_session_recorded_meanwhile(self):
        release = self.hold_runs()
        run = self.in_background(self.hook, "task-tests")
        self.wait_for_a_run()
        self.assertEqual(self.hook("session-start", session="other")[0], 0)
        release()
        self.assertEqual(self.finish(run)[0], 0)
        self.assertEqual(self.hook("stop", session="other")[0], 0)
        self.assertEqual(self.logged("all"), [], "the other session changed nothing, so its stop runs nothing")

    def test_a_long_stop_keeps_a_pass_recorded_meanwhile(self):
        release = self.hold_runs()
        stop = self.in_background(self.hook, "stop")
        self.wait_for_a_run("all")
        self.let_new_runs_through()
        self.tick()
        release()
        self.assertEqual(self.finish(stop)[0], 0)
        self.tick()
        self.assertEqual(self.runs(), 1)


class StopAfterPushTest(ScratchTask):
    """Each stop that starts the suite logs `all` and `build`."""

    def assert_stop_runs(self, expected):
        code, output = self.hook("stop")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.logged("all"), expected)

    def test_a_stop_right_after_the_push_starts_nothing_and_records_no_pass(self):
        self.assert_opened(self.pr())
        self.assert_stop_runs([])
        self.assertNotIn("green", lib.read_state(lib.root_key(self.worktree)))

    def test_a_stop_right_after_pushing_a_draft_starts_nothing(self):
        self.assert_opened(self.pr("--draft"))
        self.assert_stop_runs([])

    def test_an_edit_after_the_push_runs_everything_and_a_failure_sends_the_builder_back(self):
        write_contract(self.worktree, {"test_all": "echo all >> $ORDERS/all; ! grep -q broken app.js"})
        commit(self.worktree, "Change the suite")
        self.assert_opened(self.pr("--draft"))
        write(self.worktree, "app.js", "broken\n")
        self.assertEqual(self.hook("stop")[0], 2)
        commit(self.worktree, "Commit the edit")
        code, output = self.hook("stop")
        self.assertEqual(code, 2)
        self.assertIn("Tests fail", output)
        self.assertEqual(self.logged("all"), ["all", "all"])

    def test_a_fix_round_runs_everything_until_suede_pr_pushes_the_fix(self):
        self.assert_opened(self.pr("--draft"))
        write(self.worktree, "app.js", "const a = 3;\n")
        commit(self.worktree, "Fix the review finding")
        self.assert_stop_runs(["all", "build"])
        write(self.worktree, "app.js", "const a = 4;\n")
        commit(self.worktree, "Fix it better")
        self.assert_opened(self.pr("--draft"))
        self.assert_stop_runs(["all", "build"])

    def test_a_suede_pr_that_pushes_nothing_leaves_the_stop_to_run_everything(self):
        write(self.worktree, "FAIL_SCOPED", "")
        commit(self.worktree, "Break it")
        self.assertNotEqual(self.pr()[0], 0)
        self.assertIsNone(self.pushed())
        self.assert_stop_runs(["all", "build"])

    def test_a_refused_push_leaves_the_stop_to_run_everything(self):
        git(self.worktree, "remote", "set-url", "origin", os.path.join(self.base, "gone.git"))
        self.assertNotEqual(self.pr()[0], 0)
        self.assert_stop_runs(["all", "build"])

    def test_a_project_without_the_ci_workflow_runs_everything_after_a_push(self):
        os.unlink(os.path.join(self.worktree, CI_WORKFLOW))
        commit(self.worktree, "Drop CI")
        self.assert_opened(self.pr())
        self.assert_stop_runs(["all", "build"])

    def test_a_marker_in_the_pushed_branch_still_refuses_the_stop(self):
        write(self.worktree, "app.js", "const a = 2; // FIXME\n")
        commit(self.worktree, "Leave a marker")
        self.assert_opened(self.pr("--draft"))
        code, output = self.hook("stop")
        self.assertEqual(code, 2)
        self.assertIn("markers", output)

    def test_a_push_counts_even_when_github_then_refuses_the_pr(self):
        write(os.path.join(self.base, "bin"), "gh", FAKE_GH.replace('"pr create")', '"pr create") echo "no more today" >&2; exit 1;;\n  x)'), 0o755)
        code, output = self.pr()
        self.assertNotEqual(code, 0)
        self.assertIn("pushed worktree-list, but its PR is not up to date: no more today", output)
        self.assertEqual(self.pushed(), self.head())
        self.assert_stop_runs([])

    def test_work_that_a_draft_left_uncommitted_was_not_pushed_so_the_stop_runs_everything(self):
        write(self.worktree, "app.js", "const a = 3;\n")
        self.assert_opened(self.pr("--draft"))
        self.assert_stop_runs(["all", "build"])


class FingerprintTest(ScratchTask):
    def fingerprint(self):
        return lib.fingerprint(self.worktree)

    def test_staging_and_committing_keep_it_and_leave_the_index_alone(self):
        write(self.worktree, "new.js", "const b = 1;\n")
        os.unlink(os.path.join(self.worktree, "old.js"))
        index = git(self.worktree, "rev-parse", "--path-format=absolute", "--git-path", "index")
        with open(index, "rb") as handle:
            before = handle.read()
        edited = self.fingerprint()
        with open(index, "rb") as handle:
            self.assertEqual(handle.read(), before)
        git(self.worktree, "add", "-A")
        self.assertEqual(self.fingerprint(), edited)
        git(self.worktree, "commit", "-q", "-m", "Commit it")
        self.assertEqual(self.fingerprint(), edited)

    def test_a_changed_path_mode_or_content_changes_it_and_an_ignored_file_does_not(self):
        path = os.path.join(self.worktree, "app.js")
        os.mkdir(os.path.join(self.worktree, "folder"))
        seen = [self.fingerprint()]
        for edit in (lambda: write(self.worktree, "app.js", "const a = 9;\n"),
                     lambda: os.chmod(path, 0o755),
                     lambda: os.rename(path, os.path.join(self.worktree, "main.js")),
                     lambda: write(self.worktree, "folder/é new.txt", "one"),
                     lambda: write(self.worktree, "folder/é new.txt", "two"),
                     lambda: os.symlink("main.js", os.path.join(self.worktree, "link")),
                     lambda: (os.unlink(os.path.join(self.worktree, "link")),
                              os.symlink("old.js", os.path.join(self.worktree, "link")))):
            edit()
            edited = self.fingerprint()
            self.assertNotIn(edited, seen)
            seen.append(edited)
        write(self.worktree, "debug.log", "noise")
        self.assertEqual(self.fingerprint(), seen[-1])

    def test_an_edit_inside_a_nested_repository_changes_it(self):
        nested = os.path.join(self.worktree, "nested")
        git(self.worktree, "init", "-q", nested)
        write(nested, "lib.js", "one")
        before = self.fingerprint()
        write(nested, "lib.js", "two")
        self.assertNotEqual(self.fingerprint(), before)

    def test_a_folder_git_cannot_list_has_no_fingerprint(self):
        with self.assertRaises(RuntimeError):
            lib.fingerprint(self.base)


if __name__ == "__main__":
    unittest.main()
