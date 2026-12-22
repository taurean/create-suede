"""Who acts. Whoever runs `suede` acts as themselves, with their own logins and keys. A Claude session acts as Suede's own
account on Tangled instead, because the machine's settings for Claude set SWITCH in every session. On GitHub projects
both are the person whose `gh` it is.

Neither ever stands in for the other: without a login of their own, a person or Suede is told how to get one.
"""
import contextlib
import os
import shlex
from typing import Dict, List, NamedTuple, NoReturn, Optional, Tuple

from . import git_access, lib
from .host_types import SignedOut

SWITCH = "SUEDE_ACTS_AS"
SUEDE = "suede"
NAME = "Suede"
RECORD = "tangled.json"
LOGIN = "tangled"
SESSIONS = "tangled-logins"
KNOWN_HOSTS = "tangled-known-hosts"
SETUP = "suede setup --tangled <handle> --key <path>"
# An account or a password from here would act for whoever is meant.
OF_SOMEONE_ELSE = ("TANGLED_USER", "TANGLED_PASSWORD")


class Account(NamedTuple):
    """Suede's account on Tangled, as `suede setup --tangled` recorded it."""
    handle: str
    did: str
    key: str  # the path of its ssh key


def is_suede() -> bool:
    """Whether Suede acts, and not the person at the terminal."""
    value = os.environ.get(SWITCH)
    if value == SUEDE:
        return True
    if value:
        refuse("%s can only be `%s`, not `%s`" % (SWITCH, SUEDE, value))
    if lib.in_claude_session():
        refuse("this Claude session lacks %s=%s, which says that Suede acts and not the person. `suede setup` puts it "
               "into Claude's settings; a session that was open before that must be started again" % (SWITCH, SUEDE))
    return False


@contextlib.contextmanager
def acting_as_suede():
    before = os.environ.get(SWITCH)
    os.environ[SWITCH] = SUEDE
    try:
        yield
    finally:
        if before is None:
            del os.environ[SWITCH]
        else:
            os.environ[SWITCH] = before


def refuse(why: str) -> NoReturn:
    raise SystemExit("suede: nothing was done: %s." % why)


def login_folder() -> str:
    """What the `tangled` program keeps of Suede's login."""
    return os.path.join(lib.STATE_DIR, LOGIN)


def sessions_folder() -> str:
    """Suede's own sign-ins, the person's and that of its account, with what is written there while one is made."""
    return os.path.join(lib.STATE_DIR, SESSIONS)


def recorded() -> Optional[Account]:
    record = lib.read_json(os.path.join(lib.STATE_DIR, RECORD))
    return Account(record["handle"], record["did"], record["key"]) if record else None


def account() -> Account:
    found = recorded()
    if not found:
        raise SignedOut("Suede has no account on Tangled yet. The person runs `%s` in their own terminal" % SETUP)
    return found


def who_on_tangled() -> str:
    return "Suede's account on Tangled" if is_suede() else "your account on Tangled"


def how_to_sign_in(handle: str = "<handle>") -> str:
    """What signs in whoever acts, as a sentence. A person may have several accounts, and `handle` is the one meant."""
    if is_suede():
        known = recorded()
        return "The person runs `%s` in their own terminal" % (
            "suede setup --tangled " + known.handle if known else SETUP)
    return "Run `suede login %s`" % handle


def sign_in_command() -> str:
    """The same for the login that the `tangled` program uses."""
    return how_to_sign_in() if is_suede() else "Run `tangled auth login <handle>`"


def tangled_environment() -> Dict[str, str]:
    """For the `tangled` program: whose login it uses, and that it neither asks nor decorates."""
    env = dict(os.environ, NO_COLOR="1", TANGLED_INTERACTIVE="never", TANGLED_HYPERLINKS="never", TANGLED_PAGER="cat",
               TANGLED_DIFF_PAGER="cat", TANGLED_CONFIG_ITEMS="ui.graphics=none", GIT_TERMINAL_PROMPT="0")
    if is_suede():
        for name in OF_SOMEONE_ELSE:
            env.pop(name, None)
        env.update(TANGLED_STATE_DIR=login_folder(), TANGLED_USER=account().did)
    return env


# Git


def ssh_command(key: str) -> str:
    """Offers only this key. Neither an agent, the person's ssh configuration nor their list of known hosts has a part
    in it, so that no other key can answer and no file of theirs changes."""
    return "ssh -F none -i %s -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=accept-new " \
        "-o UserKnownHostsFile=%s -o BatchMode=yes" \
        % (shlex.quote(key), shlex.quote(os.path.join(lib.STATE_DIR, KNOWN_HOSTS)))


def with_git_settings(env: Dict[str, str], settings: List[Tuple[str, str]]) -> Dict[str, str]:
    """`env` with these git settings for the commands it is given to, on top of those it has. No file gets them."""
    first = int(env.get("GIT_CONFIG_COUNT") or 0)
    added = {"GIT_CONFIG_%s_%d" % (part, first + index): text for index, setting in enumerate(settings)
             for part, text in zip(("KEY", "VALUE"), setting)}
    return dict(env, GIT_CONFIG_COUNT=str(first + len(settings)), **added)


def git_environment(addresses: List[str]) -> Dict[str, str]:
    """For Suede's fetches and pushes at these addresses on Tangled: over ssh as `git` with its own key, whatever they
    say, and without the git settings of the person's account, which could name a credential of theirs."""
    env = dict(os.environ, GIT_SSH_COMMAND=ssh_command(account().key), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1")
    return with_git_settings(env, [("credential.helper", "")] + [
        setting for address in addresses for setting in git_access.over_ssh(address)])


def authorship() -> Dict[str, str]:
    """What makes a commit Suede's: its name, and its DID as the address, by which Tangled knows whose a commit is. It
    is not signed, because the only key to sign with is the person's."""
    did = account().did
    return {"GIT_AUTHOR_NAME": NAME, "GIT_AUTHOR_EMAIL": did, "GIT_COMMITTER_NAME": NAME, "GIT_COMMITTER_EMAIL": did,
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "commit.gpgsign", "GIT_CONFIG_VALUE_0": "false"}


def commit_environment(on_tangled: bool) -> Dict[str, str]:
    """For a commit that a `suede` command makes."""
    if not on_tangled or not is_suede():
        return dict(os.environ)
    env = {name: text for name, text in authorship().items() if not name.startswith("GIT_CONFIG_")}
    return with_git_settings(dict(os.environ, **env), [("commit.gpgsign", "false")])
