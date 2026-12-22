import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.test_checks_and_gate import GOOD_BODY, ROOT

CHECKS = os.path.join(ROOT, "plugin", "scripts", "suede", "checks.py")

# A project whose test command copies a JUnit report it was given, and lists its tests from a file.
COMMANDS = {"test_all": "sh test.sh"}
LISTED = dict(COMMANDS, list_tests="cat {tree}/names.txt")
LIMITS = {"test_all_seconds": 30, "min_tests": 3, "report": "out/report.xml"}


def testcase(name, seconds, slow=False):
    mark = '<properties><property name="slow" value="true"/></properties>' if slow else ""
    return '<testcase classname="shop.CartTest" name="%s" time="%s">%s</testcase>' % (name, seconds, mark)


REPORT = "<testsuites><testsuite>%s</testsuite></testsuites>" % "".join(
    [testcase("test_add", 0.02), testcase("test_remove", 0.4), testcase("test_checkout", 2.5, slow=True)])


class BudgetsTest(unittest.TestCase):
    """One project on a task branch; `base` is its suede.json on main and `contract` the one on the branch."""

    base = {"project": "shop", "commands": LISTED, "budgets": LIMITS}

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = os.path.realpath(tmp.name)
        cls.git("init", "--quiet", "--initial-branch=main")
        cls.write(".gitignore", "out/\n")
        cls.write("names.txt", "test_add\ntest_remove\ntest_checkout\n")
        cls.write("test.sh", "exit 0\n")
        cls.write("suede.json", json.dumps(cls.base))
        cls.git("add", "-A")
        cls.git("commit", "--quiet", "-m", "first")
        cls.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def setUp(self):
        self.git("checkout", "--quiet", "--", ".")
        shutil.rmtree(os.path.join(self.root, "out"), ignore_errors=True)
        self.write("out/given.xml", REPORT)
        self.write("test.sh", "cp out/given.xml out/report.xml\n")

    @classmethod
    def git(cls, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), cwd=cls.root,
                       check=True)

    @classmethod
    def write(cls, path, text):
        os.makedirs(os.path.dirname(os.path.join(cls.root, path)), exist_ok=True)
        with open(os.path.join(cls.root, path), "w") as handle:
            handle.write(text)

    def ci(self, budgets=LIMITS, commands=COMMANDS, body=None, **more):
        """Runs `checks.py ci` on the branch, for a PR with `body` when there is one."""
        contract = {"project": "shop", "commands": commands}
        if budgets is not None:
            contract["budgets"] = budgets
        self.write("suede.json", json.dumps(contract))
        env = dict({name: value for name, value in os.environ.items() if name != "GITHUB_EVENT_PATH"}, **more)
        if body is not None:
            self.write("out/event.json", json.dumps({"pull_request": {"body": body}}))
            env["GITHUB_EVENT_PATH"] = os.path.join(self.root, "out", "event.json")
        return subprocess.run([sys.executable, CHECKS, "ci"], cwd=self.root, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    def assert_passes(self, proc):
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))

    def assert_fails(self, proc, *shown):
        self.assertEqual(proc.returncode, 1, proc.stderr)
        for text in shown:
            self.assertIn(text, proc.stderr)
        self.assertEqual(proc.stderr.count("FAIL: "), 1, proc.stderr)


