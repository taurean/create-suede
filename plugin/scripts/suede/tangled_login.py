"""The logins on Tangled: Suede's own, as `suede setup --tangled` makes it and `suede doctor` checks it, and the person's,
as `suede login` makes it. Neither command has a part in the other's login, git settings or keys.
"""
import contextlib
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterator, List, NamedTuple, NoReturn, Optional, Tuple

from . import git_access, host_choice, identity, lib, tangled, tangled_session
from .host_types import Failure, Offline, SignedOut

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
    return _greeted(handle, shlex.split(identity.ssh_command(key)))


def is_on_account(handle: str, ssh: str) -> Optional[bool]:
    """The same of the key that `ssh` offers, which is a command for the shell, as git takes it."""
    return _greeted(handle, ["sh", "-c", ssh + ' "$@"', "ssh"])[0]


def _greeted(handle: str, ssh: List[str]) -> Tuple[Optional[bool], str]:
    try:
        said = run_program(ssh + [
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
        print("\u2713 Suede is signed in to Tangled as @%s" % asked.handle)
        for login in tangled_session.logins():
            if login.did != identity.account().did:
                end_earlier(login)


def end_earlier(login: tangled_session.Login) -> None:
    """Ends the login of an account that Suede had before, at the server first, and forgets it either way."""
    if not login.has_ended:
        try:
            tangled_session.Session(login.did).end()
        except Failure as failure:
            print("The earlier login of @%s could not be ended at its server: %s. It is gone from this Mac, and ends there "
                  "about %s." % (login.handle, failure, shown_moment(login.ends)))
    tangled_session.forget(login.did)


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


# `suede doctor` and the nights


class Checked(NamedTuple):
    """A login that there should be: what `suede doctor` calls it, and what to do about it if anything."""
    label: str
    advice: str


def suedes_login() -> Optional[tangled_session.Login]:
    account = identity.recorded()
    with identity.acting_as_suede():
        return next((login for login in tangled_session.logins() if account and login.did == account.did), None)


def setup_command() -> str:
    account = identity.recorded()
    return "suede setup --tangled " + account.handle if account else identity.SETUP


def trouble_before(end: float) -> Optional[str]:
    """What `known_trouble` finds, once Tangled was asked whether it has ended Suede's login early."""
    try:
        with identity.acting_as_suede():
            tangled.acting_did()
    except SignedOut:  # which is on record now
        pass
    except Failure as failure:
        return str(failure)
    return known_trouble(end)


def known_trouble(end: float) -> Optional[str]:
    """Why Suede cannot act on Tangled for a night with this end, as far as this Mac knows, and what to run."""
    login = suedes_login()
    if login and not login.has_ended and login.ends >= end:
        return None
    if not login:
        what = "Suede is not signed in to Tangled"
    elif login.has_ended:
        what = "Suede's login on Tangled has ended"
    else:
        what = "Suede's login on Tangled ends about %s, before the night does" % shown_moment(login.ends)
    return "%s. Run `%s`" % (what, setup_command())


def shown_moment(moment: float) -> str:
    return time.strftime("%a %d %b at %H:%M", time.localtime(moment))


def checked_logins() -> List[Checked]:
    """Suede's login, then each of the person's. Those are not Suede's to look at, so it sees its own alone."""
    with identity.acting_as_suede():
        found = [_checked("Suede signed in to Tangled", suedes_login(), setup_command())]
    if not identity.is_suede():
        found += [_checked("you signed in to Tangled", each, "suede login " + each.handle)
                  for each in tangled_session.logins()] \
            or [_checked("you signed in to Tangled", None, "suede login <handle>")]
    return found


def _checked(label: str, login: Optional[tangled_session.Login], command: str) -> Checked:
    if not login:
        return Checked(label, "run `%s`" % command)
    label += " as @" + login.handle
    try:
        tangled.acting_did(login.did)
    except SignedOut:
        return Checked(label, "the login has ended; run `%s`" % command)
    except Failure as failure:
        return Checked(label, "%s, so whether the login holds is not known" % failure)
    return Checked("%s, until about %s" % (label, shown_moment(login.ends)), "")


# `suede init`, `suede add` and `suede move`


def asked_of_suede(checkout: str) -> Tuple[Optional[str], bool]:
    """Why Suede cannot work on a project on Tangled, with what clears it, or None; and whether that was checked."""
    try:
        trouble = tangled.worker_trouble(checkout)
        if not trouble:
            with identity.acting_as_suede():
                git_access.check(checkout)
        return trouble, True
    except Offline as failure:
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
    """What `asked_of_suede` finds for a project with this `origin`."""
    with project_at(address, object_format) as folder:
        return asked_of_suede(folder)


@contextlib.contextmanager
def project_at(address: str, object_format: str = "sha1") -> Iterator[str]:
    """An empty project with this `origin`, to ask about it from."""
    with tempfile.TemporaryDirectory(prefix="suede-reach-") as folder:
        for command in (["init", "--quiet", "--template=", "--object-format=" + object_format],
                        ["remote", "add", "origin", address]):
            subprocess.run(["git"] + command, cwd=folder, check=True)
        # A knot of one's own has an address that does not say that it is Tangled's.
        lib.replace_file(os.path.join(folder, lib.CONTRACT_FILE),
                         lib.json_text({host_choice.SETTING: host_choice.TANGLED}))
        yield folder
