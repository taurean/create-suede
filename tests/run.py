"""Runs the test suite or the part of it that a change can affect, or lists the tests of another checkout.

`python3 tests/run.py` runs every test, one process per test file and as many at once as there are cores, and
writes one JUnit report to tests/report.xml. It waits for the machine's turn first, as `policy/tests.md` explains.
`python3 tests/run.py --changed <files>` runs only the test files that a change to those files can affect.
`python3 tests/run.py --list <tree>` prints the name of every test in that checkout.
"""
import argparse
import concurrent.futures
import glob
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(ROOT, "tests", "report.xml")
SLOWEST_SHOWN = 10
# The slower of CI's machines has put 47 tests over the limits with both its cores busy. With more than this, timing
# them again one after the other would take too long.
TIMED_AGAIN_AT_MOST = 60
# The hooks show 40 lines, and another file's failure must fit beside a crash.
CRASH_LINES_SHOWN = 15
# Suede does not use the program `tangled`. This one is first on PATH, notes how it was called, and fails.
NO_TANGLED = """#!/bin/sh
echo "tangled $*" >>"$0.calls"
exit 1
"""


class TimedResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.timings = {}
        self.slow = {}

    def startTest(self, test):
        super().startTest(test)
        self.started = time.perf_counter()

    def stopTest(self, test):
        self.timings[test.id()] = time.perf_counter() - self.started
        because = getattr(getattr(test, test._testMethodName), "slow_because", None)
        if because:
            self.slow[test.id()] = because
        super().stopTest(test)
        print(".", end="", flush=True)

    def problems(self):
        passed = [(test, "passed, but is marked expectedFailure\n") for test in self.unexpectedSuccesses]
        return self.failures + self.errors + passed


def discover(tree, pattern="test*.py"):
    """The tests in the files of the checkout at `tree` that match `pattern`, and the errors of those that did not
    import."""
    # Running this file put its own folder first on the path, ahead of the `tests` package in `tree`.
    sys.path[0] = tree
    loader = unittest.TestLoader()
    return loader.discover(os.path.join(tree, "tests"), pattern, tree), loader.errors