class LimitsTest(BudgetsTest):
    def test_a_suite_within_its_limits_passes(self):
        self.assert_passes(self.ci(dict(LIMITS, test_seconds=0.5, slow_tests_seconds=3)))

    def test_a_suite_that_takes_too_long_fails_with_both_times_and_the_slowest_tests(self):
        self.write("test.sh", "cp out/given.xml out/report.xml; sleep 0.1\n")
        proc = self.ci(dict(LIMITS, test_all_seconds=0.05))
        self.assert_fails(proc, "the limit is 0.05 s (test_all_seconds)", "2.50 s  shop.CartTest.test_checkout")
        self.assertRegex(proc.stderr, r"`sh test.sh` took 0\.[1-9]\d* s")
        self.assertLess(proc.stderr.index("test_checkout"), proc.stderr.index("test_remove"))

    def test_one_test_fewer_than_the_minimum_fails_with_both_counts(self):
        self.assert_fails(self.ci(dict(LIMITS, min_tests=4)), "3 tests", "the minimum is 4 (min_tests)")

    def test_a_slow_test_fails_by_name_unless_it_is_marked_slow(self):
        proc = self.ci(dict(LIMITS, test_seconds=0.25))
        self.assert_fails(proc, "the limit is 0.25 s (test_seconds)", "0.40 s  shop.CartTest.test_remove")
        self.assertNotIn("test_checkout", proc.stderr)

    def test_the_tests_marked_slow_share_one_limit(self):
        proc = self.ci(dict(LIMITS, slow_tests_seconds=2))
        self.assert_fails(proc, "2.50 s", "the limit is 2 s (slow_tests_seconds)", "shop.CartTest.test_checkout")
        self.assertNotIn("test_remove", proc.stderr)

    def test_a_failing_suite_shows_that_failure_and_no_limit(self):
        self.write("test.sh", "echo the total is wrong; exit 1\n")
        proc = self.ci(dict(LIMITS, test_all_seconds=0, min_tests=99))
        self.assertIn("the total is wrong", proc.stdout)
        self.assertEqual((proc.returncode, proc.stderr), (1, "FAIL: `sh test.sh` failed (test_all)\n"))

    def test_a_run_that_writes_no_report_fails_even_when_an_old_report_is_there(self):
        self.write("test.sh", "exit 0\n")
        self.write("out/report.xml", REPORT)
        self.assert_fails(self.ci(), "out/report.xml", "no report")

    def test_a_report_that_is_not_xml_fails_and_names_the_path(self):
        self.write("out/given.xml", "Segmentation fault")
        self.assert_fails(self.ci(), "out/report.xml", "not a JUnit report")

    def test_a_report_without_a_readable_time_for_each_test_fails_and_names_the_path(self):
        for case in ('<testcase classname="shop.CartTest" name="test_add"/>', testcase("test_add", "fast")):
            with self.subTest(case):
                self.write("out/given.xml", "<testsuite>%s</testsuite>" % case)
                self.assert_fails(self.ci(), "out/report.xml", "not a JUnit report with a time for each test")

    def test_a_time_limit_alone_needs_no_report(self):
        self.write("test.sh", "exit 0\n")
        self.assert_passes(self.ci({"test_all_seconds": 30}))

    def test_a_limit_that_needs_the_report_says_so_when_none_is_set(self):
        self.assert_fails(self.ci({"min_tests": 3}), "min_tests", "`report`")

    def test_a_renamed_test_is_printed_as_removed_and_the_count_still_passes(self):
        self.write("names.txt", "test_add\ntest_take_out\ntest_checkout\n")
        proc = self.ci(commands=LISTED)
        self.assert_passes(proc)
        self.assertEqual(proc.stdout, "Tests removed since main:\n  test_remove\n")

    def test_no_removed_test_prints_nothing(self):
        proc = self.ci(commands=LISTED)
        self.assert_passes(proc)
        self.assertEqual(proc.stdout, "")

    def test_a_branch_whose_tests_cannot_be_listed_fails(self):
        os.remove(os.path.join(self.root, "names.txt"))
        proc = self.ci(commands=LISTED)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL: `cat {tree}/names.txt` failed (list_tests)", proc.stderr)

    def assert_owner_must_be_asked(self, budgets, line):
        asked = "Raises limit: " + line
        self.assert_fails(self.ci(budgets, body=GOOD_BODY), "`" + asked + "`")
        self.assert_passes(self.ci(budgets, body=GOOD_BODY.replace("Merge?", asked + ". Merge?")))
        self.assert_fails(self.ci(budgets, body=GOOD_BODY.replace("42 passed", asked)), asked)

    def test_the_owner_must_be_asked_before_a_time_limit_is_raised(self):
        self.assert_owner_must_be_asked(dict(LIMITS, test_all_seconds=45), "test_all_seconds 30 -> 45")

    def test_the_owner_must_be_asked_before_the_minimum_is_lowered(self):
        self.assert_owner_must_be_asked(dict(LIMITS, min_tests=2), "min_tests 3 -> 2")

    def test_the_owner_must_be_asked_before_a_limit_is_removed(self):
        self.assert_owner_must_be_asked({"min_tests": 3, "report": "out/report.xml"}, "test_all_seconds 30 -> none")

    def test_permission_for_a_smaller_raise_does_not_cover_a_larger_one(self):
        body = GOOD_BODY.replace("Merge?", "Raises limit: test_all_seconds 30 -> 450\n\nMerge?")
        self.assert_fails(self.ci(dict(LIMITS, test_all_seconds=45), body=body), "30 -> 45`")

    def test_removing_every_limit_needs_the_owner_too(self):
        proc = self.ci(budgets=None, body=GOOD_BODY)
        self.assert_fails(proc, "Raises limit: test_all_seconds 30 -> none", "Raises limit: min_tests 3 -> none")

    def test_a_tighter_limit_needs_no_permission(self):
        self.assert_passes(self.ci(dict(LIMITS, test_all_seconds=20, min_tests=3, test_seconds=1), body=GOOD_BODY))


