"""Tangled as the host of a project's pull requests and issues. Only this module and `tangled_client.py`, which asks
Tangled's services, know its records, links and names, apart from the guard's rules and `tangled_login.py`. `host.py`
says what each function means, and is what the rest of Suede calls.

An issue and a pull request are both tickets, whose id here is their AT-URI: at://<repository>/<collection>/<key>. The
key is what a person sees, and is not always a number. A pull request is a series of rounds, each of one fixed commit;
a push alone makes no round.

The knot that holds the repository has each record as it is now. The index, which lists them, can lag some seconds. It
reads a private repository only for some days after it was let in, and then lists nothing without a word of why, so
`_repository` lets it in again first.
"""
import concurrent.futures
import contextvars
import datetime
import functools
import os
import re
import tempfile
import time
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from . import checks as body_checks, gate, git_access, host_choice, identity, lib, tangled_client, tangled_session
from .host_types import CLOSED, FAILED, MERGED, OPEN, PASSED, PENDING, SECONDS, Check, Comment, Failure, Id, \
    IsPullRequest, Issue, NoAccess, NotFound, NotOnHost, Offline, PullRequest, Unfinished, Unreadable
from .tangled_client import TICKET, Client, Written

# No list has more than this, newest first.
EVERY = 1000
AT_ONCE = 16
WEB = "https://tangled.org"
PULL_REQUEST_EVENT, PUSH_EVENT = "org.tangled.event.pullRequest", "org.tangled.event.push"
STATES = {"open": OPEN, "closed": CLOSED, "completed": MERGED}
AT_URI = re.compile(r"at://([^/]+)/[^/]+/([^/]+)")
LINK = re.compile(r"https?://[^/]+/([^/]+/[^/]+)/(?:issues|pulls)/([\w.~:-]+)(?:[/?#].*)?")
KEY = re.compile(r"#?([0-9]+|[2-7][2-7a-z]{12})")
# What a description can name a ticket by, after a word that closes it.
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+\[?"
                     r"(at://[^\s/]+/[^\s/]+/[\w.~:-]+|https?://[^\s/]+/[^\s/]+/[^\s/]+/issues/[\w.~:-]+"
                     r"|#[0-9]+\b|[2-7][2-7a-z]{12}\b)", re.IGNORECASE)
REVERTED = re.compile(r'Revert ".*\((#[0-9]+|[2-7][2-7a-z]{12})\)"')
STOPPED = "suede: stopped"
STOPPED_KEY = "suede-stopped"
WORKFLOW = "suede-ci"
CHECKS_STEP = "Suede checks"
WORKFLOW_FOLDER = ".tangled/workflows/"
BUCKETS = {"success": "pass", "pending": "pending", "running": "pending"}
CONCLUSIONS = {"success": "success", "failed": "failure", "timeout": "timed_out"}
RUNS_READ = 100
MERGED_READ = 30
MERGED_ROUNDS = "tangled-merged"
MERGES = "tangled-merges"
SECONDS_TO_SHOW = 15
ALLOW_BASE_PUSH = "SUEDE_ALLOW_PROTECTED_PUSH"

# The DIDs of the private repositories that this Mac has worked with, by <owner's DID>/<name>.
PRIVATE = "tangled-private"


class Repository(NamedTuple):
    held: tangled_client.Repository
    path: str  # <owner's handle>/<name>, as in its links

    @property
    def did(self) -> str:
        return self.held.did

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
            repository.path, "%s/%s" % (repository.held.owner, repository.held.name)):
        raise NotFound("%s is not in %s" % (ident, repository.path))
    return "at://%s/%s/%s" % (repository.did, TICKET, _key(ident))


# Asking Tangled


@functools.lru_cache(maxsize=None)
def _client_of(owner: str, _as_suede: bool) -> Client:
    return Client(tangled_session.acting(owner))


def _client(root: str) -> Client:
    """Whoever acts. A person with several logins acts as the one that owns the project, if one does."""
    return _client_of(_named(root).split("/")[0], identity.is_suede())


