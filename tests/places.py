"""Reads from the disk where git would say that a repository is. Suede asks that some 5,000 times in one run of the
suite, and each time would start a process."""
import os
import shutil
import subprocess

TOP = ["git", "rev-parse", "--show-toplevel"]
SHARED = ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
GIT = shutil.which("git")
git_run = subprocess.run


def read(*path):
    with open(os.path.join(*path)) as handle:
        return handle.read().strip()


def on_disk(question, folder):
    """The answer of git to one of the two questions, or None where only git itself can tell."""
    place = os.path.realpath(folder)
    while not os.path.exists(os.path.join(place, ".git")):
        # A folder of git's own, such as a bare repository.
        if os.path.exists(os.path.join(place, "HEAD")) or place == os.path.dirname(place):
            return None
        place = os.path.dirname(place)
    found = os.path.join(place, ".git")
    if os.path.isfile(found):
        found = os.path.join(place, read(found)[len("gitdir: "):])
    if not os.path.isfile(os.path.join(found, "HEAD")):
        return None
    if question == TOP:
        return place
    is_worktree = os.path.exists(os.path.join(found, "commondir"))
    return os.path.realpath(os.path.join(found, read(found, "commondir"))) if is_worktree else found


def reading(run):
    """`subprocess.run` as `run` does it, except that no process answers where a repository is."""

    def read_or_run(command, *args, **kwargs):
        if command in (TOP, SHARED) and "GIT_DIR" not in os.environ and shutil.which("git") == GIT:
            place = on_disk(command, kwargs.get("cwd") or os.getcwd())
            if place:
                return subprocess.CompletedProcess(command, 0, place + "\n", "")
        return run(command, *args, **kwargs)

    return read_or_run
