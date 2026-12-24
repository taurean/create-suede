"""Hard safety floor: blocks actions that delete for good, expose a secret, or send something outside.

Everything git can revert is deliberately not handled here.
"""
import argparse
import contextlib
import io
import json
import os
import re
import shlex
import tempfile
from typing import List, Optional

from . import attestation, cli, identity, lib, night, passes
from .secret_files import secret_in

SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
ELEVATION = {"sudo", "doas", "su"}
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}
WRAPPERS = {"timeout", "nice", "nohup", "stdbuf", "command", "builtin", "exec", "noglob",
            "xargs", "env", "caffeinate", "ionice", "setsid", "watch", "flock"}
RUNNERS_ONE = {"npx", "bunx", "pnpx", "uvx"}
RUNNERS_TWO = {("pnpm", "dlx"), ("pnpm", "exec"), ("npm", "exec"), ("npm", "x"), ("yarn", "dlx"),
               ("yarn", "exec"), ("uv", "run"), ("poetry", "run"), ("bundle", "exec"),
               ("mise", "exec"), ("mise", "x"), ("pipx", "run")}
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
OPERATORS = {";", "&&", "||", "|", "|&", "&", "(", ")", "}"}
ENV_VALUE_FLAGS = {"-u", "--unset", "-C", "--chdir", "-P"}
# What can give a variable of the shell another value, or none, besides `NAME=value`.
SETTERS = {"export", "unset", "declare", "typeset", "local", "readonly", "integer", "float", "read", "printf", "for",
           "getopts", "mapfile", "readarray", "vared"}
MARKED = "%s=%s" % (identity.SWITCH, identity.SUEDE)
NAMES_THE_MARK = re.compile(r"(-u|--unset=)?%s(\+?=.*)?" % identity.SWITCH, re.S)
# Wrappers that start a program without the environment, or that take a whole command as one word.
CLEARS_ENVIRONMENT = {"env": re.compile(r"-|-[a-zA-Z]*[iS].*|--(ignore-environment|split-string).*", re.S),
                      "exec": re.compile(r"-[al]*c.*")}

RELEASE = {
    "npm": {"publish", "unpublish", "deprecate", "owner", "access", "token", "adduser", "login"},
    "pnpm": {"publish"}, "yarn": {"publish"}, "bun": {"publish"},
    "cargo": {"publish", "yank", "login"}, "gem": {"push", "yank"}, "twine": {"upload"},
    "docker": {"push", "login"}, "podman": {"push", "login"},
    "vercel": {"deploy", "promote", "rollback", "remove", "rm"}, "netlify": {"deploy"},
    "fly": {"deploy", "destroy"}, "flyctl": {"deploy", "destroy"}, "railway": {"up", "deploy"},
    "wrangler": {"deploy", "publish", "delete"}, "firebase": {"deploy"},
    "terraform": {"apply", "destroy", "import"}, "tofu": {"apply", "destroy", "import"},
    "pulumi": {"up", "destroy"}, "helm": {"install", "upgrade", "uninstall", "rollback", "delete"},
    "kubectl": {"apply", "delete", "replace", "patch", "scale", "drain", "cordon", "rollout",
                "create", "edit", "set"},
}
REMOTE_TRANSFER = {"scp", "sftp", "ftp", "nc", "ncat", "telnet", "ssh", "mail", "sendmail", "mutt", "msmtp"}
DISK = {"shred", "srm", "mkfs", "newfs", "dropdb"}
DB_CLIENTS = {"psql", "mysql", "mariadb", "mongosh", "mongo", "redis-cli"}
DB_DESTROY = re.compile(r"(?i)\b(drop\s+(database|schema)|flushall|flushdb|dropDatabase)\b")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}
CURL_SEND_FLAGS = {"-T", "--upload-file", "-F", "--form", "-d", "--data", "--data-binary",
                   "--data-raw", "--data-urlencode", "--json", "--post-file", "--post-data",
                   "--body-file", "--body-data"}
CURL_VALUE_FLAGS = CURL_SEND_FLAGS | {"-o", "--output", "-H", "--header", "-X", "--request", "-u", "--user",
                                      "-A", "--user-agent", "-e", "--referer", "-b", "--cookie", "-c",
                                      "--cookie-jar", "-w", "--write-out", "-m", "--max-time", "--retry",
                                      "--connect-timeout", "-x", "--proxy", "--cacert", "--cert", "--key"}
