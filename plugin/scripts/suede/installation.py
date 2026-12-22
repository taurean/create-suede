"""Suede on this machine: the root-owned copy that guards every session, the managed settings that start its guard, and
the user settings, memory and plugin. `suede setup` makes all of it from the npm package, with `@home` and its backup,
and `suede update` keeps it current."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, NamedTuple, NoReturn, Optional

from . import answers, backup, home, host, host_choice, host_types, identity, lib, lsp, tangled, \
    tangled_login
from .lib import read_json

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
# What a Suede that was locked from a suede-home checkout installed itself as.
OLD_MARKETPLACE = "suede-home"
OLD_PLUGIN = "suede@" + OLD_MARKETPLACE
MEMORY_BEGIN, MEMORY_END = "<!-- suede:begin -->", "<!-- suede:end -->"
FILE_LIST = os.path.join("dist", "suede-files.json")
SUEDE_RULES = os.path.join("machine", "managed-settings.json")
# In the locked copy: the managed settings as they are without Suede's rules.
OTHER_RULES = "managed-settings.others.json"
SOURCE = "SOURCE"
FROM_A_CHECKOUT = re.compile(r".+ at [0-9a-f]{7,40}( .*)?")
# What managed-settings.json calls, whichever folder stands in for the disk.
GUARD_HOOK = lib.LOCKED_COPY + "/scripts/hook.py"
ESCAPE = "\x1b"
COMMITS_UNSIGNED = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")
POLICY_HELPER = "plugin/scripts/policy-helper"
EXECUTABLE = ("bin/suede", "plugin/scripts/hook.py", POLICY_HELPER)
INSTALL_CLAUDE = "`curl -fsSL https://claude.ai/install.sh | bash`"

SOURCE_ROOT = lib.SOURCE_ROOT


class Package(NamedTuple):
    version: str
    digests: Dict[str, str]


def fail(message: str) -> NoReturn:
    sys.exit("suede: " + message)


def read_text(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(lib.json_text(data))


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


# The user settings, which the person changes too


def shipped_user_settings(source: str, sign_commits: bool) -> dict:
    settings = read_json(os.path.join(source, "machine", "settings.user.json"))
    if sign_commits:
        settings["env"] = {name: value for name, value in settings["env"].items() if name not in COMMITS_UNSIGNED}
    return settings


def overlap(ours, theirs):
    """What both hold, or None."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        shared = {key: overlap(value, theirs.get(key)) for key, value in ours.items()}
        return {key: value for key, value in shared.items() if value is not None} or None
    if isinstance(ours, list) and isinstance(theirs, list):
        return [item for item in ours if item in theirs] or None
    return ours if ours == theirs else None


def brought_up_to_date(current, before, own, ships):
    """`current` settings with what Suede `ships` now in place of what it shipped `before`. What the person changed or
    removed since stays so, as does what was already their `own` when Suede came with the same. None stands for a
    setting that is not there."""
    if ships == before:
        return current
    kinds = [value for value in (current, before, ships) if value is not None]
    if all(isinstance(value, dict) for value in kinds):
        current, before, own, ships = current or {}, before or {}, own or {}, ships or {}
        settings = {key: brought_up_to_date(current.get(key), before.get(key), own.get(key), ships.get(key))
                    for key in list(current) + [key for key in ships if key not in current]}
        return {key: value for key, value in settings.items() if value is not None} or None
    if all(isinstance(value, list) for value in kinds):
        current, before, own, ships = current or [], before or [], own or [], ships or []
        return ([item for item in current if item not in before or item in ships or item in own]
                + [item for item in ships if item not in before and item not in current]) or None
    if before is not None and current != before:
        return current
    return own if ships is None else ships


def settings_record() -> str:
    """What Suede last shipped of the user settings, and which of that the person had already."""
    return os.path.join(lib.STATE_DIR, "user-settings.json")


def new_user_settings(source: str, sign_commits: bool) -> dict:
    """The mark that Suede acts in Claude's sessions comes back when it was changed or removed, because the guard lets
    no session without it run `suede`."""
    record = read_json(settings_record())
    settings = brought_up_to_date(read_json(USER_SETTINGS), record.get("shipped"), record.get("own"),
                                  shipped_user_settings(source, sign_commits)) or {}
    return deep_merge(settings, {"env": {identity.SWITCH: identity.SUEDE}})


