"""Works out which test files a change can affect, from what each file imports and which scripts it names."""
import ast
import functools
import glob
import json
import os
from typing import List, NamedTuple

from suede import checks

MODULE_FOLDERS = ("", "plugin/scripts/")
EVERY_TEST_USES = ("plugin/scripts/suede/lib.py",)


class Scope(NamedTuple):
    files: List[str]
    because: str


def test_files(tree):
    return sorted(os.path.relpath(path, tree) for path in glob.glob(os.path.join(tree, "tests", "test*.py")))


def is_test_file(path):
    return os.path.dirname(path) == "tests" and checks.glob_match(path, ["test*.py"])


def modules_imported(path, parsed):
    """The dotted names that `path` imports. `from a import b` gives a and a.b, as b may be a module."""
    package = os.path.dirname(path).replace("/", ".")
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = ".".join(filter(None, [package if node.level else "", node.module]))
            yield module
            yield from ("%s.%s" % (module, alias.name) for alias in node.names)


def uses(path, parsed):
    """The paths that the Python file at `path` imports. They need not exist, so that a file still importing a
    deleted one is found."""
    return {folder + name.replace(".", "/") + ".py"
            for name in modules_imported(path, parsed) for folder in MODULE_FOLDERS}


def starts(parsed, scripts):
    """The scripts a test may start: those whose file name is in one of its strings."""
    strings = {os.path.basename(node.value) for node in ast.walk(parsed)
               if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    return {path for path in scripts if os.path.basename(path) in strings}


@functools.lru_cache(maxsize=None)
def graph(tree):
    """The files that each Python file of the checkout at `tree` uses."""
    scripts = ["bin/suede"] + [
        os.path.relpath(path, tree)
        for path in glob.glob(os.path.join(tree, "plugin", "scripts", "**", "*.py"), recursive=True)]
    used_by_each = {}
    for path in scripts + test_files(tree):
        with open(os.path.join(tree, path)) as handle:
            parsed = ast.parse(handle.read())
        used_by_each[path] = uses(path, parsed) | (starts(parsed, scripts) if is_test_file(path) else set())
    return used_by_each


def reached(start, used_by_each):
    found, waiting = set(), [start]
    while waiting:
        path = waiting.pop()
        if path not in found:
            found.add(path)
            waiting += used_by_each.get(path, ())
    return found


def affected(tree, changed):
    """The test files to run when the files `changed` did, and why those."""
    with open(os.path.join(tree, "suede.json")) as handle:
        high_risk = json.load(handle).get("high_risk_paths", [])
    every, used_by_each = test_files(tree), graph(tree)
    reach = {name: reached(name, used_by_each) for name in every}
    for path in changed:
        if is_test_file(path):
            continue
        if path.startswith("tests/") or path in EVERY_TEST_USES:
            return Scope(every, "%s is shared by the tests" % path)
        if checks.glob_match(path, high_risk):
            return Scope(every, "%s is a high-risk path" % path)
        if not any(path in used for used in reach.values()):
            return Scope(every, "no test file is known to use %s" % path)
    return Scope([name for name in every if reach[name].intersection(changed)],
                 "the changed test files, and those that use a changed file")