URL_HOST = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/\s]+@)?(\[[^\]]+\]|localhost|[\w-]+(?:\.[\w-]+)+)(?::\d+)?(?:[/?#].*)?$")

GH_BLOCKED = {
    ("pr", "merge"): "merges go through `suede merge` / `suede automerge`, which check CI and review first",
    ("repo", "delete"): "repository deletion is permanent",
    ("repo", "archive"): "repository changes are the user's to make",
    ("repo", "rename"): "repository changes are the user's to make",
    ("repo", "edit"): "repository settings (including visibility) are the user's to change",
    ("repo", "transfer"): "repository changes are the user's to make",
    ("release", "create"): "publishing a release sends work outside",
    ("release", "upload"): "publishing a release sends work outside",
    ("release", "edit"): "publishing a release sends work outside",
    ("release", "delete"): "release deletion is permanent",
    ("gist", "create"): "gists publish content outside the repository",
    ("gist", "edit"): "gists publish content outside the repository",
    ("gist", "delete"): "gist deletion is permanent",
    ("auth", "token"): "this prints a credential",
    ("auth", "login"): "credentials are the user's to manage",
    ("auth", "logout"): "credentials are the user's to manage",
    ("auth", "refresh"): "credentials are the user's to manage",
    ("auth", "setup-git"): "credentials are the user's to manage",
    ("auth", "switch"): "credentials are the user's to manage",
    ("ssh-key", "add"): "credentials are the user's to manage",
    ("ssh-key", "delete"): "credentials are the user's to manage",
    ("gpg-key", "add"): "credentials are the user's to manage",
    ("gpg-key", "delete"): "credentials are the user's to manage",
}
GH_API_WRITE_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}

TANGLED_VALUE_FLAGS = {"-R", "--repo", "-u", "--user", "--appview", "--web-url", "--color", "--config", "--config-file",
                       "--knot-url", "--spindle-url", "--oauth-client-id", "--plc-url"}
TANGLED_NOUNS = {"pr": "pull", "prs": "pull", "repository": "repo", "collab": "collaborator", "attest": "attestation"}
TANGLED_READS = {"list", "ls", "view", "show", "status", "logs", "dir", "help"}
TANGLED_TICKET_WRITES = {"create", "new", "edit", "label", "assign", "close", "reopen"}
# What a session may do besides reading. Every other command of these is refused, so that an alias or a command that is
# new is too.
TANGLED_ALLOWED = {
    "issue": TANGLED_TICKET_WRITES, "pull": TANGLED_TICKET_WRITES | {"resubmit"}, "label": {"create", "new", "edit"},
    "pipeline": {"trigger", "cancel", "retry", "rerun"}, "reaction": {"create", "new"}, "repo": {"fork", "set-default"},
    "attestation": {"pending"}, "event": {"listen"},
    "config": {"get", "path", "templates"}, "skill": {"path"},
    "auth": set(), "git": set(), "comment": set(), "secret": set(), "artifact": set(), "collaborator": set(),
}
# The label that marks a stopped pull request, by its name or its key.
TANGLED_STOPPED = re.compile(r"suede\W+stopped", re.IGNORECASE)
# A key like this does not tell which label it is, so it may be that one.
TANGLED_RECORD_KEY = r"[2-7][2-7a-z]{12}"
TANGLED_REASONS = {
    "auth": "credentials are the user's to manage",
    "git": "this prints a credential",
    "comment": "a posted comment may be a recorded verdict; `suede` posts those",
    "secret": "repository secrets are the user's to manage",
    "artifact": "publishing a release sends work outside, and deleting one is permanent",
    "collaborator": "who may push is the user's to decide",
    "repo": "repository changes are the user's to make",
    ("pull", "merge"): GH_BLOCKED["pr", "merge"],
    ("pipeline", "approve"): "approving a pipeline is the user's decision",
}

HTTP_CLIENTS = {"curl", "wget", "http", "https", "xh"}
# What writes to Tangled over XRPC, or gives a token to write with. Of Tangled's own methods, all that do not say that
# they read, so that one that is new is refused too.
XRPC_WRITE = (r"/xrpc/(com\.atproto\.repo\.(?:createRecord|putRecord|deleteRecord|applyWrites)|"
              r"com\.atproto\.server\.getServiceAuth|com\.bad-example\.pocket\.(?:putRecord|deleteRecord)|"
              r"org\.tangled\.(?:[\w-]+\.)*(?!(?:get|list|query|describe)(?![a-z]))\w+)(?![\w.-])")
# The method in an address, and not one that the data of a request mentions.
XRPC_WRITE_ADDRESS = re.compile(r"[^\s?#\"']*" + XRPC_WRITE)

KEYCHAIN_SUBCOMMANDS = {"find-generic-password", "find-internet-password", "dump-keychain", "export"}

ORCHESTRATOR_ONLY = {"delegate", "dispatch", "merge", "automerge", "work", "drift", "night"}
CLAUDE_PROGRAMS = {"claude", "claude-code"}
# Claude Code documents both as running without a session or a model. It does not say what a session flag such as `--bg`
# does after them, so only their own flags pass.
CLAUDE_PLUGIN_CHECKS = (["plugin", "validate"], ["plugin", "test"])
CLAUDE_PLUGIN_CHECK_FLAGS = {"--strict", "--json", "--help"}
SUEDE_PROGRAMS = {"suede", "suede.cli"}
# Claude Code keeps a session's transcript in a folder named after the directory the session started in, with every
# character but letters and digits turned into `-`; leaving the worktree mid-session does not move it.
STARTED_IN_WORKTREE = "--claude-worktrees-"
RECORDING_PREFIXES = (lib.WORKTREE_PREFIXES["review"], lib.WORKTREE_PREFIXES["test"])
# Every abbreviation argparse accepts for `suede verdict --repo`; `--r` is ambiguous with `--raise`.
REPO_OPTIONS = {"--repo", "--rep", "--re"}

PROTECTED_WRITE_PATHS = [
    lib.ROOT + lib.LOCKED_COPY,
    lib.ROOT + "/Library/Application Support/ClaudeCode",
    os.path.join(lib.HOME, ".claude", "settings.json"),
    os.path.join(lib.HOME, ".claude", "settings.local.json"),
    os.path.join(lib.HOME, ".claude", "plugins"),
    os.path.join(lib.HOME, ".suede"),
]
# `suede update` copies the root-owned guard from here.
PACKAGE_FOLDER = "/node_modules/create-suede/"
TEMP_ROOTS = [tempfile.gettempdir(), "/tmp", "/var/folders"]
# Every sandboxed session's $TMPDIR. Claude Code keeps a session's own files, its scratchpad among them, in
# `<transcript folder>/<session id>/` under it.
CLAUDE_TEMP = os.path.realpath("/tmp/claude-%d" % os.getuid())
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", re.S)
SUBSHELL = re.compile(r"\$\((.*)\)", re.S)
BACKTICK = re.compile(r"`([^`]*)`")
RAW_FALLBACK = [
    (re.compile(r"\bgit\b[^;&|\n]*\bpush\b[^;&|\n]*(\s-f\b|--force|--mirror|--delete|\b(main|master)\b)"),
     "a push to a protected branch or a forced push"),
    (re.compile(r"\bgh\s+pr\s+merge\b|\btangled\b[^;&|\n]*\smerge\b"), "a direct PR merge"),
    (re.compile(r"\b(%s)\s[^;&|\n]*%s" % ("|".join(sorted(HTTP_CLIENTS)), XRPC_WRITE)), "a raw write to Tangled"),
    (re.compile(r"\b%s\b(?!=%s\b)" % (identity.SWITCH, identity.SUEDE)), "a change of who `suede` acts for"),
    (re.compile(r"\b(sudo|doas)\s"), "privilege elevation"),
    (re.compile(r"\b(npm|pnpm|yarn|bun|cargo)\s+publish\b"), "a package publish"),
]


def under(path: str, root: str) -> bool:
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Scope:
    """Where a command runs: `cwd` follows `cd`; `workspace`, `worker`, `started`, `night` and `marked` stay with the
    session.

    `started` is the transcript folder Claude Code named after the directory the session started in, `night` says
    whether it is a night session, and `marked` whether its environment says that Suede acts in it."""

    def __init__(self, cwd: str, scratchpad: Optional[str] = None, workspace: Optional[str] = None,
                 worker: bool = False, started: str = "", night: bool = False, marked: bool = True):
        self.cwd = cwd
        self.scratchpad = scratchpad
        self.workspace = workspace or os.path.realpath(lib.repo_root(cwd) or cwd)
        self.worker = worker
        self.started = started
        self.night = night
        self.marked = marked

    def moved(self, cwd: str) -> "Scope":
        return Scope(cwd, self.scratchpad, self.workspace, self.worker, self.started, self.night, self.marked)

    def deletable_roots(self) -> List[str]:
        return [self.workspace] + TEMP_ROOTS + ([self.scratchpad] if self.scratchpad else [])


def check_delete_target(target: str, scope: Scope, whole: bool = True) -> Optional[str]:
    expanded = os.path.expandvars(os.path.expanduser(target))
    if "$" in expanded:
        return "cannot verify delete target `%s`; use a literal path" % target
    literal = re.split(r"[*?\[]", expanded, maxsplit=1)[0]
    if literal != expanded:
        literal = os.path.dirname(literal) if not literal.endswith(os.sep) else literal
    resolved = os.path.realpath(os.path.join(scope.cwd, literal or "."))
    workspace = scope.workspace
    if not any(under(resolved, root) for root in scope.deletable_roots()):
        return "`%s` is outside the working tree and temp directories" % target
    if whole and resolved == workspace and literal == expanded:
        return "deleting the working tree root is not allowed"
    relative = os.path.relpath(resolved, workspace)
    if under(resolved, workspace) and relative.split(os.sep)[0] == ".git":
        return "deleting inside .git destroys history"
    return None


def non_flags(args: List[str]) -> List[str]:
    return [arg for arg in args if not arg.startswith("-")]


def check_rm(args: List[str], scope: Scope, whole: bool = True) -> Optional[str]:
    for target in non_flags(args):
        reason = check_delete_target(target, scope, whole)
        if reason:
            return reason
    return None


def check_find(args: List[str], scope: Scope) -> Optional[str]:
    starts = []
    for arg in args:
        if arg.startswith("-") or arg in ("(", "!"):
            break
        starts.append(arg)
    for flag in ("-exec", "-execdir", "-ok", "-okdir"):
        if flag in args:
            inner = args[args.index(flag) + 1:]
            reason = check_argv(inner, scope)
            if reason:
                return reason
            if inner and os.path.basename(inner[0]) == "rm":
                return check_rm(starts or ["."], scope, whole=False)
    if "-delete" in args:
        return check_rm(starts or ["."], scope, whole=False)
    return None


def parse_git(args: List[str], cwd: str):
    workdir, index = cwd, 0
    while index < len(args):
        arg = args[index]
        if arg == "-C" and index + 1 < len(args):
            workdir = os.path.join(workdir, os.path.expanduser(args[index + 1]))
            index += 2
        elif arg in ("-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            index += 2
        elif arg.startswith("-"):
            index += 1
        else:
            return arg, args[index + 1:], workdir
    return None, [], workdir


def remote_has_branch(workdir: str, remote: str, branch: str) -> bool:
    code, out = lib.git(["ls-remote", "--heads", remote, branch], workdir, timeout=15)
    return code != 0 or bool(out)


def check_git_push(rest: List[str], workdir: str) -> Optional[str]:
    positional, index = [], 0
    while index < len(rest):
        arg = rest[index]
        if arg in ("-o", "--push-option", "--repo", "--receive-pack", "--exec"):
            index += 2
            continue
        if arg.startswith("--"):
            if arg in ("--force", "--mirror", "--delete", "--prune", "--all", "--force-if-includes") \
                    or arg.startswith("--force-with-lease"):
                return "`git push %s` can destroy remote history or branches" % arg
        elif arg.startswith("-"):
            if "f" in arg or "d" in arg:
                return "`git push %s` can destroy remote history or branches" % arg
        else:
            positional.append(arg)
        index += 1
    remote = positional[0] if positional else "origin"
    protected = lib.protected_branches(lib.load_contract(lib.main_checkout(workdir)))
    targets = []
    for spec in positional[1:]:
        if spec.startswith("+"):
            return "`+refspec` is a forced push"
        source, _, destination = spec.rpartition(":")
        if ":" in spec and not source:
            return "`:%s` deletes a remote branch" % destination
        targets.append(destination)
    if not targets:
        code, upstream = lib.git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], workdir)
        if code == 0 and "/" in upstream:
            targets.append(upstream.split("/", 1)[1])
        targets.append("HEAD")
    for target in targets:
        branch = target.replace("refs/heads/", "")
        if branch in ("HEAD", "@"):
            branch = lib.current_branch(workdir) or ""
        if branch in protected and remote_has_branch(workdir, remote, branch):
            return ("pushing to `%s` is not allowed; push a task branch and open a PR "
                    "(`suede pr`)" % branch)
    return None


