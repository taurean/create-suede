"""Claude Code's sessions, as its own `claude` command lists and stops them. Only one in the background has an `id`. One
that a person has open in a terminal has none, and is never stopped here."""
import json
import subprocess
import time
from typing import List, Optional, Set, Tuple

from . import lib

ENDING_SECONDS = 15
# Claude Code moves a background session into a worktree before its first edit, where `suede dispatch` refuses.
STAYS_IN_ITS_FOLDER = {"worktree": {"bgIsolation": "none"}}


def listed(cwd: str, *flags: str) -> Tuple[Optional[List[dict]], str]:
    """What `claude agents --json` lists, or None and why it cannot be read."""
    code, said, errors = lib.read(["claude", "agents", "--json"] + list(flags), cwd=cwd, timeout=30)
    if code != 0:
        reason = (said + errors).strip().splitlines() or ["exit %d" % code]
        return None, "`claude agents --json` failed: %s" % reason[0]
    try:
        agents = json.loads(said)
    except ValueError:
        agents = None
    if not isinstance(agents, list):
        return None, "`claude agents --json` printed no JSON list"
    return [agent for agent in agents if isinstance(agent, dict)], ""


def stop(short_id: str, cwd: str) -> Optional[str]:
    """Why the session was not stopped, or None. Claude Code keeps its conversation."""
    code, output = lib.run(["claude", "stop", short_id], cwd=cwd, timeout=30)
    return "could not stop session %s: %s" % (short_id, lib.tail(output)) if code != 0 else None


def in_background(sessions: Set[str], cwd: str) -> Tuple[Optional[List[str]], str]:
    """The short ids of those of `sessions` that are open in the background, or None and why that cannot be told."""
    found, trouble = listed(cwd)
    if found is None:
        return None, trouble
    return [entry["id"] for entry in found if entry.get("sessionId") in sessions and entry.get("id")], ""


def end(sessions: Set[str], cwd: str) -> Optional[str]:
    """Ends those of `sessions` that are open in the background, and waits until they are gone: a session that is resumed
    while it is open becomes a second one. Returns why one may still be open, or None."""
    if not sessions:
        return None
    left, trouble = in_background(sessions, cwd)
    refusals = [stop(short_id, cwd) for short_id in left or []]
    deadline = time.time() + ENDING_SECONDS
    while left and time.time() < deadline:
        left, trouble = in_background(sessions, cwd)
        if left:
            time.sleep(0.5)
    if left:
        return "\n".join(["still open: " + ", ".join("`claude stop %s` ends it" % short_id for short_id in left)]
                         + [refusal for refusal in refusals if refusal])
    return trouble or None


def end_after_this_turn(session_id: str, cwd: str) -> None:
    """For a session's own Stop hook, which `claude stop` would otherwise end before the command itself is done."""
    for short_id in in_background({session_id}, cwd)[0] or []:
        subprocess.Popen(["claude", "stop", short_id], cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
