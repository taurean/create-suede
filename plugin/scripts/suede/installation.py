"""Suede on this machine: the root-owned copy that guards every session, the managed settings that start its guard, and
the user settings, memory and plugin. `suede update` makes or refreshes all of it from the npm package."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Dict, List, NamedTuple, NoReturn, Optional, Tuple

from . import lib, lsp

PACKAGE_NAME = "create-suede"
PYTHON = "/usr/bin/python3"
LOCK_ROOT = lib.ROOT + lib.LOCKED_COPY
MANAGED_SETTINGS = lib.ROOT + "/Library/Application Support/ClaudeCode/managed-settings.json"
USER_SETTINGS = os.path.join(lib.HOME, ".claude", "settings.json")
USER_MEMORY = os.path.join(lib.HOME, ".claude", "CLAUDE.md")
KNOWN_MARKETPLACES = os.path.join(lib.HOME, ".claude", "plugins", "known_marketplaces.json")
INSTALLED_PLUGINS = os.path.join(lib.HOME, ".claude", "plugins", "installed_plugins.json")
MARKETPLACE = "suede"
PLUGIN = "suede@" + MARKETPLACE
MEMORY_BEGIN, MEMORY_END = "<!-- suede:begin -->", "<!-- suede:end -->"
FILE_LIST = os.path.join("dist", "suede-files.json")
SUEDE_RULES = os.path.join("machine", "managed-settings.json")
# In the locked copy: the managed settings as they are without Suede's rules.
OTHER_RULES = "managed-settings.others.json"
SOURCE = "SOURCE"
# What managed-settings.json calls, whichever folder stands in for the disk.
GUARD_HOOK = lib.LOCKED_COPY + "/scripts/hook.py"
EXECUTABLE = ("bin/suede", "plugin/scripts/hook.py")

SOURCE_ROOT = lib.SOURCE_ROOT


class Package(NamedTuple):
    version: str
    digests: Dict[str, str]


def fail(message: str) -> NoReturn:
    sys.exit("suede: " + message)


def read_text(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def read_json(path: str) -> dict:
    try:
        return json.loads(read_text(path))
    except OSError:
        return {}
    except ValueError as error:
        fail("%s is not valid JSON (%s). Fix it, then run this again." % (path, error))


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")


def deep_merge(base, extra):
    if isinstance(base, dict) and isinstance(extra, dict):
        merged = dict(base)
        for key, value in extra.items():
            merged[key] = deep_merge(base[key], value) if key in base else value
        return merged
    if isinstance(base, list) and isinstance(extra, list):
        return base + [item for item in extra if item not in base]
    return extra


def previous_copy() -> str:
    return LOCK_ROOT + ".old"


def staging_copy() -> str:
    return LOCK_ROOT + ".new"


# The package, and what is installed


def digest_of(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def read_package() -> Package:
    listed = read_json(os.path.join(SOURCE_ROOT, FILE_LIST)) or fail(
        "%s has no %s. Run update from the installed npm package." % (SOURCE_ROOT, FILE_LIST))
    missing = [path for path in listed if not os.path.isfile(os.path.join(SOURCE_ROOT, path))]
    if missing:
        fail("the package at %s is incomplete: %s is missing. Nothing was changed. Install it again with `npm install "
             "-g %s@latest`." % (SOURCE_ROOT, ", ".join(missing), PACKAGE_NAME))
    return Package(read_json(os.path.join(SOURCE_ROOT, "package.json"))["version"],
                   {path: digest_of(os.path.join(SOURCE_ROOT, path)) for path in listed})


def package_digest(package: Package) -> str:
    whole = hashlib.sha256(package.version.encode())
    for path, digest in sorted(package.digests.items()):
        whole.update(("\0%s\0%s" % (path, digest)).encode())
    return whole.hexdigest()


def standing_copy() -> Optional[str]:
    """The locked copy, or the one that a run stopped between its two renames had moved aside."""
    return next((path for path in (LOCK_ROOT, previous_copy()) if os.path.isdir(path)), None)


def locked_from() -> Optional[str]:
    """What the locked copy was made from: `create-suede <version>`, or `<suede-home checkout> at <commit>`."""
    copy = standing_copy()
    path = copy and os.path.join(copy, SOURCE)
    return read_text(path).strip() if path and os.path.isfile(path) else None


def locked_version() -> Optional[str]:
    source = locked_from()
    return source[len(PACKAGE_NAME) + 1:] if source and source.startswith(PACKAGE_NAME + " ") else None


def recorded_checkout() -> Optional[str]:
    """The suede-home checkout that the locked copy was made from, if it was."""
    source = locked_from()
    return source.split(" at ", 1)[0] if source and source.startswith(os.sep) else None


def version_order(version: str) -> tuple:
    """Sorts versions as semver does: a pre-release comes before its release."""
    release, _, pre_release = version.partition("-")
    parts = [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in pre_release.split(".")]
    return [int(part) for part in release.split(".")], not pre_release, parts


def file_digests(root: str) -> Dict[str, str]:
    digests = {}
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in files:
            path = os.path.join(folder, name)
            digests[os.path.relpath(path, root)] = digest_of(path)
    return digests


def differing(ours: Dict[str, str], theirs: Dict[str, str]) -> List[str]:
    return sorted(path for path in set(ours) | set(theirs) if ours.get(path) != theirs.get(path))


# The managed settings, which may also hold an administrator's rules


def suede_rules(copy: str) -> dict:
    return read_json(os.path.join(copy, SUEDE_RULES))


def without(rules, suedes, others):
    """`rules` less what `suedes` put there. What `others` has as well stays, with the value it has there; None when
    nothing is left."""
    if isinstance(rules, dict) and isinstance(suedes, dict):
        left = {key: without(value, suedes[key], others.get(key) if isinstance(others, dict) else None)
                if key in suedes else value for key, value in rules.items()}
        return {key: value for key, value in left.items() if key not in suedes or value is not None} or None
    if isinstance(rules, list) and isinstance(suedes, list):
        shared = others if isinstance(others, list) else []
        return [item for item in rules if item not in suedes or item in shared] or None
    return others if rules == suedes else rules


def starts_guard(entry: dict) -> bool:
    return any(GUARD_HOOK in (hook.get("args") or []) for hook in entry.get("hooks") or [])


def before_tools(rules: dict) -> List[dict]:
    return (rules.get("hooks") or {}).get("PreToolUse") or []


def other_rules() -> dict:
    """The rules in the managed settings that are not Suede's. After a run that was stopped, Suede's may be those of
    either copy. A guard hook is always Suede's, also when the copy it came with was deleted by hand."""
    rules = read_json(MANAGED_SETTINGS)
    for copy in (LOCK_ROOT, previous_copy()):
        rules = without(rules, suede_rules(copy), read_json(os.path.join(copy, OTHER_RULES))) or {}
    if any(map(starts_guard, before_tools(rules))):
        rules["hooks"]["PreToolUse"] = [entry for entry in before_tools(rules) if not starts_guard(entry)]
    return rules


