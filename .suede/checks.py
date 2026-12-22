"""Checks shared by hooks, the suede CLI, and CI.

Standalone on purpose: `suede init` copies this file into a project as `.suede/checks.py`
so CI and cloud sessions run the same checks without access to suede-home.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ElementTree
from typing import Dict, List, NamedTuple, Optional

MARKER = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
MARKER_IGNORE_DEFAULT = ["*.md", "*.lock", "*.snap", ".suede/checks.py"]
DETAILS = re.compile(r"<details>.*?</details>", re.S | re.I)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
PR_SECTIONS = ["What", "Ask", "Verified"]
PR_VISIBLE_LINES = 25
COMMENT_VISIBLE_LINES = 12
TIME_LIMITS = ("test_all_seconds", "test_seconds", "slow_tests_seconds")
LIMITS_READ_FROM_REPORT = ("min_tests", "test_seconds", "slow_tests_seconds")
SLOWEST_SHOWN = 10
# Tangled answers this without a login, for a public repository.
TANGLED_PULL_REQUEST = "https://api.tangled.org/xrpc/org.tangled.track.getTicketView?uri="


def glob_regex(pattern: str) -> "re.Pattern":
    out, index = "", 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out, index = out + "(?:.*/)?", index + 3
        elif pattern.startswith("**", index):
            out, index = out + ".*", index + 2
        elif pattern[index] == "*":
            out, index = out + "[^/]*", index + 1
        elif pattern[index] == "?":
            out, index = out + "[^/]", index + 1
        else:
            out, index = out + re.escape(pattern[index]), index + 1
    return re.compile("^%s$" % out)


def glob_match(path: str, patterns: List[str]) -> bool:
    """Gitignore-style: a pattern without a slash matches the file name at any depth."""
    for pattern in patterns:
        target = path if "/" in pattern else os.path.basename(path)
        if glob_regex(pattern).match(target):
            return True
    return False


def find_markers(lines: List[str]) -> List[str]:
    return [line.strip()[:120] for line in lines if MARKER.search(line)]


def sh(args: List[str], cwd: str) -> str:
    proc = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
    return proc.stdout


def merge_base(root: str, base: str) -> str:
    return sh(["git", "merge-base", base, "HEAD"], root).strip() or base


def marker_violations(root: str, base: str, ignore: Optional[List[str]] = None) -> List[str]:
    ignore = MARKER_IGNORE_DEFAULT + (ignore or [])
    violations, current = [], None
    for line in sh(["git", "diff", "--unified=0", merge_base(root, base)], root).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("+") and current and not glob_match(current, ignore) and MARKER.search(line):
            violations.append("%s: %s" % (current, line[1:].strip()[:120]))
    for path in sh(["git", "ls-files", "--others", "--exclude-standard"], root).splitlines():
        if glob_match(path, ignore):
            continue
        try:
            with open(os.path.join(root, path), errors="replace") as handle:
                violations += ["%s: %s" % (path, hit) for hit in find_markers(handle.read().splitlines())]
        except OSError:
            continue
    return violations


def visible_lines(body: str) -> List[str]:
    stripped = HTML_COMMENT.sub("", DETAILS.sub("", body))
    return [line for line in stripped.splitlines() if line.strip()]


def pr_sections(body: str) -> Dict[str, str]:
    """The visible text under each `## ` heading."""
    visible = "\n".join(visible_lines(body))
    headings = [heading.strip() for heading in re.findall(r"^## (.*)$", visible, flags=re.M)]
    return dict(zip(headings, re.split(r"^## .*$", visible, flags=re.M)[1:]))


def lint_pr_body(body: str) -> List[str]:
    problems = []
    visible = visible_lines(body)
    headings = [line[3:].strip() for line in visible if line.startswith("## ")]
    if headings != PR_SECTIONS:
        problems.append("visible sections must be exactly `## What`, `## Ask`, `## Verified`, in that order "
                        "(found: %s)" % (", ".join(headings) or "none"))
    else:
        for name, text in pr_sections(body).items():
            if not text.strip():
                problems.append("`## %s` is empty (write `None` under Ask if nothing is needed)" % name)
    if len(visible) > PR_VISIBLE_LINES:
        problems.append("%d visible lines; the limit is %d. Move detail into "
                        "<details><summary>Agent context</summary>" % (len(visible), PR_VISIBLE_LINES))
    for block in DETAILS.findall(body):
        if "<summary>Agent context</summary>" not in block:
            problems.append("collapsed blocks must start with <summary>Agent context</summary>")
    return problems


def lint_comment_body(body: str) -> List[str]:
    visible = visible_lines(body)
    if len(visible) > COMMENT_VISIBLE_LINES:
        return ["%d visible lines; the limit is %d. Move detail into "
                "<details><summary>Agent context</summary>" % (len(visible), COMMENT_VISIBLE_LINES)]
    return []


class TestTime(NamedTuple):
    name: str
    seconds: float
    slow: bool


def read_report(path: str) -> List[TestTime]:
    """The tests in a JUnit report. A test is slow when it has the property `slow` with the value `true`."""
    return [TestTime("%s.%s" % (case.get("classname"), case.get("name")), float(case.get("time")),
                     case.find("properties/property[@name='slow'][@value='true']") is not None)
            for case in ElementTree.parse(path).iter("testcase")]


def slowest(tests: List[TestTime]) -> str:
    by_time = sorted(tests, key=lambda test: -test.seconds)[:SLOWEST_SHOWN]
    return "".join("\n  %.2f s  %s" % (test.seconds, test.name) for test in by_time)


def budget_failures(root: str, budgets: dict, command: str, seconds: float) -> List[str]:
    """What broke the project's limits in a test run that passed and took `seconds`."""
    failures, tests = [], []
    if "report" in budgets:
        report = budgets["report"]
        try:
            tests = read_report(os.path.join(root, report))
        except FileNotFoundError:
            return ["`%s` passed but wrote no report at %s (budgets.report)" % (command, report)]
        except (ElementTree.ParseError, TypeError, ValueError) as error:
            return ["%s is not a JUnit report with a time for each test (budgets.report): %s" % (report, error)]
    else:
        unread = [key for key in LIMITS_READ_FROM_REPORT if key in budgets]
        if unread:
            return ["budgets in suede.json sets %s but no `report` to read it from" % ", ".join(unread)]
    if "test_all_seconds" in budgets and seconds > budgets["test_all_seconds"]:
        failures.append("`%s` took %.2f s; the limit is %s s (test_all_seconds)%s" % (
            command, seconds, budgets["test_all_seconds"], "\n  Slowest tests:" + slowest(tests) if tests else ""))
    if "min_tests" in budgets and len(tests) < budgets["min_tests"]:
        failures.append("%s has %d tests; the minimum is %d (min_tests)" % (report, len(tests), budgets["min_tests"]))
    if "test_seconds" in budgets:
        over = [test for test in tests if not test.slow and test.seconds > budgets["test_seconds"]]
        if over:
            failures.append("%d tests not marked slow took too long; the limit is %s s (test_seconds)%s" % (
                len(over), budgets["test_seconds"], slowest(over)))
    if "slow_tests_seconds" in budgets:
        marked = [test for test in tests if test.slow]
        total = sum(test.seconds for test in marked)
        if total > budgets["slow_tests_seconds"]:
            failures.append("the tests marked slow took %.2f s together; the limit is %s s (slow_tests_seconds)%s" % (
                total, budgets["slow_tests_seconds"], slowest(marked)))
    return failures


