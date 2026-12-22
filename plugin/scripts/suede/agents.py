"""Claude Code's sessions, as its own `claude` command lists and stops them."""
import json
from typing import List, Optional, Tuple

from . import lib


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
