"""What the person chose for each project: how it is published, and how its versions work.

It lies in `~/.suede`, which the guard keeps Claude from writing, because `suede publish` runs a command from it as the
person. It is never read from the project or from `@home`, where Claude can write.
"""
import os

from . import lib

COMMAND, ON_TAG, MANUALLY = "command", "tag", "manually"
WAYS = (COMMAND, ON_TAG, MANUALLY)


def path() -> str:
    return os.path.join(lib.STATE_DIR, "projects.json")


def of(name: str, checkout: str) -> dict:
    """The choices for the project `name`. They were made for one folder, and another that takes the name has none."""
    chosen = lib.read_json(path()).get(name) or {}
    return chosen if chosen.get("checkout") == os.path.realpath(checkout) else {}


def change(name: str, checkout: str, **choices) -> None:
    everything = lib.read_json(path())
    everything[name] = dict(of(name, checkout), checkout=os.path.realpath(checkout), **choices)
    lib.replace_file(path(), lib.json_text(everything))
