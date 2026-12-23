"""Tangled's services over XRPC: the index, the knots that hold repositories, the server of each account and the
directory of DIDs. Every request to any of them goes through `send`. `tangled_session.py` knows who is signed in.

A knot, a spindle and the index take a token that is good for one method for a minute, which the account's server gives.
What someone writes on a knot counts as theirs only with an attestation: in public on their own server, or for a private
repository in the pocket, the index's store for what nobody else may see.
"""
import base64
import calendar
import contextlib
import contextvars
import datetime
import functools
import http.client
import importlib.machinery
import importlib.util
import json
import os
import random
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional

from . import identity, lib, tangled_stream
from .host_types import Failure, NoAccess, NotFound, Offline, SignedOut, Unfinished, Unreadable

INDEX = "api.tangled.org"
# Tangled's own knot for new repositories, and the one that most are on.
KNOT = "knot1.tangled.sh"
POCKET = "did:web:tangled.org#tangled_pocket"
DIRECTORY = "https://plc.directory"
# What stands before the knots refuses the name that Python gives itself.
USER_AGENT = "suede"
SECONDS = 30
TOKEN_SECONDS = 60
# The moment by which an answer has to be there, for a caller that waits for a list only so long.
UNTIL: "contextvars.ContextVar[Optional[float]]" = contextvars.ContextVar("until", default=None)
# A CI does not know a repository at once that was made a moment ago.
DECLARED_AFTER = (2, 5)
PAGE = 1000
# Names a file of Python that answers in Tangled's place, for trying Suede out under `--root`.
STAND_IN = "SUEDE_STAND_IN_FOR_TANGLED"

MANIFEST = "org.tangled.repo.manifest"
DECLARATION = "org.tangled.repo.declaration"
ATTESTATION = "org.tangled.graph.attestation"
TICKET = "org.tangled.track.ticket"
COMMENT = "org.tangled.feed.comment"
LABEL = "org.tangled.label.definition"
COLLABORATOR = "org.tangled.graph.collaborator"
SUBMIT = "org.tangled.review.submitPatch"
LOGS = "org.tangled.ci.subscribePipelineLogs"
HOLDS_PRIVATE = "knot-private-repos"
# The knot stamps this on what it holds, and does not take it back.
EDITOR = "x-tngl-editor"
KEY_LETTERS = "234567abcdefghijklmnopqrstuvwxyz"

DID = re.compile(r"did:(plc:[a-z0-9-]+|web:[\w.-]+(%3A\d+)?)")
HOST = r"([\w.-]+(?:(?:%3A|:)\d+)?)"
# The second form is that of newer repositories. Their knot answers at the host too, and not under the path.
SERVICE = re.compile(r"(?:did:web:|https://)?" + HOST + "/?|https://" + HOST + r"/repo/[^/?#\s]+/?")
AT_URI = re.compile(r"at://([^/]+)/([^/]+)/([^/]+)")
MISSING = {"NotFound", "RecordNotFound", "PipelineNotFound"}
UNREACHED = {502, 503, 504}


class Response(NamedTuple):
    status: int
    headers: Dict[str, str]  # by their names in lower case
    body: bytes


class Account(NamedTuple):
    did: str
    handle: str
    server: str  # the address of the server that holds it


class Repository(NamedTuple):
    did: str
    owner: str  # its DID
    name: str
    knot: str  # the host that holds it
    spindle: Optional[str]  # the host that runs its CI
    visibility: str

    @property
    def is_private(self) -> bool:
        """One whose visibility Suede does not know is handled as private too."""
        return self.visibility != "public"


class Written(NamedTuple):
    uri: str
    cid: str


# Requests


class EveryAnswer(urllib.request.HTTPErrorProcessor):
    """Returns a refusal like any other answer, and a redirect too: a request may carry a token, which is for the host it
    names and for no other."""

    def http_response(self, request, response):
        return response

    https_response = http_response


OPENER = urllib.request.build_opener(EveryAnswer)


@contextlib.contextmanager
def within(seconds: float) -> Iterator[None]:
    """Whatever is asked in the block, answers that are not there after `seconds` count as Tangled being offline."""
    before = UNTIL.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        UNTIL.reset(before)


