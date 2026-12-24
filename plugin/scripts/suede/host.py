"""The host of a project's pull requests and issues. Everything that Suede asks of it or changes there is a function
here. `github.py` and `tangled.py` behind it know how each host does it, and `host_choice.py` which one a project is on.

An id is what the host gives, and `shown` is how a person reads it. Nothing else may be read from either. A question
that the host did not answer raises a Failure, which is never the same as an answer of none.
"""
from typing import Iterable, List, Optional, Tuple

from . import github, host_choice, tangled
from .host_types import CLOSED, FAILED, MERGED, OPEN, PASSED, PENDING, SECONDS, Check, Comment, Failure, Id, \
    IsPullRequest, Issue, NoAccess, NotFound, NotInstalled, NotOnHost, Offline, PullRequest, SignedOut, Unasked, \
    Unfinished, Unreadable

__all__ = ["CLOSED", "FAILED", "MERGED", "OPEN", "PASSED", "PENDING", "Check", "Comment", "Failure", "Id",
           "IsPullRequest", "Issue", "NoAccess", "NotFound", "NotInstalled", "NotOnHost", "Offline", "PullRequest",
           "SignedOut", "Unasked", "Unfinished", "Unreadable"]

EVERY = github.EVERY
GITHUB, TANGLED = "GitHub", "Tangled"


def _of(root: str):
    return tangled if host_choice.is_tangled(root) else github


def name(root: str) -> str:
    """What a person calls the project's host."""
    return TANGLED if host_choice.is_tangled(root) else GITHUB


def shown(ident: Id) -> str:
    return github.shown(ident) if isinstance(ident, int) else tangled.shown(ident)


def id_in(text: str) -> Optional[Id]:
    """What a person or a record means by `text`: a number, a key or a link. None when it is none of these. `resolved`
    makes the id of it that the project's host gives."""
    return github.id_in(text) or tangled.id_in(text)


def resolved(root: str, ident: Id) -> Id:
    return _of(root).resolved(root, ident)


def pull_request_at(link: str) -> Optional[Tuple[Id, str]]:
    """The id and the shown form in a pull request's link, for a record from before both were kept beside it."""
    return github.pull_request_at(link)


# Pull requests


def pull_request(root: str, ident: Id) -> Optional[PullRequest]:
    """The pull request with an id, or None when there is none."""
    return _of(root).pull_request(root, ident)


def pull_request_from(root: str, branch: Optional[str] = None) -> Optional[PullRequest]:
    """The newest one that was opened from the branch, by default from the one checked out in `root`, or None."""
    return _of(root).pull_request_from(root, branch)


def state_of(link: str, ident: Optional[Id]) -> str:
    """The state of the pull request with this link and id, of which an old record has only the link."""
    return tangled.state_of(ident) if tangled.is_id(ident) else github.state_of(link)


def own_open_pull_requests(root: str, seconds: float = SECONDS) -> List[PullRequest]:
    """The open ones by the person who is signed in or by Suede, with their checks."""
    return _of(root).own_open_pull_requests(root, seconds)


def merged_pull_requests(root: str, seconds: float) -> List[PullRequest]:
    """The latest merged ones, with their branches and commits."""
    return _of(root).merged_pull_requests(root, seconds)


def every_pull_request_from(root: str, branch: str, seconds: float) -> List[PullRequest]:
    """Every one that was opened from the branch, with its state and commits."""
    return _of(root).every_pull_request_from(root, branch, seconds)


def head_ref(root: str, pr: PullRequest) -> str:
    """What to fetch from origin to get the pull request's commit when its branch is gone."""
    return _of(root).head_ref(pr)


def diff(root: str, pr: PullRequest) -> str:
    return _of(root).diff(root, pr)


def open_pull_request(root: str, title: str, body: str, branch: str, base: str, draft: bool) -> PullRequest:
    """Opens one from a branch that is pushed."""
    return _of(root).open_pull_request(root, title, body, branch, base, draft)


def update_pull_request(root: str, pr: PullRequest, words: Optional[Tuple[str, str]] = None,
                        draft: Optional[bool] = None) -> None:
    """Brings an open pull request up to date after a push to its branch, with a new title and body when `words` has
    them."""
    _of(root).update_pull_request(root, pr, words, draft)


def comment_on(root: str, pr: PullRequest, text: str) -> None:
    _of(root).comment_on(root, pr, text)


def close_pull_request(root: str, ident: Id) -> None:
    _of(root).close_pull_request(root, ident)


def merge(root: str, pr: PullRequest) -> None:
    """Merges it, only while it is still at `pr.head`, closes the issues that its body closes, and deletes its branch on
    the host. Raises Unfinished when it stopped after the merge itself: `landed` is then true, and a second call does
    the rest."""
    _of(root).merge(root, pr)


