"""One machine-wide turn for heavy test runs, across all projects, so that each one gets the whole machine."""
import contextlib
import fcntl
import os
import sys
import time
from typing import IO, Iterator, NamedTuple, Optional

from . import lib

# Set for everything that a run with the turn starts, such as `tests/run.py` in the Stop hook.
HELD_MARKER = "SUEDE_TEST_TURN"
CALL_WAIT_SECONDS = 180  # `suede check` and `suede pr`, whose Bash call has to fit the run too
WAIT_SECONDS = 600
POLL_SECONDS = 0.1


class Wait(NamedTuple):
    got_lock: bool
    seconds: float  # 0 when the lock was free


def locked(lock: IO) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def wait_for_lock(lock: IO, limit: float) -> Wait:
    """Takes the exclusive `flock` on `lock`, or gives up after `limit` seconds."""
    if locked(lock):
        return Wait(True, 0.0)
    started, waited = time.monotonic(), 0.0
    while waited < limit:
        time.sleep(POLL_SECONDS)
        waited = time.monotonic() - started
        if locked(lock):
            return Wait(True, waited)
    return Wait(False, waited)


def open_turn_file() -> Optional[IO]:
    """None when a sandbox hides the file, or when it does not exist yet and a sandbox refuses to create it."""
    try:
        # Read-only, because a sandbox that refuses writing to it still allows `flock`.
        return open(os.open(lib.state_path("locks", "test-turn.lock"), os.O_RDONLY | os.O_CREAT, 0o600))
    except OSError:
        return None


@contextlib.contextmanager
def taken(limit: float) -> Iterator[float]:
    """Holds the turn while a heavy run goes on, and gives the seconds it waited for it. After `limit` seconds the run
    starts without it. The system ends the turn with this process, however that ends."""
    if HELD_MARKER in os.environ:
        yield 0.0
        return
    with open_turn_file() or contextlib.nullcontext() as turn_file:
        wait = wait_for_lock(turn_file, limit) if turn_file else Wait(False, 0.0)
        if wait.seconds:
            print("suede: waited %.0f s for other test runs, then %s" % (
                wait.seconds, "got the turn" if wait.got_lock else "gave up and started without the turn"),
                file=sys.stderr, flush=True)
        # Also after giving up, or what this run starts would wait all over again.
        os.environ[HELD_MARKER] = "1"
        try:
            yield wait.seconds
        finally:
            del os.environ[HELD_MARKER]
