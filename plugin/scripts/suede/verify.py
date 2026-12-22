"""Verification points: lint on edit, scoped tests on task completion, full check on stop."""
import contextlib
import os
import shlex
import signal
import subprocess
import sys
import time
from typing import List, NamedTuple, Optional, Tuple

from . import checks, host_choice, lib, turn

BASELINES_KEPT = 20
HOOK_TEST_SECONDS = 900
CALL_TEST_SECONDS = 570  # `suede check` and `suede pr` run in a Bash call, which ends at 600 s at the latest
TICK_SECONDS = 20


def command(contract: dict, name: str):
    return (contract.get("commands") or {}).get(name)


def ci_workflow(root: str) -> str:
    folder = ".tangled" if host_choice.is_tangled(root) else ".github"
    return os.path.join(root, folder, "workflows", "suede-ci.yml")


def lint_edit(event: dict) -> None:
    tool_input = event.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not path or not os.path.isfile(path):
        return
    root = lib.repo_root(path)
    contract = lib.load_contract(root)
    if not contract:
        return
    relative = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
    problems = []
    ignore = checks.MARKER_IGNORE_DEFAULT + (contract.get("marker_ignore") or [])
    if not checks.glob_match(relative, ignore):
        added = tool_input.get("content") or tool_input.get("new_string") or tool_input.get("new_source") or ""
        markers = checks.find_markers(added.splitlines())
        if markers:
            problems.append("Stub or hack markers are not allowed; finish the work or raise it in the PR:\n  "
                            + "\n  ".join(markers))
    lint = command(contract, "lint_file")
    globs = contract.get("lint_globs")
    if lint and (not globs or checks.glob_match(relative, globs)):
        code, output = lib.run(lint.replace("{file}", shlex.quote(relative)), cwd=root, timeout=120, shell=True)
        if code != 0:
            problems.append("Lint failed for %s:\n%s" % (relative, lib.tail(output)))
    if problems:
        lib.block("\n\n".join(problems))


def scoped_command(root: str, contract: Optional[dict]) -> Optional[str]:
    """The project's `test_scoped` for the files this branch changes; None when there is nothing to run."""
    scoped = contract and command(contract, "test_scoped")
    if not scoped:
        return None
    files = lib.changed_files(root, lib.base_ref(root, contract))
    if not files:
        return None
    return scoped.replace("{files}", " ".join(shlex.quote(name) for name in files))


def end_group(proc: subprocess.Popen) -> None:
    """Kills every process in the group that `proc` leads, for up to a second: on macOS one kill misses a process that
    is being forked at that moment."""
    for _ in range(100):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # none is left; macOS refuses when all have ended unreaped
            return
        proc.poll()
        time.sleep(0.01)


def run_tests(cmd: str, root: str, timeout: float) -> Tuple[Optional[int], str]:
    """Returns the exit code and output, or no exit code when the run was stopped at `timeout`. Stopping it, by the
    timeout, Ctrl-C or SIGTERM, also ends what the command started, such as a simulator's test run, which `lib.run`
    would leave running."""
    on_sigterm = signal.signal(signal.SIGTERM, lambda signum, _frame: sys.exit(128 + signum))
    # A signal that arrived while the command starts would end this process before it knows what to stop.
    unblocked = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
    proc = subprocess.Popen(cmd, cwd=root, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            universal_newlines=True, start_new_session=True,
                            preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, unblocked))
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, unblocked)
        output = proc.communicate(timeout=timeout)[0]
        return proc.returncode, output
    except subprocess.TimeoutExpired:
        end_group(proc)
        return None, proc.communicate()[0]
    except (KeyboardInterrupt, SystemExit):
        end_group(proc)
        raise
    finally:
        signal.signal(signal.SIGTERM, on_sigterm)


def log_run(root: str, name: str, seconds: float, waited: float) -> None:
    slug, _role = lib.slug_and_role(lib.task_name(root))
    lib.log_event("check_run", project=lib.project_name(root), task=slug, command=name, seconds=round(seconds, 1),
                  waited=round(waited, 1))


class ScopedResult(NamedTuple):
    failure: Optional[str] = None  # None for a pass
    seconds: Optional[float] = None  # how long the run took, without any wait; None when this call ran none
    reused: bool = False  # an earlier run passed on this content, so this call started none
    files_changed: bool = False  # during a run that passed, so the pass is not recorded


def recorded_pass(key: str, fingerprint: str) -> Optional[ScopedResult]:
    state = lib.read_state(key)
    if state.get("scoped_green") != fingerprint or "scoped_green_seconds" not in state:  # older versions saved no time
        return None
    return ScopedResult(seconds=state["scoped_green_seconds"], reused=True)