def recorded_merges(root: str) -> List[str]:
    """The merge commits that Suede made on this Mac, where it makes them itself."""
    return _of(root).recorded_merges()


def landed(root: str, pr: PullRequest) -> bool:
    return _of(root).landed(root, pr)


def files(root: str, pr: PullRequest) -> List[str]:
    """The files that it changes, where renaming one changes two."""
    return _of(root).files(root, pr)


def round_line(root: str, pr: PullRequest) -> Optional[str]:
    """What to say when the branch has commits that the pull request does not have yet."""
    return _of(root).round_line(root, pr)


def revert_command(root: str, pr: PullRequest) -> str:
    """The commands that open a PR reverting a merged PR; its commit subject names the PR it reverts, which is what
    `reverted` finds once the revert merges."""
    return _of(root).revert_command(root, pr)


def reverted(root: str, subjects: List[str]) -> List[Id]:
    """The ids of the pull requests that the commits with these subjects revert."""
    return _of(root).reverted(root, subjects)


# Checks and the gate


def mark_gate(root: str, commit: str, passed: bool, description: str) -> None:
    """Shows on the commit whether Suede's gate passed, where the host has a place for that."""
    _of(root).mark_gate(root, commit, passed, description)


def shows_gate_passed(root: str, commit: str) -> bool:
    return _of(root).shows_gate_passed(root, commit)


def gate_trace(root: str, commit: str) -> str:
    """What is missing on a commit that was merged without Suede's gate."""
    return _of(root).gate_trace(commit)


def checks(root: str, pr: PullRequest) -> List[Check]:
    """The CI checks of the pull request, empty when none ran."""
    return _of(root).checks(root, pr)


def ci_gaps(root: str, pr: PullRequest, found: List[Check]) -> List[str]:
    """What CI does not prove about the pull request before a merge, beyond what gate.py reads in its `checks`."""
    return _of(root).ci_gaps(root, pr, found)


def failed_log(root: str, check: Check, most: int) -> str:
    """What the step that failed printed, at most its last `most` lines."""
    return _of(root).failed_log(root, check, most)


def checks_log(root: str, check: Check) -> List[str]:
    """Every line that the step with the tests printed in one of Suede's own checks, whether or not it passed."""
    return _of(root).checks_log(root, check)


def red_runs(root: str, base: str) -> List[str]:
    """The links of the runs that make CI red on origin's `base`, which is already fetched."""
    return _of(root).red_runs(root, base)


def push_checks(root: str, base: str, commit: str) -> List[Check]:
    """The CI checks that ran, or run, for the commit because it was pushed to `base`; empty when there are none yet."""
    return _of(root).push_checks(root, base, commit)


def runs_ci(root: str, base: str) -> bool:
    """Whether CI ever ran for a push to `base`, so that it can be expected for the next one."""
    return _of(root).runs_ci(root, base)


def behind_by(root: str, base: str, head: str) -> int:
    """How many commits origin's `base` has that `head` lacks."""
    return _of(root).behind_by(root, base, head)


# Issues


def open_issues(root: str, limit: int = EVERY, seconds: float = SECONDS) -> List[Issue]:
    """With title and link."""
    return _of(root).open_issues(root, limit, seconds)


def issues(root: str, closed_too: bool, whole: bool) -> List[Issue]:
    return _of(root).issues(root, closed_too, whole)


def issue(root: str, ident: Id, whole: bool = False) -> Issue:
    return _of(root).issue(root, ident, whole)


def create_issue(root: str, title: str, body_file: str, labels: Iterable[str] = ()) -> Issue:
    return _of(root).create_issue(root, title, body_file, labels)


def close_issue(root: str, ident: Id, reason: Optional[str] = None, duplicate_of: Optional[Id] = None,
                comment: Optional[str] = None) -> None:
    """`reason` is `completed` or `not planned`, and takes the place of `duplicate_of`."""
    _of(root).close_issue(root, ident, reason, duplicate_of, comment)


def closing_line(ident: Id) -> str:
    """What a pull request's body says so that its merge closes the issue."""
    return (github if isinstance(ident, int) else tangled).closing_line(ident)


def closes(root: str, text: str, ident: Id) -> bool:
    return _of(root).closes(root, text, ident)


# The person


def can_push(root: str, seconds: float = SECONDS) -> bool:
    return _of(root).can_push(root, seconds)


def worker_trouble(root: str) -> Optional[str]:
    """Why a worker could not push to the project, with what the repository's owner does about it, or None."""
    return _of(root).worker_trouble(root)


def sign_in_advice() -> Optional[str]:
    """What to do before GitHub can be asked, or None when the person is signed in."""
    return github.sign_in_advice()
