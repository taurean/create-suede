"""What the person chose in `suede setup`, in `~/.suede`, which the guard keeps Claude from writing.

`backup`           whether `@home` is backed up
`repository_name`  what the backup's repository was asked to be called
`repository`       the id of the repository and of its owner, once there is one
`sign_commits`     whether Claude's commits are signed as the person's own are
`terminal`         whether `suede` may change the folder of the person's terminal, once they were asked
`startup_file`     the shell startup file that has the line for it
`finished`         whether everything but the backup is in place
"""
import os

from . import lib


def path() -> str:
    return os.path.join(lib.STATE_DIR, "setup.json")


def read() -> dict:
    return lib.read_json(path())


def write(answers: dict) -> None:
    lib.replace_file(path(), lib.json_text(answers))