def send(verb: str, url: str, headers: Dict[str, str], body: Optional[bytes] = None) -> Response:
    """Every request goes through here. Raises Offline when nothing answers; any answer, a refusal too, is returned."""
    host = _host_in(url)
    program = stand_in()
    if program:
        return _asked_of(program, verb, url, headers, body)
    left = min(SECONDS, (UNTIL.get() or float("inf")) - time.monotonic())
    if left <= 0:
        raise unreached(host)
    request = urllib.request.Request(url, body, dict(headers, **{"User-Agent": USER_AGENT}), method=verb)
    try:
        with OPENER.open(request, timeout=left) as answer:
            return _response(answer.status, answer.headers, answer.read())
    except (OSError, http.client.HTTPException):
        raise unreached(host)


def listen(url: str, headers: Dict[str, str]) -> List[bytes]:
    """The messages of a stream, which goes through here as every other request goes through `send`."""
    host = _host_in(url)
    program = stand_in()
    if program:
        return heard(_asked_of(program, "GET", url, headers, None), host)
    try:
        return tangled_stream.messages(url, headers, USER_AGENT)
    except tangled_stream.Refused as refused:
        raise failure_of(Response(refused.status, {}, refused.body), host)
    except (OSError, http.client.HTTPException):
        raise unreached(host)


def heard(answer: Response, host: str) -> List[bytes]:
    """The messages in the answer of a stand-in, which opens no stream."""
    if answer.status != 200:
        raise failure_of(answer, host)
    return [base64.urlsafe_b64decode(each + "=" * (-len(each) % 4)) for each in json.loads(answer.body)]


def _host_in(url: str) -> str:
    if not url.startswith("https://"):  # accounts choose the addresses of their servers
        raise Unreadable("Tangled names an address that Suede does not use, because it is not https: %s" % url)
    return urllib.parse.urlsplit(url).hostname or ""


def _response(status: int, headers, body: bytes) -> Response:
    return Response(status, {name.lower(): value for name, value in headers.items()}, body)


def unreached(host: Optional[str]) -> Offline:
    return Offline("Tangled could not be reached: %s did not answer" % host)


def stand_in() -> Optional[str]:
    """Only a scratch disk has one. On this Mac it could have `suede merge` believe in CI that never ran."""
    return os.environ.get(STAND_IN) if lib.ROOT else None


