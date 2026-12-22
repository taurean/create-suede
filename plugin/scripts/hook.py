#!/usr/bin/env python3
"""Entry point for every Suede hook: `hook.py <name>` with the hook event JSON on stdin."""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from suede import guard, lib, session, verify  # noqa: E402


def stop(event: dict) -> None:
    if not session.pending_background(event.get("transcript_path")).subagents:
        verify.stop(event)
    session.turn_ended(event)
    session.emit_title(event.get("cwd") or os.getcwd(), marker="✓ ")
    session.end_with_verdict(event)


def session_start(event: dict) -> None:
    verify.record_baseline(event)
    session.start(event)


HOOKS = {
    "guard": guard.run,
    "merges": guard.run_merges,
    "lint-edit": verify.lint_edit,
    "task-tests": verify.task_tests,
    "stop": stop,
    "session-start": session_start,
    "session-end": session.end,
    "permission-denied": lambda event: session.permission(event, "permission_denied"),
    "permission-request": session.permission_request,
}


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in HOOKS:
        sys.exit("unknown hook: %s" % name)
    try:
        HOOKS[name](lib.read_event())
    except SystemExit:
        raise
    except Exception:
        if name in ("guard", "merges"):
            lib.block("Blocked by Suede guard: the guard itself failed, so the action is refused.\n"
                      + traceback.format_exc(limit=3))
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
