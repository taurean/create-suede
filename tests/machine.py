"""A scratch machine for the tests of `suede update`: a package, a folder that stands in for the disk, and a stand-in
for `claude`."""
import argparse
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from suede import installation, lib

# Refuses a push, as the real guard does, and names its version.
GUARD = """import json, sys
if "push" in json.load(sys.stdin)["tool_input"]["command"]:
    sys.exit(print("Blocked by Suede guard: %s.", file=sys.stderr) or 2)
"""
CHECK_GUARD = installation.check_guard
HOOK = {"matcher": "Bash|Edit", "hooks": [
    {"type": "command", "command": "/usr/bin/python3", "args": [installation.GUARD_HOOK, "guard"]}]}
RULES = {"permissions": {"deny": ["Read(//diary/**)", "Edit(//usr/local/suede/**)"]}, "sandbox": {"enabled": True},
         "hooks": {"PreToolUse": [HOOK]}}
FILES = {
    ".claude-plugin/marketplace.json": json.dumps({"name": "suede", "plugins": [{"name": "suede"}]}),
    "bin/suede": "#!/usr/bin/python3\n",
    "machine/managed-settings.json": json.dumps(RULES),
    "machine/settings.user.json": json.dumps({"permissions": {"defaultMode": "auto"}}),
    "machine/user-claude.md": "how to write to me\n",
    "plugin/scripts/hook.py": GUARD % "first",
    "plugin/scripts/suede/cli.py": "cli\n",
    "plugin/skills/retro/SKILL.md": "retro\n",
    "plugin/commands/brief.md": "brief\n",
    "policy/tiers.md": "tiers\n",
    "templates/pre-push": "#!/bin/sh\n",
}


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
    with open(os.path.join(root, path), "w") as handle:
        handle.write(text)


def read(*path):
    with open(os.path.join(*path)) as handle:
        return handle.read()


class ScratchMachine(unittest.TestCase):
    """Checking the package's guard starts two processes, so only the tests that are about it do that."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.disk = os.path.join(self.tmp, "disk")
        self.lock = self.disk + "/usr/local/suede"
        self.steps = []
        self.claude_calls = []
        self.claude_fails_at = None
        claude = os.path.join(self.disk, "home", ".claude")
        os.makedirs(claude)
        for module, name, value in (
            (lib, "ROOT", self.disk),
            (installation, "LOCK_ROOT", self.lock),
            (installation, "MANAGED_SETTINGS", self.disk + "/Library/managed-settings.json"),
            (installation, "USER_SETTINGS", os.path.join(claude, "settings.json")),
            (installation, "USER_MEMORY", os.path.join(claude, "CLAUDE.md")),
            (installation, "INSTALLED_PLUGINS", os.path.join(claude, "plugins", "installed_plugins.json")),
            (installation, "KNOWN_MARKETPLACES", os.path.join(claude, "plugins", "known_marketplaces.json")),
            (lib, "run", self.run_program),
            (installation, "check_guard", lambda: None),
            (shutil, "which", lambda name: None if name == self.claude_fails_at else "/bin/" + name),
        ):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.package = self.new_package("0.14.0")

    def new_package(self, version, changes=None):
        """A package folder, as npm unpacks it. `changes` maps a path to its text, or to None for a file that this
        version does not have."""
        folder = os.path.join(self.tmp, "create-suede-" + version)
        shutil.rmtree(folder, ignore_errors=True)
        files = {path: text for path, text in {**FILES, **(changes or {})}.items() if text is not None}
        for path, text in files.items():
            write(folder, path, text)
        write(folder, "package.json", json.dumps({"version": version}))
        write(folder, "dist/suede-files.json", json.dumps(sorted(files)))
        return folder

    def run_program(self, command, **_kwargs):
        """Does what `claude plugin` does to Claude Code's own files, and answers for `gh`."""
        if command[0] != "claude":
            return 0, ""
        words = command[2:]
        if self.claude_fails_at == "claude":
            return 127, "No such file or directory: 'claude'"
        if self.claude_fails_at in words:
            return 1, "the marketplace is on fire"
        self.claude_calls.append(" ".join(words))
        cache = os.path.join(self.disk, "home", ".claude", "plugins", "cache")
        if words[:2] == ["marketplace", "add"]:
            installation.write_json(installation.KNOWN_MARKETPLACES,
                                    {"suede": {"source": {"source": "directory", "path": words[2]}}})
        elif words[0] == "uninstall":
            shutil.rmtree(cache)
            installation.write_json(installation.INSTALLED_PLUGINS, {"plugins": {}})
        elif words[0] == "install":
            source = installation.read_json(installation.KNOWN_MARKETPLACES)["suede"]["source"]["path"]
            shutil.copytree(os.path.join(source, "plugin"), cache)
            installation.write_json(installation.INSTALLED_PLUGINS, {"plugins": {words[1]: [{"installPath": cache}]}})
        installed = installation.read_json(installation.INSTALLED_PLUGINS).get("plugins") or {}
        return 0, "\n".join("  > %s\n    enabled" % name for name in installed)

    def running_from(self, folder):
        return mock.patch.object(installation, "SOURCE_ROOT", folder)

    def lock_step(self, digest):
        with self.running_from(self.package):
            installation.cmd_lock(argparse.Namespace(digest=digest))

    def start(self, command):
        """Stands in for `subprocess.call`: runs the step in this process, from the folder of the program in it."""
        self.steps.append("lock" if "lock" in command else command[-1])
        try:
            if "lock" in command:
                self.lock_step(command[command.index("--digest") + 1])
            else:
                with self.running_from(self.lock):
                    installation.cmd_install(None)
        except SystemExit as stopped:
            print(stopped.code)
            return 1
        return 0

    def update(self, package=None, allow_older=False):
        """Everything that `update` and the steps it started said. `self.steps` then names those steps."""
        self.package = package or self.package
        self.steps = []
        said = io.StringIO()
        with self.running_from(self.package), contextlib.redirect_stdout(said), \
                mock.patch.object(installation.subprocess, "call", self.start):
            try:
                installation.cmd_update(argparse.Namespace(allow_older=allow_older))
            except SystemExit as stopped:
                print(stopped.code)
        return said.getvalue()

    def doctor(self):
        """The checks of `suede doctor` that fail."""
        with self.running_from(self.lock):
            return [label for label, ok in installation.doctor_checks() if not ok]

    def managed(self):
        return installation.read_json(installation.MANAGED_SETTINGS)

    def guard_hooks(self):
        return [hook for entry in (self.managed().get("hooks") or {}).get("PreToolUse", [])
                for hook in entry["hooks"] if installation.GUARD_HOOK in hook.get("args", [])]

    def files_on_disk(self):
        """Each file on the scratch disk, with when it was last written."""
        return {os.path.join(folder, name): os.stat(os.path.join(folder, name)).st_mtime_ns
                for folder, _, names in os.walk(self.disk) for name in names}
