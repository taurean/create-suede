"""The host of a project's pull requests and issues, which is GitHub. Everything that Suede asks of it or changes there
is a function here, and only this module knows GitHub's commands, links and names. `backup.py` alone has its own.

An id is what the host gives, and `shown` is how a person reads it. Nothing else may be read from either. A question
that the host did not answer raises a Failure, which is never the same as an answer of none.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple, Union

from . import gate, lib

Id = Union[int, str]
SECONDS = 600
OPEN, MERGED, CLOSED = "OPEN", "MERGED", "CLOSED"
PASSED, PENDING, FAILED = "pass", "pending", "fail"
EVERY = 100000
GATE_CONTEXT = "suede/gate"
GATE_WORKFLOW = "suede-gate"
WRITERS = ("ADMIN", "MAINTAIN", "WRITE")
GREEN = ("SUCCESS", "NEUTRAL", "SKIPPED")
UNFINISHED = ("", "PENDING", "EXPECTED")
# `gh` gives this year for a check that never ran, such as a skipped job.
NEVER_RAN = "0001-"
ACTIONS_JOB = re.compile(r"/actions/runs/\d+/job/(\d+)")
PULL_REQUEST_LINK = re.compile(r"https://\S+/pull/(\d+)")
ISSUE_LINK = re.compile(r"https://[^/]+/([^/]+)/[^/]+/issues/\d+")
CLOSING_KEYWORD = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#%d\b"
REVERTED = re.compile(r'Revert ".*\(#(\d+)\)"')
NOT_A_REASON = re.compile(r"^(\w+ )?warning:|^A new release of gh is available:|^To upgrade, run:"
                          r"|^https://github\.com/cli/cli/releases/", re.IGNORECASE)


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


# The first pattern that `gh`'s words match decides. A name in them, such as that of a branch, has no space.
KINDS = tuple((kind, re.compile(pattern, re.IGNORECASE), message) for kind, pattern, message in (
    (NotFound, r"no pull requests found for branch|could not resolve to an? (issue|pullrequest)", "%s"),
    (NotOnHost, r"no git remotes found|known GitHub host", "no GitHub remote"),
    (Offline, r"error connecting to|could not resolve host|dial tcp|no such host|network is unreachable|"
              r"connection (refused|reset)|(i/o|handshake) timeout|client\.timeout exceeded|deadline exceeded",
     "GitHub could not be reached"),
    (SignedOut, r"gh auth login|bad credentials|HTTP 401",
     "GitHub was not asked: `gh` is not signed in. Run `gh auth login`"),
    (NoAccess, r"could not resolve to a repository|HTTP 40[34]|resource not accessible|must have \w+ rights|"
               r"does not have (the correct )?permission|SAML enforcement",
     "%s. Your account on GitHub has no access to it, or it is not there"),
))


UNREAD: Any = None  # for each field that a function here did not ask GitHub for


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
    files: List[str] = UNREAD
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
    owner: str = UNREAD  # of the project


class Check(NamedTuple):
    """A CI check of a pull request's head commit."""
    name: str
    bucket: str  # as gate.py reads it: `pass`, `skipping`, `pending`, or another word for one that did not pass
    link: str
    started: Optional[int]  # None when it never ran
    completed: Optional[int]


def shown(ident: Id) -> str:
    return "#%s" % ident


def id_in(text: str) -> Optional[Id]:
    """The id that a person or a record means by `text`, or None when it is none."""
    found = re.fullmatch(r"#?([0-9]+)", text.strip())
    return int(found.group(1)) if found else None


def pull_request_at(link: str) -> Optional[Tuple[Id, str]]:
    """The id and the shown form in a pull request's link, for a record from before both were kept beside it."""
    found = PULL_REQUEST_LINK.fullmatch(link)
    return (int(found.group(1)), shown(int(found.group(1)))) if found else None


# Asking `gh`


def failure_of(said: str, code: int) -> Failure:
    """The reason is `gh`'s first line that is not a warning or its update notice, which can come before the error."""
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    reasons = [line for line in lines if not NOT_A_REASON.match(line)] or lines
    reason = reasons[0] if reasons else "gh exited with status %d and gave no reason" % code
    for kind, pattern, message in KINDS:
        if pattern.search(said):
            return kind(message.replace("%s", reason.rstrip(".") if kind is NoAccess else reason))
    return Failure(reason)


