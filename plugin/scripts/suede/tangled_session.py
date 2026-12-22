"""Who is signed in to Tangled: the sign-in in the browser, and the session that comes of it.

It is OAuth as the AT Protocol has it, with the client that Tangled publishes for programs. The account's own server
gives an access token for some minutes and a refresh token that works once. Both are bound to a key, with which every
request to that server is signed (DPoP). Python cannot sign with such a key itself, so the system's `openssl` does.

A login is one file for each account, in a folder for the person and one for Suede. Neither is ever used for the other.
Nothing here prints a token or a key, or passes one to a program in its arguments or environment.
"""
import base64
import contextlib
import fcntl
import glob
import hashlib
import html
import http.server
import json
import os
import queue
import secrets
import socketserver
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from . import identity, tangled_client
from .host_types import Failure, SignedOut, Unreadable
from .tangled_client import Account, Response, readable

# Tangled's own, for its command line: public, for any port of this Mac, and named "Tangled CLI" on the sign-in page.
CLIENT_ID = "https://tangled.org/oauth-cli-client-metadata.json"
# `tangled` does not ask for this either: Suede changes nothing about an account.
NOT_ASKED_FOR = "account:*?action=manage"
CALLBACK = "/oauth/callback"
APPROVAL_SECONDS = 5 * 60
# A token that ends sooner than this is refreshed before it is used.
SPARE_SECONDS = 30
PAGE_SECONDS = 5
# How long the accounts' servers let a login of a public client last, however much it is used.
LASTS_SECONDS = 14 * 24 * 3600
OPENSSL = "/usr/bin/openssl"
PERSON = "person"


class NotSignedIn(Exception):
    """The sign-in did not come about, and nothing was stored. The message says why."""


class Login(NamedTuple):
    did: str
    handle: str
    signed_in: float
    has_ended: bool

    @property
    def ends(self) -> float:
        """When it is expected to end, which no server says."""
        return self.signed_in + LASTS_SECONDS


# Keys and proofs


def _base64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _openssl(args: List[str], key: bytes = b"", data: bytes = b"") -> bytes:
    """`{key}` in `args` stands for the file that the key is read from, which is a pipe."""
    reading, writing = os.pipe()
    try:
        os.write(writing, key)
        os.close(writing)
        named = [arg.replace("{key}", "/dev/fd/%d" % reading) for arg in args]
        proc = subprocess.run([OPENSSL] + named, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              pass_fds=[reading])
    finally:
        os.close(reading)
    if proc.returncode != 0:
        raise Failure("`openssl %s` failed: %s" % (args[0], proc.stderr.decode("utf-8", "replace").strip()))
    return proc.stdout


def new_key() -> dict:
    """A key for one login: the private half as PEM, and the public half as a proof carries it."""
    pem = _openssl(["ecparam", "-name", "prime256v1", "-genkey", "-noout"])
    point = _openssl(["ec", "-in", "{key}", "-pubout", "-outform", "DER"], pem)[-64:]
    return {"pem": pem.decode(), "public": {"kty": "EC", "crv": "P-256", "x": _base64(point[:32]),
                                            "y": _base64(point[32:])}}


def _signature(key: dict, text: str) -> str:
    """ES256 has both numbers in 32 bytes each, where `openssl` puts each behind its length."""
    der = _openssl(["dgst", "-sha256", "-sign", "{key}"], key["pem"].encode(), text.encode())
    numbers, at = [], 2
    for _ in range(2):
        length = der[at + 1]
        numbers.append(int.from_bytes(der[at + 2:at + 2 + length], "big").to_bytes(32, "big"))
        at += 2 + length
    return _base64(b"".join(numbers))


