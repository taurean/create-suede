"""Repositories that are built once, by whichever process of a run needs them first, and copied for each test."""
import atexit
import fcntl
import functools
import os
import shutil
import tempfile

# The only files in which git keeps absolute paths: a remote's URL, and the two ends of a worktree.
FILES_WITH_PATHS = ("config", "gitdir", ".git")
# The folder in which the processes of a whole run share what they build.
SHARED = "SUEDE_TEST_BUILT"


@functools.lru_cache(maxsize=None)
def built(build):
    """The folder that `build` filled. Call it from `setUpClass`, so that no single test is timed with the build."""
    if SHARED in os.environ:
        return built_once(build, os.path.join(os.environ[SHARED], "%s.%s" % (build.__module__, build.__qualname__)))
    folder = os.path.realpath(tempfile.mkdtemp(prefix="suede-test-built-"))
    atexit.register(shutil.rmtree, folder)
    build(folder)
    return folder


def built_once(build, folder):
    with open(folder + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.exists(folder + ".done"):
            shutil.rmtree(folder, ignore_errors=True)  # of a process that ended halfway
            os.mkdir(folder)
            build(folder)
            open(folder + ".done", "w").close()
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