def check_git(args: List[str], cwd: str) -> Optional[str]:
    sub, rest, workdir = parse_git(args, cwd)
    if sub == "push":
        return check_git_push(rest, workdir)
    if sub == "commit":
        contract = lib.load_contract(lib.main_checkout(workdir))
        branch = lib.current_branch(workdir)
        _, remotes = lib.git(["remote"], lib.existing_dir(workdir))
        if branch in lib.protected_branches(contract) and remotes and lib.has_commits(workdir):
            return "committing on `%s` is not allowed; work on a task branch or worktree" % branch
    if sub == "clean":
        flags = [arg for arg in rest if arg.startswith("-")]
        forced = any(arg == "--force" or (not arg.startswith("--") and "f" in arg) for arg in flags)
        dry = any(arg == "--dry-run" or (not arg.startswith("--") and "n" in arg) for arg in flags)
        if forced and not dry:
            return "`git clean -f` deletes untracked files for good; remove specific files instead"
    return None


def check_gh(args: List[str]) -> Optional[str]:
    words, index = [], 0
    while index < len(args):
        if args[index] in ("-R", "--repo"):
            index += 2
            continue
        if not args[index].startswith("-"):
            words.append(args[index])
        index += 1
    pair = tuple(words[:2])
    if pair in GH_BLOCKED:
        return "`gh %s %s`: %s" % (pair[0], pair[1], GH_BLOCKED[pair])
    if words[:1] == ["secret"]:
        return "`gh secret`: repository secrets are the user's to manage"
    if pair == ("repo", "create") and "--private" not in args:
        return "`gh repo create` without --private would publish code"
    if pair == ("pr", "comment") and ("--edit-last" in args or "--delete-last" in args):
        return "a posted comment may be a recorded verdict; post a new comment instead of changing the last one"
    if pair == ("pr", "review") and ("--approve" in args or "-a" in args):
        return "approving a PR is the user's decision"
    if pair == ("auth", "status") and ("--show-token" in args or "-t" in args):
        return "this prints a credential"
    if words[:1] == ["api"]:
        for position, arg in enumerate(args):
            method = None
            if arg in ("-X", "--method") and position + 1 < len(args):
                method = args[position + 1]
            elif arg.startswith("--method="):
                method = arg.split("=", 1)[1]
            elif arg.startswith("-X") and len(arg) > 2:
                method = arg[2:]
            if method and method.upper() != "GET":
                return "`gh api` with a write method bypasses the Suede gates"
        if any(arg in GH_API_WRITE_FLAGS for arg in args) and "GET" not in [a.upper() for a in args]:
            return "`gh api` with fields sends a write request and bypasses the Suede gates"
    return None


