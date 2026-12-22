"""Tangled as the host of a project's pull requests and issues. Only this module knows its commands, links and names,
apart from the guard's rules and the login of `suede setup`. `host.py` says what each function means, and is what the
rest of Suede calls.

An issue and a pull request are both tickets, whose id here is their AT-URI: at://<repository>/<collection>/<key>. The
key is what a person sees, and is not always a number. A pull request is a series of rounds, each of one fixed commit;
a push alone makes no round.
"""
import concurrent.futures
import datetime
import functools
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from . import checks as body_checks, gate, git_access, host_choice, identity, lib
from .host_types import CLOSED, FAILED, MERGED, OPEN, PASSED, PENDING, SECONDS, Check, Comment, Failure, Id, \
    IsPullRequest, Issue, NoAccess, NotFound, NotInstalled, NotOnHost, Offline, PullRequest, SignedOut, Unfinished, \
    Unreadable

# `tangled` lists no more than this, newest first.
EVERY = 1000
AT_ONCE = 16
WEB = "https://tangled.org"
INSTALL = "`brew tap tangled/tap https://tangled.org/tangled.org/homebrew-tap && brew install tangled/tap/tangled`"
TICKETS = "org.tangled.track.ticket"
ROUNDS = "org.tangled.temp.review.listPatches"
PULL_REQUEST_EVENT, PUSH_EVENT = "org.tangled.event.pullRequest", "org.tangled.event.push"
STATES = {"open": OPEN, "closed": CLOSED, "completed": MERGED}
# A DID writes the colon before a port as %3A.
SERVICE_HOST = re.compile(r"(?:did:web:|\w+://)?([\w.-]+)")
AT_URI = re.compile(r"at://([^/]+)/[^/]+/([^/]+)")
LINK = re.compile(r"https?://[^/]+/([^/]+/[^/]+)/(?:issues|pulls)/([\w.~:-]+)(?:[/?#].*)?")
KEY = re.compile(r"#?([0-9]+|[2-7][2-7a-z]{12})")
# What a description can name a ticket by, after a word that closes it.
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+\[?"
                     r"(at://[^\s/]+/[^\s/]+/[\w.~:-]+|https?://[^\s/]+/[^\s/]+/[^\s/]+/issues/[\w.~:-]+"
                     r"|#[0-9]+\b|[2-7][2-7a-z]{12}\b)", re.IGNORECASE)
REVERTED = re.compile(r'Revert ".*\((#[0-9]+|[2-7][2-7a-z]{12})\)"')
STOPPED = "suede: stopped"
WORKFLOW = "suede-ci"
WORKFLOW_FOLDER = ".tangled/workflows/"
BUCKETS = {"success": "pass", "pending": "pending", "running": "pending"}
CONCLUSIONS = {"success": "success", "failed": "failure", "timeout": "timed_out"}
RUNS_READ = 100
MERGED_READ = 30
MERGED_ROUNDS = "tangled-merged"
MERGES = "tangled-merges"
SECONDS_TO_SHOW = 15
ALLOW_BASE_PUSH = "SUEDE_ALLOW_PROTECTED_PUSH"