@functools.lru_cache(maxsize=None)
def _loaded(program: str):
    loader = importlib.machinery.SourceFileLoader("stand_in_for_tangled", program)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def _asked_of(program: str, verb: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Response:
    found = _loaded(program).answer(os.environ["STAND_IN_TANGLED"], verb, url, headers, (body or b"").decode())
    if found is None:
        raise unreached(urllib.parse.urlsplit(url).hostname)
    return _response(found[0], found[1], found[2].encode())


def fields_of(answer: Response, host: str) -> dict:
    """The JSON object in an answer, which is empty for one without a body."""
    try:
        found = json.loads(answer.body) if answer.body else {}
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise Unreadable("the answer of %s cannot be read: %s" % (host, answer.body[:80].decode("utf-8", "replace")))
    return found


def xrpc(verb: str, host: str, method: str, params: Optional[dict] = None, body: Optional[dict] = None,
         headers: Optional[Dict[str, str]] = None) -> dict:
    url = _address(host, method, params)
    data = None if body is None else json.dumps(body).encode()
    answer = send(verb, url, dict(headers or {}, **({"Content-Type": "application/json"} if data else {})), data)
    if answer.status != 200:
        raise failure_of(answer, host)
    return fields_of(answer, host)


def _address(host: str, method: str, params: Optional[dict]) -> str:
    return "https://%s/xrpc/%s" % (host, method) + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")


def failure_of(answer: Response, host: str) -> Failure:
    """What a refusal means, by the name that XRPC gives it and its status."""
    try:
        said = json.loads(answer.body)
        name, message = said.get("error"), said.get("message")
    except (ValueError, AttributeError):
        name, message = None, None
    text = answer.body.decode("utf-8", "replace").strip().splitlines()
    reason = str(message or name or (text[0][:80] if text else "no reason given")).rstrip(".")
    if answer.status in UNREACHED:
        return Offline("Tangled could not be reached: %s answered %d (%s)" % (host, answer.status, reason))
    if name == "RepoNotFound":
        return NoAccess("the project's repository is private or does not exist")
    if name == "InvalidSwap":
        return Failure("someone changed it on Tangled at the same moment, so nothing was written. Run this again")
    if name and answer.status == 401:
        return SignedOut("%s did not accept the login of %s (%s). %s" % (
            host, identity.who_on_tangled(), reason, identity.how_to_sign_in()))
    if name and answer.status == 403:
        return NoAccess("%s refuses that to %s: %s" % (host, identity.who_on_tangled(), reason))
    if name in MISSING or name and answer.status == 404:
        return NotFound("%s has no such thing: %s" % (host, reason))
    return Failure("%s refused with %d: %s" % (host, answer.status, reason))


def readable(what: Callable[[], Any], host: str) -> Any:
    """What `what` takes out of an answer, or Unreadable when the answer lacks or garbles it."""
    try:
        return what()
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise Unreadable("the answer of %s cannot be read: it lacks or garbles %s" % (host, error))


# Who and where


def host_of(service: str) -> str:
    """The host in the DID or the address of a knot or a spindle."""
    found = SERVICE.fullmatch(service)
    if not found:
        raise Unreadable("Tangled names a service that Suede cannot address: %s" % service)
    return (found.group(1) or found.group(2)).replace("%3A", ":")


def did_of_host(host: str) -> str:
    return "did:web:" + host.replace(":", "%3A")


def document(did: str) -> dict:
    """The DID document, which says where an account or a repository is."""
    if not DID.fullmatch(did):
        raise Unreadable("Tangled names an account or a repository that Suede cannot look up: %s" % did)
    url = "%s/%s" % (DIRECTORY, did) if did.startswith("did:plc:") \
        else "https://%s/.well-known/did.json" % host_of(did)
    answer = send("GET", url, {})
    host = urllib.parse.urlsplit(url).hostname or ""
    if answer.status in (404, 410):
        raise NotFound("%s knows no %s" % (host, did))
    if answer.status != 200:
        raise failure_of(answer, host)
    return fields_of(answer, host)


def _endpoint(found: dict, name: str) -> Optional[str]:
    return next((service["serviceEndpoint"] for service in found.get("service", [])
                 if service["id"].endswith("#" + name)), None)


def account(name: str) -> Account:
    """The account with this handle or DID. A handle counts only when the account claims it too."""
    try:
        did = name if DID.fullmatch(name) else xrpc(
            "GET", INDEX, "blue.microcosm.identity.resolveMiniDoc", {"identifier": name})["did"]
    except NotFound:
        raise NotFound("there is no account @%s" % name)
    found = document(did)
    handles = [alias[len("at://"):] for alias in found.get("alsoKnownAs", []) if alias.startswith("at://")]
    server = readable(lambda: _endpoint(found, "atproto_pds"), did)
    if did != name and name.lower() not in map(str.lower, handles):
        raise NotFound("the account that @%s leads to, %s, does not go by that name" % (name, did))
    if not server:
        raise Unreadable("the account %s does not say which server holds it" % did)
    return Account(did, handles[0] if handles else did, server.rstrip("/"))


def knot_of(did: str) -> str:
    found = document(did)
    # The documents of older repositories name their knot as an account names its server.
    address = readable(lambda: _endpoint(found, "tangled_knot") or _endpoint(found, "atproto_pds"), did)
    if not address:
        raise Unreadable("the repository %s does not say which knot holds it" % did)
    return host_of(address)


def _repository(did: str, knot: str, manifest: dict) -> Repository:
    """One that does not say who may see it is public."""
    declared, spindle = manifest["declaration"], manifest.get("spindle")
    return Repository(did, declared["owner"], declared["name"], knot, spindle and host_of(spindle),
                      manifest.get("visibility", "public"))


def parts_of(uri: str) -> List[str]:
    """The repository or account, the collection and the key in an AT-URI."""
    found = AT_URI.fullmatch(uri)
    if not found:
        raise Unreadable("Tangled names a record in a form that Suede does not know: %s" % uri)
    return list(found.groups())


# Records


def timestamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def seconds_of(moment: str) -> int:
    """A moment in UTC, such as 2026-12-01T10:00:00.123Z, in seconds since 1970."""
    return calendar.timegm(time.strptime(moment[:19], "%Y-%m-%dT%H:%M:%S"))


def record_key() -> str:
    """A key that sorts by time, as the AT Protocol makes them."""
    number = (int(time.time() * 1000000) << 10) | random.randrange(1024)
    return "".join(KEY_LETTERS[(number >> shift) & 31] for shift in range(60, -1, -5))


class Client:
    """What Tangled does for the account that is signed in with `session`."""

    def __init__(self, session):
        self.session = session
        self._viewer, self._viewer_ends = "", 0.0

    def signed(self, verb: str, host: str, audience: str, method: str, params: Optional[dict] = None,
               body: Optional[dict] = None) -> dict:
        """`audience` is whom the token is for: the repository, or the service itself where no repository is meant."""
        given = self.session.ask("GET", "com.atproto.server.getServiceAuth",
                                 {"aud": audience, "lxm": method, "exp": int(time.time()) + TOKEN_SECONDS})
        token = readable(lambda: given["token"], "the account's server")
        return xrpc(verb, host, method, params, body, {"Authorization": "Bearer " + token})

    def index(self, method: str, params: dict) -> dict:
        """A question to the index, which shows a private repository only to a viewer who may see it."""
        return xrpc("GET", INDEX, method, params, headers={"x-tangled-viewer": self.viewer()})

    def viewer(self) -> str:
        """The token that says to the index who asks. Raises SignedOut when the login no longer holds."""
        if self._viewer_ends < time.time() + TOKEN_SECONDS:
            made = self.signed("POST", INDEX, did_of_host(INDEX), "org.tangled.temp.viewer.createToken")
            self._viewer, self._viewer_ends = readable(lambda: (made["token"], seconds_of(made["expiresAt"])), INDEX)
        return self._viewer

    def listed(self, method: str, params: dict, most: int = PAGE) -> List[dict]:
        """At most the first `most` of what the index lists, newest first."""
        found: List[dict] = []
        cursor = None
        while len(found) < most:
            said = self.index(method, dict(params, limit=min(PAGE, most - len(found)), order="desc",
                                           **({"cursor": cursor} if cursor else {})))
            found += readable(lambda: said["items"], INDEX)
            cursor = said.get("cursor")
            if not cursor:
                break
        return found

    # Repositories

    def repository(self, owner: str, name: str) -> Repository:
        """By the DID of its owner and its name, as the index has it."""
        found = self.index("org.tangled.repo.getRepoByName", {"owner": owner, "name": name})
        return readable(lambda: _repository(parts_of(found["uri"])[0], host_of(found["knot"]), found["value"]), INDEX)

    def repository_at(self, did: str) -> Repository:
        """By its own DID, as its knot has it."""
        knot = knot_of(did)
        found = self.record(knot, "at://%s/%s/self" % (did, MANIFEST))
        return readable(lambda: _repository(did, knot, found["value"]), knot)

    def create(self, knot: str, name: str, is_private: bool, spindle: Optional[str] = None,
               branch: str = "main") -> Repository:
        """`spindle` is the host that runs its CI. An older knot makes public what it is asked to keep private, so one
        that does not say that it can is not asked."""
        if is_private:
            described = xrpc("GET", knot, "org.tangled.knot.describeKnot")
            if HOLDS_PRIVATE not in described.get("capabilities", []):
                raise Failure("%s cannot hold private repositories. Nothing was made" % knot)
            if self.private_repository(name):
                raise Failure("you already have a private repository %s on Tangled. Nothing was made" % name)
        now = timestamp()
        body = {"name": name, "createdAt": now, "defaultBranch": branch}
        if is_private:
            body["private"] = True
        if spindle:
            body["spindle"] = did_of_host(spindle)
        made = self.signed("POST", knot, did_of_host(knot), "org.tangled.repo.createRepo", body=body)
        repository = Repository(readable(lambda: made["did"], knot), self.session.did, name, knot, spindle,
                                "private" if is_private else "public")
        declared = {"collection": DECLARATION, "rkey": name.lower(), "record": {
            "$type": DECLARATION, "repo": repository.did, "createdAt": now}}
        try:
            if is_private:
                self._pocket("POST", "putRecord", body=declared)
            else:
                self.session.ask("POST", "com.atproto.repo.createRecord", body=dict(declared, repo=self.session.did))
        except BaseException as stopped:
            try:
                self.delete(repository)
            except Failure as failure:
                raise Unfinished("the repository %s was made on %s, but Tangled does not list it, and it could not be "
                                 "deleted again (%s). It is %s" % (name, knot, failure, repository.did)) from stopped
            raise
        return repository

    def declare(self, repository: Repository) -> None:
        """Has its CI run for a private repository. For a public one it does so by itself."""
        host = repository.spindle or ""
        for seconds in DECLARED_AFTER + (None,):
            try:
                self.signed("POST", host, did_of_host(host), "org.tangled.ci.declareRepo", body={"repo": repository.did})
                return
            except NoAccess:
                failure: Failure = NoAccess("%s does not see the repository yet" % host)
            except Offline as unreached_yet:
                failure = unreached_yet
            if seconds is None:
                raise failure
            time.sleep(seconds)

    def let_in(self, repository: Repository, did: str) -> Written:
        """Makes the account a collaborator, who may read and push. `remove` takes that back."""
        said = self.signed("POST", repository.knot, repository.did, "com.atproto.repo.createRecord", body={
            "repo": repository.did, "collection": COLLABORATOR, "rkey": did, "record": {
                "$type": COLLABORATOR, "createdAt": timestamp()}})
        return readable(lambda: Written(said["uri"], said["cid"]), repository.knot)

    def spaces(self, knot: str) -> List[str]:
        """The DIDs of the private repositories on a knot that this account may see."""
        found: List[str] = []
        cursor = None
        while True:
            said = self.signed("GET", knot, did_of_host(knot), "org.tangled.space.listSpaces",
                               dict({"limit": PAGE}, **({"cursor": cursor} if cursor else {})))
            found += readable(lambda: [each["uri"] for each in said["spaces"]], knot)
            cursor = said.get("cursor")
            if not cursor:
                return found

    def delete(self, repository: Repository) -> None:
        """For good. The knot answers alike for a repository that it does not show, so it is asked for it afterwards."""
        self.signed("POST", repository.knot, did_of_host(repository.knot), "org.tangled.repo.deleteRepo",
                    body={"repo": repository.did})
        try:
            self.record(repository.knot, "at://%s/%s/self" % (repository.did, MANIFEST))
        except NoAccess:
            pass
        else:
            raise Failure("%s still has the repository %s, %s, after it was asked to delete it" % (
                repository.knot, repository.name, repository.did))
        if self.private_repository(repository.name) == repository.did:
            self._pocket("POST", "deleteRecord", body={"collection": DECLARATION, "rkey": repository.name.lower()})

    def refresh_lease(self, repository: Repository) -> None:
        """Lets the index read a private repository for some days more. Reads and pushes do not."""
        self.signed("POST", repository.knot, repository.did, "org.tangled.space.refreshLease",
                    body={"repo": repository.did})

    def _pocket(self, verb: str, what: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
        return self.signed(verb, INDEX, POCKET, "com.bad-example.pocket." + what, params, body)

    def private_repository(self, name: str) -> Optional[str]:
        """The DID of the private repository that this account calls `name`."""
        try:
            found = self._pocket("GET", "getRecord", {"collection": DECLARATION, "rkey": name.lower()})
        except NotFound:
            return None
        return readable(lambda: found["value"]["repo"], INDEX)

    # CI

    def pipelines(self, repository: Repository, commits: List[str], trigger: str, limit: int) -> List[dict]:
        """The runs of the commits, or of any without one, that this kind of event started. None where nothing runs CI."""
        if not repository.spindle:
            return []
        method = "org.tangled.ci.queryPipelines"
        said = xrpc("GET", repository.spindle, method, dict(
            {"repo": repository.did, "triggers": [trigger], "limit": limit}, **({"commits": commits} if commits else {})),
            headers=self._as_reader(repository, method))
        return readable(lambda: said["pipelines"], repository.spindle)

    def log(self, repository: Repository, pipeline: str, workflow: str) -> List[dict]:
        """What a run printed: the start and the end of each step, and every piece of text with its `stream`."""
        host = repository.spindle or ""
        address = _address(host, LOGS, {"repo": repository.did, "pipeline": pipeline, "workflows": [workflow]})
        frames = []
        for message in listen(address, self._as_reader(repository, LOGS)):
            head, body = readable(lambda: tangled_stream.decoded(message), host)
            if head.get("op") == -1:
                raise Failure("%s sent no log: %s" % (host, body.get("message") or body.get("error")))
            frames.append(body)
        return frames

    def _as_reader(self, repository: Repository, method: str) -> Dict[str, str]:
        """The CI of a private repository answers whoever its knot vouches for, and that of a public one everybody."""
        if not repository.is_private:
            return {}
        minted = self.signed("POST", repository.knot, repository.did, "org.tangled.repo.mintToken", body={
            "repo": repository.did, "aud": did_of_host(repository.spindle or ""), "lxm": method,
            "exp": int(time.time()) + TOKEN_SECONDS - 5})
        return {"Authorization": "Bearer " + readable(lambda: minted["token"], repository.knot)}

    # Records on a knot

    def record(self, knot: str, uri: str) -> dict:
        """`uri`, `cid` and `value`."""
        repo, collection, key = parts_of(uri)
        return self.signed("GET", knot, repo, "com.atproto.repo.getRecord",
                           {"repo": repo, "collection": collection, "rkey": key})

    def add(self, repository: Repository, collection: str, value: dict, key: Optional[str] = None) -> Written:
        """The knot picks a key where none is given."""
        return self._write(repository, "createRecord", {"collection": collection, "record": dict(
            value, **{"$type": collection}), **({"rkey": key} if key else {})})

    def change(self, repository: Repository, uri: str, change: Callable[[dict], dict]) -> Written:
        """Replaces a record with what `change` makes of it, unless someone else changed it in between."""
        found = self.record(repository.knot, uri)
        _, collection, key = parts_of(uri)
        value, cid = readable(lambda: (dict(found["value"]), found["cid"]), repository.knot)
        value.pop(EDITOR, None)
        return self._write(repository, "putRecord", {"collection": collection, "rkey": key, "swapRecord": cid,
                                                     "record": change(value)})

    def remove(self, repository: Repository, written: Written) -> None:
        _, collection, key = parts_of(written.uri)
        self.signed("POST", repository.knot, repository.did, "com.atproto.repo.deleteRecord", body={
            "repo": repository.did, "collection": collection, "rkey": key, "swapRecord": written.cid})

    def submit(self, repository: Repository, ticket: str, base: str, head: str, branch: str) -> Written:
        """Makes a round of a pull request, which is a record that only the knot writes."""
        return self._write(repository, SUBMIT, {"patch": {
            "ticket": parts_of(ticket)[2], "base": {"oid": base}, "head": {"oid": head}, "sourceRepo": repository.did,
            "sourceBranch": branch}})

    def _write(self, repository: Repository, what: str, body: dict) -> Written:
        method = what if "." in what else "com.atproto.repo." + what
        said = self.signed("POST", repository.knot, repository.did, method, body=dict(body, repo=repository.did))
        written = readable(lambda: Written(said["uri"], said["cid"]), repository.knot)
        try:
            self._attest(repository, written, said.get("x-tngl-change"))
        except Failure as failure:
            raise Unfinished("%s is saved on Tangled, but not yet shown as from %s: %s" % (
                written.uri, identity.who_on_tangled(), failure))
        return written

    def _attest(self, repository: Repository, written: Written, change: Optional[str]) -> None:
        record = {"$type": ATTESTATION, "subject": written._asdict(), "createdAt": timestamp()}
        if change:
            record["change"] = change
        body = {"collection": ATTESTATION, "rkey": record_key(), "record": record}
        if repository.is_private:
            self._pocket("POST", "putRecord", body=body)
        else:
            self.session.ask("POST", "com.atproto.repo.putRecord", body=dict(body, repo=self.session.did))