def tangled_words(args: List[str]) -> List[str]:
    words, index = [], 0
    while index < len(args):
        if args[index] in TANGLED_VALUE_FLAGS or re.fullmatch(r"-[qv]+[Ru]", args[index]):
            index += 1
        elif not args[index].startswith("-"):
            words.append(args[index])
        index += 1
    return words


def check_tangled(args: List[str]) -> Optional[str]:
    words = [TANGLED_NOUNS.get(word, word) for word in tangled_words(args)]
    # `tangled` takes the plural of each of these as well.
    kinds = [word[:-1] if word[:-1] in TANGLED_ALLOWED else word for word in words[:2]]
    if kinds[:1] == ["util"] or kinds == ["repo", "collaborator"]:
        words, kinds = words[1:], kinds[1:]
    kind, verb = (kinds + [None])[0], (words[1:] + [None])[0]
    if kind == "api":
        return check_tangled_api(args)
    if "label" in (kind, verb) and (
            "--clear" in args or any(map(TANGLED_STOPPED.search, args))
            or re.search(r"(^|\s)(--remove|-[qv]*r)[=\s]?%s(\s|$)" % TANGLED_RECORD_KEY, " ".join(args))
            or (kind, verb) == ("label", "edit") and any(re.fullmatch(TANGLED_RECORD_KEY, word) for word in words)):
        return "`tangled` may not change the label `suede: stopped`: it holds the merge of a stopped task, and " \
            "`suede pr` puts it on and takes it off. Name any other label by its name"
    if verb is None or kind == "help" or kind in TANGLED_ALLOWED and verb in TANGLED_READS | TANGLED_ALLOWED[kind]:
        return None
    if (kind, verb) in (("repo", "create"), ("repo", "new")):
        return None if option_values(args, {"--visibility"}) == ["private"] else \
            "`tangled repo create` without `--visibility private` would publish code"
    otherwise = "deleting is permanent" if verb in ("delete", "rm") else "it is not among what a session may do"
    return "`tangled %s %s`: %s" % (kind, verb, TANGLED_REASONS.get((kind, verb)) or TANGLED_REASONS.get(kind, otherwise))


def check_tangled_api(args: List[str]) -> Optional[str]:
    for position, arg in enumerate(args):
        given = re.fullmatch(r"(?:--method|-[qv]*X)=?(.*)", arg)
        if given and (given.group(1) or "".join(args[position + 1:position + 2])).lower() != "get":
            return "`tangled util api` with a write method bypasses the Suede gates"
    return None


def tangled_logins() -> List[str]:
    """The folder with the logins that Suede makes, and those of the `tangled` program: Suede's, one that an older `suede
    setup` was stopped in, and the person's."""
    state = os.environ.get("XDG_STATE_HOME") or os.path.join(lib.HOME, ".local", "state")
    return [identity.sessions_folder(), identity.login_folder(), identity.login_folder() + ".new",
            os.environ.get("TANGLED_STATE_DIR") or os.path.join(state, "tangled")]


def in_tangled_login(path: str, cwd: str) -> bool:
    # macOS opens a file by its name in any case.
    place = os.path.realpath(os.path.join(cwd, os.path.expandvars(os.path.expanduser(path)))).lower()
    return any(under(place, os.path.realpath(folder).lower()) for folder in tangled_logins())


def names_tangled_login(word: str, cwd: str) -> bool:
    """Whether a word of a command is a path in one of those folders, also as `NAME=<path>` or `<<path>`."""
    return in_tangled_login(re.sub(r"^([\w-]+=|\d*[<>]+)", "", word), cwd)


def is_local(host: str) -> bool:
    return host in LOCAL_HOSTS or host.endswith(".localhost")


def check_xrpc(name: str, args: List[str]) -> Optional[str]:
    for arg in args:
        write, host = XRPC_WRITE_ADDRESS.match(arg), URL_HOST.match(arg)
        if write and not (host and is_local(host.group(1))):
            return "`%s` with `%s` writes to Tangled around the Suede gates; use the `suede` command for it" \
                % (name, write.group(1))
    return None


def sends_data(name: str, arg: str) -> bool:
    if arg in CURL_SEND_FLAGS or arg.split("=", 1)[0] in CURL_SEND_FLAGS:
        return True
    return name == "curl" and arg.startswith("-") and not arg.startswith("--") and any(c in arg[1:] for c in "dFT")


def check_transfer(name: str, args: List[str]) -> Optional[str]:
    if not any(sends_data(name, arg) for arg in args):
        return None
    hosts, skip = [], False
    for arg in args:
        if skip or arg.startswith("-"):
            skip = arg in CURL_VALUE_FLAGS and not skip
            continue
        match = URL_HOST.match(arg)
        if match:
            hosts.append(match.group(1))
    remote = [host for host in hosts if not is_local(host)]
    if remote or not hosts:
        return "`%s` would send data to %s" % (name, ", ".join(remote) or "an unverifiable host")
    return None


def suede_arguments(name: str, args: List[str]) -> Optional[List[str]]:
    """What `suede` is given, or None when this does not run it."""
    if name.startswith("python"):
        scripts = [index for index, arg in enumerate(args) if os.path.basename(arg) == "suede"]
        return args[scripts[0] + 1:] if scripts else None
    return args if name in SUEDE_PROGRAMS else None


def suede_subcommand(name: str, args: List[str]) -> Optional[str]:
    args = suede_arguments(name, args)
    if args is None:
        return None
    words = non_flags(args[2:] if args[:1] == ["--root"] else args)
    return words[0] if words else None


def is_plugin_check(args: List[str]) -> bool:
    flags = {arg for arg in args if arg.startswith("-")}
    return args[:2] in CLAUDE_PLUGIN_CHECKS and flags <= CLAUDE_PLUGIN_CHECK_FLAGS