def acting_did(owner: str = "") -> str:
    """The DID of whoever acts. Raises SignedOut unless their login still holds."""
    client = _client_of(owner, identity.is_suede())
    client.viewer()
    return client.session.did


def _read(what: Callable, *raw):
    """What `what` makes of an answer, or Unreadable when that lacks or garbles something."""
    try:
        return what(*raw)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise Unreadable("Tangled's answer cannot be read: it lacks or garbles %s" % error)


def _at_once(question: Callable, about: Iterable) -> List:
    """What `question` answers about each, asked at the same time and under the caller's own `within`."""
    about = list(about)
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        asked = [pool.submit(contextvars.copy_context().run, question, each) for each in about]
        return [each.result() for each in asked]


def _named(root: str) -> str:
    """The project's repository by its address: <owner>/<name>, or its DID."""
    for address in lib.origins(root):
        found = re.fullmatch(r"(?:\w+://)?(?:[^/@]*@)?[^/:]+(?::\d+(?=/))?[:/]+(.+?)(?:\.git)?/?", address)
        if found and re.fullmatch(r"did:[^/]+|@?[^/]+/[^/]+", found.group(1)):
            return found.group(1).lstrip("@")
    raise NotOnHost("no Tangled remote")


@functools.lru_cache(maxsize=None)
def _repository_called(client: Client, name: str) -> Repository:
    try:
        if "/" not in name:
            held = client.repository_at(name)
            owner = tangled_client.account(held.owner)
        else:
            handle, _, called = name.partition("/")
            owner = tangled_client.account(handle)
            try:
                held = client.repository(owner.did, called)
            except NotFound:
                held = _not_in_index(client, owner.did, called)
    except (NoAccess, NotFound):
        raise NoAccess(_unseen(name))
    if held.is_private:
        with lib.changed_state(PRIVATE) as state:
            state[_name_of(held)] = held.did
        _let_index_read(client, held)
    return Repository(held, "%s/%s" % (owner.handle, held.name))


def reached(name: str) -> Tuple[Client, Repository]:
    """The repository <owner>/<name> or with this DID, and whoever acts there."""
    client = _client_of(name.split("/")[0], identity.is_suede())
    return client, _repository_called(client, name)


def _repository(root: str) -> Repository:
    return reached(_named(root))[1]


def _name_of(held: tangled_client.Repository) -> str:
    return "%s/%s" % (held.owner, held.name.lower())


def _unseen(name: str) -> str:
    return "%s is private or does not exist. If it is private, %s" % (name, _way_in(name))


def _not_in_index(client: Client, owner: str, name: str) -> tangled_client.Repository:
    """A private repository that the index may not read at the moment. Only knots know it then, by its DID."""
    wanted = "%s/%s" % (owner, name.lower())

    def held_by(did: Optional[str]) -> Optional[tangled_client.Repository]:
        try:
            held = client.repository_at(did) if did else None
        except (NoAccess, NotFound):
            return None
        return held if held and _name_of(held) == wanted else None

    found = held_by(lib.read_state(PRIVATE).get(wanted)) or held_by(
        client.private_repository(name) if client.session.did == owner else None) or next(
        filter(None, map(held_by, client.spaces(tangled_client.KNOT))), None)
    if not found:
        raise NoAccess(wanted)
    return found


def _let_index_read(client: Client, held: tangled_client.Repository) -> None:
    def is_listed() -> bool:
        try:
            return client.repository(held.owner, held.name).did == held.did
        except NotFound:
            return False

    if is_listed():
        return
    client.refresh_lease(held)
    if not _once_shown(is_listed):
        raise Failure("Tangled does not list anything of the private repository %s at the moment. Run the same command "
                      "again" % held.name)


def forget() -> None:
    """What was asked once stays known for as long as the command runs. A process that runs several forgets between."""
    _client_of.cache_clear()
    _repository_called.cache_clear()


# Pull requests


