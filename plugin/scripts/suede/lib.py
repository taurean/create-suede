import contextlib
import fcntl
import functools
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

from . import git_access, host_types

LOCKED_COPY = "/usr/local/suede"
SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE_ROOT = os.path.dirname(SCRIPTS)
if os.path.basename(SOURCE_ROOT) == "plugin":
    SOURCE_ROOT = os.path.dirname(SOURCE_ROOT)
IS_LOCKED_COPY = SOURCE_ROOT.endswith(LOCKED_COPY)
CONTRACT_FILE = "suede.json"
DEFAULT_PROTECTED = ["main", "master"]
OUTPUT_TAIL_LINES = 40
OUTPUT_TAIL_CHARS = 4000
TIMED_OUT = 124
ROOT_MARKER = ".suede-root"
# `src/scratch-root.ts` takes the same names out of the npm package's own environment.
OTHER_HOMES = ("CLAUDE_CONFIG_DIR", "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ZDOTDIR")
SIGN_INS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
            "TANGLED_STATE_DIR", "TANGLED_USER", "TANGLED_PASSWORD")
REMOTE_REPOSITORY = re.compile(r"(?:https://|ssh://|[\w.-]+@[\w.-]+:).*?([^/:]+?)(?:\.git)?/?")


def set_root(root: str) -> None:
    """Makes `root` stand in for the disk: "" for the machine itself. The other modules read these paths when they are
    imported."""
    global ROOT, HOME, STATE_DIR, AT_HOME
    ROOT = root
    HOME = root + "/home" if root else os.path.expanduser("~")
    AT_HOME = os.path.join(HOME, "Developer", "@home")
    STATE_DIR = os.environ.get("SUEDE_STATE_DIR") or os.path.join(HOME, ".suede")


# A locked copy knows its root from where it lies, so nothing in the environment can point the guard elsewhere.
set_root(SOURCE_ROOT[:-len(LOCKED_COPY)] if IS_LOCKED_COPY else "")


def scratch_root(path: str) -> str:
    """The folder that `--root` names, made when it is new. One that holds files Suede did not put there is refused."""
    root = os.path.realpath(path)
    marker = os.path.join(root, ROOT_MARKER)
    if not path or (os.path.exists(root) and os.path.samefile(root, "/")):
        sys.exit("suede: --root needs a folder that stands in for the disk, not %s" % (path or "an empty name"))
    if os.path.exists(root) and not os.path.isfile(marker) and (not os.path.isdir(root) or os.listdir(root)):
        sys.exit("suede: --root %s is not empty and Suede did not make it. Nothing was changed. Name a new or an empty "
                 "folder." % path)
    os.makedirs(os.path.join(root, "home"), exist_ok=True)
    with open(marker, "a"):
        pass
    return root


def enter_root(args: List[str]) -> List[str]:
    """Takes a leading `--root <dir>` off `args` and acts in it, as do `claude`, `gh` and every other program that is
    started from here. Call it before importing the other modules."""
    if args[:1] == ["--root"]:
        if IS_LOCKED_COPY:
            sys.exit("suede: the copy in %s acts only where it lies; give --root to the npm package's `suede`"
                     % SOURCE_ROOT)
        set_root(scratch_root("".join(args[1:2])))
        args = args[2:]
    if ROOT:
        os.environ["HOME"] = HOME
        for name in OTHER_HOMES + SIGN_INS:
            os.environ.pop(name, None)
    return args


