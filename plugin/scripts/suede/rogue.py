"""`suede rogue-mode`: one Claude Code session without Suede's rules, for the person who types their Mac password."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import List, Optional

from . import installation, ledger, lib, passes
from .installation import fail

COMMAND, ROOT_STEP = "rogue-mode", "rogue-pass"
REFUSED_INSIDE = {"delegate", "dispatch", "work", "merge", "automerge", "night start"}
OURS = ("--settings", "--append-system-prompt", "--append-system-prompt-file")
MODES = ("--permission-mode", "--dangerously-skip-permissions")
WHAT_IS_OFF = ("Rogue mode: Suede's rules, guard, plugin and instructions are off in this session only, until you leave "
               "it. A merge still needs your yes: Claude Code asks you before one, in every mode. Suede's auto-mode rules still "
               "apply in auto mode.")


def refuse_inside(command: str) -> None:
    if command in REFUSED_INSIDE and sys.platform == "darwin" and passes.inside(os.getppid()):
        fail("`suede %s` does not run inside rogue mode. Nothing was changed. Run it from a normal session or terminal."
             % command)


def refuse_claude() -> None:
    if lib.ROOT:
        return
    if lib.in_claude_session() or any(passes.CLAUDE.search(found.program) for found in passes.ancestors(os.getppid())):
        fail("only a person opens rogue mode, and Claude is running this. Nothing was changed. Ask them to run "
             "`suede rogue-mode` in their own terminal.")


# The sessions in the ledger


def open_sessions() -> List[dict]:
    """The sessions that still run. Records the end of each that ended unseen, by a crash or a restart."""
    events = ledger.read_events()
    closed = {(event["pid"], event["began"]) for event in events if event.get("event") == "rogue_closed"}
    still_open = []
    for event in events:
        if event.get("event") != "rogue_opened" or (event["pid"], event["began"]) in closed:
            continue
        found = passes.process(event["pid"])
        if found and found.started == event["began"]:
            still_open.append(event)
        else:
            lib.log_event("rogue_closed", pid=event["pid"], began=event["began"], folder=event["folder"], unseen=True)
    return still_open


def lines() -> List[str]:
    return ["rogue mode is open in %s since %s" % (lib.shown(event["folder"]), time.strftime(
        "%a %H:%M", time.localtime(event["ts"]))) for event in open_sessions()]


# What the session starts with


def with_imports(text: str, folder: str) -> str:
    """Puts each file that a line `@<path>` names in its place: Claude Code does so only in a CLAUDE.md."""
    def imported(match) -> str:
        path = os.path.join(folder, os.path.expanduser(match.group(1)))
        return lib.read_if_there(path) if os.path.isfile(path) else match.group(0)
    return re.sub(r"(?m)^@(\S+)[ \t]*$", imported, text)


def own_instructions(cwd: str) -> str:
    memory = installation.user_memory()
    begin, end = installation.MEMORY_BEGIN, installation.MEMORY_END
    if begin in memory and end in memory:
        memory = memory[:memory.index(begin)] + memory[memory.index(end) + len(end):]
    texts = [with_imports(memory, os.path.dirname(installation.USER_MEMORY))]
    home = os.path.realpath(lib.AT_HOME)
    if (os.path.realpath(cwd) + os.sep).startswith(home + os.sep):
        text = lib.read_if_there(os.path.join(home, "CLAUDE.md")) or ""
        texts.append(with_imports("\n".join(line for line in text.splitlines() if line.strip() != "@suede.md"), home))
    return "\n\n".join(text.strip() for text in texts if text.strip())


def session_command(claude: str, args: List[str], cwd: str) -> List[str]:
    left_out = [installation.USER_MEMORY, os.path.join(lib.AT_HOME, "CLAUDE.md"), os.path.join(lib.AT_HOME, "suede.md")]
    settings = {"enabledPlugins": {installation.PLUGIN: False},
                "claudeMdExcludes": sorted({path for each in left_out for path in (each, os.path.realpath(each))})}
    if installation.read_json(installation.USER_SETTINGS).get("env", {}).get("GIT_CONFIG_KEY_0") == "commit.gpgsign":
        settings["env"] = {"GIT_CONFIG_COUNT": "0"}
    command = [claude, "--settings", json.dumps(settings)]
    text = own_instructions(cwd)
    if text:
        command += ["--append-system-prompt", text]
    if not any(arg.split("=", 1)[0] in MODES for arg in args):
        command += ["--permission-mode", "default"]
    return command + ["--allow-dangerously-skip-permissions"] + args


def older_hooks(cwd: str) -> Optional[str]:
    code, folder = lib.git(["rev-parse", "--path-format=absolute", "--git-path", "hooks"], cwd)
    if code != 0:
        return None
    texts = {name: lib.read_if_there(os.path.join(folder, name)) or "" for name in ("pre-commit", "pre-push")}
    old = [name for name, text in texts.items() if "suede" in text and "policy-helper" not in text]
    return old and "This project's older %s still run%s here. `suede init %s --hooks-only` renews them." % (
        " and ".join(old), "s" if len(old) == 1 else "", lib.repo_root(cwd))


def find_claude() -> str:
    claude = shutil.which("claude")
    if not claude:
        fail("there is no `claude` on your PATH. Install it with %s." % installation.INSTALL_CLAUDE)
    if lib.ROOT and not os.path.realpath(claude).startswith(lib.ROOT + os.sep):
        fail("%s is outside %s. With --root, rogue mode starts only a stand-in `claude` in that folder. Nothing was "
             "started." % (claude, lib.ROOT))
    return claude


def open_session(args: List[str]) -> None:
    refuse_claude()
    taken = [arg for arg in args if arg.split("=", 1)[0] in OURS]
    if taken:
        fail("rogue mode sets %s itself, so it cannot take yours. Nothing was started." % taken[0])
    cwd = os.getcwd()
    command = session_command(find_claude(), args, cwd)
    open_sessions()
    wait, go = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(go)
        if not os.read(wait, 1):  # the pass was refused, or the command that asks for it is gone
            os._exit(1)
        os.execv(command[0], command)
    os.close(wait)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    began = passes.process(child).started
    step = [installation.PYTHON, "-IB", os.path.join(installation.LOCK_ROOT, "bin", "suede"), ROOT_STEP, str(child)]
    # With a command, `-k` neither uses a cached password nor leaves one behind.
    if subprocess.call(step if lib.ROOT else ["sudo", "-k"] + step) != 0:
        os.close(go)
        os.waitpid(child, 0)
        fail("rogue mode was not opened, and no session was started.")
    print(WHAT_IS_OFF)
    hooks = older_hooks(cwd)
    if hooks:
        print(hooks)
    sys.stdout.flush()
    lib.log_event("rogue_opened", pid=child, began=began, folder=cwd)
    opened = time.time()
    os.write(go, b"1")
    status = os.waitpid(child, 0)[1]
    lib.log_event("rogue_closed", pid=child, began=began, folder=cwd, seconds=int(time.time() - opened))
    print("Rogue mode is closed.")
    sys.exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status))


def write_pass(args: List[str]) -> None:
    """The root step. It gives a pass only to the process that `open_session` made to become `claude`."""
    refuse_claude()
    if os.geteuid() != 0 and not lib.ROOT:
        fail("%s is a step of `suede rogue-mode`" % ROOT_STEP)
    holder = passes.process(int(args[0])) if args and args[0].isdigit() else None
    if not holder or holder.parent not in [found.pid for found in passes.ancestors(os.getppid())]:
        fail("%s is a step of `suede rogue-mode`, for the process that it starts" % ROOT_STEP)
    os.makedirs(passes.FOLDER, exist_ok=True)
    installation.give_to_root(passes.FOLDER, 0o755)
    for name in os.listdir(passes.FOLDER):
        if not passes.process(int(name.split(".")[0])):
            os.remove(os.path.join(passes.FOLDER, name))
    path = passes.pass_path(holder.pid)
    with open(path, "w") as handle:
        json.dump({"pid": holder.pid, "started": holder.started}, handle)
    installation.give_to_root(path, 0o644)
