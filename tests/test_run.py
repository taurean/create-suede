import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ElementTree

TESTS = os.path.dirname(os.path.abspath(__file__))
PRODUCT = os.path.join("plugin", "scripts", "suede")

# Runs the script named by the second argument, creating the file named by the first when it is refused a lock.
WATCHED = """import fcntl, runpy, sys
waiting = sys.argv[1]
del sys.argv[:2]
real_flock = fcntl.flock

def flock(lock, how):
    try:
        real_flock(lock, how)
    except BlockingIOError:
        open(waiting, "w").close()
        raise

fcntl.flock = flock
runpy.run_path(sys.argv[0], run_name="__main__")
"""

PASSING = """import time
import unittest

from tests.slow import slow


class OrderTest(unittest.TestCase):
    @slow("waits for the oven")
    def test_a_slow_one(self):
        time.sleep(0.05)

    def test_a_quick_one(self):
        pass

    @unittest.skip("needs a printer")
    def test_a_skipped_one(self):
        pass
"""

FAILING = """import unittest


class OrderTest(unittest.TestCase):
    def test_the_total(self):
        self.assertEqual(3, 4, "the total is wrong")

    def test_each_line(self):
        for price in (1, -1):
            with self.subTest(price=price):
                self.assertGreater(price, 0)


    @unittest.expectedFailure
    def test_the_discount(self):
        pass


class BasketTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("no basket")

    def test_adding(self):
        pass
"""

# The tests move the runner's clock themselves, so a stall of the real machine cannot change what they are timed at.
STALLING = """import os
import time
import unittest

from tests.slow import slow

clock = 0.0
time.perf_counter = lambda: clock


def spend(seconds):
    global clock
    clock += seconds


class OrderTest(unittest.TestCase):
    def test_on_a_machine_that_stalls_once(self):
        if not os.path.exists("stalled"):
            open("stalled", "w").close()
            spend(0.06)

    def test_that_is_slow_every_time(self):
        spend(0.06)
"""

SLOW_AND_STALLING = STALLING.replace("    def test_on_a", '    @slow("waits for the oven")\n    def test_on_a')


# Each file passes only while the other one is running too.
MEETING = """import os
import time
import unittest


class MeetingTest(unittest.TestCase):
    def test_the_other_file_is_running(self):
        open("%s", "w").close()
        deadline = time.monotonic() + 10
        while not os.path.exists("%s"):
            self.assertLess(time.monotonic(), deadline, "the other file never started")
            time.sleep(0.005)
"""

# It claims success, so only the missing result gives it away.
CRASHING = """import os
import unittest


class CrashTest(unittest.TestCase):
    def test_that_ends_its_process(self):
        print("the parser gave up", flush=True)
        os._exit(0)
"""

CALLING_TANGLED = """import subprocess
import unittest


class CloneTest(unittest.TestCase):
    def test_that_makes_do_without_it(self):
        self.assertNotEqual(subprocess.run(["tangled", "--version"]).returncode, 0)
"""

NEVER_ENDING = """import os
import subprocess
import time
import unittest


class HangingTest(unittest.TestCase):
    def test_that_waits_on_a_process(self):
        sleeper = subprocess.Popen(["sleep", "60"])
        with open("pids.part", "w") as handle:
            handle.write("%d %d" % (os.getpid(), sleeper.pid))
        os.rename("pids.part", "pids")
        sleeper.wait()
"""


def start(tree, *args, env=None):
    return subprocess.Popen([sys.executable, os.path.join(tree, "tests", "run.py")] + list(args), cwd=tree, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)


def run(tree, *args, env=None):
    proc = start(tree, *args, env=env)
    output, _ = proc.communicate()
    return subprocess.CompletedProcess(proc.args, proc.returncode, output)


def is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until(condition, message):
    deadline = time.monotonic() + 10
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(message)
        time.sleep(0.005)


class RunnerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.passing = cls.project(tmp.name, "passing", {"test_orders.py": PASSING})
        cls.failing = cls.project(tmp.name, "failing", {"test_orders.py": FAILING})
        cls.stalling = cls.project(tmp.name, "stalling", {"test_orders.py": STALLING})
        cls.unlimited = cls.project(tmp.name, "unlimited", {"test_orders.py": PASSING}, budgets={})
        cls.broken = cls.project(tmp.name, "broken", {"test_orders.py": "import a_module_nobody_wrote\n"})
        cls.meeting = cls.project(tmp.name, "meeting", {"test_ann.py": MEETING % ("ann", "bob"),
                                                        "test_bob.py": MEETING % ("bob", "ann")})
        cls.crashing = cls.project(tmp.name, "crashing", {"test_crash.py": CRASHING, "test_orders.py": PASSING})
        cls.two_failing = cls.project(tmp.name, "two-failing", {
            "test_orders.py": FAILING, "test_returns.py": FAILING.replace("the total", "the refund")})
        cls.scoped = cls.project(tmp.name, "scoped", {"test_orders.py": PASSING, "test_returns.py": FAILING,
                                                      "test_quick.py": STALLING})
        shutil.copy(os.path.join(TESTS, "scope.py"), os.path.join(cls.scoped, "tests"))
        shutil.copy(os.path.join(TESTS, "..", PRODUCT, "checks.py"), os.path.join(cls.scoped, PRODUCT))
        os.makedirs(os.path.join(cls.scoped, "bin"))
        open(os.path.join(cls.scoped, "bin", "suede"), "w").close()
        cls.calling = cls.project(tmp.name, "calling", {"test_clone.py": CALLING_TANGLED, "test_orders.py": PASSING})
        cls.never_ending = cls.project(tmp.name, "never-ending", {"test_hanging.py": NEVER_ENDING})

    @staticmethod
    def project(folder, name, files, budgets={"test_seconds": 0.05}):
        tree = os.path.join(folder, name)
        os.makedirs(os.path.join(tree, "tests"))
        for script in ("run.py", "slow.py"):
            shutil.copy(os.path.join(TESTS, script), os.path.join(tree, "tests"))
        os.makedirs(os.path.join(tree, PRODUCT))
        for module in ("git_access.py", "host_choice.py", "host_types.py", "identity.py", "lib.py", "turn.py"):
            shutil.copy(os.path.join(TESTS, "..", PRODUCT, module), os.path.join(tree, PRODUCT))
        with open(os.path.join(tree, "suede.json"), "w") as handle:
            json.dump({"budgets": budgets}, handle)
        for path, text in [("__init__.py", "")] + list(files.items()):
            with open(os.path.join(tree, "tests", path), "w") as handle:
                handle.write(text)
        return tree

    @staticmethod
    def report(tree):
        return ElementTree.parse(os.path.join(tree, "tests", "report.xml"))

    def test_a_passing_run_says_what_was_slow_and_what_was_skipped(self):
        proc = run(self.passing)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        lines = proc.stdout.splitlines()
        slowest = lines.index("Slowest tests:")
        self.assertRegex(lines[slowest + 1], r"^ +0\.\d\d s  tests\.test_orders\.OrderTest\.test_a_slow_one$")
        self.assertIn("  tests.test_orders.OrderTest.test_a_skipped_one: needs a printer", lines)
        marked = next(index for index, line in enumerate(lines) if line.startswith("Tests marked slow: "))
        self.assertRegex(lines[marked], r"^Tests marked slow: 1, together 0\.\d\d s$")
        self.assertRegex(lines[marked + 1], r"^ +0\.\d\d s  tests\.test_orders\.OrderTest\.test_a_slow_one: "
                                            r"waits for the oven$")
        self.assertIn("Cores: %d" % os.cpu_count(), lines)
        self.assertRegex(lines[-1], r"^Ran 3 tests in \d+\.\d s$")
        self.assertEqual(proc.stdout.count("Ran "), 1)

        cases = {case.get("name"): case for case in self.report(self.passing).iter("testcase")}
        self.assertEqual(sorted(cases), ["test_a_quick_one", "test_a_skipped_one", "test_a_slow_one"])
        self.assertGreaterEqual(float(cases["test_a_slow_one"].get("time")), 0.05)
        self.assertEqual(cases["test_a_slow_one"].get("classname"), "tests.test_orders.OrderTest")
        self.assertEqual([name for name, case in cases.items()
                          if case.find("properties/property[@name='slow'][@value='true']") is not None],
                         ["test_a_slow_one"])
        self.assertEqual(cases["test_a_skipped_one"].find("skipped").get("message"), "needs a printer")

    def test_only_a_test_that_is_over_the_limit_twice_is_reported_over_it(self):
        proc = run(self.stalling)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertRegex(proc.stdout, r"Timed again: 0\.06 s, then 0\.00 s  "
                                      r"tests\.test_orders\.OrderTest\.test_on_a_machine_that_stalls_once\n")
        seconds = {case.get("name"): float(case.get("time")) for case in self.report(self.stalling).iter("testcase")}
        self.assertEqual({name for name, taken in seconds.items() if taken > 0.05}, {"test_that_is_slow_every_time"})

    def test_tests_marked_slow_are_timed_again_when_together_they_are_over_their_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            over = self.project(folder, "over", {"test_orders.py": SLOW_AND_STALLING},
                                budgets={"slow_tests_seconds": 0.05})
            self.assertIn("Timed again: 0.06 s, then 0.00 s  "
                          "tests.test_orders.OrderTest.test_on_a_machine_that_stalls_once\n", run(over).stdout)

    def test_without_a_limit_for_one_test_no_test_is_timed_again(self):
        proc = run(self.unlimited)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertNotIn("Timed again", proc.stdout)

    def test_a_failing_run_fails_and_shows_each_failure(self):
        proc = run(self.failing)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        for shown in ("the total is wrong", "(price=-1)", "no basket",
                      "test_the_discount\npassed, but is marked expectedFailure"):
            self.assertIn(shown, proc.stdout)
        self.assertRegex(proc.stdout.splitlines()[-1], r"^Ran 3 tests in ")
        failed = [case.get("name") for case in self.report(self.failing).iter("testcase")
                  if case.find("failure") is not None]
        self.assertEqual(len(failed), 4, failed)

    def test_a_test_file_that_does_not_import_fails_the_run_and_the_list(self):
        for args in ((), ("--list", self.broken)):
            proc = run(self.broken, *args)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("a_module_nobody_wrote", proc.stdout)
            self.assertIn("tests.test_orders", proc.stdout)

    @unittest.skipIf(os.cpu_count() == 1, "one core runs one file at a time")
    def test_files_run_at_the_same_time_and_add_up_to_one_result(self):
        proc = run(self.meeting)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertRegex(proc.stdout.splitlines()[-1], r"^Ran 2 tests in ")
        self.assertEqual([proc.stdout.count(line) for line in ("Slowest tests:", "Ran ")], [1, 1])
        self.assertEqual(sorted(case.get("classname") for case in self.report(self.meeting).iter("testcase")),
                         ["tests.test_ann.MeetingTest", "tests.test_bob.MeetingTest"])

    def test_a_file_that_ends_its_process_fails_the_run_and_shows_what_it_printed(self):
        proc = run(self.crashing)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertRegex(proc.stdout, r"FAIL: tests/test_crash\.py\n(.*\n)*.*the parser gave up\n")
        self.assertIn("tests/test_crash.py", [case.get("name") for case in self.report(self.crashing).iter("testcase")
                                              if case.find("failure") is not None])

    def test_a_file_that_starts_tangled_fails_the_run_though_its_tests_pass(self):
        proc = run(self.calling)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("FAIL: tests/test_clone.py\nit started the program `tangled`, which Suede does not use:\n"
                      "tangled --version\n", proc.stdout)
        self.assertNotIn("FAIL: tests/test_orders.py", proc.stdout)

    def test_two_failing_files_are_shown_one_after_the_other_at_the_end(self):
        proc = run(self.two_failing)
        self.assertEqual(proc.returncode, 1, proc.stdout)
        failures = proc.stdout[proc.stdout.index("FAIL: "):]
        self.assertLess(failures.rindex("tests.test_orders"), failures.index("tests.test_returns"))
        for shown in ("the total is wrong", "the refund is wrong"):
            self.assertIn(shown, failures)
        self.assertRegex(failures.splitlines()[-1], r"^Ran 6 tests in ")

    def test_two_checkouts_tested_at_once_each_get_their_own_result(self):
        passing, failing = start(self.passing), start(self.failing)
        passing_output, failing_output = passing.communicate()[0], failing.communicate()[0]
        self.assertEqual((passing.returncode, failing.returncode), (0, 1), passing_output + failing_output)
        self.assertNotIn("the total is wrong", passing_output)
        self.assertIn("the total is wrong", failing_output)

    def assert_nothing_is_left_after(self, how):
        pids = os.path.join(self.never_ending, "pids")
        runner = start(self.never_ending)
        wait_until(lambda: os.path.exists(pids), "the test never started")
        with open(pids) as handle:
            started = [int(pid) for pid in handle.read().split()]
        os.remove(pids)
        runner.send_signal(how)
        runner.communicate()
        wait_until(lambda: not any(map(is_running, started)), "still running: %s" % started)

    def test_an_interrupted_run_leaves_no_test_process_behind(self):
        self.assert_nothing_is_left_after(signal.SIGINT)

    def test_a_killed_run_leaves_no_test_process_behind(self):
        self.assert_nothing_is_left_after(signal.SIGKILL)

    def test_a_scoped_run_runs_only_the_changed_test_file_and_says_so(self):
        env = dict(os.environ, PYTHONPATH=os.path.join(self.scoped, "plugin", "scripts"))
        proc = run(self.scoped, "--changed", "tests/test_orders.py", "tests/test_deleted.py", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("Running 1 of 3 test files: ", proc.stdout)
        self.assertRegex(proc.stdout.splitlines()[-1], r"^Ran 3 tests in ")

    def test_a_scoped_run_times_no_test_again_because_only_the_full_run_has_limits(self):
        env = dict(os.environ, PYTHONPATH=os.path.join(self.scoped, "plugin", "scripts"))
        proc = run(self.scoped, "--changed", "tests/test_quick.py", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertRegex(proc.stdout, r"0\.06 s  tests\.test_quick\.OrderTest\.test_that_is_slow_every_time")
        self.assertNotIn("Timed again", proc.stdout)

    def heavy_run_elsewhere(self):
        """The environment of a run started by hand, the lock that another run holds, and a path for `WATCHED`."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        os.mkdir(os.path.join(folder.name, "locks"))
        lock = open(os.path.join(folder.name, "locks", "test-turn.lock"), "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        env = dict(os.environ, SUEDE_STATE_DIR=folder.name, PYTHONPATH=os.path.join(self.scoped, "plugin", "scripts"))
        del env["SUEDE_TEST_TURN"]
        return env, lock, os.path.join(folder.name, "waiting")

    def test_a_full_run_started_by_hand_waits_for_its_turn(self):
        env, lock, waiting = self.heavy_run_elsewhere()
        report = os.path.join(self.unlimited, "tests", "report.xml")
        if os.path.exists(report):
            os.remove(report)
        proc = subprocess.Popen([sys.executable, "-c", WATCHED, waiting, os.path.join(self.unlimited, "tests", "run.py")],
                                cwd=self.unlimited, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True)
        wait_until(lambda: os.path.exists(waiting), "the run did not wait")
        self.assertFalse(os.path.exists(report))
        lock.close()
        output, _ = proc.communicate()
        self.assertEqual(proc.returncode, 0, output)
        self.assertRegex(output.splitlines()[0], r"^suede: waited \d+ s for other test runs, then got the turn$")
        self.assertRegex(output.splitlines()[-1], r"^Ran 3 tests in ")

    def test_a_scoped_run_started_by_hand_does_not_wait(self):
        env, _lock, _waiting = self.heavy_run_elsewhere()
        proc = run(self.scoped, "--changed", "tests/test_orders.py", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertNotIn("waited", proc.stdout)

    def test_listing_another_checkout_names_its_tests_and_runs_none(self):
        proc = run(self.passing, "--list", self.failing)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertEqual(sorted(proc.stdout.splitlines()), [
            "tests.test_orders.BasketTest.test_adding",
            "tests.test_orders.OrderTest.test_each_line",
            "tests.test_orders.OrderTest.test_the_discount",
            "tests.test_orders.OrderTest.test_the_total",
        ])


if __name__ == "__main__":
    unittest.main()
