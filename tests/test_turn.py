import contextlib
import fcntl
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from suede import lib, turn

TAKE_THE_TURN = """import sys
from suede import turn
with turn.taken(0):
    print("started", flush=True)
    sys.stdin.read()
"""


class TurnTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = temp.name
        for patch in (mock.patch.dict(os.environ, SUEDE_STATE_DIR=self.state,
                                      PYTHONPATH=os.path.dirname(os.path.dirname(turn.__file__))),
                      mock.patch.object(lib, "STATE_DIR", self.state)):
            patch.start()
            self.addCleanup(patch.stop)
        del os.environ[turn.HELD_MARKER]

    def take(self, limit=0):
        """How long taking the turn made this caller wait, and what it said."""
        said = io.StringIO()
        with contextlib.redirect_stderr(said), turn.taken(limit) as waited:
            return waited, said.getvalue()

    def other_run(self):
        """Another project's run that has the turn, until it is ended."""
        run = subprocess.Popen([sys.executable, "-c", TAKE_THE_TURN], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.stdin.close)
        self.addCleanup(run.wait)
        self.addCleanup(run.kill)
        self.assertEqual(run.stdout.readline(), b"started\n")
        return run

    def test_a_free_turn_is_taken_without_a_word(self):
        self.assertEqual(self.take(), (0, ""))

    def test_a_run_behind_one_that_hangs_gives_up_at_the_limit_and_says_so(self):
        self.other_run()
        waited, said = self.take(limit=0.05)
        self.assertGreaterEqual(waited, 0.05)
        self.assertEqual(said, "suede: waited 0 s for other test runs, then gave up and started without the turn\n")

    def test_the_next_run_gets_the_turn_when_the_one_before_it_is_killed(self):
        other = self.other_run()
        refused = fcntl.flock

        def kill_once_waiting(lock, how):
            try:
                refused(lock, how)
            except BlockingIOError:
                other.kill()
                other.wait()
                raise

        with mock.patch.object(fcntl, "flock", kill_once_waiting):
            waited, said = self.take(limit=10)
        self.assertGreater(waited, 0)
        self.assertEqual(said, "suede: waited 0 s for other test runs, then got the turn\n")

    def test_what_a_run_starts_does_not_wait_for_it(self):
        with turn.taken(0):
            self.assertEqual(self.other_run().poll(), None)
            self.assertEqual(self.take(limit=10), (0, ""))
        self.assertEqual(self.take(), (0, ""), "the turn did not end with its run")

    def test_what_a_run_without_the_turn_starts_does_not_wait_again(self):
        self.other_run()
        with contextlib.redirect_stderr(io.StringIO()), turn.taken(0):
            self.assertEqual(self.take(limit=10), (0, ""))

    @unittest.skipIf(os.geteuid() == 0, "root may write to every file")
    def test_a_sandbox_where_the_state_folder_is_read_only_still_takes_turns(self):
        self.take()
        locks = os.path.join(self.state, "locks")
        self.addCleanup(os.chmod, locks, 0o700)
        os.chmod(os.path.join(locks, "test-turn.lock"), 0o400)
        os.chmod(locks, 0o500)
        self.other_run()
        self.assertIn("gave up", self.take(limit=0.05)[1])

    def test_tests_run_without_a_turn_when_the_state_folder_cannot_be_used(self):
        blocked = os.path.join(self.state, "a-file")
        open(blocked, "w").close()
        with mock.patch.object(lib, "STATE_DIR", blocked):
            self.assertEqual(self.take(limit=10), (0, ""))


if __name__ == "__main__":
    unittest.main()
