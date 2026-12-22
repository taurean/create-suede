"""The logins on Tangled: Suede's own, as `suede setup --tangled` makes it and `suede doctor` checks it, and the person's,
as `suede login` makes it. Neither command has a part in the other's login, git settings or keys.
"""
import os
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Callable, List, NamedTuple, NoReturn, Optional, Tuple

from . import git_access, host_choice, identity, lib, tangled, tangled_session
from .host_types import Failure, NotInstalled, Offline, SignedOut

HOST = "tangled.org"
KEYS_PAGE = "https://tangled.org/settings/keys/new"
HANDLE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+", re.IGNORECASE)
KEY_SECONDS = 20


class Asked(NamedTuple):
    """The account that the person wants Suede to have, once its key was checked."""
    handle: str
    key: str


def stop(why: str) -> NoReturn:
    sys.exit("suede: " + why)


def checked_handle(name: str) -> str:
    handle = name.lstrip("@")
    if not HANDLE.fullmatch(handle):
        stop("%s is not a handle on Tangled, such as ada.example. Nothing was changed." % name)
    return handle


# `suede setup`


def asked_for(args) -> Optional[Asked]:
    """What `--tangled` and `--key` ask for, once nothing speaks against it. Changes nothing."""
    if not args.tangled:
        if args.key:
            stop("--key is the key of the account that `--tangled <handle>` names. Nothing was changed.")
        return None
    if identity.is_suede():
        stop("Suede's login on Tangled is the person's to make. Nothing was changed. Ask them to run `%s` in their own "
             "terminal." % identity.SETUP)
    handle, recorded = checked_handle(args.tangled), identity.recorded()
    if not args.key and not recorded:
        stop("setup needs the key with which Suede pushes: `suede setup --tangled %s --key <path>`. `ssh-keygen -t "
             "ed25519 -N '' -f <path>` makes one. Nothing was changed." % handle)
    key = os.path.abspath(os.path.expanduser(args.key)) if args.key else recorded.key
    check_key(handle, key)
    return Asked(handle, key)


def run_program(command: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=KEY_SECONDS)


def asked_about_key(handle: str, key: str) -> Tuple[Optional[bool], str]:
    """Whether the key is on the account, or None when that is not known, and what Tangled said. Over ssh it takes a key
    for the account that the login name says, and greets the account by its handle. As `git`, the login name of its
    addresses, it knows only the keys of accounts that may push somewhere."""
    try:
        said = run_program(shlex.split(identity.ssh_command(key)) + [
            "-T", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "%s@%s" % (handle, HOST)]).stdout
    except subprocess.TimeoutExpired:
        return None, "no answer for %d seconds" % KEY_SECONDS
    if re.search(r"@%s(?![\w.-])" % re.escape(handle), said, re.IGNORECASE):
        return True, said
    return (False if "Permission denied" in said else None), said


def check_key(handle: str, key: str) -> None:
    public = run_program(["ssh-keygen", "-y", "-P", "", "-f", key])
    if public.returncode != 0:
        stop("cannot use the key %s. Nothing was changed. Suede needs the private half of a key without a passphrase, "
             "because nobody is there to type one. `ssh-keygen` said:\n%s" % (key, lib.tail(public.stdout)))
    is_known, said = asked_about_key(handle, key)
    if is_known:
        return
    if is_known is False:
        stop("Tangled does not know the key %s as one of @%s's. Nothing was changed. Signed in there as @%s, add this at "
             "%s, then run this again:\n%s" % (key, handle, handle, KEYS_PAGE, " ".join(public.stdout.split()[:2])))
    stop("cannot tell whether the key %s is one of @%s's on Tangled. Nothing was changed. Check the handle and your "
         "network, then run this again. %s said:\n%s" % (key, handle, HOST, lib.tail(said)))


def log_in(asked: Asked) -> None:
    """Has the person approve in the browser, and puts the new login and its record in place once it is whole."""
    before = identity.recorded()

    def keep(held: dict) -> None:
        tangled_session.store(held)
        try:
            lib.replace_file(os.path.join(lib.STATE_DIR, identity.RECORD),
                             lib.json_text({"handle": asked.handle, "did": held["did"], "key": asked.key}))
        except BaseException:
            if not before or before.did != held["did"]:
                tangled_session.forget(held["did"])
            raise

    with identity.acting_as_suede():
        in_browser(asked.handle, keep, "Suede's login on Tangled is as it was." if before else "Nothing was stored.")
        for login in tangled_session.logins():
            if login.did != identity.account().did:
                tangled_session.forget(login.did)
    print("\u2713 Suede is signed in to Tangled as @%s" % asked.handle)


