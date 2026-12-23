"""Every git command that talks to a remote. It never waits for a person, a remote that is silent stops it within
seconds, and a failure says which remote it was and why. `src/git-access.ts` does the same for the npm package."""
import json
import os
import re
import shlex
import signal
import subprocess
import tempfile
from time import monotonic, sleep
from typing import Dict, List, Optional, Tuple

from . import host_choice, host_types, identity, lib

TRANSFERS = ("fetch", "push")
SSH_CONNECT_SECONDS = 10
# From the start to the remote's first word. With what `suede dispatch` does before, it stays under 15 seconds.
ANSWER_SECONDS = 12
# Without a sign of life once the remote has answered.
STALL_SECONDS = 60
# A hook of the project may run its tests before a push, and be silent for as long.
HOOK_SECONDS = 600
TICK = 0.02
STOPPING_SECONDS = 2
# What is killed ends at once, but answers until it is reaped, and in some containers nothing reaps an orphan.
KILLED_SECONDS = 10
SCHEME = re.compile(r"(\w+)://")
WEB_HOST = re.compile(r"https?://([^/@]+@)?([^/:]+)(:\d+)?/")
# Tangled's own knots answer ssh under its name.
TANGLED_KNOT = re.compile(r"knot\d*\.tangled\.sh")
SSH_ADDRESS = re.compile(r"[^/]+:")
# Up to the path: the scheme, whom it signs in as, and the host.
SSH_LOGIN = re.compile(r"(ssh://)?(?:[^/@]+@)?([^/@:]+(?::\d+/|[:/]))")
WEB_SIGN_IN = re.compile(r"(https?://)[^/\s']+@")
PROGRESS = re.compile(r"(remote: )?((Enumerating|Counting|Compressing|Receiving|Writing|Unpacking) objects:|"
                      r"(Resolving deltas|Updating files|Checking connectivity|Filtering content):|Delta compression "
                      r"using|Total \d+ \(delta)")
NO_ANSWER = "no answer"
REFUSED = "login refused"
MISSING = "no such repository"
UNKNOWN_HOST = "unknown host"
NO_CONNECTION = "cannot connect"
# The remote was not reached, so it said nothing of who may do what.
AWAY = (NO_ANSWER, UNKNOWN_HOST, NO_CONNECTION)
# What Tangled's git says to an account that it knows.
MAY_NOT_PUSH = "aren't authorized to push"
# The first pattern that git's words match names the cause.
CAUSES = tuple((cause, re.compile(pattern, re.IGNORECASE)) for cause, pattern in (
    (UNKNOWN_HOST, r"could not resolve (host|proxy)|nodename nor servname|name or service not known"),
    (NO_ANSWER, r"timed out during banner exchange|operation too slow|operation timed out after"),
    (REFUSED, r"permission denied \(|permission to \S+ denied|authentication failed|terminal prompts disabled|"
              r"could not read (username|password)|access denied|returned error: 40[13]|"
              r"too many authentication failures|" + MAY_NOT_PUSH),
    (MISSING, r"repository\b.*\bnot found|does not appear to be a git repository|returned error: 404"),
    ("cannot connect, because the key of this host is not known here or has changed; connect to it once with `ssh`",
     r"host key verification failed"),
    (NO_CONNECTION, r"failed to connect|couldn't connect|connect to host|"
                    r"connection (refused|closed|reset|timed out)|tunnel failed|network is unreachable|no route to host|\bssl\b|\btls\b|certificate"),
))


class Failure(Exception):
    """A remote was not reached, or refused. The message names it, the likely cause, and what git said. `cause` is one of
    CAUSES, or None. `may_not_push` says that a refusal was of the push alone, and not of the login."""

    def __init__(self, message: str, cause: Optional[str] = None, may_not_push: bool = False):
        super().__init__(message)
        self.cause, self.may_not_push = cause, may_not_push


def environment(cwd: Optional[str]) -> Dict[str, str]:
    """With every prompt off, on top of the owner's own ssh command, or with Suede's own key where Suede acts. For ssh
    the first of two options counts, so a limit that the owner set stays."""
    try:
        env = identity.git_environment(_origin_addresses(cwd)) \
            if cwd and identity.is_suede() and host_choice.is_tangled(cwd) else None
    except host_types.Failure as unready:
        raise Failure(str(unready))
    if env:
        return dict(env, GIT_TERMINAL_PROMPT="0", LANGUAGE="en", GIT_SSH_COMMAND="%s -o ConnectTimeout=%d" % (
            env["GIT_SSH_COMMAND"], SSH_CONNECT_SECONDS))
    ssh = os.environ.get("GIT_SSH_COMMAND") or _config("core.sshCommand", cwd) \
        or shlex.quote(os.environ.get("GIT_SSH") or "ssh")
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", LANGUAGE="en",
                GIT_SSH_COMMAND="%s -o BatchMode=yes -o ConnectTimeout=%d" % (ssh, SSH_CONNECT_SECONDS))