def transcript_folder(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def option_values(args: List[str], names: set) -> List[str]:
    values = []
    for index, arg in enumerate(args):
        name, equals, value = arg.partition("=")
        if name in names:
            values.append(value if equals else (args[index + 1] if index + 1 < len(args) else ""))
    return values


def check_verdict(args: List[str], scope: Scope) -> Optional[str]:
    """`cmd_verdict` trusts the worktree it runs in, so the session must have started in that very worktree."""
    places = [scope.cwd] + [os.path.join(scope.cwd, os.path.expanduser(repo))
                            for repo in option_values(args, REPO_OPTIONS)]
    for place in places:
        root = lib.repo_root(place)
        if not (root and lib.in_task_worktree(root) and os.path.basename(root).startswith(RECORDING_PREFIXES)
                and transcript_folder(root) == scope.started):
            return ("only the session `suede dispatch` started for a review or hands-on test records a verdict, "
                    "from its own worktree; this session did not start in %s" % (root or place))
    return None


def check_sim(scope: Scope) -> Optional[str]:
    """`suede sim` reaches the Simulator from outside the sandbox; only the hands-on test needs that."""
    root = lib.repo_root(scope.cwd)
    if not (root and lib.in_task_worktree(root)
            and os.path.basename(root).startswith(lib.WORKTREE_PREFIXES["test"])
            and transcript_folder(root) == scope.started):
        return ("`suede sim` is only the hands-on tester's: only the session `suede dispatch --role test` started in "
                "a tester- worktree drives a Simulator, from that worktree; this session did not start in %s"
                % (root or scope.cwd))
    return None


def strip_prefix(argv: List[str]) -> List[str]:
    while argv:
        head = argv[0]
        name = os.path.basename(head)
        if head in KEYWORDS or ASSIGNMENT.match(head):
            argv = argv[1:]
        elif name in WRAPPERS:
            argv = argv[1:]
            while argv and (argv[0].startswith("-") or ASSIGNMENT.match(argv[0])
                            or (name in ("timeout", "xargs") and re.match(r"^(\d+(\.\d+)?[smhd]?|\{\})$", argv[0]))):
                argv = argv[2 if name == "env" and argv[0] in ENV_VALUE_FLAGS else 1:]
        else:
            break
    return argv


def changes_who_acts(before: List[str], argv: List[str]) -> bool:
    """Whether a command gives the mark of Claude's sessions another value, removes it, or runs `suede` without it.
    `before` is what stands before the program, which `argv` starts with."""
    settable = before + (argv if argv and os.path.basename(argv[0]) in SETTERS else [])
    if any(NAMES_THE_MARK.fullmatch(word) and word != MARKED for word in settable):
        return True
    wrappers = {os.path.basename(word) for word in before}
    return re.search(r"\bsuede\b", " ".join(before + argv)) is not None and any(
        name in wrappers and any(map(flag.fullmatch, before)) for name, flag in CLEARS_ENVIRONMENT.items())


def opens_rogue_mode(argv: List[str]) -> bool:
    """With `--root` between the two words it opens nothing on this Mac."""
    return any(os.path.basename(program).startswith("suede") and word in ("rogue-mode", "rogue-pass")
               for program, word in zip(argv, argv[1:]))


def check_argv(argv: List[str], scope: Scope) -> Optional[str]:
    given, argv = argv, strip_prefix(list(argv))
    if changes_who_acts(given[:len(given) - len(argv)], argv):
        return ("%s says that Suede acts in this session, and not the person. Only the person's own terminal goes "
                "without it" % MARKED)
    if any(names_tangled_login(word, scope.cwd) for word in given):
        return "a folder with a login on Tangled holds credentials; this command names one"
    if not argv:
        return None
    name, args = os.path.basename(argv[0]), argv[1:]
    words = non_flags(args)

    if opens_rogue_mode(given):
        return "only a person opens rogue mode, with `suede rogue-mode` in their own terminal"
    if suede_arguments(name, args) is not None and not scope.marked:
        return ("this session lacks %s, so `suede` would act as the person. `suede update` puts it into Claude's "
                "settings, which the person runs; then start this session again" % MARKED)
    subcommand = suede_subcommand(name, args)
    if scope.worker and subcommand in ORCHESTRATOR_ONLY:
        return ("`suede %s` is the orchestrator's: a worker session cannot start, merge or brief other sessions"
                % subcommand)
    if scope.night and subcommand == "delegate":
        return "the night session cannot run `suede delegate`: %s" % night.REFUSED_COMMANDS["delegate"]
    if scope.night and given != argv and any(os.path.basename(word) in SUEDE_PROGRAMS for word in given):
        return ("the night session runs `suede` with nothing in front of it: a variable set there could hide the "
                "session from the night's rules")
    if (scope.worker or scope.night) and name in CLAUDE_PROGRAMS and not is_plugin_check(args):
        return ("`%s` would start or resume a Claude session outside `suede dispatch`; only the orchestrator starts "
                "sessions, and only with `suede dispatch`. A worker or the night session may run `claude plugin "
                "validate` and `claude plugin test`, with no flags but %s"
                % (name, ", ".join(sorted(CLAUDE_PLUGIN_CHECK_FLAGS))))
    if subcommand == "verdict":
        reason = check_verdict(args, scope)
        if reason:
            return reason
    if subcommand == "sim":
        reason = check_sim(scope)
        if reason:
            return reason
    if name in ELEVATION:
        return "`%s` is not allowed; privileged changes are the user's to run" % name
    if name in SHELLS and "-c" in args and args.index("-c") + 1 < len(args):
        return check_command(args[args.index("-c") + 1], scope)
    if name == "eval":
        return check_command(" ".join(args), scope)
    if name in RUNNERS_ONE:
        return check_argv(words and args[args.index(words[0]):] or [], scope)
    if words and (name, words[0]) in RUNNERS_TWO:
        inner = [arg for arg in args[args.index(words[0]) + 1:] if arg != "--"]
        while inner and inner[0].startswith("-"):
            inner = inner[1:]
        return check_argv(inner, scope)
    if name.startswith("python") and "-m" in args and args.index("-m") + 1 < len(args):
        return check_argv(args[args.index("-m") + 1:], scope)

    if name == "git":
        return check_git(args, scope.cwd)
    if name == "gh":
        return check_gh(args)
    if name == "tangled":
        return check_tangled(args)
    if name == "rm" or name == "rmdir" or name == "unlink":
        return check_rm(args, scope)
    if name == "find":
        return check_find(args, scope)
    if name in RELEASE:
        candidates = words[:2] if name == "yarn" else words[:1]
        if any(word in RELEASE[name] for word in candidates) or (name == "vercel" and (not words or "--prod" in args)):
            return "`%s %s` publishes or deploys; releases are the user's to run" % (name, " ".join(candidates))
    if name in REMOTE_TRANSFER:
        return "`%s` sends data to another machine" % name
    if name == "rsync" and any(re.match(r"^[\w.@-]+:", word) for word in words):
        return "`rsync` to a remote host sends data to another machine"
    if name in HTTP_CLIENTS:
        reason = check_xrpc(name, args)
        if reason:
            return reason
    if name in ("curl", "wget"):
        return check_transfer(name, args)
    if name in DISK or name.startswith("mkfs"):
        return "`%s` destroys data permanently" % name
    if name == "dd" and any(arg.startswith("of=/dev/") for arg in args):
        return "`dd` to a device destroys data permanently"
    if name == "diskutil" and words and re.match(r"(?i)^(erase|partition|apfs|zero|secureerase|reformat)", words[0]):
        return "`diskutil %s` destroys data permanently" % words[0]
    if name in DB_CLIENTS and DB_DESTROY.search(" ".join(args)):
        return "dropping a database is permanent"
    if name == "security" and words and words[0] in KEYCHAIN_SUBCOMMANDS:
        return "`security %s` reads the keychain" % words[0]
    return None


def tokenize(text: str) -> List[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def check_command(command: str, scope: Scope) -> Optional[str]:
    reason = secret_in(command)
    if reason:
        return "%s; this command references one. Use the Edit tool for .gitignore-style changes" % reason
    text = HEREDOC.sub("\n", command).replace("\\\n", " ").replace("\n", " ; ")
    try:
        tokens = tokenize(BACKTICK.sub(lambda match: " ; %s ; " % match.group(1), text))
    except ValueError:
        for pattern, label in RAW_FALLBACK:
            if pattern.search(command):
                return "unparseable command that looks like %s" % label
        return None

    argv = []
    for token in tokens + [";"]:
        if token not in OPERATORS:
            argv.append(token)
            continue
        if argv and argv[0] == "$":
            argv = argv[1:]
        for word in argv:
            inner = SUBSHELL.search(word)
            if inner:
                reason = check_command(inner.group(1), scope)
                if reason:
                    return reason
        reason = check_argv(argv, scope)
        if reason:
            return reason
        stripped = strip_prefix(list(argv))
        if stripped[:1] == ["cd"] and len(stripped) > 1:
            scope = scope.moved(os.path.join(scope.cwd, os.path.expanduser(stripped[1])))
        argv = []
    return None


def check_file_tool(tool: str, path: str) -> Optional[str]:
    reason = secret_in(path)
    if reason:
        return "%s; `%s` is off limits" % (reason, path)
    if in_tangled_login(path, os.getcwd()):
        return "`%s` holds a login on Tangled; it is off limits" % path
    if tool == "Read":
        return None
    resolved = os.path.realpath(os.path.expanduser(path))
    for protected in PROTECTED_WRITE_PATHS:
        if under(resolved, protected):
            return "`%s` is part of the Suede safety floor; changes go through a reviewed PR and `suede update`" % path
    # macOS opens a file by its name in any case, and a link may lead into the package or out of it.
    if any(PACKAGE_FOLDER in place.lower() + "/" for place in (resolved, os.path.abspath(os.path.expanduser(path)))):
        return "`%s` is in the installed npm package that `suede update` takes the guard from" % path
    if "/.git/" in resolved + "/" and "/.git/worktrees/" not in resolved:
        return "editing inside .git is not allowed"
    return None


def session_folder(path: str) -> Optional[str]:
    """The `<transcript folder>/<session id>` folder under CLAUDE_TEMP that `path` is in, if any."""
    if not under(path, CLAUDE_TEMP):
        return None
    parts = os.path.relpath(path, CLAUDE_TEMP).split(os.sep)
    if len(parts) < 2 or not parts[0].startswith("-"):
        return None
    return os.path.join(CLAUDE_TEMP, parts[0], parts[1])


def check_worker_write(path: str, event: dict, cwd: str, started: str) -> Optional[str]:
    """A session that started in a task worktree, as every dispatched worker does, writes only in that worktree and in
    its own session's folder, so no task can change the files another task's reviewer or tester records from."""
    target = os.path.realpath(os.path.expanduser(path))
    worktree = lib.task_worktree(target)
    own = lib.task_worktree(cwd)
    if worktree and not (worktree == own and transcript_folder(own) == started):
        return ("`%s` is in %s, another task's worktree; a worker session writes only in the worktree it started in"
                % (path, worktree))
    folder = session_folder(target)
    if folder and os.path.basename(folder) != event.get("session_id"):
        return "`%s` is in another session's scratchpad (%s); a worker session writes only to its own" % (path, folder)
    return None


def worker_session(event: dict, cwd: str) -> bool:
    return lib.in_task_worktree(cwd) or STARTED_IN_WORKTREE in (event.get("transcript_path") or "")


def check(event: dict) -> Optional[str]:
    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    started = os.path.basename(os.path.dirname(event.get("transcript_path") or ""))
    if tool == "Bash":
        scope = Scope(cwd, event.get("scratchpad_dir"), worker=worker_session(event, cwd), started=started,
                      night=night.is_night_session(event.get("session_id")),
                      marked=os.environ.get(identity.SWITCH) == identity.SUEDE)
        return check_command(tool_input.get("command", ""), scope)
    if tool in ("Read", "Edit", "Write", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if not path:
            return None
        fenced = STARTED_IN_WORKTREE in started and tool != "Read"
        return check_file_tool(tool, path) or (check_worker_write(path, event, cwd, started) if fenced else None)
    return None


def plain_verdict(command: str) -> Optional[argparse.Namespace]:
    """The arguments of `command` when it is one `suede verdict` call with nothing before, after or inside it.

    Only that spelling gets an attestation: the guard vouches for nothing it cannot read exactly."""
    if "\n" in command.strip() or "`" in command or "$" in command:
        return None
    try:
        argv = tokenize(command)
    except ValueError:
        return None
    if not argv or os.path.basename(argv[0]) != "suede" or any(token in OPERATORS for token in argv):
        return None
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            args = cli.build_parser().parse_args(argv[1:])
    except SystemExit:
        return None
    return args if args.command == "verdict" else None


def attest(event: dict) -> Optional[str]:
    """Issues the attestation `suede verdict` needs when the session bound to the review or test task of the worktree
    runs a plain `suede verdict` there; otherwise issues none, and refuses a plain verdict it cannot vouch for."""
    if event.get("tool_name") != "Bash":
        return None
    args = plain_verdict((event.get("tool_input") or {}).get("command", ""))
    if not args:
        return None
    cwd = event.get("cwd") or os.getcwd()
    root = lib.repo_root(cwd)
    task_id = lib.find_task(lib.project_name(root), lib.task_name(root))
    if not task_id:
        return "no `suede dispatch` of %s is recorded, so no session can record its verdict" % os.path.basename(root)
    bound = lib.read_state("tasks")[task_id].get("session")
    session = event.get("session_id")
    if not bound or bound != session:
        return ("only the session `suede dispatch` bound to %s records its verdict, and this session is not it (%s)"
                % (os.path.basename(root), "no session is bound to that dispatch yet" if not bound else
                   "a later dispatch of the task, or the first session to start there, holds it"))
    try:
        digest = attestation.body_digest(os.path.join(cwd, os.path.expanduser(args.body_file)))
    except OSError as error:
        return "cannot read the verdict body file: %s" % error
    try:
        attestation.issue(session, task_id, args.pr, args.result, args.raised, digest)
    except OSError as error:
        return "could not write the attestation `suede verdict` needs, so it would record nothing: %s" % error
    return None


def screen(event: dict) -> Optional[str]:
    return check(event) or attest(event)


# The one rule of a rogue-mode session


INTERPRETERS = ("python", "node", "perl", "ruby", "osascript")
# Tangled's CLI, from `tangled --help` of 0.1.0: `tangled pull merge`, and `pr` is another name for `pull`.
TANGLED = "tangled"
MERGE_CLIENTS = {"gh", "suede", TANGLED} | HTTP_CLIENTS
# The flags that take a value wherever they stand, so the word after one is not a subcommand.
VALUE_FLAGS = {"gh": {"-R", "--repo"}, TANGLED: {"-R", "--repo", "-u", "--user"}, "suede": {"--root"}}
PULL_REQUEST = ("pr", "pull")
# A pull request on Tangled is merged once its record says so, in whichever order the request gives the two.
COMPLETES = r"\b(?:putRecord|applyWrites)\b.*\bstate\W+completed\b|\bstate\W+completed\b.*\b(?:putRecord|applyWrites)\b"
# What merges on a host: GitHub's REST endpoints and GraphQL mutations, and XRPC methods, the first of them from before
# Tangled 1.0.
ENDPOINTS = (r"\bpulls/[^/\s?#]+/merge\b|/merges\b|\bsh\.tangled\.repo\.merge\b|"
             r"\borg\.tangled\.temp\.git\.mergeCommit\b|mergePullRequest|"
             r"enablePullRequestAutoMerge|enqueuePullRequest|" + COMPLETES)
MERGE_ENDPOINT = re.compile("(?i)" + ENDPOINTS)
# A line with none of this cannot be a merge, whatever its variables hold.
MERGE_HINT = re.compile(r"(?i)merge|enqueuePullRequest|" + COMPLETES, re.S)
MERGE_TEXT = re.compile(r"(?i)\b(gh|tangled)\b.{0,80}\bmerge\b|\bsuede\b.{0,80}merge\b|\b(pr|pull)\s+merge\b|"
                        + ENDPOINTS, re.S)
WHOLLY_UNREAD = re.compile(r"\s*(\$\{?[\w@*]+\}?|\$\(.*\)|`.*`|\{\})\s*", re.S)
REDIRECT = re.compile(r"\d*(<<<|<<|<>|<|>>|>\||>)&?(.*)", re.S)
STDIN = {"-", "/dev/stdin", "/dev/fd/0"}
FEEDS_ARGUMENTS = {"xargs", "parallel"}


def unread(word: str) -> bool:
    """Whether the shell puts something in `word` that the guard cannot see."""
    return "$" in word or "`" in word or word == "{}"


def subcommand_words(name: str, args: List[str]) -> List[str]:
    words, index = [], 0
    while index < len(args):
        if args[index] in VALUE_FLAGS.get(name, ()):
            index += 1
        elif not args[index].startswith("-"):
            words.append(args[index])
        index += 1
    return words


def merges(name: str, args: List[str], hint: bool) -> bool:
    """Whether `name args` merges a pull request or switches on a host's auto-merge, or hides whether it does. `hint`
    says that the line it is in names a merge somewhere."""
    words, text = subcommand_words(name, args), " ".join(args)
    from_a_file = any(re.match(r"(-\w*d)?@|--(post|body)-file\b", arg) or "=@" in arg for arg in args)
    if name in HTTP_CLIENTS:
        return bool(MERGE_ENDPOINT.search(text)) or (bool(re.search(r"(?i)graphql|xrpc", text))
                                                     and (from_a_file or (hint and any(map(unread, args)))))
    if name == "suede":
        return words[:1] in (["merge"], ["automerge"]) or any(map(unread, words[:1]))
    if any(map(unread, words[:2])):
        return True
    if name == TANGLED:
        if words[:2] == ["util", "api"]:
            return bool(MERGE_HINT.search(text)) or from_a_file or (hint and any(map(unread, args)))
        return words[:1] in (["pull"], ["pr"]) and words[1:2] == ["merge"]
    if words[:1] == ["api"]:
        if MERGE_ENDPOINT.search(text):
            return True
        if "graphql" in words:
            return "--input" in args or from_a_file or any(
                arg.startswith("query=") and WHOLLY_UNREAD.fullmatch(arg[len("query="):]) for arg in args)
        return hint and any(map(unread, args))
    if words[:1] == ["alias"]:
        return bool(MERGE_HINT.search(text)) or words[1:2] == ["import"]
    if words[:2] == ["repo", "edit"]:
        return any(arg.startswith("--enable-auto-merge") and not arg.endswith("=false") for arg in args)
    return words[:2] == ["pr", "merge"]


def without_redirects(args: List[str]) -> List[str]:
    kept, index = [], 0
    while index < len(args):
        found = REDIRECT.fullmatch(args[index])
        if found:
            index += 0 if found.group(2) else 1
        else:
            kept.append(args[index])
        index += 1
    return kept


def runs_unread_commands(argv: List[str]) -> bool:
    """Whether `argv` runs commands that are not in it: a shell that reads them from stdin or from a variable, `eval`
    or `source` of one, or `xargs` handing the rest to a program that can merge."""
    names = [os.path.basename(word) for word in argv]
    if set(names) & FEEDS_ARGUMENTS and set(names) & (MERGE_CLIENTS - HTTP_CLIENTS):
        return True
    for index, name in enumerate(names):
        if name not in SHELLS:
            continue
        rest = without_redirects(argv[index + 1:])
        flags = "".join(arg[1:] for arg in rest if arg.startswith("-") and not arg.startswith("--"))
        scripts = [arg for arg in rest if not arg.startswith("-") or arg == "-"]
        if "c" in flags:
            if scripts and WHOLLY_UNREAD.fullmatch(scripts[0]):
                return True
        elif "s" in flags or not scripts or scripts[0] in STDIN or unread(scripts[0]):
            return True
    command = strip_prefix(list(argv))
    if command[:1] == ["eval"]:
        return any(map(unread, command[1:]))
    if command[:1] in (["source"], ["."]):
        rest = without_redirects(command[1:])
        return not rest or rest[0] in STDIN or unread(rest[0])
    return False


def check_merges(command: str, hint: Optional[bool] = None) -> bool:
    """Whether `command` merges or could: a line that names a merge and runs something the guard cannot read is taken
    for one. `hint` is passed on to the commands inside this one."""
    hint = bool(MERGE_HINT.search(command)) if hint is None else hint
    text = command.replace("\\\n", " ").replace("\n", " ; ")
    try:
        tokens = tokenize(BACKTICK.sub(lambda match: " ; %s ; " % match.group(1), text))
    except ValueError:
        return bool(MERGE_TEXT.search(command))
    argv = []
    for token in tokens + [";"]:
        if token not in OPERATORS:
            argv.append(token)
            continue
        names = [os.path.basename(word) for word in argv]
        if hint and (any(map(unread, strip_prefix(list(argv))[:1])) or runs_unread_commands(argv)):
            return True
        # Whatever the program is called: a link, an alias or a variable may stand for `gh` or `tangled`.
        if any(first in PULL_REQUEST and second == "merge" for first, second in zip(argv, argv[1:])):
            return True
        if any(name in MERGE_CLIENTS and merges(name, argv[index + 1:], hint) for index, name in enumerate(names)):
            return True
        if any(name in SHELLS or name in ("eval", "su") for name in names) and any(
                " " in word and check_merges(word, hint) for word in argv):
            return True
        if any(name.startswith(INTERPRETERS) for name in names) and MERGE_TEXT.search(command):
            return True
        if any(check_merges(found.group(1), hint) for found in map(SUBSHELL.search, argv) if found):
            return True
        argv = []
    return False


# The commands that Claude Code asks the person about, as the rogue-mode session's `ask` rules spell them.
PLAIN_MERGES = tuple(rule[len("Bash("):-len(" *)")] for rule in passes.MERGE_ASK)
# With any of these the shell could run more than the one command, or another one.
NOT_PLAIN = set("$`;&|()<>{}\\\n\r!~*?[]#=")
MERGE_FLAGS = ("--squash", "--merge", "--rebase", "--auto", "--delete-branch")
REPOSITORY = re.compile(r"[\w.-]+/[\w.-]+|did:[\w:.-]+|https://[\w./@:-]+")
REST_MERGE = re.compile(r"repos/([\w.-]+/[\w.-]+)/pulls/(\d+)/merge\b")
ASKS = "Suede: nothing merges from a rogue-mode session without the person's yes."


def plain_merge(command: str) -> bool:
    """Whether `command` is one merge and nothing else, written so that the session's `ask` rule is certain to match
    it: Claude Code then asks the person, in every permission mode."""
    if command != command.strip() or set(command) & NOT_PLAIN:
        return False
    try:
        words = tokenize(command)
    except ValueError:
        return False
    return any(command.startswith(plain + " ") and words[:3] == plain.split() and len(words) > 3
               for plain in PLAIN_MERGES)


def paste_line(command: str) -> str:
    """The plain merge that `command` stands for, as far as it can be read: `<number>` where the pull request
    cannot."""
    words = re.sub(r"['\"`]", " ", command).split()
    tangled = any(os.path.basename(word) == TANGLED for word in words)
    repository = next((value for flag, value in zip(words, words[1:])
                       if flag in ("-R", "--repo") and REPOSITORY.fullmatch(value)), None)
    words = [word for index, word in enumerate(words)
             if word not in ("-R", "--repo") and words[index - 1:index] not in (["-R"], ["--repo"])]
    rest = next((words[index + 2:] for index in range(len(words) - 1)
                 if words[index] in PULL_REQUEST and words[index + 1] == "merge"), [])
    rest = rest[:next((index for index, word in enumerate(rest) if set(word) & set(";&|()")), len(rest))]
    number = next((word for word in rest if re.fullmatch(r"\d+|https://[\w./-]+/pulls?/\d+", word)), None)
    over_rest = REST_MERGE.search(command)
    if over_rest and not number:
        repository, number = over_rest.groups()
    line = ["tangled pull merge" if tangled else "gh pr merge", number or "<number>"]
    line += ["--repo", repository] if repository else []
    return " ".join(line + [flag for flag in MERGE_FLAGS if flag in rest and not tangled])


def merge_refusal(command: str) -> str:
    line = paste_line(command)
    unread = [what for what, missing in (("the pull request's number could not be read from this command", "<number>"),
                                         ("without --repo it acts on the project of the folder it runs in", "--repo"))
              if (missing in line) == (missing == "<number>")]
    return ("Blocked by Suede: in a rogue-mode session a merge needs the person's yes, and only a plainly written one "
            "can ask for it. Run it as the whole command, with nothing before or after it, and Claude Code asks them: "
            "`%s`. Or they paste that line into their own terminal.%s If this is no merge, write the command out: no "
            "variable or substitution as the program or its subcommand, and no shell that reads its commands from a "
            "pipe." % (line, "".join(" %s%s." % (what[0].upper(), what[1:]) for what in unread)))


def run_merges(event: dict) -> None:
    """A plain merge goes on to Claude Code's prompt, which the session's `ask` rule holds in every mode; this answer
    asks for it as well. Everything else that merges or could is refused."""
    command = (event.get("tool_input") or {}).get("command", "")
    if event.get("tool_name") == "Bash" and plain_merge(command):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                                 "permissionDecisionReason": ASKS}}))
        return
    if event.get("tool_name", "").startswith("mcp__") or check_merges(command):
        lib.block(merge_refusal(command))


def run(event: dict) -> None:
    reason = screen(event)
    if reason:
        lib.block("Blocked by Suede guard: %s." % reason.rstrip("."))