# `suede login`


def log_in_person(name: str) -> None:
    if identity.is_suede():
        stop("`suede login` signs in the person, and Suede acts here. Nothing was changed. Ask them to run `suede login "
             "%s` in their own terminal." % name)
    handle, others = checked_handle(name), tangled_session.logins()
    did = in_browser(handle, tangled_session.store, "Nothing was stored." if not others else
                     "You are still signed in as before.")
    print("\u2713 You are signed in to Tangled as @%s" % handle)
    others = [login for login in others if login.did != did and not login.has_ended]
    if others:
        print("You act as @%s from now on. %s signed in too." % (handle, " and ".join(
            "@" + login.handle for login in others) + (" stays" if len(others) == 1 else " stay")))


def in_browser(handle: str, keep: Callable[[dict], None], otherwise: str) -> str:
    """Signs in to an account and returns its DID. `otherwise` is what holds when that does not come about."""

    def show(link: str) -> None:
        print("Approve the sign-in as @%s in your browser, where Suede is called Tangled CLI. If no page opened, go to:"
              "\n\n  %s\n\nWaiting for up to %d minutes. Ctrl-C cancels." % (handle, link, tangled_session.APPROVAL_SECONDS // 60), flush=True)
        lib.run(["open", link])

    try:
        return tangled_session.sign_in(handle, show, keep).did
    except KeyboardInterrupt:
        print()
        stop("cancelled. " + otherwise)
    except (tangled_session.NotSignedIn, Failure) as failure:
        stop("@%s was not signed in to Tangled: %s. %s" % (handle, failure, otherwise))


# `suede doctor`


def sign_in_advice() -> Optional[str]:
    """What to do before Suede can act on Tangled, or None when its login holds."""
    account = identity.recorded()
    if not account:
        return "run `%s`" % identity.SETUP
    try:
        with identity.acting_as_suede():
            tangled.acting_did()
    except Offline as failure:
        return "%s, so whether Suede is signed in is not known" % failure
    except SignedOut:
        return "the login of @%s has ended; run `suede setup --tangled %s`" % (account.handle, account.handle)
    except Failure as failure:
        return str(failure)
    return None


# `suede init`, `suede add` and `suede move`


def asked_of_suede(checkout: str) -> Tuple[Optional[str], bool]:
    """Why Suede cannot work on a project on Tangled, with what clears it, or None; and whether that was checked."""
    try:
        trouble = tangled.worker_trouble(checkout)
        if not trouble:
            with identity.acting_as_suede():
                git_access.check(checkout)
        return trouble, True
    except (Offline, NotInstalled) as failure:
        return str(failure), False
    except Failure as failure:
        return str(failure), True
    except git_access.Failure as failure:
        return str(failure), failure.cause not in git_access.AWAY


def trouble_in(checkout: str) -> Optional[str]:
    """What `asked_of_suede` found, for a person to read. Without an `origin`, or on GitHub, there is nothing to ask."""
    try:
        if not lib.origins(checkout) or not host_choice.is_tangled(checkout):
            return None
        trouble, checked = asked_of_suede(checkout)
    except Failure as failure:
        trouble, checked = str(failure), True
    if not trouble:
        return None
    found = "Suede cannot work on %s yet. %s" if checked else "It was not checked whether Suede can work on %s: %s"
    return (found + "\nOnce that is cleared, `suede add %s` checks it again.") % (
        lib.project_name(checkout), trouble, shlex.quote(checkout))


def asked_at(address: str, object_format: str) -> Tuple[Optional[str], bool]:
    """What `asked_of_suede` finds for a project with this `origin`, asked from a repository of its own."""
    with tempfile.TemporaryDirectory(prefix="suede-reach-") as folder:
        for command in (["init", "--quiet", "--template=", "--object-format=" + object_format],
                        ["remote", "add", "origin", address]):
            subprocess.run(["git"] + command, cwd=folder, check=True)
        # A knot of one's own has an address that does not say that it is Tangled's.
        lib.replace_file(os.path.join(folder, lib.CONTRACT_FILE),
                         lib.json_text({host_choice.SETTING: host_choice.TANGLED}))
        return asked_of_suede(folder)
