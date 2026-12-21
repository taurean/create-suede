"""The backup of `@home` in a private GitHub repository of the person's own.

Its git data lies in `~/.suede/backup.git`, out of Claude's reach, with `@home` as the work tree. `@home` may have a
`.git` of its own, which nothing here reads. The branch `main` there is what GitHub is known to have.

What leaves this Mac leaves through `send`, which asks GitHub each time whether the repository is still private."""
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from typing import Callable, Dict, Iterator, List, NamedTuple, NoReturn, Optional

from . import lib
from .secret_files import secret_in

DEFAULT_NAME = "at-home"
NAME = re.compile(r"[A-Za-z0-9._-]+")
BRANCH = "refs/heads/main"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
NO_FILE = "0" * 6
GITHUB_REFUSES_OVER = 100 * 1024 * 1024
RULES = os.path.join("machine", "gitleaks.toml")
LEAKS_FOUND = 99
SIGNED_OUT = 4
SECONDS = 600
SETTINGS = ("core.excludesFile=/dev/null", "core.attributesFile=/dev/null", "core.hooksPath=/dev/null",
            "core.autocrlf=false", "gc.auto=0", "maintenance.auto=false", "user.name=Suede",
            "user.email=suede@localhost")


class Problem(Exception):
    """Why nothing was backed up, and what the person can do about it."""


class NotFound(Problem):
    pass


class NameTaken(Problem):
    pass


class NotABackup(Problem):
    pass


class Saved(NamedTuple):
    where: Optional[str]  # the repository's full name; None when GitHub had everything already
    held_back: Dict[str, str]  # why, for each path


class Entry(NamedTuple):
    """A file that the next commit changes, and what the last one has in its place."""
    path: str
    old_mode: str
    old_blob: str
    mode: str
    blob: str


# GitHub


def run_gh(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True, timeout=60)


def gh_api(*args: str) -> dict:
    try:
        proc = run_gh(["api"] + list(args))
    except FileNotFoundError:
        raise Problem("the GitHub CLI is not installed. Run `brew install gh`, then `gh auth login`")
    except subprocess.TimeoutExpired:
        raise Problem("GitHub did not answer within a minute")
    if proc.returncode == 0:
        return json.loads(proc.stdout)
    if proc.returncode == SIGNED_OUT or "HTTP 401" in proc.stderr:
        raise Problem("`gh` is not signed in to GitHub. Run `gh auth login`")
    if "HTTP 404" in proc.stderr:
        raise NotFound("GitHub knows no `%s`" % args[0])
    raise Problem("`gh api %s` failed: %s" % (args[0], lib.tail(proc.stderr)))


def is_private(repository: dict) -> bool:
    return repository.get("private") is True and repository.get("visibility") == "private"


def private_address(known: dict) -> dict:
    """What GitHub says now of the repository `known`, which may have a new name, when it may still be pushed to."""
    try:
        now = gh_api("repositories/%d" % known["id"])
    except NotFound:
        raise NotFound("its GitHub repository was deleted, or `gh` is signed in to an account that cannot see it. "
                       "`suede setup --backup <name>` starts a new one")
    if not is_private(now):
        raise Problem("%s is not private any more. Make it private on GitHub, or start a new backup with `suede setup "
                      "--backup <other name>`" % now["full_name"])
    if now["owner"]["id"] != known["owner"]:
        raise Problem("%s belongs to another account now. `suede setup --backup <other name>` starts a new backup"
                      % now["full_name"])
    if (now.get("permissions") or {}).get("push") is not True:
        raise Problem("`gh` is signed in to an account that may not push to %s" % now["full_name"])
    return now


def create(name: str) -> dict:
    made = gh_api("user/repos", "-f", "name=" + name, "-F", "private=true")
    if not is_private(made):
        raise Problem("GitHub made %s but does not say that it is private, so nothing was pushed. Delete it, then run "
                      "`suede setup --backup` again" % made["full_name"])
    return made


