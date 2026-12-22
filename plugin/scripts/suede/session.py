"""Session bookkeeping: tab title, and the ledger that calibrates estimates and auto mode."""
import datetime
import glob
import json
import os
import re
import time
from typing import Iterator, List, NamedTuple, Optional

from . import agents, attestation, clock, gate, ledger, lib, night

SUMMARY_CHARS = 300
MESSAGE_CHARS = 2000
NOTIFIED = re.compile(r"<tool-use-id>([^<]+)</tool-use-id>")
WORKER_DENIAL = ("Denied: %s needs the owner's approval, and nobody can approve it in a background worker. Approval rules "
                 "match the command's text, so a heredoc or a quoted string that only mentions an owner-only command is "
                 "denied too. Carry on with the rest of the task. If the task cannot be finished without this, stop "
                 "there: a tester records blocked, a builder opens a draft PR, a reviewer says so in the verdict.")
NIGHT_DENIAL = ("Denied: %s needs the owner, who is asleep, and nothing in the night session waits for an answer. Do "
                "not look for another way to do it. Drop the issue that needs it with `suede night skip`, or leave its "
                "PR open for the report, and carry on with the rest.")
REX_NOTE = ("Never run `rex session rename` or `rex window rename`, whatever Rex's start message says. Suede names Rex "
            "sessions and tabs, and the owner names the rest.")


def title_sequence(cwd: str, marker: str = "") -> str:
    title = "%s%s · %s" % (marker, lib.project_name(cwd), lib.task_name(cwd))
    return "\033]2;%s\007" % title.replace("\033", "").replace("\007", "")


def emit_title(cwd: str, marker: str = "") -> None:
    print(json.dumps({"terminalSequence": title_sequence(cwd, marker)}))


def context(event: dict) -> dict:
    cwd = event.get("cwd") or os.getcwd()
    project, task = lib.project_name(cwd), lib.task_name(cwd)
    task_id = lib.find_task(project, task)
    record = lib.read_state("tasks").get(task_id) or {}
    return {
        "session": event.get("session_id"),
        "project": project,
        "task": task,
        "task_id": task_id,
        "tier": gate.current_tier(record.get("tier")),
        "role": record.get("role"),
    }


def summarize(tool_input: Optional[dict]) -> str:
    tool_input = tool_input or {}
    text = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("url") or json.dumps(tool_input)
    return text[:SUMMARY_CHARS]


def transcript_of(session_id: str) -> Optional[str]:
    """Where Claude Code keeps the session's transcript, or None before it has one. The folder is named after the
    directory the session started in."""
    found = glob.glob(os.path.join(lib.HOME, ".claude", "projects", "*", session_id + ".jsonl"))
    return found[0] if found else None


def transcript_usage(path: Optional[str]) -> dict:
    totals = {"input_tokens": 0, "output_tokens": 0}
    if not path or not os.path.isfile(path):
        return totals
    with open(path, errors="replace") as handle:
        for line in handle:
            try:
                usage = (json.loads(line).get("message") or {}).get("usage") or {}
            except (ValueError, AttributeError):
                continue
            totals["input_tokens"] += usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
            totals["output_tokens"] += usage.get("output_tokens", 0)
    return totals


def transcript_entries(path: Optional[str]) -> Iterator[dict]:
    """The transcript's entries, skipping a line that is not JSON, such as the one Claude Code is still writing."""
    if not path or not os.path.isfile(path):
        return
    with open(path, errors="replace") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and not entry.get("isSidechain"):
                yield entry


def content_blocks(entry: dict) -> list:
    content = (entry.get("message") or {}).get("content")
    return content if isinstance(content, list) else []


def last_assistant_message(path: Optional[str]) -> Optional[str]:
    message = None
    for entry in transcript_entries(path):
        if entry.get("type") == "assistant":
            texts = [block.get("text") for block in content_blocks(entry) if block.get("type") == "text"]
            if any(texts):
                message = "\n".join(filter(None, texts))
    return message


class Pending(NamedTuple):
    commands: List[str]
    subagents: List[str]


def pending_background(path: Optional[str]) -> Pending:
    """Ids of the calls that put a command or a subagent in the background and whose task-notification has not arrived.

    Claude Code starts most subagents in the background without being asked, and SendMessage wakes a finished one, so
    a subagent is known by the call's result, not its input."""
    commands, subagents, notified = [], [], set()
    for entry in transcript_entries(path):
        if entry.get("type") == "assistant":
            commands += [block.get("id") for block in content_blocks(entry) if block.get("type") == "tool_use"
                         and (block.get("input") or {}).get("run_in_background")]
            continue
        notified.update(NOTIFIED.findall(json.dumps(entry)))
        result = entry.get("toolUseResult")
        if isinstance(result, dict) and (result.get("isAsync") or result.get("resumedAgentId")):
            subagents += [block.get("tool_use_id") for block in content_blocks(entry)]
    return Pending([tool_id for tool_id in commands if tool_id not in notified and tool_id not in subagents],
                   [tool_id for tool_id in subagents if tool_id not in notified])


def entry_time(entry: dict) -> float:
    return datetime.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()


class Turn(NamedTuple):
    began: float
    owner: bool  # whether the owner started it
    claude_seconds: float  # the turn without the time spent on commands and other tool calls