def _is_pull(raw: dict) -> bool:
    return "targetBranch" in raw["value"]


def _text(markup: Optional[dict]) -> str:
    return (markup or {}).get("text", "")


def _timestamp(text: str) -> int:
    whole = re.sub(r"\.\d+", "", text).replace("Z", "+00:00")
    return int(datetime.datetime.fromisoformat(whole).timestamp())


def _ticket(root: str, uri: str) -> dict:
    """As the knot has it: `uri`, `cid` and `value`."""
    return _client(root).record(_repository(root).held.knot, uri)


def _state(raw: dict) -> str:
    return _read(lambda: STATES[raw["value"]["state"]])


def _latest_round(root: str, uri: str) -> Optional[Round]:
    """None for a pull request that nobody has submitted a commit to, or whose first one Tangled does not list yet."""
    found = _client(root).listed("org.tangled.temp.review.listPatches", {"ticket": uri}, 1)
    return _read(lambda value: Round(value["head"]["oid"], value["base"]["oid"], value["source"]["branch"]),
                 found[0]["value"]) if found else None


def _round_of(root: str, raw: dict) -> Optional[Round]:
    """The rounds of a merged pull request do not change, so what this Mac read of one, it keeps."""
    uri = raw["uri"]
    if _state(raw) != MERGED:
        return _latest_round(root, uri)
    kept = lib.read_state(MERGED_ROUNDS).get(uri)
    if kept:
        return Round(*kept)
    found = _latest_round(root, uri)
    if found:
        with lib.changed_state(MERGED_ROUNDS) as state:
            state[uri] = found
    return found


def _with_rounds(root: str, raws: List[dict]) -> List[Tuple[dict, Round]]:
    return [(raw, latest) for raw, latest in zip(raws, _at_once(lambda raw: _round_of(root, raw), raws)) if latest]


def _listed(root: str, state: Optional[str] = None, limit: int = EVERY) -> List[dict]:
    """The project's pull requests, newest first: each as `_ticket` gives it, with its `author`."""
    return _client(root).listed("org.tangled.repo.listPulls", dict(
        {"subject": _repository(root).did}, **({"status": state} if state else {})), limit)


def _comments(root: str, uri: str) -> List[dict]:
    """Oldest first."""
    return _client(root).listed("org.tangled.feed.listComments", {"subject": uri})[::-1]