def name_taken(repository: dict, because: str) -> NoReturn:
    aside = " (move the folder that is there now aside first)" if os.path.isdir(lib.AT_HOME) else ""
    raise NameTaken("GitHub already has %s, and %s. There are two ways on:\n"
                    "  - It is your backup: `gh repo clone %s ~/Developer/@home`%s, then `suede setup --backup`.\n"
                    "  - It is something else: `suede setup --backup <other name>`"
                    % (repository["full_name"], because, repository["full_name"], aside))


def existing(name: str) -> Optional[dict]:
    """The person's repository of that name if the backup can go on in it, None if there is none, and otherwise
    `NameTaken`. It changes nothing."""
    account = gh_api("user")
    try:
        found = gh_api("repos/%s/%s" % (account["login"], name))
    except NotFound:
        return None
    if found["name"].lower() != name.lower():  # GitHub leads on from the old name of a renamed repository
        return None
    if not is_private(found) or found["owner"]["id"] != account["id"]:
        name_taken(found, "it is not a private one of your own")
    if any(not os.path.lexists(os.path.join(lib.AT_HOME, path)) for path in files_in(found)):
        name_taken(found, "it holds files that this Mac's @home does not have")
    return found


# git


def git_folder() -> str:
    return os.path.join(lib.STATE_DIR, "backup.git")


