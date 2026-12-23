"""What GitHub says in a test that runs in one process. `tests/stand-ins/gh` is the program for the other tests."""
import json
import subprocess
from unittest import mock

from suede import github

PULL_REQUEST = {"number": 7, "url": "https://github.com/o/demo/pull/7", "title": "Add list", "state": "OPEN",
                "isDraft": False, "body": "Adds a list.", "headRefName": "worktree-list", "headRefOid": "abc123",
                "baseRefName": "main", "comments": [], "files": []}
PRINTED = (["pr", "diff"], ["run", "view"])
CHANGES = (["pr", "create"], ["pr", "edit"], ["pr", "ready"], ["pr", "comment"], ["pr", "merge"], ["pr", "close"],
           ["api", "-X"], ["issue", "create"], ["issue", "close"])
NONE_FOUND = {"view": 'no pull requests found for branch "x"', "checks": "no checks reported on the 'x' branch"}
FROM_THE_PROGRAM = object()
real_run_gh = github.run_gh


def says(answer=None, changes=None):
    """A patch in which `answer` is GitHub's JSON for each question, or a function that gives it for `gh`'s arguments.

    Fields that a pull request lacks are those of PULL_REQUEST, and None is no pull request. A CompletedProcess is how
    `gh` itself ended, for what is no JSON. `changes` gets each
    command that would change something. Without it these run the `gh` on PATH, as do a diff and a log, and any
    question whose answer is FROM_THE_PROGRAM."""
    def run_gh(args, root, seconds):
        if args[:2] in CHANGES and changes:
            return printed(args, changes(["gh"] + args) or "")
        said = FROM_THE_PROGRAM if args[:2] in CHANGES + PRINTED else answer(args) if callable(answer) else answer
        if said is FROM_THE_PROGRAM:
            return real_run_gh(args, root, seconds)
        if said is None:
            return subprocess.CompletedProcess(args, 1, "", NONE_FOUND[args[1]])
        if isinstance(said, subprocess.CompletedProcess):
            return said
        if args[:2] == ["pr", "view"]:
            said = dict(PULL_REQUEST, **said)
        return printed(args, json.dumps(said))
    return mock.patch.object(github, "run_gh", side_effect=run_gh)


def printed(args, text):
    return subprocess.CompletedProcess(args, 0, text, "")
