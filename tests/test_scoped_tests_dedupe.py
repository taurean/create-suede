import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests.copies import built, copy_into
from tests.slow import slow
from tests.test_hooks import HOOK, git

# Runs the hook, adding a line to the file named by the first argument when it starts waiting for another run.
WATCHED_HOOK = """import fcntl, runpy, sys
waits = sys.argv.pop(1)
real_flock = fcntl.flock

def flock(lock, how):
    try:
        real_flock(lock, how)
    except BlockingIOError:
        with open(waits, "a") as log:
            log.write("wait\\n")
        raise

fcntl.flock = flock
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""

# Logs the run, holds it while the test keeps the gate open, then fails if the test says so. It opens the gate before
# it is logged, so that `let_new_runs_through` never frees a run the test has already counted.
SCOPED = "exec 3< ../gate; echo run >> ../runs; cat <&3; test ! -f FAIL_SCOPED"


def edited_layout(base):
    """A project in `repo`, on the branch of task `add-list`, with an edit not yet committed."""
    repo = os.path.join(base, "repo")
    git(base, "init", "-q", "-b", "main", repo)
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    write(repo, "suede.json", json.dumps({"project": "demo", "commands": {"test_scoped": SCOPED}}))
    write(repo, "app.js", "const a = 1;\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "checkout", "-q", "-b", "worktree-add-list")
    write(repo, "app.js", "const a = 2;\n")


def write(repo, name, text):
    with open(os.path.join(repo, name), "w") as handle:
        handle.write(text)


class ScopedTestsDedupeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(edited_layout)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.realpath(tmp.name)
        copy_into(base, edited_layout)
        self.repo, self.runs, self.waits, self.gate = (os.path.join(base, name)
                                                       for name in ("repo", "runs", "waits", "gate"))
        self.let_new_runs_through()

    def let_new_runs_through(self):
        if os.path.exists(self.gate):
            os.remove(self.gate)
        open(self.gate, "w").close()

    def hold_runs(self):
        """Runs that start from now on last until the returned function is called."""
        os.remove(self.gate)
        os.mkfifo(self.gate)
        held = os.open(self.gate, os.O_RDWR)
        return lambda: os.close(held)

    @staticmethod
    def lines(path):
        if not os.path.exists(path):
            return 0
        with open(path) as handle:
            return len(handle.readlines())

    def run_count(self):
        return self.lines(self.runs)

    def start_completion(self, subject="Add list", hook=(HOOK,)):
        event = tempfile.TemporaryFile("w+")
        event.write(json.dumps({"cwd": self.repo, "session_id": "s", "task_subject": subject}))
        event.seek(0)
        err = tempfile.TemporaryFile("w+")
        self.addCleanup(event.close)
        self.addCleanup(err.close)
        proc = subprocess.Popen([sys.executable, *hook, "task-tests"], stdin=event, stdout=subprocess.DEVNULL,
                                stderr=err, start_new_session=True)
        return proc, err

    def finish(self, completion):
        proc, err = completion
        code = proc.wait(timeout=30)
        err.seek(0)
        return code, err.read()

    def kill(self, completion):
        proc, _ = completion
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()

    def complete(self):
        return self.finish(self.start_completion())

    def wait_for(self, path, what):
        """Waits until the first line is in `path`."""
        deadline = time.time() + 10
        while not self.lines(path):
            self.assertLess(time.time(), deadline, what)
            time.sleep(0.005)

    def wait_for_a_run(self):
        self.wait_for(self.runs, "no scoped tests started")

    def complete_two_at_once(self):
        """Ends the run only when one completion has started it and the other is waiting for it."""
        release = self.hold_runs()
        watched = ("-c", WATCHED_HOOK, self.waits, HOOK)
        completions = [self.start_completion(subject, watched) for subject in ("First", "Second")]
        self.wait_for_a_run()
        self.wait_for(self.waits, "the second completion did not wait for the first one's run")
        self.let_new_runs_through()
        release()
        return [self.finish(completion) for completion in completions]

    @slow("starts the hook three times, and only a real process shows that the pass was remembered")
    def test_repeated_completions_without_edits_run_tests_once(self):
        self.assertEqual([self.complete()[0] for _ in range(3)], [0, 0, 0])
        self.assertEqual(self.run_count(), 1)

    def test_an_edit_after_a_pass_runs_tests_again(self):
        self.assertEqual(self.complete()[0], 0)
        write(self.repo, "app.js", "const a = 3;\n")
        self.assertEqual(self.complete()[0], 0)
        self.assertEqual(self.run_count(), 2)

    def test_a_failure_is_not_remembered_so_the_next_completion_runs_again(self):
        write(self.repo, "FAIL_SCOPED", "")
        first, second = self.complete(), self.complete()
        self.assertEqual((first[0], second[0]), (2, 2))
        self.assertIn("scoped tests fail", second[1])
        self.assertEqual(self.run_count(), 2)

    def test_concurrent_completions_share_one_passing_run(self):
        self.assertEqual([code for code, _ in self.complete_two_at_once()], [0, 0])
        self.assertEqual(self.run_count(), 1)

    def test_concurrent_completions_share_one_failing_run(self):
        write(self.repo, "FAIL_SCOPED", "")
        results = self.complete_two_at_once()
        self.assertEqual([code for code, _ in results], [2, 2])
        self.assertIn("Task `First` is not complete: scoped tests fail.", results[0][1])
        self.assertIn("Task `Second` is not complete: scoped tests fail.", results[1][1])
        self.assertEqual(self.run_count(), 1)

    def test_a_run_on_another_fingerprint_does_not_wait(self):
        self.addCleanup(self.hold_runs())
        slow = self.start_completion()
        self.wait_for_a_run()
        self.let_new_runs_through()
        write(self.repo, "app.js", "const a = 3;\n")
        self.assertEqual(self.complete()[0], 0)
        self.assertIsNone(slow[0].poll(), "the completion on the new fingerprint waited for the earlier run")
        self.kill(slow)

    def test_a_killed_run_does_not_block_the_next_completion(self):
        self.addCleanup(self.hold_runs())
        killed = self.start_completion()
        self.wait_for_a_run()
        self.kill(killed)
        self.let_new_runs_through()
        self.assertEqual(self.complete()[0], 0)
        self.assertEqual(self.run_count(), 2)


if __name__ == "__main__":
    unittest.main()