def write_user_settings(source: str, sign_commits: bool) -> None:
    current, record = read_json(USER_SETTINGS), read_json(settings_record())
    settings, ships = new_user_settings(source, sign_commits), shipped_user_settings(source, sign_commits)
    if settings != current:
        if current:
            shutil.copy(USER_SETTINGS, "%s.before-suede-%d" % (USER_SETTINGS, int(time.time())))
        lib.replace_file(USER_SETTINGS, lib.json_text(settings))
    added = without(ships, record.get("shipped"), {})
    own = deep_merge(overlap(record.get("own"), ships) or {}, overlap(added, current) or {})
    lib.replace_file(settings_record(), lib.json_text({"shipped": ships, "own": own}))


# What `setup` and `update` find to do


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
    return "%s\n%s\n%s" % (MEMORY_BEGIN, home.memory(source), MEMORY_END)


def user_memory() -> str:
    return lib.read_if_there(USER_MEMORY) or ""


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


def old_plugin_is_installed() -> bool:
    return OLD_PLUGIN in (read_json(INSTALLED_PLUGINS).get("plugins") or {})


def without_old_plugin(settings: dict) -> dict:
    kept = dict(settings)
    for section, old in (("enabledPlugins", OLD_PLUGIN), ("extraKnownMarketplaces", OLD_MARKETPLACE)):
        if old in settings.get(section, {}):
            kept[section] = {name: value for name, value in settings[section].items() if name != old}
    return kept


def old_plugin_is_left() -> bool:
    settings = read_json(USER_SETTINGS)
    return (old_plugin_is_installed() or OLD_MARKETPLACE in read_json(KNOWN_MARKETPLACES)
            or without_old_plugin(settings) != settings)


def install_changes(package: Package, sign_commits: bool) -> List[str]:
    changes = []
    if new_user_settings(SOURCE_ROOT, sign_commits) != read_json(USER_SETTINGS):
        changes.append(USER_SETTINGS)
    if memory_block(SOURCE_ROOT) not in user_memory():
        changes.append(USER_MEMORY)
    changes += ["the plugin %s: %s" % (PLUGIN, path) for path in plugin_changes(package.digests)]
    return changes + (["the plugin %s: (removed)" % OLD_PLUGIN] if old_plugin_is_left() else [])


# The commands


def refuse_in_a_claude_session(command: str) -> None:
    if lib.in_claude_session():
        fail("`suede %s` replaces the guard on Claude, so Claude cannot run it. Nothing was changed. Ask the person to "
             "run `suede %s` in their own terminal." % (command, "update" if command == "lock" else command))


def refuse_a_copy_of_unknown_origin() -> None:
    """The rules that such a copy put in the managed settings are unknown too, so `settle` could drop its guard."""
    if standing_copy() and not locked_version() and not FROM_A_CHECKOUT.fullmatch(locked_from() or ""):
        fail("%s does not say that it came from this package or from a suede-home checkout: its %s file %s. This package "
             "leaves it alone: nothing was changed." % (standing_copy(), SOURCE, "says `%s`" % locked_from()
                                                        if locked_from() else "is missing or empty"))


def refuse_a_suede_home_checkout() -> None:
    if home.is_suede_home_checkout():
        fail("%s is a suede-home checkout, which this package leaves alone. Nothing was changed. Move the checkout to "
             "another folder, keep your own files in %s, then run this again." % (lib.AT_HOME, lib.shown(lib.AT_HOME)))
    if os.path.lexists(lib.AT_HOME) and not home.exists():
        fail("%s is not a folder. Nothing was changed. Move it away, then run this again." % lib.AT_HOME)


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


def helper_answers(copy: str) -> bool:
    """Whether the policy helper in `copy` answers as it must outside rogue mode. When it does not, no Claude starts."""
    code, said, _errors = lib.read([os.path.join(copy, POLICY_HELPER)], timeout=10)
    return code == 0 and said.strip() == "{}"


# Takes Suede's helper out of the managed settings and leaves every rule in them, an administrator's too.
DROP_HELPER = ("import json,os,sys;p=sys.argv[1];r=json.load(open(p));r.pop('policyHelper',None);"
               "json.dump(r,open(p+'.new','w'),indent=2);os.replace(p+'.new',p)")


def drop_helper_command() -> str:
    return "%s%s -c \"%s\" '%s'" % ("" if lib.ROOT else "sudo ", PYTHON, DROP_HELPER, MANAGED_SETTINGS)


