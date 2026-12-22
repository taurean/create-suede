#!/usr/bin/env python3
"""Runs the tests that the changed files, given as paths from the top of the checkout, can affect: tests/run.py for
Suede's own files, Vitest for the rest. Fails when either does."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUEDE = ("bin/", "machine/", "plugin/", "policy/", "templates/", "tests/", ".claude-plugin/", "IMPOSSIBLE.md",
         ".suede/", ".github/", ".tangled/", "suede.json")
PYTHON_TESTS = ["python3", "tests/run.py", "--changed"]
VITEST = ["node_modules/.bin/vitest", "related", "--run", "--passWithNoTests"]


def main(changed):
    suede = [path for path in changed if path.startswith(SUEDE)]
    rest = [path for path in changed if not path.startswith(SUEDE)]
    codes = [subprocess.run(command + files, cwd=ROOT).returncode
             for command, files in ((PYTHON_TESTS, suede), (VITEST, rest)) if files]
    return 1 if any(codes) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
