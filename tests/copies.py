"""Repositories that are built once per process and copied for each test."""
import atexit
import functools
import os
import shutil
import tempfile

# The only files in which git keeps absolute paths: a remote's URL, and the two ends of a worktree.
FILES_WITH_PATHS = ("config", "gitdir", ".git")


@functools.lru_cache(maxsize=None)
def built(build):
    """The folder that `build` filled. Call it from `setUpClass`, so that no single test is timed with the build."""
    folder = os.path.realpath(tempfile.mkdtemp(prefix="suede-test-built-"))
    atexit.register(shutil.rmtree, folder)
    build(folder)
    return folder


def copy_into(base, build):
    """Fills `base` with what `build(folder)` makes; the repositories in it know only their paths under `base`."""
    original = built(build)
    shutil.copytree(original, base, dirs_exist_ok=True)
    for folder, _, files in os.walk(base):
        for name in set(files).intersection(FILES_WITH_PATHS):
            path = os.path.join(folder, name)
            with open(path) as handle:
                text = handle.read()
            if original in text:
                with open(path, "w") as handle:
                    handle.write(text.replace(original, base))