def _pull_request(root: str, raw: dict, latest: Round, **more) -> PullRequest:
    uri = raw["uri"]
    return _read(lambda: PullRequest(
        id=uri, shown=shown(uri), url="%s/pulls/%s" % (_repository(root).url, _key(uri)),
        title=_text(raw["value"]["title"]), state=_state(raw), draft=_is_stopped(root, raw),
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
    found = _client(root).listed("org.tangled.label.listDefinitions", {"subject": _repository(root).did})
    return _read(lambda: {_key(label["uri"]): label["value"]["name"] for label in found})


def pull_request(root: str, ident: Id) -> Optional[PullRequest]:
    uri = resolved(root, ident)
    try:
        raw = _ticket(root, uri)
    except NotFound:
        return None
    latest = _latest_round(root, uri) if _read(_is_pull, raw) else None
    if not latest:
        return None
    return _pull_request(root, raw, latest, comments=_read(lambda: [
        _text(said["body"]) for said in _comments(root, uri)]))


def files(root: str, pr: PullRequest) -> List[str]:
    """The base that a round names is the word of whoever submitted it, so while the commit is not on the base yet, git
    finds where the two parted."""
    _fetch(root, pr.base)
    if lib.git(["cat-file", "-e", pr.head + "^{commit}"], root)[0] != 0:
        _fetch(root, pr.branch if pr.state == OPEN else pr.head)
    span = ["%s..%s" % (_submitted(root, pr).base, pr.head)] if _is_on_base(root, pr.head, pr.base) \
        else ["origin/%s...%s" % (pr.base, pr.head)]
    code, names, errors = lib.read(["git", "diff", "--name-only", "--no-renames", "-z"] + span, cwd=root)
    if code != 0:
        raise Failure("cannot tell which files %s changes: %s" % (pr.shown, lib.tail(errors)))
    return names.split("\0")[:-1]


def _submitted(root: str, pr: PullRequest) -> Round:
    latest = _latest_round(root, str(pr.id))
    if not latest:
        raise Failure("Tangled lists no commit of %s at the moment. Run the same command again" % pr.shown)
    return latest


def pull_request_from(root: str, branch: Optional[str] = None) -> Optional[PullRequest]:
    wanted = branch or lib.current_branch(root)
    try:
        found = [raw for raw, latest in _with_rounds(root, _listed(root))
                 if latest.branch == wanted]
    except NotOnHost:
        return None
    # An open one comes first, although a branch's later pull request may have been merged.
    best = next((raw for raw in found if _state(raw) == OPEN), found[0] if found else None)
    return pull_request(root, best["uri"]) if best else None


def state_of(ident: str) -> str:
    did = AT_URI.fullmatch(ident).group(1)
    client = _client_of("", identity.is_suede())
    return _state(client.record(tangled_client.knot_of(did), ident))


def own_open_pull_requests(root: str, seconds: float = SECONDS) -> List[PullRequest]:
    """Those of whoever asks and those of Suede, which on Tangled are two accounts."""
    suede = identity.recorded()
    with tangled_client.within(seconds):
        ours = {_client(root).session.did, suede.did if suede else None}
        found = _with_rounds(root, [raw for raw in _listed(root, "open") if raw["author"] in ours])
        if not found:
            return []
        runs = _pipelines(root, PULL_REQUEST_EVENT)
        said = _at_once(lambda each: _comments(root, each[0]["uri"]), found)
        return [_pull_request(root, raw, latest, comments=[_text(comment["body"]) for comment in comments],
                              checks=[_result(check) for check in _checks_in(root, runs, latest.head, raw["uri"])])
                for (raw, latest), comments in zip(found, said)]


def _result(check: Check) -> str:
    return check.bucket if check.bucket in (PASSED, PENDING) else FAILED


def merged_pull_requests(root: str, seconds: float) -> List[PullRequest]:
    """Fewer than GitHub's, because each takes a question of its own. A merge by Suede is a merge commit, which git sees
    by itself."""
    with tangled_client.within(seconds):
        return [_pull_request(root, raw, latest)
                for raw, latest in _with_rounds(root, _listed(root, "completed", MERGED_READ))]


def every_pull_request_from(root: str, branch: str, seconds: float) -> List[PullRequest]:
    with tangled_client.within(seconds):
        return [_pull_request(root, raw, latest) for raw, latest in _with_rounds(root, _listed(root))
                if latest.branch == branch]


def head_ref(pr: PullRequest) -> str:
    return pr.head


def diff(root: str, pr: PullRequest) -> str:
    latest = _submitted(root, pr)
    code, text, errors = lib.read(["git", "diff", latest.base, latest.head], cwd=root)
    if code != 0:
        raise Failure("cannot read the diff of %s: %s" % (pr.shown, lib.tail(errors)))
    return text


def open_pull_request(root: str, title: str, body: str, branch: str, base: str, draft: bool) -> PullRequest:
    client, held, head = _client(root), _repository(root).held, _head(root)
    ticket = _begun(root, title, base)
    if ticket:
        client.change(held, ticket.uri, lambda value: dict(value, body=_markdown(body)))
    else:
        ticket = client.add(held, TICKET, _new_ticket(title, body, targetBranch=base))
    try:
        _submit(root, ticket.uri, base, head, branch)
    except (Offline, Unfinished):
        raise  # the next run goes on with the ticket
    except Failure as failure:
        _take_back(client, held, ticket, failure)
        raise
    if draft:
        _mark_stopped(root, ticket.uri)
    opened = _once_shown(lambda: pull_request(root, ticket.uri))
    if not opened:
        raise Failure("the PR was created as %s, but Tangled does not show it yet; run the same command again"
                      % ticket.uri)
    return opened


def _new_ticket(title: str, body: str, **more) -> dict:
    return dict(more, title=_markdown(title, "#inline"), body=_markdown(body), state="open",
                createdAt=tangled_client.timestamp())


def _markdown(text: str, kind: str = "") -> dict:
    return {"$type": "org.tangled.markup.markdown" + kind, "text": text}


def _begun(root: str, title: str, base: str) -> Optional[Written]:
    """The ticket that an earlier run made before it was cut off, and that no commit was submitted to."""
    me = _client(root).session.did
    return next((Written(raw["uri"], raw["cid"]) for raw in _listed(root, "open")
                 if raw["author"] == me and (_text(raw["value"]["title"]), raw["value"]["targetBranch"]) == (title, base)
                 and not _latest_round(root, raw["uri"])), None)


def _take_back(client: Client, held: tangled_client.Repository, ticket: Written, failure: Failure) -> None:
    """Leaves no pull request behind that has no commit."""
    try:
        client.remove(held, Written(ticket.uri, client.record(held.knot, ticket.uri)["cid"]))
    except Failure as left:
        raise Unfinished("%s\nThe empty pull request %s is left behind, because it could not be deleted: %s. Run the "
                         "same command again, which goes on with it" % (failure, shown(ticket.uri), left))


def _submit(root: str, uri: str, base: str, head: str, branch: str) -> None:
    """Makes a round of the commit, which has been pushed."""
    _fetch(root, base)
    parted = _git(root, ["merge-base", "origin/" + base, head])
    _client(root).submit(_repository(root).held, uri, parted, head, branch)


def _once_shown(question: Callable):
    """The answer once there is one. Tangled saves a change at once, and can take some seconds to show it."""
    answer, seconds = question(), SECONDS_TO_SHOW
    while not answer and seconds > 0:
        time.sleep(1)
        seconds -= 1
        answer = question()
    return answer


def update_pull_request(root: str, pr: PullRequest, words: Optional[Tuple[str, str]] = None,
                        draft: Optional[bool] = None) -> None:
    if pr.state != OPEN:
        raise Failure("%s is %s, so it takes no more commits; start a new task" % (pr.shown, pr.state.lower()))
    if words:
        title, body = words
        _change(root, pr.id, lambda value: dict(value, title=_markdown(title, "#inline"), body=_markdown(body)))
    head = _head(root)
    if _submitted(root, pr).head != head:
        _submit(root, str(pr.id), pr.base, head, pr.branch)
        if not _once_shown(lambda: _submitted(root, pr).head == head):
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


def _change(root: str, ident: Id, change: Callable[[dict], dict]) -> None:
    _client(root).change(_repository(root).held, str(ident), change)


def _mark_stopped(root: str, uri: str) -> None:
    key = next((key for key, name in _labels(root).items() if name == STOPPED), None)
    if not key:
        key = STOPPED_KEY
        _client(root).add(_repository(root).held, tangled_client.LABEL,
                          {"name": STOPPED, "createdAt": tangled_client.timestamp()}, key)
    _change(root, uri, lambda value: dict(value, tangledLabels=_others(value, [key]) + _tokens([key])))


def _clear_stopped(root: str, uri: str) -> None:
    keys = _stopped_keys(root, _ticket(root, uri))
    if keys:
        _change(root, uri, lambda value: dict(value, tangledLabels=_others(value, keys)))


def _tokens(keys: Iterable[str]) -> List[dict]:
    return [{"$type": "org.tangled.label.defs#labelToken", "key": key} for key in keys]


def _others(value: dict, keys: List[str]) -> List[dict]:
    return [label for label in value.get("tangledLabels", []) if label["key"] not in keys]


def comment_on(root: str, pr: PullRequest, text: str) -> None:
    _comment(root, pr.id, text, embed={"$type": "org.tangled.embed.commit", "repo": _repository(root).did,
                                       "commit": {"oid": pr.head}})


def _comment(root: str, ident: Id, text: str, **more) -> None:
    about = _ticket(root, str(ident))
    _client(root).add(_repository(root).held, tangled_client.COMMENT, dict(
        more, body=_markdown(text), createdAt=tangled_client.timestamp(), subject={
            "$type": "com.atproto.repo.strongRef", "uri": about["uri"], "cid": about["cid"]}))


def close_pull_request(root: str, ident: Id) -> None:
    _close(root, resolved(root, ident))


def _close(root: str, uri: str) -> None:
    if _state(_ticket(root, uri)) == OPEN:
        _change(root, uri, lambda value: dict(value, state="closed"))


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
    raw = _ticket(root, str(pr.id))
    head = _submitted(root, pr).head
    if head != pr.head:
        raise Failure("a new round arrived while this ran: %s is now at %s, and the review and CI were of %s"
                      % (pr.shown, head[:8], pr.head[:8]))
    if _state(raw) != OPEN:
        raise Failure("%s was %s while this ran" % (pr.shown, _state(raw).lower()))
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
    if _state(_ticket(root, str(pr.id))) == OPEN:
        _change(root, pr.id, lambda value: dict(value, state="completed"))
    for issue_key in _closed_by(root, pr.body):
        uri = resolved(root, issue_key)
        try:
            raw = _ticket(root, uri)
        except NotFound:
            continue
        if not _is_pull(raw):
            _close(root, uri)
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
            "git push origin %s && git switch - && open '%s/pulls/new?sourceBranch=%s&targetBranch=%s'" % (
                pr.base, branch, pr.base, commit, branch, _repository(root).url, branch, pr.base))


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


def _pipelines(root: str, event: str, commits: Iterable[str] = ()) -> List[dict]:
    held = _repository(root).held
    try:
        return _client(root).pipelines(held, list(commits), event, RUNS_READ)
    except NoAccess:
        if held.is_private:
            return []  # its CI was never told of it, so nothing ran, as `ci_gaps` says
        raise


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
        return _newest_checks(root, ours)
    return _read(read)


def _newest_checks(root: str, pipelines: List[dict]) -> List[Check]:
    if not pipelines:
        return []
    newest = max(pipelines, key=lambda run: _timestamp(run["createdAt"]))
    return [Check(workflow["id"], BUCKETS.get(workflow["status"], workflow["status"]), _link(root, newest, workflow),
                  _time(workflow.get("startedAt")), _time(workflow.get("finishedAt")),
                  os.path.splitext(workflow["id"])[0] == WORKFLOW)
            for workflow in newest["workflows"]]


def checks(root: str, pr: PullRequest) -> List[Check]:
    runs = _pipelines(root, PULL_REQUEST_EVENT, [pr.head])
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
        repository = _repository(root)
        return wording + ["no pull request pipeline ran for %s (%s/pipelines); one that a push started does not count%s"
                          % (pr.head[:8], repository.url, _how_ci_starts(repository) if repository.held.is_private else "")]
    names = {os.path.splitext(check.name)[0] for check in found}
    gaps = wording + _left_by_ci(root, pr) + ([] if WORKFLOW in names else [
        "the pipeline has no `%s` workflow, only %s: %s" % (
            WORKFLOW, ", ".join(check.name for check in found), found[0].link)])
    return gaps + ["`%s` is %s: %s" % (check.name, check.bucket, check.link) for check in found
                   if check.bucket != PASSED]


def _how_ci_starts(repository: Repository) -> str:
    return ". If none ever ran for this private repository, its owner has to choose the spindle again at %s, which has " \
        "CI run for it from the next round on" % ci_settings(repository.path)


def ci_settings(path: str) -> str:
    return "%s/%s/settings/pipelines" % (WEB, path)


def _frames(root: str, check: Check) -> List[dict]:
    pipeline = check.link.split("/pipelines/")[1].split("/")[0]
    return _client(root).log(_repository(root).held, pipeline, check.name)


def _printed(frames: List[dict], step: dict) -> List[str]:
    return "".join(frame["content"] for frame in frames
                   if frame["step"] == step["step"] and "stream" in frame).splitlines()


def failed_log(root: str, check: Check, most: int) -> str:
    """The step that failed: its name, at most the last `most` lines that it printed, and how it ended. What the machine
    and the other steps printed is left out. Steps can overlap: Tangled offers a debug shell before the failed one
    ends."""
    log = _read(_failed_step, _frames(root, check), most)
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
    lines = _printed(frames, failed)
    left_out = ["(%d lines left out)" % (len(lines) - most)] if len(lines) > most else []
    how = "failed" if failed["step"] in ends else "did not end"
    return "\n".join(["\u25b8 " + failed["content"]] + left_out + lines[-most:]
                     + ["\u2717 %s %s" % (failed["content"], how)])


def checks_log(root: str, check: Check) -> List[str]:
    lines = _read(_checks_step, _frames(root, check))
    if lines is None:
        raise Failure("%s has no `%s` step" % (check.link, CHECKS_STEP))
    return lines


def _checks_step(frames: List[dict]) -> Optional[List[str]]:
    step = next((frame for frame in frames if frame.get("status") == "start" and frame["content"] == CHECKS_STEP), None)
    return _printed(frames, step) if step else None


def red_runs(root: str, base: str) -> List[str]:
    pipelines = _pipelines(root, PUSH_EVENT)
    runs = _read(lambda: [
        {"path": workflow["definition"]["source"].get("path", ""), "created_at": _timestamp(run["createdAt"]),
         "conclusion": CONCLUSIONS.get(workflow["status"]), "html_url": _link(root, run, workflow)}
        for run in pipelines if run["trigger"].get("ref") == "refs/heads/" + base for workflow in run["workflows"]])
    return gate.red_runs(runs, lib.tracked_files(root, "origin/" + base, WORKFLOW_FOLDER))


def push_checks(root: str, base: str, commit: str) -> List[Check]:
    pipelines = _pipelines(root, PUSH_EVENT, [commit])
    return _read(lambda: _newest_checks(root, [run for run in pipelines if run["commit"] == commit
                                               and run["trigger"].get("ref") == "refs/heads/" + base]))


def runs_ci(root: str, base: str) -> bool:
    pipelines = _pipelines(root, PUSH_EVENT)
    return _read(lambda: any(run["trigger"].get("ref") == "refs/heads/" + base for run in pipelines))


def behind_by(root: str, base: str, head: str) -> int:
    return int(_git(root, ["rev-list", "--count", "%s..origin/%s" % (head, base)]))


# Issues


def _issue(root: str, raw: dict, names: Dict[str, str], said: Optional[List[dict]] = None) -> Issue:
    uri, value = raw["uri"], raw["value"]
    suede = identity.recorded()
    repository = _repository(root)
    return _read(lambda: Issue(
        uri, shown(uri), title=_text(value["title"]), state=OPEN if value["state"] == "open" else CLOSED,
        url="%s/issues/%s" % (repository.url, _key(uri)),
        labels=[names[label["key"]] for label in value.get("tangledLabels", []) if label["key"] in names],
        milestone=None, body=_text(value.get("body")), author=raw["author"],
        created=_timestamp(value["createdAt"]),
        comments=None if said is None else [Comment(each["editor"], each["createdAt"], _text(each["body"]))
                                            for each in said],
        trusted=[repository.held.owner] + ([suede.did] if suede else []), editor=value.get(tangled_client.EDITOR)))


def _issues(root: str, state: Optional[str], limit: int = EVERY) -> List[dict]:
    return _client(root).listed("org.tangled.repo.listIssues", dict(
        {"subject": _repository(root).did}, **({"state": state} if state else {})), limit)


def open_issues(root: str, limit: int = EVERY, seconds: float = SECONDS) -> List[Issue]:
    with tangled_client.within(seconds):
        return [_issue(root, raw, {}) for raw in _issues(root, "open", limit)]


def issues(root: str, closed_too: bool, whole: bool) -> List[Issue]:
    raws = _issues(root, None if closed_too else "open")
    names = _names_of_labels(root, raws)
    if not whole:
        return [_issue(root, raw, names) for raw in raws]
    return [_issue(root, raw, names, said)
            for raw, said in zip(raws, _at_once(lambda raw: _comments(root, raw["uri"]), raws))]


def _names_of_labels(root: str, raws: List[dict]) -> Dict[str, str]:
    return _labels(root) if any(raw["value"].get("tangledLabels") for raw in raws) else {}


def issue(root: str, ident: Id, whole: bool = False) -> Issue:
    uri = resolved(root, ident)
    raw = _ticket(root, uri)
    if _read(_is_pull, raw):
        raise IsPullRequest("%s is a pull request, not an issue" % shown(uri))
    view = _client(root).index("org.tangled.track.getTicketView", {"uri": uri})  # the knot does not say who opened it
    return _issue(root, dict(raw, author=_read(lambda: view["author"]["did"])), _names_of_labels(root, [raw]),
                  _comments(root, uri) if whole else None)


def create_issue(root: str, title: str, body_file: str, labels: Iterable[str] = ()) -> Issue:
    with open(body_file, encoding="utf-8") as handle:
        body = handle.read()
    wanted = list(labels)
    keys = {name: key for key, name in _labels(root).items()} if wanted else {}
    for name in wanted:
        if name not in keys:
            raise Failure("%s has no label `%s`; nothing was created" % (_repository(root).path, name))
    ticket = _new_ticket(title, body, **({"tangledLabels": _tokens(keys[name] for name in wanted)} if wanted else {}))
    uri = _client(root).add(_repository(root).held, TICKET, ticket).uri
    return Issue(uri, shown(uri), title=title, url="%s/issues/%s" % (_repository(root).url, _key(uri)))


def close_issue(root: str, ident: Id, reason: Optional[str] = None, duplicate_of: Optional[Id] = None,
                comment: Optional[str] = None) -> None:
    """Tangled keeps no reason, so a comment says one that is not plain."""
    uri = resolved(root, ident)
    said = comment or ("Closed as not planned." if reason == "not planned" else None)
    if said:
        _comment(root, uri, said)
    _close(root, uri)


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
    from . import tangled_login  # which imports this module
    with identity.acting_as_suede():
        account = identity.account()
        try:
            git_access.check_push(root)
        except git_access.Failure as failure:
            if failure.cause == git_access.MISSING:
                return _unseen(_named(root))
            if failure.cause != git_access.REFUSED:
                raise _unanswered(failure)
            # Tangled refuses the key of an account that may push nowhere too.
            if not failure.may_not_push and tangled_login.asked_about_key(account.handle, account.key)[0] is False:
                return "Tangled refused Suede's own key. It is not on the account @%s. %s" % (
                    account.handle, identity.how_to_sign_in())
            try:
                path = _repository(root).path
            except NoAccess as unseen:
                return str(unseen)
            return "Suede's account cannot push to %s: %s" % (path, _way_in(path))
        acting_did()
        _repository(root)
    return None


def _way_in(path: str) -> str:
    """How a repository's owner lets in whoever acts."""
    handle = "@" + _client_of(path.split("/")[0], identity.is_suede()).session.held()["handle"]
    page = "%s/%s/settings/access" % (WEB, path) if "/" in path else "Settings \u2192 Access on its page on " + WEB
    return "its owner lets %s in at %s" % ("Suede, which is %s," % handle if identity.is_suede() else handle, page)


def worker_hosts(root: str) -> List[str]:
    """What a worker reaches on Tangled: the site, and the hosts of the repository and of its CI."""
    held = _repository(root).held
    return ["tangled.org", tangled_client.INDEX] + [
        service.partition(":")[0] for service in (held.knot, held.spindle) if service]