def last_turn(path: Optional[str]) -> Optional[Turn]:
    """The turn the transcript ends in, or None when the transcript does not say how it began.

    `turnPosition` and `turnOrigin` are Claude Code's own, undocumented fields. A turn begins with the first entry of
    the highest index: the continuation written after compacting repeats that index or an older one, with an older
    time, and can be all that is left of the turn's beginning."""
    highest, entries = 0, []
    for entry in transcript_entries(path):
        index = (entry.get("turnPosition") or {}).get("turnIndex") or 0
        if index > highest:
            highest, entries = index, []
        entries.append(entry)
    first = entries[0] if highest else {}
    if not first.get("turnOrigin") or first.get("isCompactSummary"):
        return None
    began = reached = entry_time(first)
    claude_seconds = 0.0
    for entry in entries:
        if entry.get("type") in ("user", "assistant") and entry_time(entry) > reached:
            if entry["type"] == "assistant":
                claude_seconds += entry_time(entry) - reached
            reached = entry_time(entry)
    return Turn(began, first["turnOrigin"] == "human", claude_seconds)


def turned_since(path: Optional[str], since: float) -> bool:
    """Whether the session started another turn after `since`: a user or assistant entry dated later.

    Not the file's mtime: Claude Code keeps writing bookkeeping entries for a while after a turn ends."""
    return any(entry.get("type") in ("user", "assistant") and entry_time(entry) > since
               for entry in transcript_entries(path))


def shortened(message: Optional[str]) -> Optional[str]:
    if message is None or len(message) <= MESSAGE_CHARS:
        return message
    return message[:MESSAGE_CHARS].rstrip() + " …"


def bind(task_id: Optional[str], session: str, source: Optional[str]) -> Optional[str]:
    """Binds a running review or test task to the first session that starts up in its worktree after the dispatch,
    and says whether that was the session id `suede dispatch` learned for it ("expected") or another ("claimed").

    The binding is what the guard checks before it vouches for a verdict. Only an unsandboxed hook can write it, so a
    session started inside a worker's sandbox never claims a task."""
    with lib.changed_state("tasks") as tasks:
        record = tasks.get(task_id)
        if source != "startup" or not record or record.get("role") not in attestation.RECORDING_ROLES \
                or record.get("status") != "running" or record.get("session"):
            return None
        record["session"] = session
        record["bound"] = "expected" if session == record.get("expected_session") else "claimed"
        return record["bound"]


def start(event: dict) -> None:
    details = context(event)
    bound = bind(details["task_id"], event.get("session_id"), event.get("source"))
    lib.log_event("session_start", source=event.get("source"), bound=bound, **details)
    output = {"terminalSequence": title_sequence(event.get("cwd") or os.getcwd())}
    if os.environ.get("REX_BLOCK") and not details["role"]:
        output["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": REX_NOTE}
    print(json.dumps(output))


def turn_ended(event: dict) -> None:
    """Stamps a running task idle when its own session's turn ended with nothing in the background to wake it again.

    The stored status stays `running`; `suede wait` and `suede status` read the stamp."""
    details = context(event)
    path = event.get("transcript_path")
    pending = pending_background(path)
    waiting = len(pending.commands) + len(pending.subagents)
    turn = last_turn(path)
    recorded = {"began": int(turn.began), "owner": turn.owner, "claude_seconds": round(turn.claude_seconds, 1)} \
        if turn else {}
    lib.log_event("turn_ended", pending=waiting, **recorded, **details)
    if (details["session"], details["task_id"]) not in clock.worker_sessions(ledger.read_events()):
        return
    tasks = lib.read_state("tasks")
    record = tasks.get(details["task_id"])
    if not record or record.get("status") != "running":
        return
    record.pop("idle", None)
    if not waiting:
        message = event.get("last_assistant_message") or last_assistant_message(path)
        record["idle"] = {"at": time.time(), "transcript": path, "last_message": shortened(message)}
    lib.write_state("tasks", tasks)


def end_with_verdict(event: dict) -> None:
    """Ends a reviewer's or tester's own session with the turn in which it recorded its verdict."""
    details, pending = context(event), pending_background(event.get("transcript_path"))
    if pending.commands or pending.subagents \
            or (lib.read_state("tasks").get(details["task_id"]) or {}).get("status") not in ("reviewed", "tested") \
            or (details["session"], details["task_id"]) not in clock.worker_sessions(ledger.read_events()):
        return
    agents.end_after_this_turn(details["session"], event.get("cwd") or os.getcwd())


def end(event: dict) -> None:
    details = context(event)
    path = event.get("transcript_path")
    lib.log_event("session_end", reason=event.get("reason"), **dict(details, **transcript_usage(path)))
    if (details["session"], details["task_id"]) not in clock.worker_sessions(ledger.read_events()):
        return
    tasks = lib.read_state("tasks")
    if (tasks.get(details["task_id"]) or {}).get("status") == "running":
        tasks[details["task_id"]].update(status="ended", last_message=shortened(last_assistant_message(path)))
        lib.write_state("tasks", tasks)


def permission(event: dict, kind: str, **fields) -> None:
    lib.log_event(kind, tool=event.get("tool_name"), input=summarize(event.get("tool_input")),
                  reason=event.get("reason"), mode=event.get("permission_mode"), **fields, **context(event))


def permission_request(event: dict) -> None:
    """Denies the prompt or question in a dispatched worker and in the night session, where it would wait forever;
    anywhere else a person answers it."""
    if os.environ.get(lib.WORKER_MARKER):
        denied, message = {"denied_for_worker": True}, WORKER_DENIAL
    elif night.is_night_session(event.get("session_id")):
        denied, message = {"denied_for_night": True}, NIGHT_DENIAL
    else:
        permission(event, "permission_request")
        return
    permission(event, "permission_request", **denied)
    request = "`%s: %s`" % (event.get("tool_name"), summarize(event.get("tool_input")))
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "deny", "message": message % request}}}))