def in_claude_session() -> bool:
    """Whether Claude runs this. With `--root`, a session counts as a person who tries Suede out."""
    return not ROOT and bool(os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDECODE"))


def shown(path: str) -> str:
    """`path` as a person would type it."""
    return "~" + path[len(HOME):] if not ROOT and path.startswith(HOME + os.sep) else path


def read_if_there(path: str) -> Optional[str]:
    """The text of a person's file, exactly as it is, or None when there is no such file. One that cannot be read is
    not an empty one, so it stops the command."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as error:
        sys.exit("suede: cannot read %s (%s). Fix that, then run this again." % (path, error.strerror))


def read_json(path: str) -> dict:
    text = read_if_there(path)
    if text is None:
        return {}
    try:
        return json.loads(text)
    except ValueError as error:
        sys.exit("suede: %s is not valid JSON (%s). Fix it, then run this again." % (path, error))


def replace_file(path: str, text: str) -> None:
    """Writes a person's file by a rename, so that a run stopped here leaves the old text or the new. A link stays a
    link, and the file keeps its mode."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    staged = path + ".suede-new"
    with open(staged, "w", encoding="utf-8", errors="surrogateescape", newline="") as handle:
        handle.write(text)
    if os.path.exists(path):
        os.chmod(staged, stat.S_IMODE(os.stat(path).st_mode))
    os.replace(staged, path)


def json_text(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def read_event() -> dict:
    try:
        return json.load(sys.stdin)
    except ValueError:
        return {}


def block(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(2)


def run(cmd, cwd: Optional[str] = None, timeout: float = 600, shell: bool = False,
        errors: Optional[List[str]] = None, env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """The exit code and all that the command printed, to show to a person. `read` is for output that is parsed."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            shell=shell,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if errors is None else subprocess.PIPE,
            timeout=timeout,
            universal_newlines=True,
            env=env,
        )
        if errors is not None:
            errors.append(proc.stderr)
        return proc.returncode, proc.stdout
    except subprocess.TimeoutExpired as exc:
        # What was printed until then comes as bytes, even when text was asked for.
        printed = "".join((part or b"").decode("utf-8", "replace") for part in (exc.stdout, exc.stderr))
        return TIMED_OUT, "%s\ntimed out after %ss" % (printed, timeout)
    except OSError as exc:
        return 127, str(exc)


def read(cmd: List[str], cwd: Optional[str] = None, timeout: int = 600,
         env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    """The exit code, stdout and stderr. A tool may warn on stderr while it succeeds."""
    errors: List[str] = []
    code, out = run(cmd, cwd=cwd, timeout=timeout, errors=errors, env=env)
    return code, out, "".join(errors)


def git(args: List[str], cwd: str, timeout: int = 30) -> Tuple[int, str]:
    """The exit code and stdout. Where a failure is shown to a person, use `run` or `read`, which have git's reason.
    `git_access.run` is for what fetches or pushes."""
    env = git_access.environment(cwd) if args[0] == "ls-remote" else None
    code, out, _ = read(["git"] + args, cwd=cwd, timeout=timeout, env=env)
    return code, out.strip()


def tail(text: str) -> str:
    lines = text.strip().splitlines()[-OUTPUT_TAIL_LINES:]
    return "\n".join(lines)[-OUTPUT_TAIL_CHARS:]


def existing_dir(path: str) -> str:
    path = os.path.abspath(path)
    while not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def repo_root(path: str) -> Optional[str]:
    code, out = git(["rev-parse", "--show-toplevel"], existing_dir(path))
    return out if code == 0 and out else None


def main_checkout(path: str) -> Optional[str]:
    code, out = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], existing_dir(path))
    if code != 0 or not out:
        return None
    return os.path.dirname(out) if os.path.basename(out) == ".git" else out


def current_branch(path: str) -> Optional[str]:
    code, out = git(["symbolic-ref", "--quiet", "--short", "HEAD"], existing_dir(path))
    return out if code == 0 and out else None


def has_commits(path: str) -> bool:
    code, _ = git(["rev-parse", "--verify", "--quiet", "HEAD"], existing_dir(path))
    return code == 0


def load_contract(root: Optional[str]) -> Optional[dict]:
    if not root:
        return None
    try:
        with open(os.path.join(root, CONTRACT_FILE)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def protected_branches(contract: Optional[dict]) -> List[str]:
    return (contract or {}).get("protected_branches") or DEFAULT_PROTECTED


def base_ref(root: str, contract: Optional[dict]) -> str:
    branch = protected_branches(contract)[0]
    for candidate in ("origin/" + branch, branch):
        code, _ = git(["rev-parse", "--verify", "--quiet", candidate], root)
        if code == 0:
            return candidate
    return "HEAD"


def origins(path: str) -> Tuple[str, ...]:
    """The address of `origin` as the project writes it and, where the person's git settings make another of it, as git
    reads it too; none without an `origin`."""
    return _origins(os.path.realpath(path))


@functools.lru_cache(maxsize=None)
def _origins(path: str) -> Tuple[str, ...]:
    """Kept, because every question about a project starts here, and only `suede move` changes an `origin`, from outside
    this process."""
    _, settings = git(["config", "--get-regexp", r"^(remote\.origin\.url|url\..*\.insteadof)$"], path)
    written = [line.split(" ", 1)[1] for line in settings.splitlines() if line.startswith("remote.origin.url ")]
    if not written or "\nurl." not in "\n" + settings:
        return tuple(written[:1])
    return written[0], git(["remote", "get-url", "origin"], path)[1]


def project_name(path: str) -> str:
    main = main_checkout(path)
    contract = load_contract(main)
    if contract and contract.get("project"):
        return contract["project"]
    remote = REMOTE_REPOSITORY.fullmatch(origins(main)[-1]) if main and origins(main) else None
    if remote:
        return remote.group(1)
    return os.path.basename(main or os.path.abspath(path)).lstrip("@")


WORKTREES_DIR = os.path.join(".claude", "worktrees")
# Set only by `suede dispatch`, through `--settings`: a variable on `claude --bg` itself would reach other workers.
WORKER_MARKER = "SUEDE_WORKER"
# The same, on the night session: it stays a night session even when no recorded night names it.
NIGHT_MARKER = "SUEDE_NIGHT"
WORKTREE_PREFIXES = {"build": "", "review": "review-", "test": "tester-"}


def task_worktree(path: str) -> Optional[str]:
    """The `.claude/worktrees/<name>` folder of a repository that `path` resolves into, if any."""
    parts = os.path.realpath(path).split(os.sep)
    marker = WORKTREES_DIR.split(os.sep)
    for index in range(len(parts)):
        if parts[index:index + 2] == marker and len(parts) > index + 2:
            return os.sep.join(parts[:index + 3])
    return None


def in_task_worktree(path: str) -> bool:
    """Workers run in `.claude/worktrees/<name>` of a repository; the orchestrator runs in the main checkout."""
    return task_worktree(path) is not None


def task_name(path: str) -> str:
    """The worktree directory names the task, so identity survives a detached HEAD."""
    root = repo_root(path)
    if root and os.path.dirname(root).endswith(os.sep + WORKTREES_DIR):
        return os.path.basename(root)
    branch = current_branch(path)
    if not branch:
        return "home" if not repo_root(path) else "detached"
    for prefix in ("worktree-", "suede/"):
        if branch.startswith(prefix):
            return branch[len(prefix):]
    return branch


def changed_files(root: str, base: str) -> List[str]:
    code, merge_base = git(["merge-base", base, "HEAD"], root)
    start = merge_base if code == 0 and merge_base else base
    names = []
    for question in (["diff", "--name-only", start], ["ls-files", "--others", "--exclude-standard"]):
        code, listed, errors = read(["git"] + question, cwd=root, timeout=30)
        if code != 0:
            raise RuntimeError("cannot list the changed files in %s: %s" % (root, tail(listed + errors)))
        names += listed.splitlines()
    return sorted(set(names))


def tracked_files(root: str, commit: str, folder: str) -> List[str]:
    """The files that `commit` has in `folder`."""
    code, listed, errors = read(["git", "-c", "core.quotePath=false", "ls-tree", "-r", "--full-tree", "--name-only",
                                 commit, folder], cwd=root)
    if code != 0:
        raise host_types.Failure("`git ls-tree %s` failed:\n%s" % (commit, tail(listed + errors)))
    return listed.splitlines()


def fingerprint(root: str) -> str:
    """Identifies what is in the working tree: the path, mode and content of every tracked file, and of every untracked
    file that is not ignored. Staging and committing keep it, so a test run counts for the commit made after it."""
    code, listed, errors = read(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                                timeout=30)
    if code != 0:
        raise RuntimeError("cannot list the files in %s: %s" % (root, tail(listed + errors)))
    digest = hashlib.sha1()
    for name in sorted(set(filter(None, listed.split("\0")))):
        try:
            mode, content = file_identity(os.path.join(root, name))
        except (FileNotFoundError, NotADirectoryError):
            continue  # git still lists a tracked file that was deleted, or whose folder became a file
        digest.update(("%s\0%s\0%s\0" % (name, mode, content)).encode("utf-8"))
    return digest.hexdigest()


def file_identity(path: str) -> Tuple[str, str]:
    """The mode git records for `path`, and a hash of its content."""
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):
        return "link", hashlib.sha1(os.fsencode(os.readlink(path))).hexdigest()
    if stat.S_ISDIR(mode):  # git lists a folder only for a submodule or a nested repository
        return "repository", fingerprint(path) if os.path.exists(os.path.join(path, ".git")) else ""
    with open(path, "rb") as handle:
        return "executable" if mode & stat.S_IXUSR else "file", hashlib.sha1(handle.read()).hexdigest()


def state_path(*parts: str) -> str:
    path = os.path.join(STATE_DIR, *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def read_state(name: str) -> dict:
    try:
        with open(state_path("state", name + ".json")) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def write_state(name: str, data: dict) -> None:
    with open(state_path("state", name + ".json"), "w") as handle:
        json.dump(data, handle)


@contextlib.contextmanager
def changed_state(name: str):
    """Reads state `name` for changing and writes it back, holding a lock so that a hook and `suede dispatch`
    changing it at once do not lose each other's fields. Unchanged data is not written, so writers that take no lock
    and readers like the guard are not exposed to a rewrite that changes nothing."""
    with open(state_path("state", name + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_state(name)
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            write_state(name, data)


def root_key(root: str) -> str:
    return hashlib.sha1(root.encode()).hexdigest()[:16]


def log_event(kind: str, **fields) -> None:
    record = {"ts": int(time.time()), "event": kind}
    record.update({key: value for key, value in fields.items() if value is not None})
    with open(state_path("ledger", "events.jsonl"), "a") as handle:
        handle.write(json.dumps(record) + "\n")


def slug_and_role(worktree: str) -> Tuple[str, str]:
    """The task's slug and the role of the session that a worktree name stands for."""
    for role, prefix in WORKTREE_PREFIXES.items():
        if prefix and worktree.startswith(prefix):
            return worktree[len(prefix):], role
    return worktree, "build"


def find_task(project: str, task: str) -> Optional[str]:
    """A session's task is found from its worktree name, never from environment variables.

    Background sessions share one service process, so variables set for one worker reach the next.
    """
    name, role = slug_and_role(task)
    matches = [key for key, value in read_state("tasks").items()
               if value.get("project") == project and value.get("task") == name and value.get("role") == role]
    return matches[-1] if matches else None