def git(*args: str, stdin: bytes = b"", folder: Optional[str] = None, **variables: str) -> bytes:
    """Runs git on the backup, or on the git data in `folder`, with nobody's git configuration and with `gh`'s
    sign-in."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    folder = folder or git_folder()
    environment.update(GIT_DIR=folder, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
                       GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", **variables)
    settings = SETTINGS + ("credential.helper=", "credential.helper=!'%s' auth git-credential" % shutil.which("gh"))
    command = ["git"] + [word for setting in settings for word in ("-c", setting)] + list(args)
    try:
        proc = subprocess.run(command, input=stdin, env=environment, cwd=variables.get("GIT_WORK_TREE", folder),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise Problem("`git %s` took longer than %d minutes" % (args[0], SECONDS // 60))
    if proc.returncode != 0:
        raise Problem("`git %s` failed: %s" % (args[0], lib.tail(proc.stderr.decode(errors="replace"))))
    return proc.stdout


def words(output: bytes) -> List[str]:
    return [os.fsdecode(word) for word in output.split(b"\0") if word]


def commit_at(name: str) -> Optional[str]:
    try:
        return git("rev-parse", "--verify", "--quiet", name + "^{commit}").decode().strip()
    except Problem:
        return None


def make_git_folder(folder: str) -> None:
    os.makedirs(folder, exist_ok=True)
    git("init", "--quiet", "--bare", "--template=", "--initial-branch=main", folder=folder)


def head_at(address: str, folder: Optional[str] = None) -> Optional[str]:
    listed = git("ls-remote", address, folder=folder).decode().split("\n")
    heads = dict(reversed(line.split("\t")) for line in listed if line)
    if heads and BRANCH not in heads:
        raise NotABackup("it has no branch `main`, so Suede did not make it")
    return heads.get(BRANCH)


def files_in(repository: dict) -> List[str]:
    """The paths in a repository on GitHub, read without touching the backup."""
    with tempfile.TemporaryDirectory(prefix="suede-look-") as folder:
        make_git_folder(folder)
        try:
            if not head_at(repository["clone_url"], folder):
                return []
        except NotABackup as because:
            name_taken(repository, str(because))
        git("fetch", "--quiet", "--depth=1", repository["clone_url"], BRANCH, folder=folder)
        return words(git("ls-tree", "-r", "-z", "--name-only", "FETCH_HEAD", folder=folder))


# What the next backup holds


class Snapshot:
    """`@home` as the next commit would have it, in an index of its own that is gone with the run."""

    def __init__(self, scratch: str):
        self.scratch = scratch
        self.at = {"GIT_INDEX_FILE": os.path.join(scratch, "index"), "GIT_WORK_TREE": os.path.realpath(lib.AT_HOME)}
        self.base = commit_at(BRANCH) or EMPTY_TREE
        git("read-tree", self.base, **self.at)

    def changed(self) -> Dict[str, bool]:
        """The paths that changed, and whether each is gone."""
        listed = words(git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", **self.at))
        return {entry[3:]: entry[1] == "D" for entry in listed}

    def take(self, paths: Dict[str, bool]) -> None:
        """Takes in exactly these. `git add` would take all of `@home` for an empty list, and for a file that became a
        folder all that is in it."""
        for option, gone in (("--force-remove", True), ("--add", False)):
            git("update-index", option, "-z", "--stdin", **self.at,
                stdin=b"".join(os.fsencode(path) + b"\0" for path in paths if paths[path] == gone))

    def entries(self) -> List[Entry]:
        listed = words(git("diff-index", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", self.base, **self.at))
        found = []
        for facts, path in zip(listed[::2], listed[1::2]):
            old_mode, mode, old_blob, blob, _ = facts.lstrip(":").split()
            found.append(Entry(path, old_mode, old_blob, mode, blob))
        return found

    def take_back(self, entries: List[Entry]) -> None:
        """Leaves these files as the last commit has them."""
        git("update-index", "-z", "--index-info", **self.at, stdin=b"".join(
            b"%s %s\t%s\0" % (entry.old_mode.encode(), entry.old_blob.encode(), os.fsencode(entry.path))
            for entry in entries))

    def tree(self) -> str:
        return git("write-tree", **self.at).decode().strip()


def why_held_back(path: str) -> Optional[str]:
    """What the name and the size of a file say against it."""
    full = os.path.join(lib.AT_HOME, path)
    if secret_in(path):
        return secret_in(path)
    state = os.lstat(full)
    if stat.S_ISDIR(state.st_mode):  # git lists the files of any other folder
        return "a git repository of its own"
    if state.st_size > GITHUB_REFUSES_OVER:
        return "over 100 MB, which GitHub refuses"
    if stat.S_ISREG(state.st_mode) and not os.access(full, os.R_OK):
        return "it cannot be read"
    return None


def contents(entries: List[Entry]) -> Iterator[bytes]:
    """What git stored for each entry, which is what it would commit."""
    output = io.BytesIO(git("cat-file", "--batch", stdin="".join(entry.blob + "\n" for entry in entries).encode()))
    for _ in entries:
        size = int(output.readline().split()[2])
        yield output.read(size)
        output.read(1)


def with_secrets(entries: List[Entry], scratch: str, source: str) -> Dict[str, str]:
    """The paths in which gitleaks finds a secret, with the rule that found it. It reads what git would commit.

    Its rules pass over some files because of their path, such as a `gitleaks.toml`, and look into others for the same
    reason. So each file is there twice: under its own path, and under a number."""
    added = [entry for entry in entries if entry.mode != NO_FILE]
    for number, (entry, content) in enumerate(zip(added, contents(added))):
        for place in (os.path.join("numbered", str(number)), os.path.join("named", entry.path)):
            full = os.path.join(scratch, "scan", place)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(content)
    found = {}
    for finding in run_gitleaks(scratch, os.path.join(source, RULES)) if added else []:
        _, kind, name = finding["File"].split("/", 2)
        path = added[int(name)].path if kind == "numbered" else name
        found[path] = "gitleaks found a secret in it: %s" % finding["RuleID"]
    return found


def run_gitleaks(scratch: str, rules: str) -> List[dict]:
    """What gitleaks finds in the folder `scan`. The options leave nothing in that folder a say in it."""
    report = os.path.join(scratch, "report.json")
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GITLEAKS_")}
    proc = subprocess.run(
        ["gitleaks", "dir", "scan", "--config", rules, "--gitleaks-ignore-path", "/dev/null",
         "--ignore-gitleaks-allow", "--redact", "--no-banner", "--log-level", "error", "--exit-code", str(LEAKS_FOUND),
         "--report-format", "json", "--report-path", report],
        cwd=scratch, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        universal_newlines=True)
    if proc.returncode not in (0, LEAKS_FOUND) or not os.path.isfile(report):
        raise Problem("gitleaks, which looks for secrets, failed with exit code %d: %s. `brew upgrade gitleaks` may "
                      "help" % (proc.returncode, lib.tail(proc.stdout) or "it wrote no report"))
    return json.loads(lib.read_if_there(report) or "[]")


# The backup


def is_started(answers: dict) -> bool:
    return bool(answers.get("repository")) and os.path.isdir(git_folder())


def pending(answers: dict) -> List[str]:
    """What there is to back up, held back or not. It asks nothing of GitHub."""
    if not is_started(answers):
        return ["(new)"]
    with tempfile.TemporaryDirectory(prefix="suede-backup-") as scratch:
        return list(Snapshot(scratch).changed())


def check_repository(answers: dict) -> None:
    """Raises `NameTaken` when the backup cannot go where `answers` say, before anything has changed. It forgets a
    repository that is gone, and one whose files are gone from this Mac. What else is wrong, `save` says."""
    try:
        if answers.get("repository"):
            if os.path.isdir(lib.AT_HOME) and not was_deleted(answers["repository"]):
                return
            del answers["repository"]
        existing(answers["repository_name"])
    except NameTaken:
        raise
    except Problem:
        return


def was_deleted(known: dict) -> bool:
    try:
        gh_api("repositories/%d" % known["id"])
    except NotFound:
        return gh_api("user")["id"] == known["owner"]
    return False


def continue_from(repository: dict) -> None:
    """Takes over what an existing repository holds, so that its history goes on."""
    if head_at(repository["clone_url"]):
        git("fetch", "--quiet", repository["clone_url"], "+%s:%s" % (BRANCH, BRANCH))


def save(answers: dict, source: str, remember: Callable[[dict], None]) -> Saved:
    """Backs up what changed in `@home`. `remember` stores the answers once they name a repository."""
    if not shutil.which("gitleaks"):
        raise Problem("gitleaks, which looks for secrets before anything leaves this Mac, is not installed. Run `brew "
                      "install gitleaks`")
    found = None
    if not is_started(answers):
        answers.pop("repository", None)
        if os.path.isdir(git_folder()):
            shutil.rmtree(git_folder())
        make_git_folder(git_folder())
        found = existing(answers["repository_name"])
        if found:
            continue_from(found)
            remember_repository(answers, found, remember)
    with tempfile.TemporaryDirectory(prefix="suede-backup-") as scratch:
        snapshot = Snapshot(scratch)
        changed = snapshot.changed()
        reasons = {path: why_held_back(path) for path, gone in changed.items() if not gone}
        held_back = {path: why for path, why in reasons.items() if why}
        snapshot.take({path: gone for path, gone in changed.items() if path not in held_back})
        entries = snapshot.entries()
        secrets = with_secrets(entries, scratch, source)
        if secrets:
            snapshot.take_back([entry for entry in entries if entry.path in secrets])
        held_back.update(secrets)
        if snapshot.base != EMPTY_TREE and all(entry.path in secrets for entry in entries):
            return Saved(found and found["full_name"], held_back)
        tree = snapshot.tree()
    if not answers.get("repository"):
        remember_repository(answers, create(answers["repository_name"]), remember)
    return Saved(send(tree, answers["repository"]), held_back)


def remember_repository(answers: dict, repository: dict, remember: Callable[[dict], None]) -> None:
    answers["repository"] = {"id": repository["id"], "owner": repository["owner"]["id"]}
    remember(answers)


def send(tree: str, known: dict) -> str:
    """The one way out of this Mac: asks GitHub whether the repository is still private and the person's own, then
    commits `tree` and pushes it to the address in that same answer. Returns the repository's full name."""
    now = private_address(known)
    there, ours = head_at(now["clone_url"]), commit_at(BRANCH)
    parent = ours
    if there and there != ours:
        if not commit_at(there):
            raise Problem("another Mac has backed up to %s since, and Suede does not mix two backups. `suede setup "
                          "--backup <other name>` gives this Mac its own" % now["full_name"])
        parent = there  # pushed from here, by a run that was stopped before it noted that
    commit = parent
    if not parent or git("rev-parse", parent + "^{tree}").decode().strip() != tree:
        commit = git("commit-tree", tree, "-m", "Back up @home",
                     *(["-p", parent] if parent else [])).decode().strip()
    if commit != there:
        git("push", "--quiet", "--no-recurse-submodules", now["clone_url"], "%s:%s" % (commit, BRANCH))
    git("update-ref", BRANCH, commit)
    return now["full_name"]