def way_back(installed: Optional[str]) -> str:
    if installed:
        return ("If Claude does not start after this, go back without it: npm install -g %s@%s && suede update "
                "--allow-older" % (PACKAGE_NAME, installed))
    return ("If Claude does not start after this, take Suede's helper out of the managed settings without it. Every "
            "rule in them stays:\n  %s" % drop_helper_command())


def lock_command(digest: str) -> List[str]:
    suede = [PYTHON, os.path.join(SOURCE_ROOT, "bin", "suede")]
    return (suede + ["--root", lib.ROOT] if lib.ROOT else ["sudo"] + suede) + ["lock", "--digest", digest]


class Work(NamedTuple):
    """What there is to do, as a list of what will change for each step."""
    lock: List[str]
    install: List[str]
    home: Dict[str, str]
    briefs: bool
    backup: List[str]


def find_work(package: Package, chosen: dict, setting_up: bool) -> Work:
    return Work(lock_changes(package), install_changes(package, chosen["sign_commits"]),
                home.changes(SOURCE_ROOT, setting_up), home.needs_briefs(setting_up),
                backup_changes(chosen) if chosen.get("backup") else [])


def backup_changes(chosen: dict) -> List[str]:
    try:
        return backup.pending(chosen) if home.exists() else ["(new)"]
    except backup.Problem as problem:
        return [str(problem)]


def package_to_apply(command: str, allow_older: bool = False) -> Package:
    """The npm package that this runs from, once nothing speaks against putting it in place."""
    if SOURCE_ROOT == LOCK_ROOT:
        fail("%s is a command of the npm package: `npm install -g %s@latest`, then `suede %s`."
             % (command, PACKAGE_NAME, command))
    if os.geteuid() == 0 and not lib.ROOT:
        fail("run %s as yourself, without sudo; it asks for your password when it needs it" % command)
    refuse_a_copy_of_unknown_origin()
    refuse_a_suede_home_checkout()
    package, installed = read_package(), locked_version()
    if installed and version_order(package.version) < version_order(installed) and not allow_older:
        fail("this package is %s %s, older than the installed %s. Nothing was changed. Get the newest with `npm install "
             "-g %s@latest`, or go back on purpose with `suede update --allow-older`."
             % (PACKAGE_NAME, package.version, installed, PACKAGE_NAME))
    return package


def put_in_place(package: Package, work: Work, chosen: dict) -> None:
    """Does the work, step by step, and says so after each. A run that is stopped in here is finished by the next."""
    installed = locked_version()
    if work.lock:
        check_guard()
        if not lib.ROOT:
            print("Your password is needed once, so that Claude cannot change the guard.", flush=True)
        if subprocess.call(lock_command(package_digest(package))) != 0:
            fail("the lock step did not finish. Run `suede update` again.")
        print(way_back(installed), flush=True)
    if work.install and subprocess.call([os.path.join(LOCK_ROOT, "bin", "suede"), "install"]) != 0:
        sys.exit(1)
    if work.home or work.briefs:
        done = "Updated" if home.exists() else "Made"
        home.write(work.home, work.briefs)
        print("\u2713 %s %s" % (done, lib.shown(lib.AT_HOME)))
        for name in work.home:
            if name.startswith("suede.edited"):
                print("You had changed suede.md, which Suede replaces. Your version is now %s: move your changes to "
                      "CLAUDE.md, which Suede never replaces." % lib.shown(home.path_of(name)))
    chosen["finished"] = True
    if chosen != answers.read():
        answers.write(chosen)
    if chosen["backup"]:
        back_up(chosen)


def back_up(chosen: dict) -> None:
    """A backup that cannot be made says why, and stops nothing."""
    try:
        saved = backup.save(chosen, SOURCE_ROOT, answers.write)
    except backup.Problem as problem:
        print("\u2717 Not backed up: %s.\n  Everything else is in place, and the next `suede update` tries the backup "
              "again." % problem)
        return
    if saved.where:
        print("\u2713 Backed up to %s (private)" % saved.where)
    if saved.held_back:
        print("Held back from the backup, which only this Mac has now:\n" + "\n".join(
            "  %s: %s" % item for item in sorted(saved.held_back.items())))