def raised_limits(old: dict, new: dict) -> List[str]:
    """One line per limit that `new` loosens or drops, as `## Ask` must state it."""
    raised = []
    for key in TIME_LIMITS + ("min_tests",):
        if key not in old:
            continue
        if key not in new:
            raised.append("Raises limit: %s %s -> none" % (key, old[key]))
        elif new[key] < old[key] if key == "min_tests" else new[key] > old[key]:
            raised.append("Raises limit: %s %s -> %s" % (key, old[key], new[key]))
    return raised


def unasked_raises(root: str, base: str, contract: dict, body: str) -> List[str]:
    on_base = sh(["git", "show", merge_base(root, base) + ":suede.json"], root)
    old = json.loads(on_base).get("budgets", {}) if on_base else {}
    ask = pr_sections(body).get("Ask", "")
    return ["a limit in suede.json is looser than on %s; `## Ask` must have `%s`" % (base, line)
            for line in raised_limits(old, contract.get("budgets", {}))
            if not re.search(re.escape(line) + r"(?!\.?\w)", ask)]


def test_names(command: str, root: str, tree: str) -> Optional[List[str]]:
    """The names `command` prints for the checkout at `tree`, or None when it fails."""
    proc = subprocess.run(command.replace("{tree}", shlex.quote(tree)), cwd=root, shell=True, stdout=subprocess.PIPE,
                          universal_newlines=True)
    return proc.stdout.splitlines() if proc.returncode == 0 else None


