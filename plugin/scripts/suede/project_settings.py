"""What Suede keeps about each project: how its versions work, where the person said so with `suede config versions`, and
which release `suede publish` put out last.

It lies in `~/.suede`, because Suede writes nothing into a project that may be someone else's.
"""
import os

from . import lib


def path() -> str:
    return os.path.join(lib.STATE_DIR, "projects.json")


def _of(name: str, checkout: str) -> dict:
    """What is kept for the project `name`. It was kept for one folder, and another that takes the name has nothing."""
    kept = lib.read_json(path()).get(name) or {}
    return kept if kept.get("checkout") == os.path.realpath(checkout) else {}


def _keep(name: str, checkout: str, **values: str) -> None:
    kept = dict(_of(name, checkout), checkout=os.path.realpath(checkout), **values)
    lib.replace_file(path(), lib.json_text(dict(lib.read_json(path()), **{name: kept})))


def versioning(name: str, checkout: str) -> str:
    """The scheme chosen for the project, or an empty text."""
    return _of(name, checkout).get("versioning", "")


def set_versioning(name: str, checkout: str, scheme: str) -> None:
    _keep(name, checkout, versioning=scheme)


def published(name: str, checkout: str) -> str:
    """The tag of the release that was published last, or an empty text."""
    return _of(name, checkout).get("published", "")


def set_published(name: str, checkout: str, tag: str) -> None:
    _keep(name, checkout, published=tag)