def tests_in(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from tests_in(item)
        else:
            yield item


def list_tests(tree):
    suite, errors = discover(tree)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("\n".join(test.id() for test in tests_in(suite)))
    return 0


def outcome(result):
    """What the run as a whole needs to know of one file's `result`, as JSON can hold it."""
    return {
        "timings": result.timings,
        "slow": result.slow,
        "skipped": {test.id(): reason for test, reason in result.skipped},
        "failed": sorted({getattr(test, "test_case", test).id() for test, _ in result.problems()}),
        "problems": [(test.id(), traceback) for test, traceback in result.problems()],
    }


def end_with(parent):
    """Kills this process and everything it started once the run that started it has ended, however that ended: nobody
    writes to the pipe `parent`, so reading it returns only when the run's end of it is closed."""
    os.read(parent, 1)
    os.killpg(0, signal.SIGKILL)


def run_one_file(name, outcome_path, parent, *only):
    """Runs the tests of one file, or those named in `only`, and writes their outcome to `outcome_path`."""
    threading.Thread(target=end_with, args=(int(parent),), daemon=True).start()
    suite, _ = discover(ROOT, name)
    result = TimedResult()
    unittest.TestSuite(test for test in tests_in(suite) if not only or test.id() in only).run(result)
    with open(outcome_path, "w") as handle:
        json.dump(outcome(result), handle)


def outcome_of(name, only, folder, parent):
    """Runs the test file `name`, or its tests named in `only`, in a process of its own, whose temporary folder is
    inside `folder`."""
    temporary, programs = os.path.join(folder, name), os.path.join(folder, name + ".programs")
    os.mkdir(temporary)
    os.mkdir(programs)
    trap = os.path.join(programs, "tangled")
    with open(trap, "w") as handle:
        handle.write(NO_TANGLED)
    os.chmod(trap, 0o755)
    outcome_path = temporary + ".json"
    command = [sys.executable, os.path.abspath(__file__), "--one-file", name, outcome_path, str(parent)] + only
    env = dict(os.environ, TMPDIR=temporary, PATH=programs + os.pathsep + os.environ["PATH"])
    proc = subprocess.run(command, cwd=ROOT, env=env, pass_fds=[parent],
                          start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True, errors="replace")
    print(proc.stdout, end="", flush=True)
    path = "tests/" + name
    if proc.returncode == 0 and os.path.exists(outcome_path):
        with open(outcome_path) as handle:
            found = json.load(handle)
    else:
        ending = "\n".join(proc.stdout.splitlines()[-CRASH_LINES_SHOWN:])
        found = {"failed": [path], "problems": [
            (path, "its process ended with exit code %d before it gave a result; its output ended with:\n%s\n"
             % (proc.returncode, ending))]}
    if os.path.exists(trap + ".calls"):
        with open(trap + ".calls") as handle:
            found["failed"].append(path)
            found["problems"].append(
                (path, "it started the program `tangled`, which Suede does not use:\n" + handle.read()))
    return found


def run_files(files, at_once):
    """The merged outcome of the test files in `files`, which maps each file name to the tests to run in it: all of
    them when it names none. No more than `at_once` files run at the same time."""
    # The largest file is usually the slowest, and one that started last would keep the run waiting for it alone.
    largest_first = sorted(files, key=lambda name: -os.path.getsize(os.path.join(ROOT, "tests", name)))
    parent, held_open = os.pipe()
    with tempfile.TemporaryDirectory(prefix="suede-test-run-") as folder, \
            concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        try:
            runs = {name: pool.submit(outcome_of, name, files[name], folder, parent) for name in largest_first}
            return merged([runs[name].result() for name in files])
        finally:
            os.close(held_open)
            pool.shutdown(cancel_futures=True)
            os.close(parent)


def merged(outcomes):
    whole = {"timings": {}, "slow": {}, "skipped": {}, "failed": [], "problems": []}
    for one in outcomes:
        for key, found in one.items():
            if isinstance(found, dict):
                whole[key].update(found)
            else:
                whole[key].extend(found)
    return whole


def over_the_limits(timings, slow):
    """The tests that break a limit in suede.json: each one over `test_seconds`, and all those marked slow when together
    they are over `slow_tests_seconds`."""
    with open(os.path.join(ROOT, "suede.json")) as handle:
        budgets = json.load(handle)["budgets"]
    over = []
    if "test_seconds" in budgets:
        over += [name for name, taken in timings.items() if name not in slow and taken > budgets["test_seconds"]]
    if "slow_tests_seconds" in budgets and sum(timings[name] for name in slow) > budgets["slow_tests_seconds"]:
        over += slow
    return over


def time_again(whole):
    """Runs the tests that break a limit once more, one file at a time, and keeps the faster time. The files running
    beside a test slow it down, and a CI machine sometimes stalls for a few tenths of a second, so only a test that is
    over the limit twice is slow. Returns both times of each test that was run again."""
    timings = whole["timings"]
    over = [name for name in over_the_limits(timings, whole["slow"]) if name not in whole["skipped"]]
    if len(over) > TIMED_AGAIN_AT_MOST:
        return {}
    files = {}
    for name in over:
        files.setdefault(name.split(".")[1] + ".py", []).append(name)
    again = run_files(files, at_once=1)
    whole["failed"] += again["failed"]
    whole["problems"] += again["problems"]
    both = {name: (timings[name], taken) for name, taken in again["timings"].items()}
    timings.update({name: min(times) for name, times in both.items()})
    return both


def write_report(whole, seconds):
    timings = whole["timings"]
    report = ElementTree.Element("testsuite", name="tests", tests=str(len(timings)), time="%.3f" % seconds)
    for name, taken in timings.items():
        classname, _, method = name.rpartition(".")
        case = ElementTree.SubElement(report, "testcase", classname=classname, name=method, time="%.3f" % taken)
        if name in whole["slow"]:
            ElementTree.SubElement(ElementTree.SubElement(case, "properties"), "property", name="slow", value="true")
        if name in whole["failed"]:
            ElementTree.SubElement(case, "failure")
        if name in whole["skipped"]:
            ElementTree.SubElement(case, "skipped", message=whole["skipped"][name])
    # A class or module whose setup failed, or a file whose process ended, has no test of its own to carry the failure.
    for name in sorted(set(whole["failed"]) - set(timings)):
        ElementTree.SubElement(ElementTree.SubElement(report, "testcase", classname="", name=name), "failure")
    ElementTree.ElementTree(report).write(REPORT, encoding="utf-8", xml_declaration=True)


def print_summary(whole, timed_again, seconds):
    """Failures come last, because the hooks show only the end of the output."""
    timings = whole["timings"]
    print("\n\nSlowest tests:")
    for name, taken in sorted(timings.items(), key=lambda timing: -timing[1])[:SLOWEST_SHOWN]:
        print("%7.2f s  %s" % (taken, name))
    for name, (first, second) in timed_again.items():
        print("Timed again: %.2f s, then %.2f s  %s" % (first, second, name))
    slow = [(name, taken) for name, taken in timings.items() if name in whole["slow"]]
    print("Tests marked slow: %d, together %.2f s" % (len(slow), sum(taken for _, taken in slow)))
    for name, taken in slow:
        print("%7.2f s  %s: %s" % (taken, name, whole["slow"][name]))
    print("Skipped tests: %d" % len(whole["skipped"]))
    for name, reason in whole["skipped"].items():
        print("  %s: %s" % (name, reason))
    print("Cores: %d" % os.cpu_count())
    for name, traceback in whole["problems"]:
        print("\nFAIL: %s\n%s" % (name, traceback))
    print("Ran %d tests in %.1f s" % (len(timings), seconds))


def affected_by(changed):
    """The names of the test files that the files `changed`, as paths from the top of the checkout, can affect."""
    sys.path[0] = ROOT
    from tests import scope  # importing the package changes the environment, so a full run leaves that to each file
    chosen = scope.affected(ROOT, changed)
    print("Running %d of %d test files: %s" % (len(chosen.files), len(scope.test_files(ROOT)), chosen.because))
    return [os.path.basename(path) for path in chosen.files]


def run_tests(changed):
    """Runs every test file, or those that the files `changed` can affect. The limits are for the full run, so only
    that one times a test again."""
    started = time.perf_counter()
    names = affected_by(changed) if changed else sorted(
        map(os.path.basename, glob.glob(os.path.join(ROOT, "tests", "test*.py"))))
    with tempfile.TemporaryDirectory(prefix="suede-test-built-") as shared:
        os.environ["SUEDE_TEST_BUILT"] = os.path.realpath(shared)  # for `copies.py`
        whole = run_files({name: [] for name in names}, at_once=os.cpu_count())
        timed_again = {} if changed or whole["problems"] else time_again(whole)
    seconds = time.perf_counter() - started
    write_report(whole, seconds)
    print_summary(whole, timed_again, seconds)
    return 1 if whole["problems"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", metavar="<tree>", help="print the test names of the checkout at <tree>, running none")
    parser.add_argument("--one-file", nargs="+", help=argparse.SUPPRESS)
    parser.add_argument("--changed", metavar="<file>", nargs="+", help="run only the test files these can affect")
    args = parser.parse_args()
    if args.one_file:
        sys.exit(run_one_file(*args.one_file))
    if args.list:
        sys.exit(list_tests(os.path.abspath(args.list)))
    if args.changed:
        sys.exit(run_tests(args.changed))
    sys.dont_write_bytecode = True
    sys.path.append(os.path.join(ROOT, "plugin", "scripts"))
    from suede import turn
    with turn.taken(turn.WAIT_SECONDS):
        sys.exit(run_tests(None))
