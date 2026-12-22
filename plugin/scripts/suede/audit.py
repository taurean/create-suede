"""What landed on a base branch on Tangled without `suede merge`. On GitHub a workflow of the project looks at each
merge and files an issue. Tangled has no place where CI could see that the gate passed, so Suede looks whenever it runs
a command that merges or starts work.

It reports and never holds a command back: what landed has landed.
"""
import os
import tempfile
from typing import List, NamedTuple

from . import cli, git_access, host, lib

AUDITED = "audited"
TITLE = "Landed outside the Suede gate: %s"
BODY = """%s by %s landed on `%s` without `suede merge`: it is not a merge that this Mac recorded, so its review, \
hands-on test or CI may not have passed.

    %s
"""
SHORT = 12


class Landed(NamedTuple):
    commit: str
    author: str
    subject: str


def run(root: str) -> None:
    """Prints the commits that are new on the base since the last audit and are no merge of Suede's, and files an issue
    for each. The first audit starts at the base as it is now."""
    if host.name(root) != host.TANGLED:
        return
    checkout = lib.main_checkout(root)
    base, key = lib.protected_branches(lib.load_contract(checkout))[0], lib.root_key(checkout)
    try:
        git_access.run(["fetch", "origin", base], root)
    except git_access.Failure as failure:
        cli.note("the base was not audited: %s" % failure)
        return
    head = cli.must(["git", "rev-parse", "origin/" + base], cwd=root)
    last = lib.read_state(AUDITED).get(key)
    if last is None:
        mark(key, head)
    if last in (None, head):
        return
    if lib.git(["merge-base", "--is-ancestor", last, head], root)[0] != 0:
        cli.note("%s was rewritten: %s, where the last audit ended, is no longer on it" % (base, last[:SHORT]))
        last = head
    for landed in unrecorded(root, last, head):
        cli.note("%s by %s landed on %s outside the Suede gate: %s"
                 % (landed.commit[:SHORT], landed.author, base, landed.subject))
        try:
            print("filed %s" % file_issue(root, base, landed).url)
        except host.Failure as failure:
            cli.note("no issue was filed for it, so the next command tries again: %s" % failure)
            return
        mark(key, landed.commit)
    mark(key, head)


def unrecorded(root: str, last: str, head: str) -> List[Landed]:
    """Oldest first. A merge commit stands for all that it brought in."""
    listed = cli.must(["git", "log", "--reverse", "--first-parent", "--format=%H%x00%an%x00%s", last + ".." + head],
                      cwd=root)
    recorded = set(host.recorded_merges(root))
    return [landed for landed in (Landed(*line.split("\0")) for line in listed.splitlines())
            if landed.commit not in recorded]


def file_issue(root: str, base: str, landed: Landed) -> host.Issue:
    title = TITLE % landed.commit[:SHORT]
    filed = next((issue for issue in host.issues(root, closed_too=True, whole=False) if issue.title == title), None)
    if filed:
        return filed
    with tempfile.TemporaryDirectory(prefix="suede-audit-") as folder:
        body = os.path.join(folder, "body.md")
        with open(body, "w") as handle:
            handle.write(BODY % (landed.commit[:SHORT], landed.author, base, landed.subject))
        return host.create_issue(root, title, body)


def mark(key: str, commit: str) -> None:
    with lib.changed_state(AUDITED) as state:
        state[key] = commit