def run_gh(args: List[str], root: Optional[str], seconds: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["gh"] + args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        raise Offline("GitHub could not be reached")
    except FileNotFoundError:
        raise NotInstalled("GitHub was not asked: `gh` is not installed. Install it with `brew install gh`")


def gh(args: List[str], root: Optional[str], seconds: float = SECONDS) -> str:
    proc = run_gh(args, root, seconds)
    if proc.returncode != 0:
        raise failure_of(proc.stderr, proc.returncode)
    return proc.stdout


def gh_json(args: List[str], root: Optional[str], seconds: float = SECONDS):
    return parsed(gh(args, root, seconds))


def parsed(said: str):
    try:
        return json.loads(said)
    except ValueError:
        raise Unreadable("GitHub's answer cannot be read: %s" % (said.strip()[:80] or "it is empty"))


def timestamp(text: str) -> int:
    return int(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def _as_it_is(value):
    return value


def _buckets(rollup: Optional[List[dict]]) -> List[str]:
    results = [(check.get("conclusion") or check.get("state") or "").upper() for check in rollup or []
               if check.get("context") != GATE_CONTEXT and check.get("workflowName") != GATE_WORKFLOW]
    return [PASSED if result in GREEN else PENDING if result in UNFINISHED else FAILED for result in results]


# GitHub's name for each field, with ours and how its value is read.
PULL_REQUEST_FIELDS: Dict[str, Tuple[str, Callable]] = {
    "url": ("url", _as_it_is), "title": ("title", _as_it_is), "state": ("state", _as_it_is),
    "isDraft": ("draft", bool), "body": ("body", _as_it_is), "headRefName": ("branch", _as_it_is),
    "headRefOid": ("head", _as_it_is), "baseRefName": ("base", _as_it_is),
    "comments": ("comments", lambda found: [comment["body"] for comment in found]),
    "files": ("files", lambda found: [entry["path"] for entry in found]),
    "statusCheckRollup": ("checks", _buckets)}
ISSUE_FIELDS: Dict[str, Tuple[str, Callable]] = {
    "title": ("title", _as_it_is), "state": ("state", _as_it_is), "url": ("url", _as_it_is),
    "body": ("body", _as_it_is), "labels": ("labels", lambda found: [label["name"] for label in found]),
    "milestone": ("milestone", lambda found: (found or {}).get("title")),
    "author": ("author", lambda found: found["login"]), "createdAt": ("created", timestamp),
    "comments": ("comments", lambda found: [Comment(comment["author"]["login"], comment["createdAt"], comment["body"])
                                            for comment in found])}
WHOLE_PULL_REQUEST = ("url", "title", "state", "isDraft", "body", "headRefName", "headRefOid", "baseRefName",
                      "comments", "files")
LISTED_ISSUE = ("title", "state", "url", "labels", "milestone")
WHOLE_ISSUE = LISTED_ISSUE + ("body", "comments", "author", "createdAt")


def _ask(kind, known: Dict[str, Tuple[str, Callable]], fields: Iterable[str], args: List[str], root: str,
         seconds: float = SECONDS):
    """The pull request or issue that `gh <args>` prints, or a list of them, with `fields`."""
    said = gh_json(args + ["--json", ",".join(("number",) + tuple(fields))], root, seconds)

    def read(raw: dict):
        ours = {known[field][0]: known[field][1](raw[field]) for field in fields}
        return kind(id=raw["number"], shown=shown(raw["number"]), **ours)

    try:
        return [read(raw) for raw in said] if isinstance(said, list) else read(said)
    except (KeyError, TypeError, ValueError) as error:
        raise Unreadable("GitHub's answer cannot be read: it lacks or garbles %s" % error)


# Pull requests


def pull_request(root: str, ident: Id) -> Optional[PullRequest]:
    """The pull request with an id, or None when there is none."""
    return _viewed(root, [str(ident)])


def pull_request_from(root: str, branch: Optional[str] = None) -> Optional[PullRequest]:
    """The newest one that was opened from the branch, by default from the one checked out in `root`, or None."""
    return _viewed(root, [branch] if branch else [])


def _viewed(root: str, which: List[str]) -> Optional[PullRequest]:
    try:
        return _ask(PullRequest, PULL_REQUEST_FIELDS, WHOLE_PULL_REQUEST, ["pr", "view"] + which, root)
    except (NotFound, NotOnHost):
        return None


def state_of(link: str) -> str:
    """The state of the pull request at a link."""
    return _ask(PullRequest, PULL_REQUEST_FIELDS, ("state",), ["pr", "view", link], None).state


def _pull_requests(root: str, fields: Iterable[str], filters: List[str], seconds: float) -> List[PullRequest]:
    return _ask(PullRequest, PULL_REQUEST_FIELDS, fields, ["pr", "list"] + filters, root, seconds)


def own_open_pull_requests(root: str, seconds: float = SECONDS) -> List[PullRequest]:
    """The open ones by the person who is signed in, with their checks."""
    fields = ("title", "url", "body", "isDraft", "headRefName", "headRefOid", "baseRefName", "statusCheckRollup",
              "comments")
    return _pull_requests(root, fields, ["--state", "open", "--author", "@me", "--limit", "100"], seconds)


def merged_pull_requests(root: str, seconds: float) -> List[PullRequest]:
    """The latest merged ones, with their branches and commits."""
    return _pull_requests(root, ("headRefName", "headRefOid", "baseRefName"), ["--state", "merged", "--limit", "200"],
                          seconds)


def every_pull_request_from(root: str, branch: str, seconds: float) -> List[PullRequest]:
    """Every one that was opened from the branch, with its state and commits."""
    return _pull_requests(root, ("state", "headRefName", "headRefOid", "baseRefName"),
                          ["--state", "all", "--head", branch, "--limit", "100"], seconds)


def head_ref(pr: PullRequest) -> str:
    """The ref on origin that still has the pull request's commit when its branch is gone."""
    return "refs/pull/%s/head" % pr.id


def diff(root: str, pr: PullRequest) -> str:
    return gh(["pr", "diff", str(pr.id)], root)


class _TextFile:
    """`gh` takes a long text only as a file."""

    def __init__(self, text: str):
        self.text = text

    def __enter__(self) -> str:
        handle, self.path = tempfile.mkstemp(suffix=".md")
        with os.fdopen(handle, "w") as writing:
            writing.write(self.text)
        return self.path

    def __exit__(self, *_) -> None:
        os.unlink(self.path)


def open_pull_request(root: str, title: str, body: str, branch: str, base: str, draft: bool) -> PullRequest:
    """Opens one from a branch that is pushed."""
    with _TextFile(body) as path:
        gh(["pr", "create", "--title", title, "--body-file", path, "--base", base, "--head", branch]
               + (["--draft"] if draft else []), root)
    opened = pull_request_from(root)
    if not opened:
        raise Failure("the PR was not created")
    return opened


def update_pull_request(root: str, pr: PullRequest, words: Optional[Tuple[str, str]] = None,
                        draft: Optional[bool] = None) -> None:
    """Brings an open pull request up to date after a push to its branch, with a new title and body when `words` has
    them. GitHub itself moves it to the new commit."""
    if words:
        title, body = words
        with _TextFile(body) as path:
            gh(["pr", "edit", str(pr.id), "--title", title, "--body-file", path], root)
    if draft is not None and draft != pr.draft:
        gh(["pr", "ready", str(pr.id)] + (["--undo"] if draft else []), root)


def comment_on(root: str, pr: PullRequest, text: str) -> None:
    with _TextFile(text) as path:
        gh(["pr", "comment", str(pr.id), "--body-file", path], root)


def close_pull_request(root: str, ident: Id) -> None:
    gh(["pr", "close", str(ident)], root)


def merge(root: str, pr: PullRequest) -> None:
    """Merges it as one commit, only while it is still at `pr.head`, closes the issues that its body closes, and
    deletes its branch on the host."""
    gh(["pr", "merge", str(pr.id), "--squash", "--match-head-commit", pr.head], root)
    try:
        gh(["api", "-X", "DELETE", "repos/{owner}/{repo}/git/refs/heads/" + pr.branch], root)
    except Failure:
        pass  # it is merged, and a repository can be set to delete the branch itself


def revert_command(root: str, pr: PullRequest) -> str:
    """The commands that open a PR reverting a merged PR; its commit subject names the PR it reverts, which is what
    `reverted` finds once the revert merges."""
    view = gh_json(["pr", "view", str(pr.id), "--json", "mergeCommit"], root)
    try:
        commit = view["mergeCommit"]["oid"]
    except (KeyError, TypeError):
        raise Unreadable("GitHub's answer has no merge commit")
    branch = "revert-%s" % pr.id
    return ("git fetch origin %s && git switch -c %s origin/%s && git revert --no-edit %s && git push -u origin %s && "
            "gh pr create --fill && git switch -" % (pr.base, branch, pr.base, commit, branch))


def reverted(subjects: List[str]) -> List[Id]:
    """The ids of the pull requests that the commits with these subjects revert."""
    return [int(found.group(1)) for found in map(REVERTED.match, subjects) if found]


# Checks and the gate


def mark_gate(root: str, commit: str, passed: bool, description: str) -> None:
    """Shows on the commit whether Suede's gate passed. On GitHub that is the `suede/gate` commit status, which the PR
    page shows and the `suede-gate` workflow reads after a merge. GitHub keeps every status a commit was given; a later
    one only supersedes it."""
    gh(["api", "-X", "POST", "repos/{owner}/{repo}/statuses/" + commit,
            "-f", "state=" + ("success" if passed else "pending"), "-f", "context=" + GATE_CONTEXT,
            "-f", "description=" + description], root)


def shows_gate_passed(root: str, commit: str) -> bool:
    statuses = _field("commits/%s/status" % commit, "statuses", root)
    return any(status["context"] == GATE_CONTEXT and status["state"] == "success" for status in statuses)


def checks(root: str, pr: PullRequest) -> List[Check]:
    """The CI checks of the pull request, empty when none ran.

    `gh pr checks` lists every status and workflow job on the head commit, so it lists the gate's own two as well,
    which are not CI: the `suede/gate` status, whose pending state would hold every merge, and the `suede-gate`
    workflow's job, which fails on a PR merged outside the gate whether or not its CI passed.
    """
    proc = run_gh(["pr", "checks", str(pr.id), "--json", "name,bucket,link,workflow,startedAt,completedAt"], root,
                  SECONDS)
    # It also exits with an error when it lists a check that failed or still runs.
    if proc.returncode != 0 and not proc.stdout.strip():
        if "no checks reported" in proc.stderr:
            return []
        raise failure_of(proc.stderr, proc.returncode)
    try:
        return [Check(row["name"], row["bucket"], row["link"], _time_of_check(row["startedAt"]),
                      _time_of_check(row["completedAt"]))
                for row in parsed(proc.stdout) if row["name"] != GATE_CONTEXT and row["workflow"] != GATE_WORKFLOW]
    except (KeyError, TypeError, ValueError) as error:
        raise Unreadable("GitHub's answer cannot be read: it lacks or garbles %s" % error)


def _time_of_check(text: str) -> Optional[int]:
    return None if text.startswith(NEVER_RAN) else timestamp(text)


def failed_log(root: str, check: Check) -> str:
    job = ACTIONS_JOB.search(check.link or "")
    if not job:
        raise Failure("%s is not a GitHub Actions job" % check.link)
    return gh(["run", "view", "--job", job.group(1), "--log-failed"], root)


def red_runs(root: str, base: str) -> List[str]:
    """The links of the runs that make CI red on origin's `base`, which is already fetched."""
    runs = _field("actions/runs?branch=%s&event=push&per_page=100" % base, "workflow_runs", root)
    code, workflows, errors = lib.read(["git", "-c", "core.quotePath=false", "ls-tree", "-r", "--full-tree",
                                        "--name-only", "origin/" + base, ".github/workflows"], cwd=root)
    if code != 0:
        raise Failure("`git ls-tree origin/%s` failed:\n%s" % (base, lib.tail(workflows + errors)))
    return gate.red_runs(runs, workflows.splitlines())


def behind_by(root: str, base: str, head: str) -> int:
    """How many commits origin's `base` has that `head` lacks."""
    return _field("compare/%s...%s" % (base, head), "behind_by", root)


def _field(path: str, field: str, root: str):
    """One field of what GitHub's API answers about the repository. An answer without it is an error body, which must
    not pass for a green base or a branch that is 0 behind."""
    answer = gh_json(["api", "repos/{owner}/{repo}/" + path], root)
    if field not in answer:
        raise Unreadable("GitHub's answer has no `%s`: %s" % (field, answer.get("message")))
    return answer[field]


# Issues


def open_issues(root: str, limit: int = EVERY, seconds: float = SECONDS) -> List[Issue]:
    """With title and link."""
    return _ask(Issue, ISSUE_FIELDS, ("title", "url"),
                ["issue", "list", "--state", "open", "--limit", str(limit)], root, seconds)


def issues(root: str, closed_too: bool, whole: bool) -> List[Issue]:
    found = _ask(Issue, ISSUE_FIELDS, WHOLE_ISSUE if whole else LISTED_ISSUE,
                 ["issue", "list", "--state", "all" if closed_too else "open", "--limit", str(EVERY)], root)
    return [_with_owner(issue) for issue in found]


def issue(root: str, ident: Id, whole: bool = False) -> Issue:
    found = _ask(Issue, ISSUE_FIELDS, WHOLE_ISSUE if whole else ("title", "state", "url"),
                 ["issue", "view", str(ident)], root)
    if PULL_REQUEST_LINK.fullmatch(found.url):
        raise IsPullRequest("%s is a pull request, not an issue" % found.shown)
    return _with_owner(found)


def _with_owner(found: Issue) -> Issue:
    link = ISSUE_LINK.match(found.url)
    if not link:
        raise Unreadable("GitHub's answer cannot be read: %s is not the link of an issue" % found.url)
    return found._replace(owner=link.group(1))


def create_issue(root: str, title: str, body_file: str, labels: Iterable[str] = ()) -> Issue:
    url = gh(["issue", "create", "--title", title, "--body-file", body_file]
                 + [arg for name in labels for arg in ("--label", name)], root).strip()
    number = id_in(url.rsplit("/", 1)[-1])
    if number is None:
        raise Unreadable("GitHub's answer cannot be read: %s is not the link of an issue" % (url or "nothing"))
    return Issue(number, shown(number), title=title, url=url)


def close_issue(root: str, ident: Id, reason: Optional[str] = None, duplicate_of: Optional[Id] = None,
                comment: Optional[str] = None) -> None:
    """`reason` is `completed` or `not planned`, and takes the place of `duplicate_of`."""
    how = ["--reason", reason] if duplicate_of is None else ["--duplicate-of", str(duplicate_of)]
    gh(["issue", "close", str(ident)] + how + (["--comment", comment] if comment else []), root)


def closing_line(ident: Id) -> str:
    """What a pull request's body says so that its merge closes the issue."""
    return "Closes %s" % shown(ident)


def closes(text: str, ident: Id) -> bool:
    return bool(re.search(CLOSING_KEYWORD % ident, text, re.IGNORECASE))


# The person


def can_push(root: str, seconds: float = SECONDS) -> bool:
    answer = gh_json(["repo", "view", "--json", "viewerPermission"], root, seconds)
    if "viewerPermission" not in answer:
        raise Unreadable("GitHub's answer has no `viewerPermission`")
    return answer["viewerPermission"] in WRITERS


def sign_in_advice() -> Optional[str]:
    """What to do before the host can be asked, or None when the person is signed in."""
    if shutil.which("gh") is None:
        return "run `brew install gh`, then `gh auth login`"
    try:
        gh(["auth", "status"], None)
    except Offline as failure:
        return "%s, so whether you are signed in is not known" % failure
    except Failure:
        return "run `gh auth login`"
    return None