def names_at_merge_base(command: str, root: str, base: str) -> Optional[List[str]]:
    with tempfile.TemporaryDirectory(prefix="suede-merge-base-") as folder:
        tree = os.path.join(folder, "tree")
        subprocess.run(["git", "clone", "--quiet", "--shared", "--no-checkout", root, tree], check=True)
        subprocess.run(["git", "checkout", "--quiet", "--detach", merge_base(root, base)], cwd=tree, check=True)
        return test_names(command, root, tree)


def print_removed_tests(command: str, root: str, base: str) -> List[str]:
    """Prints the tests that the merge base has and this checkout does not; returns what failed."""
    branch = base.split("/", 1)[1]
    current = test_names(command, root, root)
    if current is None:
        return ["`%s` failed (list_tests)" % command]
    before = names_at_merge_base(command, root, base)
    if before is None:
        # A PR that repairs the tests on main must still pass.
        print("Removed tests are unknown: `%s` failed on %s" % (command, branch))
        return []
    removed = sorted(set(before) - set(current))
    if removed:
        print("Tests removed since %s:\n  %s" % (branch, "\n  ".join(removed)))
    return []


class Unread(Exception):
    """CI runs for a pull request whose description cannot be read."""


def pr_body() -> Optional[str]:
    """The description of the pull request that CI runs for, or None when it runs for none."""
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path and os.path.isfile(event_path):
        with open(event_path) as handle:
            pull_request = json.load(handle).get("pull_request")
        return (pull_request.get("body") or "") if pull_request else None
    if os.environ.get("TANGLED_PIPELINE_KIND") != "pull_request":
        return None
    uri = os.environ.get("TANGLED_PR_AT_URI")
    if not uri:
        raise Unread("the run names no pull request in TANGLED_PR_AT_URI")
    return tangled_body(uri)


def tangled_body(uri: str) -> str:
    # Every hook of a session loads this module, and these would make each of them start a quarter slower.
    import urllib.parse
    import urllib.request
    try:
        with urllib.request.urlopen(TANGLED_PULL_REQUEST + urllib.parse.quote(uri, safe=""), timeout=30) as answer:
            ticket = json.load(answer)
    except (OSError, ValueError) as error:
        raise Unread("%s could not be read from Tangled: %s" % (uri, error))
    if "targetBranch" not in ticket:
        raise Unread("Tangled's answer about %s is not a pull request" % uri)
    # Tangled leaves out an empty one.
    return ticket.get("body", {}).get("text", "")


def ci(root: str) -> int:
    with open(os.path.join(root, "suede.json")) as handle:
        contract = json.load(handle)
    budgets = contract.get("budgets", {})
    failures = []
    base = "origin/" + (contract.get("protected_branches") or ["main"])[0]
    violations = marker_violations(root, base, contract.get("marker_ignore"))
    if violations:
        failures.append("stub or hack markers added:\n  " + "\n  ".join(violations))
    try:
        body = pr_body()
        problems = [] if body is None else lint_pr_body(body) + unasked_raises(root, base, contract, body)
    except Unread as unread:
        problems = [str(unread)]
    if problems:
        failures.append("PR description:\n  " + "\n  ".join(problems))
    commands = contract.get("commands") or {}
    if "report" in budgets and os.path.exists(os.path.join(root, budgets["report"])):
        os.remove(os.path.join(root, budgets["report"]))
    for name in ("lint_all", "test_all", "build"):
        command = commands.get(name)
        if not command:
            continue
        started = time.monotonic()
        code = subprocess.run(command, cwd=root, shell=True).returncode
        seconds = time.monotonic() - started
        if code != 0:
            failures.append("`%s` failed (%s)" % (command, name))
        elif name == "test_all":
            failures += budget_failures(root, budgets, command, seconds)
            if commands.get("list_tests"):
                failures += print_removed_tests(commands["list_tests"], root, base)
    for failure in failures:
        print("FAIL: " + failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["ci"]:
        sys.exit(ci(os.getcwd()))
    sys.exit("usage: checks.py ci")
