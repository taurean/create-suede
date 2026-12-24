"""What `host.py` and the hosts behind it have in common: how a host fails, and what it says of a pull request, an issue
and a check. A question that the host did not answer raises a Failure, which is never the same as an answer of none."""
from typing import Any, List, NamedTuple, Optional, Union

Id = Union[int, str]
SECONDS = 600
OPEN, MERGED, CLOSED = "OPEN", "MERGED", "CLOSED"
PASSED, PENDING, FAILED = "pass", "pending", "fail"


class Failure(Exception):
    """The host did not answer, or did not do what was asked. The message says why."""


class NotFound(Failure):
    """The host has no such pull request or issue."""


class IsPullRequest(NotFound):
    """What was taken for an issue is a pull request."""


class NoAccess(Failure):
    """The host does not show this project to the person who is signed in."""


class NotOnHost(Failure):
    """The project has no remote on the host."""


class Unfinished(Failure):
    """What was asked is done, but not everything that follows it. The message says that too."""


class Unreadable(Failure):
    """The host's answer is not in the form that Suede reads."""


class Unasked(Failure):
    """The host cannot be asked at all, which is no project's fault."""


class NotInstalled(Unasked):
    pass


class SignedOut(Unasked):
    pass


class Offline(Unasked):
    pass


UNREAD: Any = None  # for each field that was not asked for


class Comment(NamedTuple):
    author: str
    written: str
    body: str


class PullRequest(NamedTuple):
    id: Id
    shown: str
    url: str = UNREAD
    title: str = UNREAD
    state: str = UNREAD  # OPEN, MERGED or CLOSED
    draft: bool = UNREAD  # its build stopped with a question, or a person says that it is not ready
    body: str = UNREAD
    branch: str = UNREAD
    head: str = UNREAD  # the commit it is at
    base: str = UNREAD
    comments: List[str] = UNREAD
    files: List[str] = UNREAD  # `host.files` is what to ask
    checks: List[str] = UNREAD  # PASSED, PENDING or FAILED for each CI check, without the gate's own


class Issue(NamedTuple):
    id: Id
    shown: str
    title: str = UNREAD
    state: str = UNREAD  # OPEN or CLOSED
    url: str = UNREAD
    labels: List[str] = UNREAD
    milestone: Optional[str] = UNREAD
    body: str = UNREAD
    author: str = UNREAD
    created: int = UNREAD
    comments: List[Comment] = UNREAD
    trusted: List[str] = UNREAD  # the authors whose words can be the owner's instructions
    editor: Optional[str] = UNREAD  # who last changed its title or body, where the host says that


class Check(NamedTuple):
    """A CI check of a pull request's head commit."""
    name: str
    bucket: str  # as gate.py reads it: `pass`, `skipping`, `pending`, or another word for one that did not pass
    link: str
    started: Optional[int]  # None when it never ran
    completed: Optional[int]
    is_suedes: bool = UNREAD  # it runs the project's tests, in the workflow that `suede init` installs