def cmd_update(args) -> None:
    package = package_to_apply("update", args.allow_older)
    chosen, installed = answers.read(), locked_version()
    if not chosen:
        fail("Suede is not set up in %s. Run `suede --root %s setup` to set it up." % (lib.ROOT, lib.ROOT) if lib.ROOT
             else "Suede is not set up on this machine. Run `suede setup` to set it up.")
    if chosen["finished"] and not home.exists():
        fail("%s is gone. Nothing was changed. Put it back, or run `suede setup` to make a new one." % lib.AT_HOME)
    work = find_work(package, chosen, setting_up=not chosen["finished"])
    print("installed: %s\nnew:       %s" % (installed or locked_from() or "nothing yet", package.version))
    if not any(work) and chosen["finished"]:
        print("nothing to do")
        return
    at_home = list(work.home) + (["briefs/"] if work.briefs else [])
    changes = (work.lock + work.install + ["%s: %s" % (lib.shown(lib.AT_HOME), name) for name in at_home]
               + ["the backup: " + change for change in work.backup])
    if changes:
        print("will change:\n" + "\n".join("  " + change for change in changes), flush=True)
    put_in_place(package, work, chosen)
    print("Suede %s is in place. `suede doctor` checks it." % package.version)


def refuse_what_setup_cannot_use() -> None:
    if not lib.ROOT and sys.platform != "darwin":
        fail("Suede guards Claude Code on macOS only, and this is not a Mac. Nothing was changed.")
    if not shutil.which("claude"):
        fail("Claude Code is not installed: there is no `claude` on your PATH. Nothing was changed. Install it with "
             "%s, then run `suede setup` again." % INSTALL_CLAUDE)


def choices(saved: dict, args) -> dict:
    """The saved answers with those that the flags give. `backup` is missing while nobody has answered it."""
    chosen = {"sign_commits": False, "finished": False, **saved}
    if args.sign_commits:
        chosen["sign_commits"] = True
    if args.no_backup:
        chosen["backup"] = False
    elif args.backup is not None:
        chosen["backup"] = True
        name = args.backup or saved.get("repository_name") or backup.DEFAULT_NAME
        if not backup.NAME.fullmatch(name):
            fail("%s cannot be the name of a GitHub repository. Use letters, digits, `.`, `-` and `_`, without an "
                 "account name before it. Nothing was changed." % name)
        if name != saved.get("repository_name"):
            chosen["repository_name"] = name
            chosen.pop("repository", None)
    return chosen


def signs_commits() -> bool:
    code, output, _errors = lib.read(["git", "config", "--global", "--type=bool", "--get", "commit.gpgsign"])
    return code == 0 and output.strip() == "true"


def setup_plan(work: Work) -> List[str]:
    at_home, plan = lib.shown(lib.AT_HOME), []
    if work.lock:
        plan.append((LOCK_ROOT, "the guard on Claude, owned by the system"))
    if work.install:
        plan.append(("Claude Code", "Suede's plugin and settings; auto mode becomes the default"))
    if old_plugin_is_left():
        plan.append(("", "%s in place of %s, which is removed" % (PLUGIN, OLD_PLUGIN)))
    if work.home or work.briefs:
        plan.append((at_home, "your briefs, projects and instructions"))
    if "CLAUDE.md" in work.home and os.path.exists(home.path_of("CLAUDE.md")):
        plan.append(("", "the line `%s` in your CLAUDE.md there; the rest of it stays" % home.IMPORT_LINE))
    if work.backup:
        plan.append(("GitHub", "a backup of @home, in a private repository"))
    width = max((len(where) for where, _ in plan), default=0)
    return ["%-*s    %s" % (width, where, what) for where, what in plan]


def ask_for_a_backup() -> bool:
    if not sys.stdin.isatty():
        fail("setup asks whether to back up @home to a private GitHub repository, and there is no terminal to ask in. "
             "Nothing was changed. Answer with `suede setup --backup` or `suede setup --no-backup`.")
    try:
        answer = input("Back up @home to a private GitHub repository? (y/N) ")
    except (KeyboardInterrupt, EOFError):
        print()
        answer = ESCAPE
    if ESCAPE in answer:
        print("Cancelled. Nothing changed.")
        sys.exit(1)
    return answer.strip().lower() in ("y", "yes")


def check_repository(chosen: dict) -> None:
    try:
        backup.check_repository(chosen)
    except backup.NameTaken as taken:
        fail("%s\nNothing was changed." % taken)


