"""Which host a project is on: the `host` in its suede.json, else what its `origin` says, else GitHub."""
import functools
import os
import re
import subprocess
from typing import Optional, Tuple

from . import lib
from .host_types import Failure

GITHUB, TANGLED = "github", "tangled"
HOSTS = (GITHUB, TANGLED)
SETTING = "host"
TANGLED_ADDRESS = re.compile(r"(\w+://)?([^@/]+@)?([\w-]+\.)*tangled\.(org|sh)(:|/|$)", re.IGNORECASE)


def of(path: str) -> str:
    """The host of the project that `path` is in, as its main checkout says."""
    return said_in(lib.main_checkout(path) or path)


def said_in(checkout: str) -> str:
    """The host of the project by the suede.json of this checkout, which can be a worktree."""
    chosen = _setting(checkout)
    if chosen is None:
        return TANGLED if any(map(TANGLED_ADDRESS.match, origins(checkout))) else GITHUB
    if chosen not in HOSTS:
        raise Failure("`%s` in suede.json is %r, and can be %s" % (SETTING, chosen, " or ".join(map(repr, HOSTS))))
    return chosen


def is_settled(checkout: str) -> bool:
    """Whether the project says where it is, with the setting or an `origin`."""
    return _setting(checkout) is not None or bool(origins(checkout))


def _setting(checkout: str) -> Optional[str]:
    return (lib.load_contract(checkout) or {}).get(SETTING)


def origins(path: str) -> Tuple[str, ...]:
    """The address of `origin` as the project writes it and as git reads it, which the person's git settings can make
    another; none without an `origin`."""
    return _origins(os.path.realpath(path))


@functools.lru_cache(maxsize=None)
def _origins(path: str) -> Tuple[str, ...]:
    """Kept, because every question about a project starts here, and no command of Suede changes an `origin`."""
    asked = (["config", "--get", "remote.origin.url"], ["remote", "get-url", "origin"])
    found = [subprocess.run(["git"] + question, cwd=path, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            universal_newlines=True).stdout.strip() for question in asked]
    return tuple(address for address in found if address)


def is_tangled(path: str) -> bool:
    return of(path) == TANGLED
