"""A project's task worktrees, and what git itself says about each one."""
import os
import re
from typing import Dict, List, NamedTuple, Optional

from . import lib

ISSUE_SETTING = re.compile(r"branch\.(.+)\.suede-issue (\d+)")
ISSUE_PREFIX = re.compile(r"\d+-(?=.)")


class Worktree(NamedTuple):
    path: str
    head: str
    branch: Optional[str]  # None on a detached HEAD
    locked: bool

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


def label(name: str) -> str:
    """A task's name as a person reads it: `12-recipe-search` is `recipe-search`."""
    return ISSUE_PREFIX.sub("", name, count=1)


def listed(checkout: str) -> List[Worktree]:
    """Every worktree but the main checkout, wherever it lies. One whose folder was deleted by hand is left out."""
    code, output = lib.git(["worktree", "list", "--porcelain"], checkout)
    if code != 0:
        return []
    found = []
    for block in output.split("\n\n")[1:]:
        facts = dict((line.split(" ", 1) + [""])[:2] for line in block.splitlines())
        if os.path.isdir(facts["worktree"]):
            branch = facts.get("branch")
            found.append(Worktree(facts["worktree"], facts.get("HEAD", ""),
                                  branch[len("refs/heads/"):] if branch else None, "locked" in facts))
    return found


def is_companion(name: str) -> bool:
    """Whether the worktree is a reviewer's or a tester's, which go with their task."""
    return lib.slug_and_role(name)[1] != "build"


def issues(checkout: str) -> Dict[str, int]:
    """The issue each branch was started for."""
    _code, output = lib.git(["config", "--get-regexp", r"^branch\..*\.suede-issue$"], checkout)
    return {found.group(1): int(found.group(2)) for found in map(ISSUE_SETTING.fullmatch, output.splitlines()) if found}


def has_own_commits(checkout: str, branch: str) -> bool:
    """Whether the branch moved since it was made. Its oldest reflog entry is where it began; one without a reflog
    counts as having moved."""
    _code, output = lib.git(["reflog", "show", "--format=%H", "refs/heads/" + branch], checkout)
    entries = output.splitlines()
    return not entries or entries[0] != entries[-1]


class Bases(NamedTuple):
    """What decides whether a branch of the project is merged."""
    base: str  # the branch's name on origin
    contained: List[str]  # the local branches whose every commit is on the base
    merged_prs: Optional[List[dict]]  # None while GitHub has not said


def bases(checkout: str, base: str, ref: str, merged_prs: Optional[List[dict]]) -> Bases:
    """`ref` is the base branch as `lib.base_ref` names it here."""
    _code, output = lib.git(["branch", "--format=%(refname:short)", "--merged", ref], checkout)
    return Bases(base, output.splitlines(), merged_prs)


def is_merged(checkout: str, worktree: Worktree, known: Bases) -> Optional[bool]:
    """None when a squash merge is possible and GitHub has not said."""
    if not worktree.branch:
        return False
    if worktree.branch in known.contained and has_own_commits(checkout, worktree.branch):
        return True
    if known.merged_prs is None:
        return None if has_own_commits(checkout, worktree.branch) else False
    return any(pr["headRefName"] == worktree.branch and pr["baseRefName"] == known.base
               and is_in(checkout, worktree.head, pr) for pr in known.merged_prs)


def is_in(checkout: str, commit: str, pr: dict) -> bool:
    """Whether the merged pull request had `commit`. One pushed from elsewhere may have to be fetched first."""
    head = pr["headRefOid"]
    if commit == head:
        return True
    if lib.git(["cat-file", "-e", head + "^{commit}"], checkout)[0] != 0:
        lib.git(["fetch", "--quiet", "origin", "refs/pull/%d/head" % pr["number"]], checkout)
    return lib.git(["merge-base", "--is-ancestor", commit, head], checkout)[0] == 0