def in_any_order(rules):
    if isinstance(rules, dict):
        return {key: in_any_order(value) for key, value in rules.items()}
    if isinstance(rules, list):
        return sorted(json.dumps(in_any_order(item), sort_keys=True) for item in rules)
    return rules


def rules_are_current(suedes: dict) -> bool:
    return in_any_order(read_json(MANAGED_SETTINGS)) == in_any_order(deep_merge(other_rules(), suedes))


def give_to_root(path: str, mode: int) -> None:
    if not lib.ROOT:
        os.chown(path, 0, 0)
    os.chmod(path, mode)


def write_managed_settings(rules: dict) -> None:
    """Replaces the file by a rename, so that Claude Code reads the old rules or the new ones, never half a file."""
    staged = MANAGED_SETTINGS + ".new"
    write_json(staged, rules)
    give_to_root(staged, 0o644)
    with open(staged) as handle:
        os.fsync(handle.fileno())
    os.replace(staged, MANAGED_SETTINGS)


# What `update` finds to do


def lock_changes(package: Package) -> List[str]:
    if not standing_copy():
        return [LOCK_ROOT + " (new)", MANAGED_SETTINGS]
    changed = []
    if os.path.isdir(previous_copy()):
        changed.append("an update that was stopped half-way")
    if os.path.isdir(LOCK_ROOT):
        installed = file_digests(LOCK_ROOT)
        changed += differing(package.digests, {path: digest for path, digest in installed.items()
                                               if path not in (SOURCE, OTHER_RULES)})
        if locked_version() != package.version:
            changed.append(SOURCE)
    changes = ["%s: %s" % (LOCK_ROOT, path) for path in changed]
    if not rules_are_current(suede_rules(SOURCE_ROOT)):
        changes.append(MANAGED_SETTINGS)
    return changes