def scoped_tests(root: str, scoped: str, timeout: int, turn_wait: int) -> ScopedResult:
    """Runs `scoped` unless it already passed on this fingerprint. Waiting, for a turn no longer than `turn_wait`, and
    running end within `timeout` together.

    Callers on the same fingerprint share one run: the lock file holds the output of the last failed run, so a caller
    that waited for that run reports its failure instead of running the tests again. Every caller takes this lock
    before the turn, so that two of them never wait for each other.
    """
    key = lib.root_key(root)
    current = lib.fingerprint(root)
    passed = recorded_pass(key, current)
    if passed:
        return passed
    with open(lib.state_path("locks", "%s-%s.lock" % (key, current)), "a+") as lock:
        shared = turn.wait_for_lock(lock, timeout)
        if not shared.got_lock:
            return ScopedResult("Stopped after waiting %d s for another run of these tests on the same content. "
                                "Try again when it has ended." % shared.seconds)
        passed = recorded_pass(key, current)
        if passed:
            return passed
        lock.seek(0)
        failure = lock.read()
        if shared.seconds and failure:
            return ScopedResult(failure)
        lock.truncate(0)
        left = timeout - shared.seconds
        with turn.taken(min(turn_wait, left)) if is_heavy(root) else contextlib.nullcontext(0.0) as turn_waited:
            left -= turn_waited
            started = time.monotonic()
            code, output = run_tests(scoped, root, left)
            seconds = time.monotonic() - started
        log_run(root, "test_scoped", seconds, timeout - left)
        if code == 0:
            # Files edited during the run mean the tests saw neither the old content nor the new one whole.
            if lib.fingerprint(root) != current:
                return ScopedResult(seconds=seconds, files_changed=True)
            with lib.changed_state(key) as state:
                state["scoped_green"] = current
                state["scoped_green_seconds"] = seconds
            return ScopedResult(seconds=seconds)
        if code is not None:
            reason = "Exit code %d." % code
        elif left < timeout:
            reason = "Stopped at %d s, after waiting %d s for other test runs. Try again." % (left, timeout - left)
        else:
            reason = ("Stopped at %d s: the scoped tests have outgrown one call. `test_scoped` has to get faster or "
                      "run less." % timeout)
        failure = "%s\n%s" % (reason, lib.tail(output))
        lock.write(failure)
        return ScopedResult(failure, seconds)


def recorded_seconds(root: str) -> Optional[float]:
    """How long `test_scoped` last took in any worktree of this project, as `suede check` or `suede pr` recorded it."""
    return lib.read_state(lib.root_key(lib.main_checkout(root))).get("scoped_seconds")


def is_heavy(root: str) -> bool:
    seconds = recorded_seconds(root)
    return seconds is None or seconds > TICK_SECONDS


def record_seconds(root: str, seconds: float, passed: bool) -> None:
    """A failed run may have ended early, so it counts only when it took longer than the time on record."""
    with lib.changed_state(lib.root_key(lib.main_checkout(root))) as state:
        if passed or seconds > state.get("scoped_seconds", 0):
            state["scoped_seconds"] = seconds


def task_tests(event: dict) -> None:
    root = lib.repo_root(event.get("cwd") or os.getcwd())
    scoped = scoped_command(root, lib.load_contract(root))
    if not scoped or (recorded_seconds(root) or 0) > TICK_SECONDS:
        return
    failure = scoped_tests(root, scoped, HOOK_TEST_SECONDS, turn.WAIT_SECONDS).failure
    if failure:
        lib.block("Task `%s` is not complete: scoped tests fail.\n%s" % (event.get("task_subject", ""), failure))


def record_baseline(event: dict) -> None:
    root = lib.repo_root(event.get("cwd") or os.getcwd())
    if not lib.load_contract(root):
        return
    current = lib.fingerprint(root)
    with lib.changed_state(lib.root_key(root)) as state:
        baselines = state.get("baselines") or {}
        baselines[event.get("session_id", "")] = current
        state["baselines"] = dict(list(baselines.items())[-BASELINES_KEPT:])


def failures_on_stop(root: str, contract: dict, ci_runs_it: bool) -> List[str]:
    violations = checks.marker_violations(root, lib.base_ref(root, contract), contract.get("marker_ignore"))
    if violations:
        return ["Stub or hack markers were added:\n  " + "\n  ".join(violations)]
    if ci_runs_it:
        return []
    worktree = os.path.basename(lib.task_worktree(root) or "")
    if worktree.startswith((lib.WORKTREE_PREFIXES["review"], lib.WORKTREE_PREFIXES["test"])):
        return []
    if not (command(contract, "test_all") or command(contract, "build")):
        return []
    with turn.taken(turn.WAIT_SECONDS) as waited:
        for name, label in (("test_all", "Tests fail"), ("build", "Build fails")):
            cmd = command(contract, name)
            if cmd:
                started = time.monotonic()
                code, output = lib.run(cmd, cwd=root, timeout=1800, shell=True)
                log_run(root, name, time.monotonic() - started, waited)
                waited = 0.0
                if code != 0:
                    return ["%s (`%s`):\n%s" % (label, cmd, lib.tail(output))]
    return []


def stop(event: dict) -> None:
    root = lib.repo_root(event.get("cwd") or os.getcwd())
    contract = lib.load_contract(root)
    if not contract:
        return
    key = lib.root_key(root)
    state = lib.read_state(key)
    current = lib.fingerprint(root)
    if current in (state.get("green"), (state.get("baselines") or {}).get(event.get("session_id", ""))):
        return
    ci_runs_it = current == state.get("pushed") and os.path.isfile(ci_workflow(root))
    failures = failures_on_stop(root, contract, ci_runs_it)
    if failures:
        lib.block("Not done yet. Fix this, then finish:\n\n" + "\n\n".join(failures))
    if not ci_runs_it:
        with lib.changed_state(key) as state:
            state["green"] = current