def cmd_setup(args) -> None:
    package = package_to_apply("setup")
    refuse_what_setup_cannot_use()
    on_tangled = tangled_login.asked_for(args)
    saved = answers.read()
    chosen = choices(saved, args)
    if chosen.get("backup") and (args.backup is not None or not chosen["finished"] or not home.exists()):
        check_repository(chosen)
    work = find_work(package, chosen, setting_up=True)
    if chosen == saved and chosen["finished"] and not any(work):
        if on_tangled:
            tangled_login.log_in(on_tangled)
        else:
            print("Suede is already set up.")
        return
    plan = setup_plan(work)
    if plan:
        print("Suede will add to this Mac:\n" + "\n".join("  " + line for line in plan))
    if not chosen["sign_commits"] and work.install and signs_commits():
        print("Claude's commits will not be signed, though your git signs yours. Your own stay signed. `suede setup "
              "--sign-commits` has Claude's signed too.")
    sys.stdout.flush()
    if "backup" not in chosen:
        chosen["backup"] = ask_for_a_backup()
        chosen["repository_name"] = backup.DEFAULT_NAME
        if chosen["backup"]:
            check_repository(chosen)
    chosen["finished"] = False
    answers.write(chosen)
    put_in_place(package, work, chosen)
    if not chosen["backup"]:
        print("@home is not backed up. `suede setup --backup` adds that later." if not chosen.get("repository") else
              "The backup is off. What is on GitHub stays there; `suede setup --backup` goes on with it.")
    if on_tangled:
        tangled_login.log_in(on_tangled)
    print("Next: cd %s && claude" % lib.shown(lib.AT_HOME))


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
        fail("lock is a step of `suede setup` and `suede update`, which say first what will change. Run `suede "
             "update`.")
    if os.geteuid() != 0 and not lib.ROOT:
        fail("lock writes root-owned files; `suede update` runs it with sudo")
    refuse_a_copy_of_unknown_origin()
    settle()
    package = read_package()
    stage(package)
    staged = Package(package.version, file_digests(staging_copy()))
    if package_digest(staged) != args.digest:
        remove(staging_copy())
        fail("the package at %s changed after `suede update` showed what it would do. Nothing was replaced. Run it "
             "again." % SOURCE_ROOT)
    finish_staging(package)
    if "policyHelper" in suede_rules(staging_copy()) and not helper_answers(staging_copy()):
        remove(staging_copy())
        fail("the new policy helper did not answer `{}`, and Claude would not start with it. Nothing was replaced.")
    if os.path.isdir(LOCK_ROOT):
        os.rename(LOCK_ROOT, previous_copy())
    os.rename(staging_copy(), LOCK_ROOT)
    settle()
    print("\u2713 Locked the guard", flush=True)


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


def remove_old_plugin() -> None:
    """`claude` refuses to remove a marketplace that it no longer knows, also when the user settings still name it."""
    if old_plugin_is_installed():
        run_claude_plugin("uninstall", OLD_PLUGIN, "--scope", "user", "--keep-data")
    if OLD_MARKETPLACE in read_json(KNOWN_MARKETPLACES):
        run_claude_plugin("marketplace", "remove", OLD_MARKETPLACE)
    settings = read_json(USER_SETTINGS)
    if without_old_plugin(settings) != settings:
        lib.replace_file(USER_SETTINGS, lib.json_text(without_old_plugin(settings)))


def cmd_install(_args) -> None:
    refuse_outside_the_locked_copy("install")
    write_user_settings(LOCK_ROOT, answers.read().get("sign_commits", False))
    block, memory = memory_block(LOCK_ROOT), user_memory()
    if block not in memory:
        if MEMORY_BEGIN in memory and MEMORY_END in memory:
            memory = memory[:memory.index(MEMORY_BEGIN)] + block + memory[memory.index(MEMORY_END) + len(MEMORY_END):]
        else:
            memory = (memory.rstrip() + "\n\n" if memory.strip() else "") + block + "\n"
        lib.replace_file(USER_MEMORY, memory)
    install_plugin()
    remove_old_plugin()
    os.makedirs(os.path.join(lib.STATE_DIR, "ledger"), exist_ok=True)
    print("\u2713 Installed the plugin and settings", flush=True)


class Check(NamedTuple):
    state: str  # "ok", "note", or "FAIL", which alone fails `suede doctor`
    label: str
    advice: str = ""


def checked(label: str, passes: bool, clears_it: str) -> Check:
    return Check("ok", label) if passes else Check("FAIL", label, clears_it)