NO_PRIVATE = "Tangled's command line cannot work with private repositories yet"
UNSEEN_REPOSITORY = re.compile(r"repository `[^`]+`( of `[^`]+`)? was not found$", re.IGNORECASE)
# The first pattern that `tangled`'s words match decides.
KINDS = tuple((kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in (
    (SignedOut, r"not logged in|log in again|run `tangled auth login|401 Unauthorized"),
    (Offline, r"could not reach the server|error sending request|dns error|connection (refused|reset)"),
    (NoAccess, r"403 Forbidden|only the owner and collaborators|contribution policy"),
    (NotFound, r" was not found$|404 Not Found"),
))


class Repository(NamedTuple):
    did: str
    owner: str  # its DID
    path: str  # <owner's handle>/<name>, as in its links
    object_format: Optional[str]  # None before the first push
    knot: str  # the host of its git server
    spindle: Optional[str]  # what runs its CI: `did:web:<host>`, or an address

    @property
    def url(self) -> str:
        return "%s/%s" % (WEB, self.path)


class Round(NamedTuple):
    head: str
    base: str
    branch: str


# Ids


def shown(ident: Id) -> str:
    key = _key(ident)
    return "#" + key if key.isdigit() else key


def id_in(text: str) -> Optional[Id]:
    """An AT-URI, a link or a key. `resolved` makes an AT-URI of the others."""
    text = text.strip()
    if AT_URI.fullmatch(text) or LINK.fullmatch(text):
        return text
    found = KEY.fullmatch(text)
    return None if not found else int(found.group(1)) if found.group(1).isdigit() else found.group(1)


def is_id(ident: Any) -> bool:
    return isinstance(ident, str) and bool(AT_URI.fullmatch(ident))


def _key(ident: Id) -> str:
    found = AT_URI.fullmatch(str(ident)) or LINK.fullmatch(str(ident))
    return found.group(2) if found else str(ident)


def resolved(root: str, ident: Id) -> Id:
    repository = _repository(root)
    named, linked = AT_URI.fullmatch(str(ident)), LINK.fullmatch(str(ident))
    if named and named.group(1) != repository.did or linked and linked.group(1).lstrip("@") not in (
            repository.path, "%s/%s" % (repository.owner, repository.path.split("/")[1])):
        raise NotFound("%s is not in %s" % (ident, repository.path))
    return "at://%s/%s/%s" % (repository.did, TICKETS, _key(ident))


# Asking `tangled`


def start(args: List[str], env: Dict[str, str], seconds: float, text: Optional[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["tangled"] + args, input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=seconds, env=env)


def run_tangled(args: List[str], seconds: float, text: Optional[str] = None) -> subprocess.CompletedProcess:
    try:
        return start(args, identity.tangled_environment(), seconds, text)
    except subprocess.TimeoutExpired:
        raise Offline("Tangled could not be reached")
    except FileNotFoundError:
        raise NotInstalled("Tangled was not asked: `tangled` is not installed. Install it with " + INSTALL)


def failure_of(said: str, code: int) -> Failure:
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("Error: ")]
    reason = errors[0][len("Error: "):] if errors else lines[0] if lines \
        else "tangled exited with status %d and gave no reason" % code
    if UNSEEN_REPOSITORY.search(reason):
        return NoAccess("the project's repository is private or does not exist. " + NO_PRIVATE)
    kind = next((kind for kind, pattern in KINDS if pattern.search(reason)), Failure)
    if kind is SignedOut:
        return signed_out(reason)
    if kind is Offline:
        return Offline("Tangled could not be reached")
    if kind is NoAccess:
        return NoAccess("%s. %s may not do that there" % (reason.rstrip("."), _who()))
    return kind(reason)


def _who() -> str:
    return "Suede's account on Tangled" if identity.is_suede() else "Your account on Tangled"


def signed_out(reason: str) -> SignedOut:
    ended = re.search(r"expired|revoked|no longer valid|deleted|invalid", reason)
    how = "login has ended (%s)" % ended.group() if ended else "is not signed in"
    return SignedOut("Tangled was not asked: %s %s. %s" % (
        ("Suede's" if ended else "Suede") if identity.is_suede() else ("your" if ended else "you"),
        how if ended or identity.is_suede() else "are not signed in", identity.sign_in_command()))


def tangled(args: List[str], seconds: float = SECONDS, text: Optional[str] = None) -> str:
    proc = run_tangled(args, seconds, text)
    if proc.returncode != 0:
        raise failure_of(proc.stderr, proc.returncode)
    return proc.stdout


def _parsed(said: str):
    try:
        return json.loads(said)
    except ValueError:
        raise Unreadable("Tangled's answer cannot be read: %s" % (said.strip()[:80] or "it is empty"))


def _read(what: Callable, *raw):
    """What `what` makes of an answer, or Unreadable when that lacks or garbles something."""
    try:
        return what(*raw)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise Unreadable("Tangled's answer cannot be read: it lacks or garbles %s" % error)


def ask(root: str, args: List[str], seconds: float = SECONDS, text: Optional[str] = None):
    """What `tangled <args>` answers about the project, as whoever acts. A login that ended stops it here, because some
    questions are answered without one."""
    acting_did()
    return _parsed(tangled(args + ["--repo", _named(root), "--template", "json"], seconds, text))


def do(root: str, args: List[str], text: Optional[str] = None) -> None:
    """Has `tangled <args>` change something. It only warns, and prints nothing, when that is so already."""
    acting_did()
    tangled(args + ["--repo", _named(root)], text=text)


def _titled(title: str) -> str:
    """In one word, because `tangled` takes a title that starts with a dash for a flag."""
    return "--title=" + title


def _named(root: str) -> str:
    """The project's repository, as `--repo` takes it. `tangled` would take it from a remote called `upstream` first."""
    for address in lib.origins(root):
        found = re.fullmatch(r"(?:\w+://)?(?:[^/@]*@)?[^/:]+(?::\d+(?=/))?[:/]+(.+?)(?:\.git)?/?", address)
        if found and re.fullmatch(r"did:[^/]+|@?[^/]+/[^/]+", found.group(1)):
            return found.group(1).lstrip("@")
    raise NotOnHost("no Tangled remote")


@functools.lru_cache(maxsize=None)
def _repository_called(name: str, _as: bool) -> Repository:
    raw = _parsed(tangled(["repo", "view", "--repo", name, "--template", "json"]))
    return _read(lambda: Repository(raw["did"], raw["owner"], "%s/%s" % (raw["ownerHandle"], raw["name"]),
                                    raw["objectFormat"], raw["knot"], raw["spindle"]))


def _repository(root: str) -> Repository:
    return _repository_called(_named(root), identity.is_suede())


@functools.lru_cache(maxsize=None)
def _acting(_as: bool) -> str:
    proc = run_tangled(["auth", "status", "--template", "json"], SECONDS)
    if not proc.stdout.strip():
        raise failure_of(proc.stderr, proc.returncode)
    logins = _parsed(proc.stdout)
    wanted = identity.account().did if _as else None
    login = next((login for login in logins if (login["did"] == wanted if wanted else login["current"])), None)
    if not login:
        raise signed_out("no login")
    if login["status"] == "unreachable":
        raise Offline("Tangled could not be reached")
    if login["status"] not in ("valid", "unknown"):
        raise signed_out("the session is " + login["status"])
    return login["did"]


def acting_did() -> str:
    """The DID of whoever acts. Raises SignedOut unless their login still holds."""
    return _acting(identity.is_suede())


def forget() -> None:
    """What was asked once stays known for as long as the command runs. A process that runs several forgets between."""
    _acting.cache_clear()
    _repository_called.cache_clear()


# Pull requests


def _is_pull(raw: dict) -> bool:
    return "targetBranch" in raw["value"]


def _text(markup: Optional[dict]) -> str:
    return (markup or {}).get("text", "")


def _timestamp(text: str) -> int:
    whole = re.sub(r"\.\d+", "", text).replace("Z", "+00:00")
    return int(datetime.datetime.fromisoformat(whole).timestamp())


def _latest_round(uri: str, seconds: float = SECONDS) -> Round:
    found = _parsed(tangled(["util", "api", ROUNDS, "--field", "ticket=" + uri, "--field", "limit=1",
                             "--field", "order=desc"], seconds))
    return _read(lambda: (lambda value: Round(value["head"]["oid"], value["base"]["oid"], value["source"]["branch"]))(
        found["items"][0]["value"]))


def _round_of(raw: dict, seconds: float) -> Round:
    """The rounds of a merged pull request do not change, so what this Mac read of one, it keeps."""
    uri = raw["uri"]
    if raw["state"] != "completed":
        return _latest_round(uri, seconds)
    kept = lib.read_state(MERGED_ROUNDS).get(uri)
    if kept:
        return Round(*kept)
    found = _latest_round(uri, seconds)
    with lib.changed_state(MERGED_ROUNDS) as state:
        state[uri] = found
    return found


def _with_rounds(raws: List[dict], seconds: float) -> List[Tuple[dict, Round]]:
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        return list(zip(raws, pool.map(lambda raw: _round_of(raw, seconds), raws)))


def _listed(root: str, state: str, seconds: float, limit: int = EVERY) -> List[dict]:
    """The project's pull requests, newest first, each as `tangled` prints it."""
    return ask(root, ["pull", "list", "--state", state, "--limit", str(limit)], seconds)


def _pull_request(root: str, raw: dict, latest: Round, **more) -> PullRequest:
    uri = raw["uri"]
    return _read(lambda: PullRequest(
        id=uri, shown=shown(uri), url="%s/pulls/%s" % (_repository(root).url, _key(uri)),
        title=_text(raw["value"]["title"]), state=STATES[raw["state"]], draft=_is_stopped(root, raw),
        body=_text(raw["value"].get("body")), branch=latest.branch, head=latest.head,
        base=raw["value"]["targetBranch"], **more))


def _is_stopped(root: str, raw: dict) -> bool:
    """Whether the label or this Mac's own record says that the build stopped with a question."""
    return bool(_stopped_keys(root, raw)) or _recorded_as_stopped(raw["uri"])


def _recorded_as_stopped(uri: str) -> bool:
    """A task that goes on after its question has a second record, which knows of the pull request once `suede pr` ran."""
    records = [task for task in lib.read_state("tasks").values() if task.get("pr_id") == uri and "pr_opened" in task]
    return bool(records) and bool(max(records, key=lambda task: task["pr_opened"]).get("draft"))


def _stopped_keys(root: str, raw: dict) -> List[str]:
    """The labels on it that say so, which for almost every pull request takes no question."""
    keys = [label["key"] for label in raw["value"].get("tangledLabels", [])]
    names = _labels(root) if keys else {}
    return [key for key in keys if names.get(key) == STOPPED]


def _labels(root: str) -> Dict[str, str]:
    """The name of each label of the project, by its key."""
    found = ask(root, ["label", "list", "--limit", "1000"])
    return _read(lambda: {label["key"]: label["name"] for label in found})


def _viewed(root: str, uri: str) -> dict:
    return ask(root, ["pull", "view", _key(uri), "--comments", "--no-patch"])


def pull_request(root: str, ident: Id) -> Optional[PullRequest]:
    uri = resolved(root, ident)
    try:
        raw = _viewed(root, uri)
    except NotFound:
        return None
    # `tangled` shows an issue here too, with only a warning.
    if not _read(_is_pull, raw):
        return None
    latest = _latest_round(uri)
    return _pull_request(root, raw, latest, comments=_read(lambda: [_text(said["body"]) for said in raw["comments"]]))


def files(root: str, pr: PullRequest) -> List[str]:
    """The base that a round names is the word of whoever submitted it, so while the commit is not on the base yet, git
    finds where the two parted."""
    _fetch(root, pr.base)
    if lib.git(["cat-file", "-e", pr.head + "^{commit}"], root)[0] != 0:
        _fetch(root, pr.branch if pr.state == OPEN else pr.head)
    span = ["%s..%s" % (_latest_round(str(pr.id)).base, pr.head)] if _is_on_base(root, pr.head, pr.base) \
        else ["origin/%s...%s" % (pr.base, pr.head)]
    code, names, errors = lib.read(["git", "diff", "--name-only", "--no-renames", "-z"] + span, cwd=root)
    if code != 0:
        raise Failure("cannot tell which files %s changes: %s" % (pr.shown, lib.tail(errors)))
    return names.split("\0")[:-1]


def pull_request_from(root: str, branch: Optional[str] = None) -> Optional[PullRequest]:
    wanted = branch or lib.current_branch(root)
    try:
        found = [raw for raw, latest in _with_rounds(_listed(root, "all", SECONDS), SECONDS)
                 if latest.branch == wanted]
    except NotOnHost:
        return None
    # An open one comes first, although a branch's later pull request may have been merged.
    best = next((raw for raw in found if raw["state"] == "open"), found[0] if found else None)
    return pull_request(root, best["uri"]) if best else None


def state_of(ident: str) -> str:
    did, key = AT_URI.fullmatch(ident).groups()
    raw = _parsed(tangled(["pull", "view", key, "--no-patch", "--repo", did, "--template", "json"]))
    return _read(lambda: STATES[raw["state"]])


def own_open_pull_requests(root: str, seconds: float = SECONDS) -> List[PullRequest]:
    """Those of whoever asks and those of Suede, which on Tangled are two accounts."""
    suede = identity.recorded()
    ours = {acting_did(), suede.did if suede else None}
    raws = [raw for raw in _listed(root, "open", seconds) if raw["author"]["did"] in ours]
    if not raws:
        return []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        runs = pool.submit(_pipelines, root, ["--trigger", "pull-request", "--limit", str(RUNS_READ)], seconds)
        comments = pool.map(lambda raw: ask(root, ["pull", "view", _key(raw["uri"]), "--comments", "--no-patch"],
                                            seconds)["comments"], raws)
        found = _with_rounds(raws, seconds)
        return [_pull_request(root, raw, latest, comments=[_text(comment["body"]) for comment in said],
                              checks=[_result(check) for check in _checks_in(root, runs.result(), latest.head,
                                                                             raw["uri"])])
                for (raw, latest), said in zip(found, comments)]


def _result(check: Check) -> str:
    return check.bucket if check.bucket in (PASSED, PENDING) else FAILED


def merged_pull_requests(root: str, seconds: float) -> List[PullRequest]:
    """Fewer than GitHub's, because each takes a question of its own. A merge by Suede is a merge commit, which git sees
    by itself."""
    raws = [raw for raw in _listed(root, "closed", seconds, MERGED_READ) if raw["state"] == "completed"]
    return [_pull_request(root, raw, latest) for raw, latest in _with_rounds(raws, seconds)]


def every_pull_request_from(root: str, branch: str, seconds: float) -> List[PullRequest]:
    return [_pull_request(root, raw, latest) for raw, latest in _with_rounds(_listed(root, "all", seconds), seconds)
            if latest.branch == branch]


def head_ref(pr: PullRequest) -> str:
    return pr.head


def diff(root: str, pr: PullRequest) -> str:
    latest = _latest_round(str(pr.id))
    code, text, errors = lib.read(["git", "diff", latest.base, latest.head], cwd=root)
    if code != 0:
        raise Failure("cannot read the diff of %s: %s" % (pr.shown, lib.tail(errors)))
    return text


def open_pull_request(root: str, title: str, body: str, branch: str, base: str, draft: bool) -> PullRequest:
    created = ask(root, ["pull", "create", "--from", branch, "--to", base, _titled(title), "--body", "-"], text=body)
    uri = _read(lambda: created["uri"])
    if draft:
        _mark_stopped(root, uri)
    opened = _once_shown(lambda: pull_request(root, uri))
    if not opened:
        raise Failure("the PR was created as %s, but Tangled does not show it yet; run the same command again" % uri)
    return opened


def _once_shown(question: Callable, seconds: int = SECONDS_TO_SHOW):
    """The answer once there is one. Tangled saves a change at once, and can take some seconds to show it."""
    answer = question()
    while not answer and seconds > 0:
        time.sleep(1)
        seconds -= 1
        answer = question()
    return answer


def update_pull_request(root: str, pr: PullRequest, words: Optional[Tuple[str, str]] = None,
                        draft: Optional[bool] = None) -> None:
    if pr.state != OPEN:
        raise Failure("%s is %s, so it takes no more commits; start a new task" % (pr.shown, pr.state.lower()))
    key = _key(pr.id)
    if words:
        title, body = words
        do(root, ["pull", "edit", key, _titled(title), "--body", "-"], text=body)
    head = _head(root)
    if _latest_round(str(pr.id)).head != head:
        do(root, ["pull", "resubmit", key, "--head", head, "--source-branch", pr.branch])
        if not _once_shown(lambda: _latest_round(str(pr.id)).head == head):
            raise Failure("the latest round of %s is not at the pushed %s; run the same command again"
                          % (pr.shown, head[:8]))
    if draft is None:
        return
    if draft:
        _mark_stopped(root, str(pr.id))
    else:
        _clear_stopped(root, str(pr.id))


def _head(root: str) -> str:
    return lib.git(["rev-parse", "HEAD"], root)[1]


def _mark_stopped(root: str, uri: str) -> None:
    if STOPPED not in _labels(root).values():
        do(root, ["label", "create", STOPPED])
    do(root, ["pull", "label", _key(uri), STOPPED])


def _clear_stopped(root: str, uri: str) -> None:
    if _stopped_keys(root, ask(root, ["pull", "view", _key(uri), "--no-patch"])):
        do(root, ["pull", "label", _key(uri), "--remove", STOPPED])


def comment_on(root: str, pr: PullRequest, text: str) -> None:
    do(root, ["comment", "create", _key(pr.id), "--body", "-", "--revision", pr.head], text=text)


def close_pull_request(root: str, ident: Id) -> None:
    do(root, ["pull", "close", _key(ident)])


def _pushed(root: str, branch: str) -> Optional[str]:
    """The commit that the branch is at on Tangled, or None without the branch. ssh can print warnings beside it."""
    try:
        listed = git_access.run(["ls-remote", "origin", "refs/heads/" + branch], root)
    except git_access.Failure as failure:
        raise Failure(str(failure))
    found = re.search(r"^(\w+)\trefs/heads/", listed, re.MULTILINE)
    return found.group(1) if found else None


def round_line(root: str, pr: PullRequest) -> Optional[str]:
    """What to say when someone pushed to the branch and did not resubmit."""
    if pr.state != OPEN:
        return None
    pushed = _pushed(root, pr.branch)
    if not pushed or pushed == pr.head:
        return None
    return "%s is at %s, ahead of the pull request's latest round, which is at %s: `suede pr` submits it" \
        % (pr.branch, pushed[:8], pr.head[:8])


# Merging


def landed(root: str, pr: PullRequest) -> bool:
    """Whether a merge of the latest round by Suede is on the base already, and what follows it is not done."""
    return not lib.read_state(MERGES).get(str(pr.id), {}).get("finished") and _landed_merge(root, pr) is not None


def _landed_merge(root: str, pr: PullRequest) -> Optional[str]:
    kept = lib.read_state(MERGES).get(str(pr.id))
    if not kept or kept["head"] != pr.head:
        return None
    _fetch(root, pr.base)
    return kept["commit"] if _is_on_base(root, kept["commit"], pr.base) else None


def _is_on_base(root: str, commit: str, base: str) -> bool:
    return lib.git(["merge-base", "--is-ancestor", commit, "origin/" + base], root)[0] == 0


def _fetch(root: str, *branches: str) -> None:
    try:
        git_access.run(["fetch", "origin"] + list(branches), root)
    except git_access.Failure as failure:
        raise Failure(str(failure))


def recorded_merges() -> List[str]:
    """Each merge commit that Suede made to push."""
    return [kept["commit"] for kept in lib.read_state(MERGES).values()]


def merge(root: str, pr: PullRequest) -> None:
    commit = _landed_merge(root, pr) or _land(root, pr)
    try:
        _finish_merge(root, pr)
    except (Failure, git_access.Failure) as failure:
        raise Unfinished("%s is merged into %s as %s, but not everything after that is done: %s\nRun the same command "
                         "again to finish it" % (pr.shown, pr.base, commit[:8], failure))
    with lib.changed_state(MERGES) as state:
        state[str(pr.id)]["finished"] = True


def _land(root: str, pr: PullRequest) -> str:
    """Puts a merge commit of the round's commit on the base. Until the push, nothing of the project changes."""
    _fetch(root, pr.base, pr.branch)
    with tempfile.TemporaryDirectory(prefix="suede-merge-") as folder:
        tree = os.path.join(folder, "tree")
        _git(root, ["worktree", "add", "--detach", tree, "origin/" + pr.base])
        try:
            commit = _merge_commit(tree, pr)
            _refuse_when_changed(root, pr)
            with lib.changed_state(MERGES) as state:
                state[str(pr.id)] = {"commit": commit, "head": pr.head}
            _push_base(root, tree, pr, commit)
        finally:
            _git(root, ["worktree", "remove", "--force", tree])
    return commit


def _git(cwd: str, args: List[str], env: Optional[Dict[str, str]] = None) -> str:
    code, said, errors = lib.read(["git"] + args, cwd=cwd, env=env)
    if code != 0:
        raise Failure("`git %s` failed: %s" % (args[0], lib.tail(said + errors)))
    return said.strip()


def _merge_commit(tree: str, pr: PullRequest) -> str:
    """The project's hooks have no say in it: the gate has judged this commit already."""
    _git(tree, ["-c", "core.hooksPath=" + os.devnull, "merge", "--no-ff", "-m", "%s (%s)" % (pr.title, pr.shown),
                "-m", pr.url, pr.head], identity.commit_environment(on_tangled=True))
    return _git(tree, ["rev-parse", "HEAD"])


def _refuse_when_changed(root: str, pr: PullRequest) -> None:
    raw = ask(root, ["pull", "view", _key(pr.id), "--no-patch"])
    head = _latest_round(str(pr.id)).head
    if head != pr.head:
        raise Failure("a new round arrived while this ran: %s is now at %s, and the review and CI were of %s"
                      % (pr.shown, head[:8], pr.head[:8]))
    if raw["state"] != "open":
        raise Failure("%s was %s while this ran" % (pr.shown, STATES[raw["state"]].lower()))
    if _is_stopped(root, raw):
        raise Failure("%s was marked as stopped while this ran" % pr.shown)


def _push_base(root: str, tree: str, pr: PullRequest, commit: str) -> None:
    before = _git(root, ["rev-parse", "origin/" + pr.base])
    try:
        git_access.run(["push", "origin", "%s:refs/heads/%s" % (commit, pr.base)], tree, more={ALLOW_BASE_PUSH: "1"})
    except git_access.Failure as failure:
        # The connection can drop after the push has landed.
        try:
            _fetch(root, pr.base)
        except Failure:
            raise Unfinished("%s may be merged: the connection dropped during the push. Run the same command again, "
                             "which finds out and goes on from there\n%s" % (pr.shown, failure))
        if _is_on_base(root, commit, pr.base):
            return
        moved = _git(root, ["rev-parse", "origin/" + pr.base]) != before
        raise Failure("%s moved while this ran; run the same command again" % pr.base if moved else str(failure))


def _finish_merge(root: str, pr: PullRequest) -> None:
    key = _key(pr.id)
    if ask(root, ["pull", "view", key, "--no-patch"])["state"] == "open":
        do(root, ["pull", "merge", "--manual", key])
    for issue_key in _closed_by(root, pr.body):
        try:
            raw = ask(root, ["issue", "view", issue_key])
        except NotFound:
            continue
        if not _is_pull(raw) and raw["state"] == "open":
            do(root, ["issue", "close", issue_key])
    # One that someone pushed to after the last round holds work that was not merged.
    if _pushed(root, pr.branch) == pr.head:
        git_access.run(["push", "--force-with-lease=%s:%s" % (pr.branch, pr.head), "origin", ":refs/heads/" + pr.branch],
                       root)


def _closed_by(root: str, body: str) -> List[str]:
    """The keys of the project's own tickets that a description closes."""
    keys = []
    for found in CLOSING.finditer(body):
        try:
            keys.append(_key(resolved(root, id_in(found.group(1)))))
        except NotFound:
            continue
    return list(dict.fromkeys(keys))


def _key_named(text: str) -> str:
    return _key(id_in(text))


def revert_command(root: str, pr: PullRequest) -> str:
    merges = _git(root, ["rev-list", "--merges", "--first-parent", "--parents", "origin/" + pr.base]).splitlines()
    commit = next((line.split()[0] for line in merges if line.split()[2] == pr.head), None)
    if not commit:
        raise Failure("%s has no merge commit of %s" % (pr.base, pr.head[:8]))
    branch = "revert-" + _key(pr.id)
    return ("git fetch origin %s && git switch --no-track -c %s origin/%s && git revert --no-edit -m 1 %s && "
            "git push origin %s && tangled pull create --fill && git switch -" % (pr.base, branch, pr.base, commit,
                                                                                 branch))


def reverted(root: str, subjects: List[str]) -> List[Id]:
    """Each once, although a revert and the merge of its pull request both say it."""
    keys = [_key_named(found.group(1)) for found in map(REVERTED.match, subjects) if found]
    return [resolved(root, key) for key in dict.fromkeys(keys)]


# Checks


def mark_gate(_root: str, _commit: str, _passed: bool, _description: str) -> None:
    """Tangled has no place for it."""


def shows_gate_passed(_root: str, _commit: str) -> bool:
    return False


def gate_trace(commit: str) -> str:
    return "this Mac has no record of merging head %s" % commit[:8]


def _pipelines(root: str, filters: List[str], seconds: float = SECONDS) -> List[dict]:
    return ask(root, ["pipeline", "list"] + filters, seconds)


def _link(root: str, pipeline: dict, workflow: dict) -> str:
    return "%s/pipelines/%s/workflow/%s" % (_repository(root).url, pipeline["id"], workflow["id"])


def _time(text: Optional[str]) -> Optional[int]:
    return _timestamp(text) if text else None


def _checks_in(root: str, pipelines: List[dict], head: str, uri: str) -> List[Check]:
    """The workflows of the newest pipeline that ran for this commit as a round of this pull request. One that a push
    started says nothing about it."""
    def read() -> List[Check]:
        ours = [run for run in pipelines if run["commit"] == head and run["trigger"]["$type"] == PULL_REQUEST_EVENT
                and run["trigger"].get("pull", uri) == uri]
        if not ours:
            return []
        newest = max(ours, key=lambda run: _timestamp(run["createdAt"]))
        return [Check(workflow["id"], BUCKETS.get(workflow["status"], workflow["status"]), _link(root, newest, workflow),
                      _time(workflow.get("startedAt")), _time(workflow.get("finishedAt")))
                for workflow in newest["workflows"]]
    return _read(read)


def checks(root: str, pr: PullRequest) -> List[Check]:
    runs = _pipelines(root, ["--revision", pr.head, "--trigger", "pull-request", "--limit", str(RUNS_READ)])
    return _checks_in(root, runs, pr.head, str(pr.id))


def _left_by_ci(root: str, pr: PullRequest) -> List[str]:
    """What is wrong with the commits that CI could not tell: it does not read the description, which a raised limit
    must be stated in, and in a private repository it has no base to compare with."""
    base = "origin/" + pr.base
    parted = _git(root, ["merge-base", base, pr.head])
    try:
        old, new = (body_checks.contract_at(root, commit) for commit in (parted, pr.head))
    except ValueError as error:
        return ["suede.json is not valid JSON at %s, or where it left %s: %s" % (pr.head[:8], base, error)]
    markers = body_checks.added_markers(root, [parted, pr.head], new.get("marker_ignore"))
    return ["the PR description: " + problem for problem in body_checks.unasked_raises(old, new, base, pr.body)] + (
        ["stub or hack markers added:\n    " + "\n    ".join(markers)] if markers else [])


def ci_gaps(root: str, pr: PullRequest, found: List[Check]) -> List[str]:
    """Those of CI each with its link. Once it ran, the commits must be here: `files` fetches them."""
    wording = ["the PR description does not meet the format: " + problem for problem in body_checks.lint_pr_body(pr.body)]
    if not found:
        return wording + ["no pull request pipeline ran for %s (%s/pipelines); one that a push started does not count"
                % (pr.head[:8], _repository(root).url)]
    names = {os.path.splitext(check.name)[0] for check in found}
    gaps = wording + _left_by_ci(root, pr) + ([] if WORKFLOW in names else [
        "the pipeline has no `%s` workflow, only %s: %s" % (
            WORKFLOW, ", ".join(check.name for check in found), found[0].link)])
    return gaps + ["`%s` is %s: %s" % (check.name, check.bucket, check.link) for check in found
                   if check.bucket != PASSED]


def failed_log(root: str, check: Check, most: int) -> str:
    """The step that failed: its name, at most the last `most` lines that it printed, and how it ended. What the machine
    and the other steps printed is left out. Steps can overlap: Tangled offers a debug shell before the failed one
    ends."""
    pipeline = check.link.split("/pipelines/")[1].split("/")[0]
    acting_did()
    said = tangled(["pipeline", "logs", "--json", "--pipeline", pipeline, "--repo", _named(root), check.name])
    frames = [_parsed(line) for line in said.split("\n") if line]
    log = _read(_failed_step, frames, most)
    if log is None:
        raise Failure("none of its steps failed: " + check.link)
    return log


def _failed_step(frames: List[dict], most: int) -> Optional[str]:
    """None when none did. A run that is out of time stops in a step, which then has no end."""
    ends = {frame["step"]: frame for frame in frames if frame.get("status") == "end"}
    started = [frame for frame in frames if frame.get("status") == "start"]
    failed = next((step for step in started if ends.get(step["step"], {}).get("outcome") not in (None, "success")),
                  next((step for step in started if step["step"] not in ends), None))
    if not failed:
        return None
    printed = "".join(frame["content"] for frame in frames if frame["step"] == failed["step"] and "stream" in frame)
    lines = printed.splitlines()
    left_out = ["(%d lines left out)" % (len(lines) - most)] if len(lines) > most else []
    how = "failed" if failed["step"] in ends else "did not end"
    return "\n".join(["\u25b8 " + failed["content"]] + left_out + lines[-most:]
                     + ["\u2717 %s %s" % (failed["content"], how)])


def red_runs(root: str, base: str) -> List[str]:
    pipelines = _pipelines(root, ["--trigger", "push", "--limit", str(RUNS_READ)])
    runs = _read(lambda: [
        {"path": workflow["definition"]["source"].get("path", ""), "created_at": _timestamp(run["createdAt"]),
         "conclusion": CONCLUSIONS.get(workflow["status"]), "html_url": _link(root, run, workflow)}
        for run in pipelines if run["trigger"].get("ref") == "refs/heads/" + base for workflow in run["workflows"]])
    return gate.red_runs(runs, lib.tracked_files(root, "origin/" + base, WORKFLOW_FOLDER))


def behind_by(root: str, base: str, head: str) -> int:
    return int(_git(root, ["rev-list", "--count", "%s..origin/%s" % (head, base)]))


# Issues


def _issue(root: str, raw: dict, names: Dict[str, str], said: Optional[List[dict]] = None) -> Issue:
    uri, value = raw["uri"], raw["value"]
    suede = identity.recorded()
    repository = _repository(root)
    return _read(lambda: Issue(
        uri, shown(uri), title=_text(value["title"]), state=OPEN if raw["state"] == "open" else CLOSED,
        url="%s/issues/%s" % (repository.url, _key(uri)),
        labels=[names[label["key"]] for label in value.get("tangledLabels", []) if label["key"] in names],
        milestone=None, body=_text(value.get("body")), author=raw["author"]["did"],
        created=_timestamp(value["createdAt"]),
        comments=None if said is None else [Comment(each["editor"], each["createdAt"], _text(each["body"]))
                                            for each in said],
        trusted=[repository.owner] + ([suede.did] if suede else []), editor=value.get("x-tngl-editor")))


def _issues(root: str, state: str, limit: int, seconds: float) -> List[dict]:
    return ask(root, ["issue", "list", "--state", state, "--limit", str(min(limit, EVERY))], seconds)


def open_issues(root: str, limit: int = EVERY, seconds: float = SECONDS) -> List[Issue]:
    return [_issue(root, raw, {}) for raw in _issues(root, "open", limit, seconds)]


def issues(root: str, closed_too: bool, whole: bool) -> List[Issue]:
    raws = _issues(root, "all" if closed_too else "open", EVERY, SECONDS)
    names = _names_of_labels(root, raws)
    if not whole:
        return [_issue(root, raw, names) for raw in raws]
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        viewed = pool.map(lambda raw: ask(root, ["issue", "view", _key(raw["uri"]), "--comments"]), raws)
        return [_issue(root, raw, names, raw["comments"]) for raw in viewed]


def _names_of_labels(root: str, raws: List[dict]) -> Dict[str, str]:
    return _labels(root) if any(raw["value"].get("tangledLabels") for raw in raws) else {}


def issue(root: str, ident: Id, whole: bool = False) -> Issue:
    uri = resolved(root, ident)
    raw = ask(root, ["issue", "view", _key(uri)] + (["--comments"] if whole else []))
    if _read(_is_pull, raw):
        raise IsPullRequest("%s is a pull request, not an issue" % shown(uri))
    return _issue(root, raw, _names_of_labels(root, [raw]), raw["comments"] if whole else None)


def create_issue(root: str, title: str, body_file: str, labels: Iterable[str] = ()) -> Issue:
    with open(body_file, encoding="utf-8") as handle:
        body = handle.read()
    created = ask(root, ["issue", "create", _titled(title), "--body", "-"]
                  + [arg for name in labels for arg in ("--label", name)], text=body)
    uri = _read(lambda: created["uri"])
    return Issue(uri, shown(uri), title=title, url="%s/issues/%s" % (_repository(root).url, _key(uri)))


def close_issue(root: str, ident: Id, reason: Optional[str] = None, duplicate_of: Optional[Id] = None,
                comment: Optional[str] = None) -> None:
    """Tangled keeps no reason, so a comment says one that is not plain."""
    key = _key(ident)
    said = comment or ("Closed as not planned." if reason == "not planned" else None)
    if said:
        do(root, ["comment", "create", key, "--body", "-"], text=said)
    do(root, ["issue", "close", key])


def closing_line(ident: Id) -> str:
    return "Closes %s" % shown(ident)


def closes(root: str, text: str, ident: Id) -> bool:
    return _key(ident) in _closed_by(root, text)


# Access


def can_push(root: str, _seconds: float = SECONDS) -> bool:
    try:
        git_access.check_push(root)
    except git_access.Failure as failure:
        if failure.cause in (git_access.REFUSED, git_access.MISSING):
            return False
        raise _unanswered(failure)
    return True


def _unanswered(failure: git_access.Failure) -> Failure:
    return Offline("Tangled could not be reached") if failure.cause in git_access.AWAY else Failure(str(failure))


def worker_trouble(root: str) -> Optional[str]:
    """Why Suede cannot work on the project, or None. Its git server says whether Suede may push there."""
    with identity.acting_as_suede():
        trouble, is_shut_out = _suedes_trouble(root)
    return "%s %s" % (trouble, _invitation(root)) if is_shut_out else trouble


def _suedes_trouble(root: str) -> Tuple[Optional[str], bool]:
    """What Suede meets, and whether being let in clears it."""
    from . import tangled_login  # which imports this module
    account = identity.account()
    try:
        git_access.check_push(root)
    except git_access.Failure as failure:
        if failure.cause == git_access.MISSING:
            return "Suede's account does not see %s: it is private, or there is no such repository. %s." % (
                _named(root), NO_PRIVATE), True
        if failure.cause != git_access.REFUSED:
            raise _unanswered(failure)
        # Tangled refuses the key of an account that may push nowhere too.
        if not failure.may_not_push and tangled_login.asked_about_key(account.handle, account.key)[0] is False:
            return "Tangled refused Suede's own key. It is not on the account @%s. %s" % (
                account.handle, identity.sign_in_command()), False
        return "Suede's account cannot push to %s." % _path_and_owner(root)[0], True
    acting_did()
    try:
        _repository(root)
    except NoAccess:
        return "Suede may push to %s, but it is private, and %s" % (_named(root), NO_PRIVATE), False
    return None, False


def _path_and_owner(root: str) -> Tuple[str, str, bool]:
    """<owner>/<name>, the owner's DID or handle, and whether `tangled` finds the repository. When it does not, the first
    two are what the address in `origin` says."""
    try:
        repository = _repository(root)
        return repository.path, repository.owner, True
    except NoAccess:
        path = _named(root)
        return path, path.split("/")[0], False


def _invitation(root: str) -> str:
    """How the repository's owner lets Suede in. Only the person's own logins tell whether that is the person. For a
    repository that `tangled` does not find, its page is the only way."""
    account, (path, owner, is_found) = identity.account(), _path_and_owner(root)
    command = "tangled repo collaborator add %s --repo %s" % (account.did, path)
    page = "at %s, under Settings \u2192 Access: add %s" % (
        "%s/%s/settings" % (WEB, path) if "/" in path else "its page on " + WEB, account.handle)
    if not is_found:
        return "Its owner lets it in " + page
    logins = _persons_logins()
    own = next((login for login in logins if owner in (login["did"], login["handle"])), None)
    if own:
        return "You let it in with this command:\n  %s%s" % (
            command, "" if own["current"] else " --user " + own["handle"])
    if logins and "/" in path:
        return "%s lets it in %s" % (path.split("/")[0], page)
    return "Its owner lets it in with this command:\n  %s\nFor an organisation's repository, its owner does it %s" % (
        command, page)


def _persons_logins() -> List[dict]:
    """Empty where Suede acts, which may not use them."""
    if identity.is_suede():
        return []
    said = run_tangled(["auth", "status", "--template", "json"], SECONDS).stdout
    return _parsed(said) if said.strip() else []


def worker_hosts(root: str) -> List[str]:
    """What a worker reaches on Tangled: the site, and the hosts of the repository and of its CI."""
    repository = _repository(root)
    services = [service for service in (repository.knot, repository.spindle) if service]
    return ["tangled.org", "api.tangled.org"] + [SERVICE_HOST.match(service).group(1) for service in services]
