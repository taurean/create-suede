"""How CI on GitHub shares this repository's own tests between two jobs, from its workflow file and suede.json."""
import json
import os
import re
import subprocess
import tempfile
import unittest

from suede import gate, host, lib
from tests import fake_github
from tests.test_increments import ci_check

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Stands in for `pnpm` and `python3`: notes how it was called, and fails when there is a file `<its name>-fails`.
RUNNER = """#!/bin/sh
echo "${0##*/} $*" >> calls
[ ! -e "${0##*/}-fails" ]
"""
BOTH = ["pnpm test", "python3 tests/run.py"]


def read(*path):
    return lib.read_if_there(os.path.join(ROOT, *path))


def contract():
    return json.loads(read("suede.json"))


def jobs():
    """The lines of each job of `suede-ci`, by its name."""
    found = {}
    for line in read(".github", "workflows", "suede-ci.yml").split("\njobs:\n")[1].splitlines():
        name = re.fullmatch(r"  (\S+):", line)
        if name:
            found[name.group(1)] = []
        else:
            found[list(found)[-1]].append(line)
    return found


def keys_of(job):
    return [line.split(":")[0].strip() for line in job if re.match(r"    \w", line)]


def javascript_step():
    """What the step `JavaScript tests` runs, and how many minutes it may take."""
    step = "\n".join(jobs()["javascript"]).split("- name: JavaScript tests\n")[1]
    return re.search(r"^ +run: (.+)$", step, re.M).group(1), int(re.search(r"timeout-minutes: (\d+)", step).group(1))


def environment_of_checks():
    """What the job `checks` sets for all of its steps."""
    variables = "\n".join(jobs()["checks"]).split("\n    env:\n")[1].split("\n    steps:")[0]
    return dict(re.findall(r"^      (\w+): (.+)$", variables, re.M))


class TwoJobsTest(unittest.TestCase):
    """`checks` leaves the JavaScript tests out, so `javascript` must run them in every run, and its failure count."""

    def test_neither_job_waits_for_the_other_and_neither_can_be_skipped_or_fail_quietly(self):
        found = jobs()
        self.assertEqual(sorted(found), ["checks", "javascript"])
        self.assertEqual(keys_of(found["checks"]), ["runs-on", "timeout-minutes", "env", "steps"])
        self.assertEqual(keys_of(found["javascript"]), ["runs-on", "timeout-minutes", "steps"])
        for name, lines in found.items():
            for line in lines:
                self.assertNotRegex(line, r"^[ -]*(if|needs|continue-on-error):", name)

    def test_the_javascript_step_may_take_no_longer_than_the_limit_for_the_full_run(self):
        self.assertLessEqual(javascript_step()[1] * 60, contract()["budgets"]["test_all_seconds"])

    def test_only_the_job_checks_leaves_the_javascript_tests_out(self):
        (variable,) = environment_of_checks()
        self.assertIn(variable, contract()["commands"]["test_all"])
        self.assertEqual(read(".github", "workflows", "suede-ci.yml").count(variable), 1)
        for path in ((".tangled", "workflows", "suede-ci.yml"), (".github", "workflows", "ci.yml"),
                     (".suede", "setup.sh"), (".suede", "checks.py")):
            self.assertNotIn(variable, read(*path))


class HalvesTest(unittest.TestCase):
    """The test commands themselves, in a folder where both programs only note that they were started."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = scratch.name
        for name in ("pnpm", "python3"):
            with open(self.path(name), "w") as handle:
                handle.write(RUNNER)
            os.chmod(self.path(name), 0o755)

    def path(self, name):
        return os.path.join(self.folder, name)

    def run_command(self, command, failing=None, **variables):
        """Whether the command passed, and what it started. It sees only `variables`, as this test may itself run in the
        job `checks`."""
        for name in ("pnpm-fails", "python3-fails", "calls"):
            if os.path.exists(self.path(name)):
                os.remove(self.path(name))
        if failing:
            open(self.path(failing + "-fails"), "w").close()
        code = subprocess.run(command, shell=True, cwd=self.folder,
                              env=dict(variables, PATH=self.folder + ":/usr/bin:/bin")).returncode
        return code == 0, (lib.read_if_there(self.path("calls")) or "").splitlines()

    def test_everywhere_else_test_all_runs_both_halves_and_fails_when_either_does(self):
        test_all = contract()["commands"]["test_all"]
        self.assertEqual(self.run_command(test_all), (True, BOTH))
        self.assertEqual(self.run_command(test_all, failing="python3"), (False, BOTH))
        self.assertFalse(self.run_command(test_all, failing="pnpm")[0])

    def test_in_the_job_checks_test_all_runs_the_python_half_alone_and_still_fails_with_it(self):
        test_all, variables = contract()["commands"]["test_all"], environment_of_checks()
        self.assertEqual(self.run_command(test_all, **variables), (True, BOTH[1:]))
        self.assertEqual(self.run_command(test_all, failing="python3", **variables), (False, BOTH[1:]))

    def test_the_javascript_job_runs_the_other_half_and_fails_with_it(self):
        command, _ = javascript_step()
        self.assertEqual(self.run_command(command), (True, BOTH[:1]))
        self.assertEqual(self.run_command(command, failing="pnpm"), (False, BOTH[:1]))


class GateTest(unittest.TestCase):
    def test_one_job_that_failed_was_cancelled_or_still_runs_holds_the_merge(self):
        reviewed = gate.Standing("pass", "abc123", 0)
        for bucket in ("pass", "fail", "cancel", "pending"):
            for held in ("checks", "javascript"):
                with self.subTest(job=held, bucket=bucket):
                    rows = [ci_check(name, bucket if name == held else "pass") for name in ("checks", "javascript")]
                    with fake_github.says(rows):
                        found = [check.bucket for check in host.checks(".", host.PullRequest(7, "#7"))]
                    blockers = gate.merge_blockers({"state": "OPEN", "isDraft": False}, found, reviewed, reviewed)
                    how = "1 pending, 0 not passing" if bucket == "pending" else "0 pending, 1 not passing"
                    self.assertEqual(blockers, [] if bucket == "pass" else ["CI is not green (%s)" % how])


if __name__ == "__main__":
    unittest.main()
