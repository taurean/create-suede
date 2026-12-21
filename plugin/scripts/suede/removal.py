"""Removes task worktrees and their branches: works out what would be lost with one, what is using it, and deletes it.

Everything of the person's that Suede deletes on their Mac is deleted here. Branches on GitHub are never touched.
"""
import concurrent.futures
import hashlib
import json
import os
import shutil
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import cli, lib, overview, worktrees

MADE_BY_FINDER = ".DS_Store"
AT_ONCE = 16
PR_FIELDS = "number,state,headRefName,headRefOid,baseRefName"


class Candidate(NamedTuple):
    """A task's worktree, and what removing it would mean."""
    worktree: worktrees.Worktree
    merged: Optional[bool]  # None when a squash merge is possible and GitHub has not said
    files: List[str]  # uncommitted, untracked and ignored ones, which exist nowhere else
    commits: List[str]  # `<hash> <subject>` of each one that is not on origin; none for merged work
    companions: List["Candidate"]  # the reviewer's and the tester's worktrees, which go with it
    in_use: Optional[str]  # why it is never removed now

    @property
    def label(self) -> str:
        return worktrees.label(self.worktree.name)

    @property
    def digest(self) -> str:
        """Stands for all that a person was shown, so that a yes covers nothing that came after it."""
        facts = [self.worktree, self.merged, self.files, self.commits, [each.digest for each in self.companions]]
        return hashlib.sha256(json.dumps(facts).encode("utf-8")).hexdigest()[:16]


def files_only_here(path: str) -> List[str]:
    """What `git worktree remove` would delete for good. It refuses for some of these and deletes ignored files without
    a word. An ignored folder can be built again, and an ignored link is not the file itself."""
    code, output, errors = lib.read(["git", "status", "--porcelain=v1", "-z", "--ignored=matching",
                                     "--untracked-files=all"], cwd=path, timeout=60)
    if code != 0:
        cli.fail("cannot tell what is in %s, so nothing was removed: %s" % (path, lib.tail(output + errors)))
    found, entries = [], iter(output.split("\0"))
    for entry in entries:
        kind, name = entry[:2], entry[3:]
        if not name:
            continue
        if kind[0] in "RC":
            next(entries)  # the name it had before
        expendable = name.endswith("/") or os.path.basename(name) == MADE_BY_FINDER \
            or os.path.islink(os.path.join(path, name))
        if kind != "!!" or not expendable:
            found.append(name)
    return sorted(found)


def commits_only_here(path: str, *known: str) -> List[str]:
    """The commits of the worktree at `path` that neither origin nor the refs `known` have."""
    code, output, errors = lib.read(["git", "log", "--format=%h %s", "HEAD", "--not", "--remotes=origin"] + list(known),
                                    cwd=path, timeout=60)
    if code != 0:
        cli.fail("cannot tell which commits of %s are on origin, so nothing was removed: %s"
                 % (path, lib.tail(output + errors)))
    return output.splitlines()


def session_folders(checkout: str) -> Optional[List[str]]:
    """The folders that Claude sessions are open in, or None when Claude does not say."""
    if not shutil.which("claude"):
        return []
    sessions, _trouble = cli.listed_sessions(checkout)
    return None if sessions is None else [os.path.realpath(each["cwd"]) for each in sessions if each.get("cwd")]


def used_by(worktree: worktrees.Worktree, folders: Optional[List[str]], running: Dict[str, str]) -> Optional[str]:
    path = os.path.realpath(worktree.path)
    if worktree.name in running:
        return "Claude is working on it. If that worker is dead, `suede close %s` says so" % running[worktree.name]
    if folders is None:
        return "`claude agents` did not say whether a session is open in it"
    if any(is_inside(folder, path) for folder in folders):
        return "a Claude session is open in it"
    if worktree.locked:
        return "it is locked: `git worktree unlock %s` unlocks it" % lib.shown(worktree.path)
    return None


def is_inside(folder: str, path: str) -> bool:
    return folder == path or folder.startswith(path + os.sep)


def pull_requests(checkout: str, branch: str) -> Optional[List[dict]]:
    """Every pull request that was opened from the branch, or None when GitHub does not say."""
    try:
        return overview.ask_github(["pr", "list", "--state", "all", "--head", branch, "--limit", "100", "--json",
                                    PR_FIELDS], checkout, overview.GITHUB_SECONDS)
    except (overview.Unreachable, overview.NoAccess):
        return None


def is_merged(checkout: str, worktree: worktrees.Worktree, known: worktrees.Bases) -> Optional[bool]:
    by_git = worktrees.is_merged(checkout, worktree, known)
    if by_git is not None:
        return by_git
    prs = pull_requests(checkout, worktree.branch)
    if prs is None:
        return None
    if any(pr["state"] == "OPEN" for pr in prs):
        return False
    merged = [pr for pr in prs if pr["state"] == "MERGED"]
    return worktrees.is_merged(checkout, worktree, known._replace(merged_prs=merged))