def default_mode_check(repair: str) -> Check:
    """Suede leaves a mode that the person chose after it had set auto mode, so only one that it never set can fail."""
    if read_json(USER_SETTINGS).get("permissions", {}).get("defaultMode") == "auto":
        return Check("ok", "auto mode is the default")
    if "defaultMode" in (read_json(settings_record()).get("shipped") or {}).get("permissions", {}):
        return Check("note", "auto mode is not the default", "`defaultMode` was changed in %s, and Suede leaves it so"
                     % lib.shown(USER_SETTINGS))
    return Check("FAIL", "auto mode is the default", repair)


def plugin_check(changes: List[str], repair: str) -> Check:
    listed = lib.read(["claude", "plugin", "list"])[1].split().count(PLUGIN)
    if not shutil.which("claude"):
        repair = "install Claude Code with %s, or put `claude` on your PATH" % INSTALL_CLAUDE
    elif listed > 1:
        repair = ("`claude plugin list` has it %d times: run `claude plugin uninstall %s --scope <scope>` for each "
                  "scope but `user`" % (listed, PLUGIN))
    elif not changes:
        repair = "run `%s install`, which installs it again" % suede_command()
    return checked("%s installed" % PLUGIN, listed == 1, repair)


def suede_command() -> str:
    return "suede --root %s" % lib.ROOT if lib.ROOT else "suede"


def is_on_tangled(checkout: str) -> bool:
    try:
        return os.path.isdir(checkout) and host_choice.is_tangled(checkout)
    except host_types.Failure:  # its suede.json names a host that there is not, as every command there says
        return False


def tangled_checks() -> List[Check]:
    """Neither fails `suede doctor` while no project of the person's is on Tangled."""
    projects = read_json(os.environ.get("SUEDE_PROJECTS") or home.path_of("projects.json"))
    trouble = "FAIL" if any(map(is_on_tangled, projects.values())) else "note"
    installed = shutil.which("tangled") is not None
    advice = tangled_login.sign_in_advice() if installed else "not known without `tangled`"
    return [Check("ok", "tangled installed") if installed else
            Check(trouble, "tangled installed", "run %s" % tangled.INSTALL),
            Check("ok", "Suede signed in to Tangled") if advice is None else
            Check(trouble, "Suede signed in to Tangled", advice)]


def doctor_checks() -> List[Check]:
    managed, plugin_differs = read_json(MANAGED_SETTINGS), plugin_changes(file_digests(LOCK_ROOT))
    repair = "run `%s %s`" % (suede_command(), "update" if answers.read() else "setup")
    checks_run = [
        checked("safety floor locked (managed settings present)", bool((managed.get("sandbox") or {}).get("enabled")),
                repair),
        checked("one guard hook in the managed settings", sum(map(starts_guard, before_tools(managed))) == 1, repair),
        checked("managed settings hold the locked copy's rules", rules_are_current(suede_rules(LOCK_ROOT)), repair),
        checked("Claude's sessions act as Suede",
                read_json(USER_SETTINGS).get("env", {}).get(identity.SWITCH) == identity.SUEDE, repair),
        default_mode_check(repair),
        plugin_check(plugin_differs, repair),
        checked("installed plugin matches the locked copy", not plugin_differs, repair),
        checked("gitleaks installed (secret scanning)", shutil.which("gitleaks") is not None,
                "run `brew install gitleaks`"),
    ] + tangled_checks()
    if "policyHelper" in suede_rules(LOCK_ROOT):
        checks_run.append(checked("the policy helper answers", helper_answers(LOCK_ROOT), repair))
    if old_plugin_is_left():
        checks_run.append(Check("FAIL", "%s removed" % OLD_PLUGIN, repair))
    if not lib.ROOT:
        advice = host.sign_in_advice()
        checks_run.append(checked("gh authenticated", advice is None, advice))
    return checks_run


def cmd_doctor(_args) -> None:
    refuse_outside_the_locked_copy("doctor")
    print("locked from %s" % locked_from())
    checks_run = doctor_checks()
    for check in checks_run:
        print("%-4s %s%s" % (check.state, check.label, ": " + check.advice if check.advice else ""))
    if lib.ROOT:
        print("skip gh authenticated: %s has no sign-in of its own" % lib.ROOT)
    for line in lsp.doctor_lines(INSTALLED_PLUGINS, USER_SETTINGS):
        print(line)
    if any(check.state == "FAIL" for check in checks_run):
        sys.exit(1)