def memory_block(source: str) -> str:
    return "%s\n%s\n%s" % (MEMORY_BEGIN, read_text(os.path.join(source, "machine", "user-claude.md")).strip(),
                           MEMORY_END)


def user_memory() -> str:
    return read_text(USER_MEMORY) if os.path.isfile(USER_MEMORY) else ""


def merged_user_settings(source: str) -> dict:
    return deep_merge(read_json(USER_SETTINGS), read_json(os.path.join(source, "machine", "settings.user.json")))


def marketplace_is_ours() -> bool:
    known = read_json(KNOWN_MARKETPLACES).get(MARKETPLACE) or {}
    return (known.get("source") or {}).get("path") == LOCK_ROOT


def installed_plugin_path() -> Optional[str]:
    """Sessions run the plugin from Claude Code's cached copy, which only `suede install` refreshes."""
    entries = (read_json(INSTALLED_PLUGINS).get("plugins") or {}).get(PLUGIN) or []
    return entries[0].get("installPath") if entries else None


def plugin_changes(shipped: Dict[str, str]) -> List[str]:
    """The plugin's files that differ between those `shipped` and the installed copy, in which Claude Code may leave
    notes of its own, such as `.orphaned_at`."""
    installed = installed_plugin_path()
    if not installed or not marketplace_is_ours():
        return ["(new)"]
    ours = {path[len("plugin/"):]: digest for path, digest in shipped.items() if path.startswith("plugin/")}
    theirs = file_digests(installed)
    return differing(ours, {path: digest for path, digest in theirs.items() if path in ours or path[0] != "."})


def install_changes(package: Package) -> List[str]:
    changes = []
    if merged_user_settings(SOURCE_ROOT) != read_json(USER_SETTINGS):
        changes.append(USER_SETTINGS)
    if memory_block(SOURCE_ROOT) not in user_memory():
        changes.append(USER_MEMORY)
    return changes + ["the plugin %s: %s" % (PLUGIN, path) for path in plugin_changes(package.digests)]


# The commands


