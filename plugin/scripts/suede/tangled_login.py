"""Suede's own login on Tangled, as `suede setup --tangled` makes it and `suede doctor` checks it.

The person's login, git settings and keys have no part in it. The password goes from the prompt to `tangled` in the
environment of that one process.
"""
import contextlib
import ctypes
import getpass
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from typing import List, NamedTuple, NoReturn, Optional

from . import git_access, host_choice, identity, lib, tangled
from .host_types import Failure, NotInstalled, Offline, SignedOut

HOST = "tangled.org"
KEYS_PAGE = "https://tangled.org/settings/keys/new"
AS_BEFORE = "Suede's login on Tangled is as it was."
HANDLE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+", re.IGNORECASE)
KEY_SECONDS = 20
LOGIN_SECONDS = 60


class Asked(NamedTuple):
    """The account that the person wants Suede to have, once its key was checked."""
    handle: str
    key: str


def stop(why: str) -> NoReturn:
    sys.exit("suede: " + why)


def staging_folder() -> str:
    """Where a new login is made, beside the one that Suede has until then."""
    return identity.login_folder() + ".new"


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
    handle, recorded = args.tangled.lstrip("@"), identity.recorded()
    if not HANDLE.fullmatch(handle):
        stop("%s is not a handle on Tangled, such as suede.example. Nothing was changed." % args.tangled)
    if not args.key and not recorded:
        stop("setup needs the key with which Suede pushes: `suede setup --tangled %s --key <path>`. `ssh-keygen -t "
             "ed25519 -N '' -f <path>` makes one. Nothing was changed." % handle)
    if not sys.stdin.isatty():
        stop("setup asks for the app password of @%s, and there is no terminal to ask in. Nothing was changed." % handle)
    if not shutil.which("tangled"):
        stop("`tangled` is not installed. Nothing was changed. Run %s, then this again." % tangled.INSTALL)
    key = os.path.abspath(os.path.expanduser(args.key)) if args.key else recorded.key
    check_key(handle, key)
    return Asked(handle, key)


def run_program(command: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=KEY_SECONDS)


def check_key(handle: str, key: str) -> None:
    """Asks Tangled over ssh. It takes a key for the account that the login name says, and greets the account by its
    handle. As `git`, the login name of its addresses, it knows only the keys of accounts that may push somewhere."""
    public = run_program(["ssh-keygen", "-y", "-P", "", "-f", key])
    if public.returncode != 0:
        stop("cannot use the key %s. Nothing was changed. Suede needs the private half of a key without a passphrase, "
             "because nobody is there to type one. `ssh-keygen` said:\n%s" % (key, lib.tail(public.stdout)))
    try:
        said = run_program(shlex.split(identity.ssh_command(key)) + [
            "-T", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "%s@%s" % (handle, HOST)]).stdout
    except subprocess.TimeoutExpired:
        said = "no answer for %d seconds" % KEY_SECONDS
    if re.search(r"@%s(?![\w.-])" % re.escape(handle), said, re.IGNORECASE):
        return
    if "Permission denied" in said:
        stop("Tangled does not know the key %s as one of @%s's. Nothing was changed. Signed in there as @%s, add this at "
             "%s, then run this again:\n%s" % (key, handle, handle, KEYS_PAGE, " ".join(public.stdout.split()[:2])))
    stop("cannot tell whether the key %s is one of @%s's on Tangled. Nothing was changed. Check the handle and your "
         "network, then run this again. %s said:\n%s" % (key, handle, HOST, lib.tail(said)))


def log_in(asked: Asked) -> None:
    """Asks for the app password, and puts the new login and its record in place once the login is complete."""
    folder, staging = identity.login_folder(), staging_folder()
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, 0o700)
    try:
        did = new_login(asked.handle, staging)
        os.makedirs(folder, 0o700, exist_ok=True)
        exchange(staging, folder)
        try:
            lib.replace_file(os.path.join(lib.STATE_DIR, identity.RECORD),
                             lib.json_text({"handle": asked.handle, "did": did, "key": asked.key}))
        except BaseException:
            exchange(staging, folder)
            raise
    except (KeyboardInterrupt, EOFError):
        print()
        stop("cancelled. " + AS_BEFORE)
    finally:
        shutil.rmtree(staging)
    print("\u2713 Suede is signed in to Tangled as @%s" % asked.handle)


def new_login(handle: str, folder: str) -> str:
    """Signs in to `folder`, and returns the DID of the account."""
    password = getpass.getpass("App password of @%s on Tangled (it stays hidden): " % handle)
    if not password:
        stop("no password was typed. " + AS_BEFORE)
    env = dict(identity.tangled_environment(), TANGLED_STATE_DIR=folder)
    env.pop("TANGLED_USER", None)
    ask_tangled(["auth", "login", handle], dict(env, TANGLED_PASSWORD=password), handle)
    env.pop("TANGLED_PASSWORD", None)
    return json.loads(ask_tangled(["auth", "status", "--template", "json"], env, handle))[0]["did"]


def ask_tangled(args: List[str], env: dict, handle: str) -> str:
    try:
        proc = tangled.start(args, env, LOGIN_SECONDS, "")
    except subprocess.TimeoutExpired:
        stop("Tangled could not be reached. " + AS_BEFORE)
    if proc.returncode != 0:
        stop("@%s was not signed in to Tangled. %s `tangled` said:\n%s" % (handle, AS_BEFORE, lib.tail(proc.stderr)))
    return proc.stdout


def exchange(one: str, other: str) -> None:
    """Swaps two folders in one step, so that a run stopped at any moment leaves a whole login in place."""
    system = ctypes.CDLL(None, use_errno=True)
    names, here, swap = (os.fsencode(one), os.fsencode(other)), -100, 2
    code = system.renamex_np(*names, swap) if sys.platform == "darwin" \
        else system.renameat2(here, names[0], here, names[1], swap)
    if code != 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), one)


# `suede doctor`


@contextlib.contextmanager
def acting_as_suede():
    before = os.environ.get(identity.SWITCH)
    os.environ[identity.SWITCH] = identity.SUEDE
    try:
        yield
    finally:
        if before is None:
            del os.environ[identity.SWITCH]
        else:
            os.environ[identity.SWITCH] = before


def sign_in_advice() -> Optional[str]:
    """What to do before Suede can act on Tangled, or None when its login holds."""
    account = identity.recorded()
    if not account:
        return "run `%s`" % identity.SETUP
    try:
        with acting_as_suede():
            tangled.acting_did()
    except Offline as failure:
        return "%s, so whether Suede is signed in is not known" % failure
    except SignedOut:
        return "the login of @%s has ended; run `suede setup --tangled %s`" % (account.handle, account.handle)
    except Failure as failure:
        return str(failure)
    return None


# `suede init` and `suede add`


def trouble_in(checkout: str) -> Optional[str]:
    """Why Suede cannot work on a project, with what clears it, or None. Without an `origin`, or on GitHub, there is
    nothing to ask."""
    found = "Suede cannot work on %s yet. %s"
    try:
        if not lib.origins(checkout) or not host_choice.is_tangled(checkout):
            return None
        with acting_as_suede():
            trouble = tangled.worker_trouble(checkout)
            if not trouble:
                git_access.check(checkout)
                return None
    except (Offline, NotInstalled) as failure:
        found = "It was not checked whether Suede can work on %s: %s"
        trouble = str(failure)
    except (Failure, git_access.Failure) as failure:
        trouble = str(failure)
    return (found + "\nOnce that is cleared, `suede add %s` checks it again.") % (
        lib.project_name(checkout), trouble, shlex.quote(checkout))