def candidates(checkout: str, only: Optional[List[str]] = None, merged_pr: Optional[dict] = None) -> List[Candidate]:
    """The project's task worktrees, or those whose name is in `only`. GitHub is not asked about one whose
    `merged_pr` is known."""
    contract = lib.load_contract(checkout)
    base = lib.protected_branches(contract)[0]
    known = worktrees.bases(checkout, base, lib.base_ref(checkout, contract), merged_pr and [merged_pr])
    everything = worktrees.listed(checkout)
    tasks = [each for each in everything if not worktrees.is_companion(each.name)]
    wanted = tasks if only is None else [each for each in tasks if each.name in only]
    if not wanted:
        return []
    folders, running = session_folders(checkout), running_tasks(checkout)

    def candidate(worktree: worktrees.Worktree) -> Candidate:
        merged = is_merged(checkout, worktree, known)
        others = [companion(each) for each in everything if worktrees.is_companion(each.name)
                  and lib.slug_and_role(each.name)[0] == worktree.name]
        commits = [] if merged else commits_only_here(worktree.path)
        return Candidate(worktree, merged, files_only_here(worktree.path), commits, others,
                         used_by(worktree, folders, running))

    def companion(worktree: worktrees.Worktree) -> Candidate:
        task = "HEAD"
        for each in everything:
            if each.name == lib.slug_and_role(worktree.name)[0]:
                task = each.head
        others = ["--exclude=" + worktree.branch] if worktree.branch else []
        return Candidate(worktree, None, files_only_here(worktree.path),
                         commits_only_here(worktree.path, task, *(others + ["--branches"])), [],
                         used_by(worktree, folders, {}))

    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        return list(pool.map(candidate, wanted))


def running_tasks(checkout: str) -> Dict[str, str]:
    """The id of the record that says a worker, reviewer or tester is running, by the task it runs on."""
    project = lib.project_name(checkout)
    return {record["task"]: key for key, record in cli.load_tasks().items()
            if record.get("project") == project and record.get("status") == "running"}


def losses(candidate: Candidate) -> str:
    """What removing it would delete for good, as one line; empty when that is nothing."""
    parts = []
    if candidate.commits:
        parts.append("%s not on origin (%s)" % (cli.counted_noun(len(candidate.commits), "commit"),
                                                ", ".join(candidate.commits)))
    if candidate.files:
        parts.append("%s (%s)" % (cli.counted_noun(len(candidate.files), "file"), ", ".join(candidate.files)))
    return "; ".join(parts)


def move_file() -> Optional[str]:
    """Where to write the folder that the person's terminal moves to; only the shell function gives one."""
    return os.environ.get("SUEDE_MOVE_TO")


def stands_in(worktree: worktrees.Worktree) -> bool:
    return is_inside(os.path.realpath(os.getcwd()), os.path.realpath(worktree.path))


def reason_to_keep(candidate: Candidate) -> Optional[str]:
    if candidate.in_use:
        return candidate.in_use
    if stands_in(candidate.worktree) and not move_file():
        return "you are in it, and this terminal cannot be moved out. Run this from another folder"
    return None


class Removed(NamedTuple):
    removed: bool
    lines: List[str]  # what to tell the person


def remove(checkout: str, candidate: Candidate) -> Removed:
    """Removes the worktree with its companions, unless something uses it. What is lost must have been agreed to."""
    keep = reason_to_keep(candidate)
    if keep:
        return Removed(False, ["Kept %s: %s." % (candidate.label, keep)])
    moves = stands_in(candidate.worktree)
    if moves:
        os.chdir(checkout)
    problem, lines = delete(checkout, candidate)
    if problem:
        return Removed(False, ["Kept %s: %s" % (candidate.label, problem)])
    if moves:
        with open(move_file(), "w") as handle:
            handle.write(checkout)
        lines.append("You're in %s" % lib.project_name(checkout))
    for companion in candidate.companions:
        name = companion.worktree.name
        keep = reason_to_keep(companion) or (companion.commits and "it has " + losses(companion._replace(files=[])))
        problem, gone = (keep, []) if keep else delete(checkout, companion)
        lines.append("Kept %s: %s" % (name, problem) if problem else "Removed %s too%s" % (
            name, " with " + ", ".join(companion.files) if companion.files else ""))
        lines += gone
    return Removed(True, lines)


def delete(checkout: str, candidate: Candidate) -> Tuple[Optional[str], List[str]]:
    """Why git would not, or else how to get the branch back. Without a loss to delete, git checks again itself."""
    path, branch = candidate.worktree.path, candidate.worktree.branch
    force = ["--force"] if candidate.files else []
    code, output = lib.run(["git", "worktree", "remove"] + force + [path], cwd=checkout)
    if code != 0:
        return lib.tail(output), []
    if not branch:
        return None, ["To get its commit back: git branch %s %s" % (candidate.worktree.name, candidate.worktree.head)]
    code, output = lib.run(["git", "branch", "-D", branch], cwd=checkout)
    if code != 0:
        return None, ["Its branch %s is still there: %s" % (branch, lib.tail(output))]
    return None, ["To get its branch back: git branch %s %s" % (branch, candidate.worktree.head)]


def as_data(candidate: Candidate) -> Dict[str, object]:
    return {"name": candidate.worktree.name, "label": candidate.label, "merged": candidate.merged,
            "files": candidate.files, "commits": candidate.commits, "losses": losses(candidate),
            "keep": reason_to_keep(candidate), "digest": candidate.digest}