def refuse_in_a_claude_session(command: str) -> None:
    if not lib.ROOT and (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDECODE")):
        fail("`suede %s` replaces the guard on Claude, so Claude cannot run it. Nothing was changed. Ask the person to "
             "run `suede update` in their own terminal." % command)


def refuse_a_copy_from_a_checkout() -> None:
    if standing_copy() and not locked_version():
        fail("%s was not locked from the npm package but from %s. This package leaves it alone: nothing was changed."
             % (standing_copy(), locked_from() or "a suede-home checkout"))


def refuse_outside_the_locked_copy(command: str) -> None:
    if SOURCE_ROOT != LOCK_ROOT:
        fail("%s works only from the locked copy: run `%s/bin/suede %s`" % (command, LOCK_ROOT, command))


def check_guard() -> None:
    """Runs the package's guard on a command it must refuse and on one it must allow."""
    for command, refuses in (("git push --force origin main", True), ("ls", False)):
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": SOURCE_ROOT}
        proc = subprocess.run([PYTHON, "-B", os.path.join(SOURCE_ROOT, "plugin", "scripts", "hook.py"), "guard"],
                              input=json.dumps(event), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True)
        # Python itself also exits 2, when it cannot open the script.
        refused = proc.returncode == 2 and "Blocked by Suede guard: " in proc.stdout
        if not (refused if refuses else proc.returncode == 0):
            fail("the new guard did not %s `%s`, so nothing was replaced. It exited %d and said:\n%s"
                 % ("refuse" if refuses else "allow", command, proc.returncode, lib.tail(proc.stdout)))


def lock_command(digest: str) -> List[str]:
    suede = [PYTHON, os.path.join(SOURCE_ROOT, "bin", "suede")]
    return (suede + ["--root", lib.ROOT] if lib.ROOT else ["sudo"] + suede) + ["lock", "--digest", digest]


def cmd_update(args) -> None:
    if SOURCE_ROOT == LOCK_ROOT:
        fail("update is a command of the npm package: `npm install -g %s@latest`, then `suede update`." % PACKAGE_NAME)
    if os.geteuid() == 0 and not lib.ROOT:
        fail("run update as yourself, without sudo; it asks for your password when it needs it")
    refuse_a_copy_from_a_checkout()
    package, installed = read_package(), locked_version()
    if installed and version_order(package.version) < version_order(installed) and not args.allow_older:
        fail("this package is %s %s, older than the installed %s. Nothing was changed. Get the newest with `npm install "
             "-g %s@latest`, or go back on purpose with `suede update --allow-older`."
             % (PACKAGE_NAME, package.version, installed, PACKAGE_NAME))
    to_lock, to_install = lock_changes(package), install_changes(package)
    print("installed: %s\nnew:       %s" % (installed or "nothing yet", package.version))
    if not to_lock and not to_install:
        print("nothing to do")
        return
    print("will change:\n" + "\n".join("  " + change for change in to_lock + to_install), flush=True)
    if to_lock:
        check_guard()
        if not lib.ROOT:
            print("Your password is needed once, to replace the root-owned files.", flush=True)
        if subprocess.call(lock_command(package_digest(package))) != 0:
            fail("the lock step did not finish. Run `suede update` again.")
    if to_install and subprocess.call([os.path.join(LOCK_ROOT, "bin", "suede"), "install"]) != 0:
        sys.exit(1)
    print("Suede %s is in place. `suede doctor` checks it." % package.version)


def stage(package: Package) -> None:
    """Fills the staging folder, which only root can open until it is in place."""
    staging = staging_copy()
    remove(staging)
    os.makedirs(os.path.dirname(staging), exist_ok=True)
    os.mkdir(staging, 0o700)
    for path in package.digests:
        os.makedirs(os.path.dirname(os.path.join(staging, path)), exist_ok=True)
        shutil.copyfile(os.path.join(SOURCE_ROOT, path), os.path.join(staging, path))


def finish_staging(package: Package) -> None:
    staging = staging_copy()
    os.symlink(os.path.join("plugin", "scripts"), os.path.join(staging, "scripts"))
    with open(os.path.join(staging, SOURCE), "w") as handle:
        handle.write("%s %s\n" % (PACKAGE_NAME, package.version))
    write_json(os.path.join(staging, OTHER_RULES), other_rules())
    for folder, _dirs, files in os.walk(staging, topdown=False):
        for name in files:
            path = os.path.join(folder, name)
            give_to_root(path, 0o755 if os.path.relpath(path, staging) in EXECUTABLE else 0o644)
        give_to_root(folder, 0o755)


def remove(folder: str) -> None:
    if os.path.lexists(folder):
        shutil.rmtree(folder)


def settle() -> None:
    """Ends a swap, whether this run made it or an earlier one was stopped in it: a copy is in place, the managed
    settings hold its rules, and only then does the copy before it go."""
    if not os.path.isdir(LOCK_ROOT):
        if not os.path.isdir(previous_copy()):
            return
        os.rename(previous_copy(), LOCK_ROOT)
    if not rules_are_current(suede_rules(LOCK_ROOT)):
        write_managed_settings(deep_merge(other_rules(), suede_rules(LOCK_ROOT)))
    remove(previous_copy())


def cmd_lock(args) -> None:
    if SOURCE_ROOT == LOCK_ROOT or not args.digest:
        fail("lock is a step of `suede update`, which says first what will change. Run that.")
    if os.geteuid() != 0 and not lib.ROOT:
        fail("lock writes root-owned files; `suede update` runs it with sudo")
    refuse_a_copy_from_a_checkout()
    settle()
    package = read_package()
    stage(package)
    staged = Package(package.version, file_digests(staging_copy()))
    if package_digest(staged) != args.digest:
        remove(staging_copy())
        fail("the package at %s changed after `suede update` showed what it would do. Nothing was replaced. Run it "
             "again." % SOURCE_ROOT)
    finish_staging(package)
    if os.path.isdir(LOCK_ROOT):
        os.rename(LOCK_ROOT, previous_copy())
    os.rename(staging_copy(), LOCK_ROOT)
    settle()


def run_claude_plugin(*args: str) -> None:
    code, output = lib.run(["claude", "plugin"] + list(args))
    if code == 0:
        return
    if not shutil.which("claude"):
        reason = "`claude` is not on your PATH. Install Claude Code"
    else:
        reason = "`claude plugin %s` said:\n%s\nFix that" % (" ".join(args), lib.tail(output))
    fail("the plugin step failed: %s, then run `suede update` again. The steps before it stand." % reason)


def install_plugin() -> None:
    run_claude_plugin(*(["marketplace", "update", MARKETPLACE] if marketplace_is_ours()
                        else ["marketplace", "add", LOCK_ROOT]))
    if installed_plugin_path():
        run_claude_plugin("uninstall", PLUGIN, "--scope", "user", "--keep-data")
    run_claude_plugin("install", PLUGIN, "--scope", "user")


def cmd_install(_args) -> None:
    refuse_outside_the_locked_copy("install")
    current, merged = read_json(USER_SETTINGS), merged_user_settings(LOCK_ROOT)
    if merged != current:
        if current:
            shutil.copy(USER_SETTINGS, "%s.before-suede-%d" % (USER_SETTINGS, int(time.time())))
        write_json(USER_SETTINGS, merged)
    block, memory = memory_block(LOCK_ROOT), user_memory()
    if block not in memory:
        if MEMORY_BEGIN in memory and MEMORY_END in memory:
            memory = memory[:memory.index(MEMORY_BEGIN)] + block + memory[memory.index(MEMORY_END) + len(MEMORY_END):]
        else:
            memory = (memory.rstrip() + "\n\n" if memory.strip() else "") + block + "\n"
        with open(USER_MEMORY, "w") as handle:
            handle.write(memory)
    install_plugin()
    os.makedirs(os.path.join(lib.STATE_DIR, "ledger"), exist_ok=True)
    print("user settings, user memory, and the plugin %s are installed from %s" % (PLUGIN, LOCK_ROOT))


def doctor_checks() -> List[Tuple[str, bool]]:
    managed, user = read_json(MANAGED_SETTINGS), read_json(USER_SETTINGS)
    listed = lib.run(["claude", "plugin", "list"])[1].split()
    checks_run = [
        ("safety floor locked (managed settings present)", bool((managed.get("sandbox") or {}).get("enabled"))),
        ("one guard hook in the managed settings", sum(map(starts_guard, before_tools(managed))) == 1),
        ("managed settings hold the locked copy's rules", rules_are_current(suede_rules(LOCK_ROOT))),
        ("auto mode is the default", user.get("permissions", {}).get("defaultMode") == "auto"),
        ("%s installed" % PLUGIN, listed.count(PLUGIN) == 1),
        ("installed plugin matches the locked copy", not plugin_changes(file_digests(LOCK_ROOT))),
        ("gitleaks installed (secret scanning)", shutil.which("gitleaks") is not None),
    ]
    if not lib.ROOT:
        checks_run.append(("gh authenticated", lib.run(["gh", "auth", "status"])[0] == 0))
    return checks_run


def cmd_doctor(_args) -> None:
    refuse_outside_the_locked_copy("doctor")
    print("locked from %s" % locked_from())
    checks_run = doctor_checks()
    for label, ok in checks_run:
        print("%s %s" % ("ok  " if ok else "FAIL", label))
    if lib.ROOT:
        print("skip gh authenticated: %s has no sign-in of its own" % lib.ROOT)
    for line in lsp.doctor_lines(INSTALLED_PLUGINS, USER_SETTINGS):
        print(line)
    if not all(ok for _label, ok in checks_run):
        sys.exit(1)
