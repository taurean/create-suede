"""The summary lines of test runners in what a run of CI printed, to quote as they are."""
import re
from typing import List

# Each is a whole line, so that text which only mentions tests is not taken for one. What is quoted is the group.
FORMS = tuple(re.compile(form) for form in (
    r"\s*(Tests  \d+ [a-z ]+(?: \| \d+ [a-z ]+)* \(\d+\))",  # Vitest
    r"(Ran \d+ tests? in [\d.]+ ?s)",  # unittest, and tests/run.py of Suede
    r"=* ?((?:\d+ failed, )?\d+ passed(?:, \d+ [a-z ]+)* in [\d.]+s(?: \(.+\))?) ?=*",  # pytest
    r"\S+\s+(Test run with \d+ tests? .+)",  # Swift Testing
))
# XCTest prints the line for each suite, and then for all of them.
XCTEST_TOTAL, XCTEST = "Test Suite 'All tests'", re.compile(r"\s*(Executed \d+ tests?, .+)")


def in_lines(lines: List[str]) -> List[str]:
    found = []
    for before, line in zip([""] + lines, lines):
        forms = FORMS + (XCTEST,) if before.startswith(XCTEST_TOTAL) else FORMS
        found += [match.group(1) for match in (form.fullmatch(line) for form in forms) if match]
    return found