class Prover:
    """Sends requests to an account's server, each with a proof that this Mac has the key of the login."""

    def __init__(self, key: dict):
        self.key = key
        self.nonces: Dict[str, str] = {}

    def _proof(self, verb: str, url: str, token: Optional[str]) -> str:
        place = urllib.parse.urlsplit(url)
        claims = {"jti": secrets.token_urlsafe(16), "htm": verb, "iat": int(time.time()),
                  "htu": "%s://%s%s" % (place.scheme, place.netloc, place.path)}
        if place.netloc in self.nonces:
            claims["nonce"] = self.nonces[place.netloc]
        if token:
            claims["ath"] = _base64(hashlib.sha256(token.encode()).digest())
        head = {"typ": "dpop+jwt", "alg": "ES256", "jwk": self.key["public"]}
        text = ".".join(_base64(json.dumps(part).encode()) for part in (head, claims))
        return "%s.%s" % (text, _signature(self.key, text))

    def send(self, verb: str, url: str, headers: Dict[str, str], body: Optional[bytes] = None,
             token: Optional[str] = None) -> Response:
        """The server names a word that the proof must hold, and changes it from time to time. It then refuses the
        request without having looked at it, and the answer has the new word."""
        host = urllib.parse.urlsplit(url).netloc
        answer = self._once(verb, url, headers, body, token)
        if answer.status in (400, 401) and "use_dpop_nonce" in _complaint(answer) and host in self.nonces:
            answer = self._once(verb, url, headers, body, token)
        return answer

    def _once(self, verb: str, url: str, headers: Dict[str, str], body: Optional[bytes],
              token: Optional[str]) -> Response:
        answer = tangled_client.send(verb, url, dict(headers, DPoP=self._proof(verb, url, token)), body)
        if "dpop-nonce" in answer.headers:
            self.nonces[urllib.parse.urlsplit(url).netloc] = answer.headers["dpop-nonce"]
        return answer

    def post_form(self, url: str, fields: Dict[str, str]) -> Response:
        return self.send("POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                         urllib.parse.urlencode(fields).encode())


def _complaint(answer: Response) -> str:
    return answer.headers.get("www-authenticate", "") + answer.body.decode("utf-8", "replace")


def _refusal(answer: Response, address: str) -> Failure:
    """OAuth says why in fields of its own."""
    host = urllib.parse.urlsplit(address).netloc
    if answer.status in tangled_client.UNREACHED:
        return tangled_client.failure_of(answer, host)
    try:
        said = json.loads(answer.body)
        reason = said.get("error_description") or said.get("error")
    except (ValueError, AttributeError):
        reason = None
    return Failure("%s refused with %d: %s" % (host, answer.status, reason or "no reason given"))


# The logins on this Mac


def _folder() -> str:
    return os.path.join(identity.sessions_folder(), identity.SUEDE if identity.is_suede() else PERSON)


def _file(did: str) -> str:
    if not tangled_client.DID.fullmatch(did):
        raise Unreadable("%s is not a DID" % did)
    return os.path.join(_folder(), did + ".json")


def _read(did: str) -> Optional[dict]:
    try:
        with open(_file(did), encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None


def _write(did: str, held: dict) -> None:
    """In one step, so that whoever reads it meanwhile finds the old login or the new one, whole."""
    staged = _file(did) + ".new"
    with open(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(held, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(staged, _file(did))


@contextlib.contextmanager
def _locked():
    """One process at a time changes a login. A refresh token works once, and using it twice ends the session."""
    os.makedirs(_folder(), 0o700, exist_ok=True)
    os.chmod(identity.sessions_folder(), 0o700)
    with open(os.open(os.path.join(_folder(), "lock"), os.O_WRONLY | os.O_CREAT, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def store(held: dict) -> None:
    with _locked():
        _write(held["did"], held)


def forget(did: str) -> None:
    with _locked():
        with contextlib.suppress(FileNotFoundError):
            os.remove(_file(did))


def logins() -> List[Login]:
    """Whoever acts may have several, as the owner of an organisation needs. The newest sign-in comes first."""
    dids = [os.path.basename(path)[:-len(".json")] for path in glob.glob(os.path.join(_folder(), "did:*.json"))]
    found = [Login(did, held["handle"], held["signed_in"], "tokens" not in held)
             for did, held in ((did, _read(did)) for did in dids) if held]
    return sorted(found, key=lambda login: login.signed_in, reverse=True)


def nobody_signed_in() -> SignedOut:
    return SignedOut("%s not signed in to Tangled. %s" % (
        "Suede is" if identity.is_suede() else "you are", identity.how_to_sign_in()))


def ended(held: dict) -> SignedOut:
    return SignedOut("the login of @%s on Tangled has ended. %s" % (
        held["handle"], identity.how_to_sign_in(held["handle"])))


def acting(owner: str = "") -> "Session":
    """The session of whoever acts: Suede as the account on its record, and a person as the one of theirs with the handle
    or DID `owner`, or else as the one they signed in to last. It never opens a browser."""
    if identity.is_suede():
        did = identity.account().did
    else:
        found = logins()
        if not found:
            raise nobody_signed_in()
        did = next((login.did for login in found if owner in (login.did, login.handle)), found[0].did)
    session = Session(did)
    session.held()
    return session


class Session:
    """A login on this Mac. Every process reads it anew, because another may have refreshed it."""

    def __init__(self, did: str):
        self.did = did
        self._kept: Optional[Prover] = None

    def held(self) -> dict:
        held = _read(self.did)
        if held is None:
            raise nobody_signed_in()
        if "tokens" not in held:
            raise ended(held)
        return held

    def _prover(self, held: dict) -> Prover:
        """Kept, because it knows the word that the server wants next. A new sign-in has a new key."""
        if self._kept is None or self._kept.key != held["key"]:
            self._kept = Prover(held["key"])
        return self._kept

    def ask(self, verb: str, method: str, params: Optional[dict] = None, body: Optional[dict] = None) -> dict:
        """A request to the account's own server."""
        token = self._token()
        answer = self._send(token, verb, method, params, body)
        if answer.status == 401 and "invalid_token" in _complaint(answer):
            answer = self._send(self._token(refused=token), verb, method, params, body)
        host = urllib.parse.urlsplit(self.held()["server"]).netloc
        if answer.status != 200:
            raise tangled_client.failure_of(answer, host)
        return tangled_client.fields_of(answer, host)

    def _send(self, token: str, verb: str, method: str, params: Optional[dict], body: Optional[dict]) -> Response:
        held = self.held()
        url = "%s/xrpc/%s" % (held["server"], method) + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = {"Authorization": "DPoP " + token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return self._prover(held).send(verb, url, headers, None if body is None else json.dumps(body).encode(), token)

    def _token(self, refused: Optional[str] = None) -> str:
        """An access token that holds. `refused` is one that the server took no longer."""

        def of(held: dict) -> Optional[str]:
            tokens = held["tokens"]
            holds = tokens["ends"] > time.time() + SPARE_SECONDS and tokens["access"] != refused
            return tokens["access"] if holds else None

        found = of(self.held())
        if found:
            return found
        with _locked():
            held = self.held()  # whoever had the lock before may have refreshed it
            return of(held) or self._refreshed(held)

    def _refreshed(self, held: dict) -> str:
        """Stores the new tokens before anyone uses them, because the old refresh token is spent."""
        address = held["authority"]["token_endpoint"]
        answer = self._prover(held).post_form(address, {"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                                        "refresh_token": held["tokens"]["refresh"]})
        if answer.status == 400 and "invalid_grant" in _complaint(answer):
            del held["tokens"]
            _write(self.did, held)
            raise ended(held)
        if answer.status != 200:
            raise _refusal(answer, address)
        _write(self.did, dict(held, tokens=_tokens(answer, address, self.did)))
        return self.held()["tokens"]["access"]

    def end(self) -> None:
        """Ends it at the server too, and forgets it."""
        held = self.held()
        _revoke(self._prover(held), held["authority"], held["tokens"]["refresh"])
        forget(self.did)


def _tokens(answer: Response, address: str, did: str) -> dict:
    host = urllib.parse.urlsplit(address).netloc
    said = tangled_client.fields_of(answer, host)
    if said.get("sub") != did:
        raise Unreadable("%s gave a login of %s in place of %s" % (host, said.get("sub"), did))
    return readable(lambda: {"access": said["access_token"], "refresh": said["refresh_token"],
                             "ends": int(time.time()) + int(said["expires_in"])}, host)


def _revoke(prover: Prover, authority: dict, token: str) -> None:
    address = authority["revocation_endpoint"]
    answer = prover.post_form(address, {"token": token, "client_id": CLIENT_ID})
    if answer.status not in (200, 204):
        raise _refusal(answer, address)


# The sign-in


def _published(address: str) -> dict:
    host = urllib.parse.urlsplit(address).netloc
    answer = tangled_client.send("GET", address, {"Accept": "application/json"})
    if answer.status != 200:
        raise _refusal(answer, address)
    return tangled_client.fields_of(answer, host)


def authority_of(server: str) -> dict:
    """What signs in the accounts of a server, and the addresses to do it at."""
    names = _published(server + "/.well-known/oauth-protected-resource")
    issuer = readable(lambda: names["authorization_servers"][0].rstrip("/"), server)
    found = _published(issuer + "/.well-known/oauth-authorization-server")
    wanted = ("issuer", "authorization_endpoint", "token_endpoint", "pushed_authorization_request_endpoint",
              "revocation_endpoint")
    authority = readable(lambda: {name: found[name] for name in wanted}, issuer)
    if authority["issuer"] != issuer:
        raise Unreadable("%s says that it is %s" % (issuer, authority["issuer"]))
    return authority


def _scope() -> str:
    published = _published(CLIENT_ID)
    return " ".join(word for word in readable(lambda: published["scope"].split(), CLIENT_ID) if word != NOT_ASKED_FOR)


class Callback(http.server.BaseHTTPRequestHandler):
    # A browser may open a connection that it then does not use.
    timeout = 10

    server: "Listener"

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        given = dict(urllib.parse.parse_qsl(query))
        if path != CALLBACK or not secrets.compare_digest(given.get("state", "").encode(), self.server.state.encode()):
            self.send_error(404)
            return
        shown: "queue.Queue[Tuple[int, str]]" = queue.Queue()
        written = threading.Event()
        self.server.answers.put((given, shown, written))
        status, page = shown.get()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with contextlib.suppress(ConnectionError):  # a browser that went away misses only the page
            self.wfile.write(page.encode())
        written.set()

    def log_message(self, format: str, *args) -> None:
        """The address it would print has the code of the sign-in."""


class Listener(http.server.ThreadingHTTPServer):
    """Takes the browser's way back, on a port of this Mac alone."""
    daemon_threads = True
    block_on_close = False

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Callback)
        self.state = secrets.token_urlsafe(24)
        self.answers: "queue.Queue[Tuple[dict, queue.Queue, threading.Event]]" = queue.Queue()
        self.address = "http://127.0.0.1:%d%s" % (self.server_address[1], CALLBACK)

    def server_bind(self) -> None:
        """Without the lookup of this address's name that the parent makes, which can take seconds."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def __enter__(self) -> "Listener":
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_how) -> None:
        self.shutdown()
        self.server_close()

    @contextlib.contextmanager
    def answer(self):
        """What the browser came back with. It waits for its page until the block ends, so that the page is true."""
        try:
            given, shown, written = self.answers.get(timeout=APPROVAL_SECONDS)
        except queue.Empty:
            raise NotSignedIn("nobody approved it in the browser for %d minutes" % (APPROVAL_SECONDS // 60))
        try:
            yield given
        except BaseException as error:
            shown.put((400, page(False, str(error) if isinstance(error, (NotSignedIn, Failure)) else "")))
            written.wait(PAGE_SECONDS)
            raise
        shown.put((200, page(True, "")))
        written.wait(PAGE_SECONDS)


def sign_in(handle: str, show: Callable[[str], None], keep: Callable[[dict], Any]) -> Account:
    """Has the person approve in the browser, and gives the login to `keep` once it is whole. `show` gets the address to
    open. Raises NotSignedIn or Failure, and then `keep` was not called."""
    wanted = tangled_client.account(handle)
    authority, prover = authority_of(wanted.server), Prover(new_key())
    verifier = secrets.token_urlsafe(48)
    with Listener() as listener:
        address = authority["pushed_authorization_request_endpoint"]
        pushed = prover.post_form(address, {
            "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": listener.address, "scope": _scope(),
            "state": listener.state, "login_hint": wanted.did, "code_challenge_method": "S256",
            "code_challenge": _base64(hashlib.sha256(verifier.encode()).digest())})
        if pushed.status not in (200, 201):
            raise _refusal(pushed, address)
        fields = tangled_client.fields_of(pushed, urllib.parse.urlsplit(address).netloc)
        show(_link(authority["authorization_endpoint"], readable(lambda: fields["request_uri"], address)))
        with listener.answer() as given:
            if given.get("iss") != authority["issuer"]:
                raise NotSignedIn("the browser came back from %s and not from %s" % (
                    given.get("iss", "an unnamed server"), authority["issuer"]))
            if given.get("error") == "access_denied":
                raise NotSignedIn("it was denied in the browser")
            if "code" not in given:
                raise NotSignedIn(given.get("error_description") or given.get("error") or "the browser brought no code")
            keep(_exchange(prover, authority, wanted, {
                "grant_type": "authorization_code", "client_id": CLIENT_ID, "code": given["code"],
                "redirect_uri": listener.address, "code_verifier": verifier}))
    return wanted


def _link(endpoint: str, request: str) -> str:
    if not endpoint.startswith("https://"):  # it is opened as it is, and could name a program of this Mac
        raise Unreadable("the sign-in page has an address that Suede does not open: %s" % endpoint)
    return "%s%s%s" % (endpoint, "&" if "?" in endpoint else "?", urllib.parse.urlencode(
        {"client_id": CLIENT_ID, "request_uri": request}))


def _exchange(prover: Prover, authority: dict, wanted: Account, fields: Dict[str, str]) -> dict:
    address = authority["token_endpoint"]
    answer = prover.post_form(address, fields)
    if answer.status != 200:
        raise _refusal(answer, address)
    said = tangled_client.fields_of(answer, urllib.parse.urlsplit(address).netloc)
    approved = said.get("sub")
    if approved != wanted.did:
        with contextlib.suppress(Failure):  # nobody keeps its tokens, so it ends by itself too
            _revoke(prover, authority, said.get("refresh_token", ""))
        raise NotSignedIn("it was approved as %s, and not as @%s" % (_called(str(approved)), wanted.handle))
    return {"did": wanted.did, "handle": wanted.handle, "server": wanted.server, "authority": authority,
            "key": prover.key, "signed_in": time.time(), "tokens": _tokens(answer, address, wanted.did)}


def _called(did: str) -> str:
    try:
        return "@" + tangled_client.account(did).handle
    except Failure:  # the DID says it as well, in a form that nobody knows by heart
        return did


STYLE = """:root{color-scheme:light dark}
body{margin:0;min-height:100vh;display:grid;align-content:center;padding:0 clamp(1.5rem,10vw,9rem);
font:1.125rem/1.5 ui-sans-serif,system-ui,sans-serif;background:#f6f4ef;color:#1d1b18}
main{max-width:34rem;overflow-wrap:anywhere}h1{font-size:1.75rem;line-height:1.2;margin:0 0 .75rem}p{margin:0 0 .75rem}
@media(prefers-color-scheme:dark){body{background:#191816;color:#efece5}}"""


def page(is_in: bool, why: str) -> str:
    """What the browser shows once the sign-in is over."""
    title = "Signed in to Tangled" if is_in else "Not signed in to Tangled"
    lines = [why[:1].upper() + why[1:] + "."] if why else []
    lines.append("Close this tab and go back to your terminal.")
    return "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">" \
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">" \
        "<title>%s</title><style>%s</style></head><body><main><h1>%s</h1>%s</main></body></html>\n" % (
            title, STYLE, title, "".join("<p>%s</p>" % html.escape(line) for line in lines))