class TangledTest(BudgetsTest):
    """A pull request on Tangled. A private repository has no base there, because no step can fetch it."""

    def ci(self, *args, **more):
        return super().ci(*args, TANGLED_PIPELINE_KIND="pull_request", TANGLED_PR_TARGET_BRANCH="main",
                          TANGLED_PR_AT_URI="at://did:plc:nobody/org.tangled.track.ticket/1", **more)

    def test_the_description_is_not_read_so_a_raised_limit_is_left_to_the_merge(self):
        proc = self.ci(dict(LIMITS, test_all_seconds=45))
        self.assert_passes(proc)
        self.assertEqual(proc.stdout, "")

    def test_an_added_marker_fails_where_the_base_is_there(self):
        self.write("cart.py", "total = 0  # TODO: add up\n")
        self.addCleanup(os.remove, os.path.join(self.root, "cart.py"))
        self.assert_fails(self.ci(), "stub or hack markers added", "cart.py: total = 0  # TODO: add up")

    def test_without_the_base_it_says_what_was_not_compared_and_does_the_rest(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.addCleanup(self.git, "update-ref", "refs/remotes/origin/main", "HEAD")
        proc = self.ci(commands=LISTED)
        self.assert_passes(proc)
        self.assertEqual(proc.stdout, "origin/main is not here, so nothing was compared with it: no look for added "
                                      "stub and hack markers, raised limits or removed tests\n")
        self.assert_fails(self.ci(dict(LIMITS, min_tests=4)), "the minimum is 4 (min_tests)")


class FirstLimitsTest(BudgetsTest):
    """A project that has no limits on main."""

    base = {"project": "shop", "commands": COMMANDS}

    def test_without_limits_the_output_is_the_same_as_before(self):
        self.write("test.sh", "exit 0\n")
        proc = self.ci(budgets=None, body=GOOD_BODY)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))
        self.write("test.sh", "exit 3\n")
        proc = self.ci(budgets=None, body=GOOD_BODY)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr),
                         (1, "", "FAIL: `sh test.sh` failed (test_all)\n"))

    def test_the_first_limits_need_no_permission(self):
        self.assert_passes(self.ci(body=GOOD_BODY))

    def test_a_main_whose_tests_cannot_be_listed_says_so_and_does_not_block_the_fix(self):
        self.write("suede.json", "{}")
        self.write("listed/names.txt", "test_add\n")
        proc = self.ci(commands=dict(COMMANDS, list_tests="cat {tree}/listed/names.txt"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Removed tests are unknown: `cat {tree}/listed/names.txt` failed on main", proc.stdout)
        shutil.rmtree(os.path.join(self.root, "listed"))


if __name__ == "__main__":
    unittest.main()