def _config(name: str, cwd: Optional[str]) -> str:
    return subprocess.run(["git", "config", "--get", name], cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()


def _origin_addresses(cwd: str) -> List[str]:
    """As the project writes them: the one it fetches from, and the one it pushes to when that is another."""
    settings = subprocess.run(["git", "config", "--get-regexp", r"^remote\.origin\.(push)?url$"], cwd=cwd,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True).stdout
    return [line.split(" ", 1)[1] for line in settings.splitlines()]


def address_of(remote: str, cwd: str, env: Dict[str, str], pushes: bool = False) -> str:
    """Where git goes for the remote in this environment, without a password or token."""
    ask = ["remote", "get-url", "--push"] if pushes else ["ls-remote", "--get-url"]
    address = subprocess.run(["git"] + ask + [remote], cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()
    return without_sign_in(address or remote)


def over_ssh(address: str) -> List[Tuple[str, str]]:
    """The git setting that makes an address on Tangled one for ssh as `git`; none when it is that already."""
    start, as_git = _as_git(address)
    return [("url.%s.insteadOf" % as_git, start)] if start != as_git else []


def _as_git(address: str) -> Tuple[str, str]:
    """What an address on Tangled has before its path, and what leads there over ssh as `git`. Tangled knows an account
    there by its key. Under a handle it takes only the keys of that one account."""
    web = WEB_HOST.match(address)
    if not web:
        return _login(address)
    host = web.group(2).lower()
    return web.group(0), "git@%s:" % ("tangled.org" if TANGLED_KNOT.fullmatch(host) else host)


def _login(address: str) -> Tuple[str, str]:
    """What an ssh address has before its path, and the same with `git` as the user. Both are empty for another one."""
    found = SSH_LOGIN.match(address) if protocol_of(address) == "ssh" else None
    return (found.group(0), "%sgit@%s" % (found.group(1) or "", found.group(2))) if found else ("", "")


def without_sign_in(text: str) -> str:
    return WEB_SIGN_IN.sub(r"\1", text)


def protocol_of(address: str) -> str:
    scheme = SCHEME.match(address)
    if scheme:
        return scheme.group(1)
    return "ssh" if SSH_ADDRESS.match(address) else "file"


def cause_of(said: str) -> Optional[str]:
    return next((cause for cause, pattern in CAUSES if pattern.search(said)), None)


def run(args: List[str], cwd: str, remote: str = "origin", more: Optional[Dict[str, str]] = None) -> str:
    """Runs `git <args>` against the remote and returns what it printed, without its progress. `more` is what the
    environment has besides. When Tangled does not let whoever acts in, the failure says what does."""
    env = environment(cwd)
    try:
        return _run(args, cwd, remote, env, more or {})
    except Failure as failure:
        raise Failure(str(failure) + _way_in(cwd, remote, env, failure), failure.cause, failure.may_not_push)


def _run(args: List[str], cwd: str, remote: str, env: Dict[str, str], more: Dict[str, str]) -> str:
    # A list of refs is short, so there a pause is as good as no answer.
    stall = STALL_SECONDS if args[0] in TRANSFERS else ANSWER_SECONDS
    with tempfile.TemporaryDirectory(prefix="suede-git-") as folder:
        attempt = _Attempt(folder)
        silent = attempt.wait(args, cwd, stall, dict(env, **more))
        if silent is None and attempt.code == 0:
            return "\n".join(line for line in attempt.lines() if not PROGRESS.match(line)).strip()
        lines = attempt.lines()
        address = address_of(remote, cwd, env, args[0] == "push")
        if silent is not None:
            cause, detail = NO_ANSWER, " for %d seconds" % round(silent)
        else:
            lines = [line for line in lines if not PROGRESS.match(line)]
            # What a hook printed says nothing about the remote.
            cause, detail = None if attempt.ran_a_hook() else cause_of("\n".join(lines)), ""
        if cause == NO_ANSWER and protocol_of(address) == "ssh":
            detail += "; a key or its agent may be waiting for your approval"
        raise Failure("`git %s` failed with %s (%s, over %s)%s\n%s" % (
            args[0], without_sign_in(remote), address, protocol_of(address), ": " + cause + detail if cause else "",
            "Git said:\n" + without_sign_in("\n".join(lines).strip()) if any(lines) else "Git said nothing."),
            cause, cause == REFUSED and any(MAY_NOT_PUSH in line for line in lines))


def check_push(cwd: str, remote: str = "origin") -> None:
    """Raises Failure unless whoever acts may push from there to the remote, or the address, on Tangled. It opens what a push opens and
    leaves after the list of branches, so nothing changes there, and no hook of the project runs. A push that sends
    nothing does not do: git fails it on a repository without commits."""
    env = environment(cwd)
    address = address_of(remote, cwd, env, pushes=True)
    start, as_git = _as_git(address)
    address = as_git + address[len(start):]
    _run(["ls-remote", "--upload-pack=git-receive-pack", address], cwd, address, env, {})


def _way_in(cwd: str, remote: str, env: Dict[str, str], failure: Failure) -> str:
    if failure.cause not in (REFUSED, MISSING) or not host_choice.is_tangled(cwd):
        return ""
    if identity.is_suede():
        return _suedes_way_in(cwd)
    if failure.cause == MISSING or failure.may_not_push:
        return ""
    address = address_of(remote, cwd, env)
    start, as_git = _login(address)
    if start == as_git:
        return ""
    return "\nUnder that name Tangled takes only the keys of its account. As `git` it takes yours. Run:\n" \
        "  git -C %s remote set-url origin %s" % (shlex.quote(lib.main_checkout(cwd) or cwd),
                                                 shlex.quote(as_git + address[len(start):]))


def _suedes_way_in(cwd: str) -> str:
    # Every hook loads this module, and no hook needs a host.
    from . import host
    try:
        trouble = host.worker_trouble(cwd)
    except host_types.Failure as failure:
        trouble = str(failure)
    return "\n" + trouble if trouble else ""


def check(cwd: str, remote: str = "origin") -> None:
    """Raises Failure unless the remote answers and lets the person in."""
    run(["ls-remote", remote, "HEAD"], cwd, remote)


class _Attempt:
    """One run of git, which writes what it says and each packet to and from the remote to files. That these grow is
    the sign of life."""

    def __init__(self, folder: str):
        self.said, self.packets, self.events = (os.path.join(folder, name) for name in ("said", "packets", "events"))
        self.code: Optional[int] = None

    def wait(self, args: List[str], cwd: str, stall: float, env: Dict[str, str]) -> Optional[float]:
        """Returns the seconds of silence after which git was stopped, or None when it ended by itself."""
        # Git unpacks a fetch of few objects without a word of progress, however large they are, unless told not to.
        command = ["git", "-c", "fetch.unpackLimit=1", args[0]] + (["--progress"] if args[0] in TRANSFERS else []) \
            + args[1:]
        traced = dict(env, GIT_TRACE_PACKET=self.packets, GIT_TRACE2_EVENT=self.events,
                      # Curl alone sees a slow upload move. It stops a transfer that does not.
                      GIT_HTTP_LOW_SPEED_LIMIT="1", GIT_HTTP_LOW_SPEED_TIME=str(STALL_SECONDS))
        with open(self.said, "wb") as said:
            # In a session of its own, so that what git started stops with it.
            process = subprocess.Popen(command, cwd=cwd, env=traced, stdin=subprocess.DEVNULL, stdout=said,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return self.watch(process, stall)
        finally:
            if process.poll() is None:
                _stop(process)
            self.code = process.wait()

    def watch(self, process: subprocess.Popen, stall: float) -> Optional[float]:
        seen, since = 0, monotonic()
        while True:
            try:
                process.wait(TICK)
                return None
            except subprocess.TimeoutExpired:
                pass
            has_answered, size = self.size(self.packets) > 0, self.size(self.packets) + self.size(self.said)
            if has_answered and size != seen:
                seen, since = size, monotonic()
                continue
            limit = stall if has_answered else ANSWER_SECONDS
            silent = monotonic() - since
            if silent > limit and silent > (HOOK_SECONDS if self.hooks_running() else 0):
                return silent

    @staticmethod
    def size(path: str) -> int:
        return os.path.getsize(path) if os.path.exists(path) else 0

    def hooks(self) -> List[dict]:
        """The start and the end of each program that git itself ran, from the first hook on."""
        if not self.size(self.events):
            return []
        with open(self.events, errors="replace") as handle:
            events = [json.loads(line) for line in handle if line.endswith("}\n")]
        own = [event for event in events if event["sid"] == events[0]["sid"]]
        hooks = {event["child_id"] for event in own if event.get("child_class") == "hook"}
        return [event for event in own if event.get("child_id") in hooks]

    def ran_a_hook(self) -> bool:
        return bool(self.hooks())

    def hooks_running(self) -> bool:
        return len(self.hooks()) % 2 == 1

    def lines(self) -> List[str]:
        """What git said, with each line of progress as it last stood."""
        with open(self.said, encoding="utf-8", errors="replace", newline="") as handle:
            return [line.rstrip().rsplit("\r", 1)[-1] for line in handle.read().split("\n")]


def _stop(process: subprocess.Popen) -> None:
    """Returns once git and all that it started have ended. They get a moment to tidy up, git its lock files."""
    for order, seconds in ((signal.SIGTERM, STOPPING_SECONDS), (signal.SIGKILL, KILLED_SECONDS)):
        _signal_group(process, order)
        since = monotonic()
        while monotonic() - since < seconds:
            if not _signal_group(process, 0):
                return
            sleep(TICK)


def _signal_group(process: subprocess.Popen, number: int) -> bool:
    """Whether any of git's process group was left to get it."""
    # Until git is reaped, it counts as one of the group.
    process.poll()
    try:
        os.killpg(process.pid, number)
        return True
    except (ProcessLookupError, PermissionError):  # macOS refuses when all that is left has ended
        return False
