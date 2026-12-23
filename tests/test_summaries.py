"""Which lines of a log are the summary of a test run. What the runners print here is copied from real runs."""
import unittest

from suede import summaries

VITEST = """
 RUN  v5.0.2 /home/runner/work/demo/demo


 Test Files  1 passed (1)
      Tests  1 passed | 1 skipped (2)
   Start at  10:45:20
   Duration  1.43s (import 46%, transform 34%, worker 14%, tests 5%)
"""
UNITTEST = """..
----------------------------------------------------------------------
Ran 2 tests in 0.000s

OK
"""
PYTEST = """collected 2 items

test_a.py ..                                                             [100%]

============================== 2 passed in 0.01s ===============================
"""
XCTEST = """Test Suite 'All tests' started at 2026-12-23 10:49:48.225.
Test Suite 'DemoTests' started at 2026-12-23 10:49:48.227.
Test Case '-[D.DemoTests testOne]' passed (0.001 seconds).
Test Suite 'DemoTests' passed at 2026-12-23 10:49:48.228.
	 Executed 1 test, with 0 failures (0 unexpected) in 0.001 (0.001) seconds
Test Suite 'All tests' passed at 2026-12-23 10:49:48.228.
	 Executed 2 tests, with 0 failures (0 unexpected) in 0.001 (0.003) seconds
"""
SWIFT_TESTING = """\U001007c8 Test run started.
\U001007c8 Suite New started.
\U0010105b Test one() passed after 0.001 seconds.
\U0010105b Suite New passed after 0.001 seconds.
\U0010105b Test run with 1 test in 1 suite passed after 0.001 seconds.
"""


class SummariesTest(unittest.TestCase):
    def assert_found(self, log, *expected):
        self.assertEqual(summaries.in_lines(log.splitlines()), list(expected))

    def test_each_runner_has_its_own_line(self):
        for log, line in ((VITEST, "Tests  1 passed | 1 skipped (2)"), (UNITTEST, "Ran 2 tests in 0.000s"),
                          (PYTEST, "2 passed in 0.01s"),
                          ("========================= 3 passed, 1 skipped in 0.01s =========================",
                           "3 passed, 1 skipped in 0.01s"),
                          ("2 passed in 0.00s", "2 passed in 0.00s"),
                          (SWIFT_TESTING, "Test run with 1 test in 1 suite passed after 0.001 seconds.")):
            with self.subTest(line=line):
                self.assert_found(log, line)

    def test_xctest_counts_all_tests_once_and_not_each_suite(self):
        self.assert_found(XCTEST, "Executed 2 tests, with 0 failures (0 unexpected) in 0.001 (0.003) seconds")

    def test_several_runs_are_found_in_their_order(self):
        self.assert_found(VITEST + "Skipped tests: 0\nRan 1200 tests in 61.3 s\n",
                          "Tests  1 passed | 1 skipped (2)", "Ran 1200 tests in 61.3 s")

    def test_a_run_of_no_tests_is_quoted_only_when_the_runner_says_so(self):
        self.assert_found("Ran 0 tests in 0.000s\n\nOK\n", "Ran 0 tests in 0.000s")
        self.assert_found("No test files found, exiting with code 0\n")

    def test_lint_and_build_output_that_mentions_tests_is_no_summary(self):
        self.assert_found("12 tests found\nTests are in src/\nchecked: 12 passed in 0.3s by the linter\n"
                          "Executed 3 tests, with 0 failures (0 unexpected) in 0.1 (0.1) seconds\n"
                          "docs: Ran 5 tests in 1.0s means that all is well\n")


if __name__ == "__main__":
    unittest.main()
