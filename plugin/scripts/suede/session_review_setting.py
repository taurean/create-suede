"""Whether finished tasks get a session review, where the person said so with `suede config session-review`.

It lies in `~/.suede` as the time it was turned on: tasks dispatched before that are never reviewed."""
import os
import time
from typing import Optional

from . import lib


def path() -> str:
    return os.path.join(lib.STATE_DIR, "session-review.json")


def on_since() -> Optional[int]:
    return lib.read_json(path()).get("on_since")


def turn_on() -> None:
    if on_since() is None:
        lib.replace_file(path(), lib.json_text({"on_since": int(time.time())}))


def turn_off() -> None:
    lib.replace_file(path(), lib.json_text({}))
