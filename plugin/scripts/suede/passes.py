"""Which Claude Code process may run without Suede's rules. `policy-helper` runs this file by itself, so it imports
nothing of Suede and reads only what root wrote. A pass names one process by its id and start time."""
import ctypes
import json
import os
import re
import stat
import struct
import sys
from typing import Iterator, NamedTuple, Optional

LOCKED_COPY = "/usr/local/suede"
# The locked copy also reaches this file through its `scripts` link.
COPY = os.path.realpath(__file__).rsplit("/plugin/scripts/", 1)[0]
ROOT = COPY[:-len(LOCKED_COPY)] if COPY.endswith(LOCKED_COPY) else ""
FOLDER = ROOT + "/var/run/suede-rogue"
OTHER_RULES = os.path.join(COPY, "managed-settings.others.json")
MERGE_HOOK = {"matcher": "Bash|Monitor|PowerShell|mcp__.*[mM]erge.*", "hooks": [
    {"type": "command", "command": "/usr/bin/python3", "args": [LOCKED_COPY + "/scripts/hook.py", "merges"],
     "timeout": 30, "onFailure": "block"}]}
# Claude Code asks the person before a command that one of these matches, in every permission mode. The merge hook lets
# through only a command that begins with one of them, word for word.
MERGE_ASK = ["Bash(gh pr merge *)", "Bash(tangled pull merge *)", "Bash(tangled pr merge *)"]
# By full path: a program that is only named like a shell must not be looked past.
SHELLS = {"/bin/sh", "/bin/bash", "/bin/zsh", "/bin/dash", "/bin/ksh"}
# Claude Code by its program's path: `claude` itself, the native build that is named by its version, the npm package,
# and the desktop app. A folder that is only called `claude` holds a person's own programs.
CLAUDE = re.compile(r"/(claude|claude-code|claude\.exe)$|/claude/versions/[^/]+$|"
                    r"/node_modules/@anthropic-ai/claude-code/|/Claude\.app/")
PROC_PIDTBSDINFO = 3
BSD_INFO = struct.Struct("12I16s32s5Ii2Q")  # struct proc_bsdinfo in <sys/proc_info.h>


class Process(NamedTuple):
    pid: int
    parent: int
    started: str
    program: str


def process(pid: int) -> Optional[Process]:
    """None for one that is gone, or that this user may not look at."""
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    info, path = ctypes.create_string_buffer(BSD_INFO.size), ctypes.create_string_buffer(4096)
    if libproc.proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(0), info, BSD_INFO.size) != BSD_INFO.size:
        return None
    fields = BSD_INFO.unpack(info.raw)
    libproc.proc_pidpath(pid, path, len(path))
    return Process(pid, fields[4], "%d.%06d" % fields[-2:], os.fsdecode(path.value))


def ancestors(pid: int) -> Iterator[Process]:
    """The process `pid` and those above it, nearest first."""
    while pid > 1:
        found = process(pid)
        if not found:
            return
        yield found
        pid = found.parent


def pass_path(pid: int) -> str:
    return os.path.join(FOLDER, "%d.json" % pid)


def has_pass(holder: Process) -> bool:
    try:
        with open(pass_path(holder.pid)) as handle:
            facts = os.fstat(handle.fileno())
            if not ROOT and (facts.st_uid != 0 or stat.S_IMODE(facts.st_mode) & 0o022):
                return False
            return json.load(handle) == {"pid": holder.pid, "started": holder.started}
    except (OSError, ValueError):
        return False


def inside(pid: int) -> bool:
    """Whether the nearest Claude above `pid` is in rogue mode."""
    for found in ancestors(pid):
        if has_pass(found):
            return True
        if CLAUDE.search(found.program):
            return False
    return False


def answer() -> dict:
    caller = next((found for found in ancestors(os.getppid()) if found.program not in SHELLS), None)
    if not caller or not has_pass(caller):
        return {}
    with open(OTHER_RULES) as handle:
        rules = json.load(handle)
    hooks = rules.setdefault("hooks", {})
    hooks["PreToolUse"] = hooks.get("PreToolUse", []) + [MERGE_HOOK]
    permissions = rules.setdefault("permissions", {})
    permissions["ask"] = permissions.get("ask", []) + MERGE_ASK
    return {"managedSettings": rules}


if __name__ == "__main__":
    if sys.argv[1:] == ["here"]:
        sys.exit(0 if inside(os.getppid()) else 1)
    print(json.dumps(answer()))
