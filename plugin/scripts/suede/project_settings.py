"""How the versions of each project work, where the person said so with `suede config versions`.

It lies in `~/.suede`, because Suede writes nothing into a project that may be someone else's.
"""
import os

from . import lib


def path() -> str:
    return os.path.join(lib.STATE_DIR, "projects.json")


def versioning(name: str, checkout: str) -> str:
    """The scheme chosen for the project `name`, or an empty text. It was chosen for one folder, and another that takes
    the name has none."""
    chosen = lib.read_json(path()).get(name) or {}
    return chosen["versioning"] if chosen.get("checkout") == os.path.realpath(checkout) else ""


def set_versioning(name: str, checkout: str, scheme: str) -> None:
    everything = lib.read_json(path())
    everything[name] = {"checkout": os.path.realpath(checkout), "versioning": scheme}
    lib.replace_file(path(), lib.json_text(everything))
