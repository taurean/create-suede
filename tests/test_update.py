"""After a suede-home merge: pulling the main checkout, reporting what is stale, the locked install, and `update`.

Each test runs against a throwaway `origin` bare repository, a clone of it as the main checkout, and a second
clone that pushes the merges. Everything installed (the plugin copy, user settings and memory, the lock, the
managed settings) lives in temp paths too.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import cli
from tests.copies import built, copy_into

FILES = {
    ".gitignore": "__pycache__/\nbriefs/\n",
    "CLAUDE.md": "orchestrator rules\n",
    "README.md": "readme\n",
    "policy/tiers.md": "tiers\n",
    "bin/suede": "#!/usr/bin/python3\n",
    "plugin/scripts/hook.py": "hook\n",
    "plugin/scripts/suede/cli.py": "cli\n",
    "plugin/scripts/suede/guard.py": "guard\n",
    "plugin/hooks/hooks.json": "{}\n",
    "plugin/agents/reviewer.md": "reviewer\n",
    "plugin/skills/retro/SKILL.md": "retro\n",
    "machine/managed-settings.json": json.dumps({"sandbox": {"enabled": True}}),
    "machine/settings.user.json": json.dumps({"permissions": {"defaultMode": "auto"}}),
    "machine/user-claude.md": "how to write to me\n",
    "templates/brief.md": "brief\n",
    "templates/handoff.md": "handoff\n",
}
FILES.update({"templates/" + name: name + "\n" for name in cli.INIT_TEMPLATES})


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True).stdout.strip()


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
    with open(os.path.join(root, path), "w") as handle:
        handle.write(text)


def printed(function, *args):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        function(*args)
    return buffer.getvalue()


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", message)


def suede_home_layout(base):
    """`origin.git`, and two clones of it: `dev`, which pushes the merges, and the main checkout `suede-home`."""
    origin, dev = os.path.join(base, "origin.git"), os.path.join(base, "dev")
    git(base, "init", "--quiet", "--bare", "--initial-branch=main", origin)
    git(base, "clone", "--quiet", origin, dev)
    for path, text in FILES.items():
        write(dev, path, text)
    commit(dev, "first")
    git(dev, "push", "--quiet", "origin", "main")
    git(base, "clone", "--quiet", origin, os.path.join(base, "suede-home"))


class SuedeHomeMachine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(suede_home_layout)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.checkout = os.path.join(self.tmp, "suede-home")
        self.dev = os.path.join(self.tmp, "dev")
        copy_into(self.tmp, suede_home_layout)
        self.lock = os.path.join(self.tmp, "usr-local-suede")
        self.cache = os.path.join(self.tmp, "plugin-cache")
        home = os.path.join(self.tmp, "home")
        for name, value in (
            ("LOCK_ROOT", self.lock),
            ("LOCK_SOURCE", os.path.join(self.lock, "SOURCE")),
            ("MANAGED_SETTINGS", os.path.join(self.tmp, "managed-settings.json")),
            ("USER_SETTINGS", os.path.join(home, "settings.json")),
            ("USER_MEMORY", os.path.join(home, "CLAUDE.md")),
            ("INSTALLED_PLUGINS", os.path.join(home, "plugins", "installed_plugins.json")),
            ("KNOWN_MARKETPLACES", os.path.join(home, "plugins", "known_marketplaces.json")),
            ("SOURCE_ROOT", self.checkout),
        ):
            patcher = mock.patch.object(cli, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.install_and_lock()

    def merge_on_github(self, *paths):
        for path in paths:
            write(self.dev, path, json.dumps({"changed": "in a merge"}) if path.endswith(".json")
                  else "changed in a merge\n")
        commit(self.dev, "merge touching " + ", ".join(paths))
        git(self.dev, "push", "--quiet", "origin", "main")

    def install_and_lock(self):
        """What install and lock leave behind, copied from the checkout as it is now."""
        shutil.rmtree(self.cache, ignore_errors=True)
        shutil.copytree(os.path.join(self.checkout, "plugin"), self.cache)
        write(self.tmp, cli.INSTALLED_PLUGINS,
              json.dumps({"plugins": {"suede@suede-home": [{"installPath": self.cache}]}}))
        shutil.copy(os.path.join(self.checkout, "machine", "settings.user.json"), cli.USER_SETTINGS)
        write(self.tmp, cli.USER_MEMORY, "mine\n\n%s\n%s\n%s\n" % (
            cli.MEMORY_BEGIN, cli.read_text(os.path.join(self.checkout, "machine", "user-claude.md")).strip(),
            cli.MEMORY_END))
        shutil.rmtree(self.lock, ignore_errors=True)
        shutil.copytree(os.path.join(self.checkout, "plugin", "scripts"), os.path.join(self.lock, "scripts"))
        for name in cli.LOCKED_DIRS:
            shutil.copytree(os.path.join(self.checkout, name), os.path.join(self.lock, name))
        write(self.lock, "bin/suede", cli.read_text(os.path.join(self.checkout, "bin", "suede")))
        shutil.copy(os.path.join(self.checkout, "machine", "managed-settings.json"), cli.MANAGED_SETTINGS)
        write(self.lock, "SOURCE", "%s at %s first\n" % (self.checkout, git(self.checkout, "rev-parse", "--short",
                                                                              "HEAD")))

    @staticmethod
    def stubbed(program, real_run):
        """`lib.run` with `program` answering success and everything else, such as git, run for real."""
        return lambda cmd, **kwargs: (0, "") if cmd[0] == program else real_run(cmd, **kwargs)

    def head(self, repo):
        return git(repo, "rev-parse", "HEAD")

    def pull(self):
        return printed(lambda: print("\n".join(cli.pull_and_report(self.checkout))))


class MergeReportTest(SuedeHomeMachine):
    def test_a_prose_only_merge_has_nothing_to_run(self):
        self.merge_on_github("CLAUDE.md", "policy/tiers.md", "templates/brief.md", "templates/handoff.md")
        self.assertEqual(self.pull(), "nothing to run\n")
        self.assertEqual(self.head(self.checkout), self.head(self.dev))

    def test_an_agents_only_merge_needs_only_install(self):
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.pull(), "install: needed (plugin/agents/reviewer.md)\nlock: current\n")

    def test_a_cli_merge_needs_install_and_lock(self):
        self.merge_on_github("plugin/scripts/suede/cli.py")
        self.assertEqual(self.pull(), "install: needed (plugin/scripts/suede/cli.py)\n"
                                      "lock: needed (plugin/scripts/suede/cli.py)\n")

    def test_three_merges_before_one_update_name_every_stale_path(self):
        self.merge_on_github("plugin/agents/reviewer.md")
        self.pull()
        self.merge_on_github("plugin/scripts/suede/guard.py")
        self.pull()
        self.merge_on_github("machine/managed-settings.json", "bin/suede")
        self.assertEqual(self.pull(), "install: needed (plugin/agents/reviewer.md, plugin/scripts/suede/guard.py)\n"
                                      "lock: needed (bin/suede, machine/managed-settings.json, "
                                      "plugin/scripts/suede/guard.py)\n")

    def test_a_template_suede_init_copies_needs_the_lock(self):
        self.merge_on_github("templates/ci.yml")
        self.assertEqual(self.pull(), "install: current\nlock: needed (templates/ci.yml)\n")

    def test_user_settings_and_memory_need_install(self):
        self.merge_on_github("machine/user-claude.md")
        write(self.dev, "machine/settings.user.json", json.dumps({"permissions": {"defaultMode": "plan"}}))
        commit(self.dev, "settings")
        git(self.dev, "push", "--quiet", "origin", "main")
        self.assertEqual(self.pull(), "install: needed (machine/settings.user.json, machine/user-claude.md)\n"
                                      "lock: current\n")

    def test_an_untracked_file_does_not_stop_the_pull(self):
        write(self.checkout, "PILOT.md", "notes\n")
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertIn("install: needed (plugin/agents/reviewer.md)", self.pull())
        self.assertEqual(self.head(self.checkout), self.head(self.dev))

    def test_bytecode_folders_are_deleted_and_named_before_the_pull(self):
        write(self.checkout, "plugin/scripts/suede/__pycache__/cli.cpython-39.pyc", "bytecode\n")
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.pull(), "deleted plugin/scripts/suede/__pycache__\n"
                                      "install: needed (plugin/agents/reviewer.md)\nlock: current\n")
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        self.assertEqual(git(self.checkout, "status", "--porcelain", "--ignored"), "")

    def test_a_stray_file_beside_bytecode_still_stops_the_pull_and_is_the_only_file_named(self):
        before = self.head(self.checkout)
        write(self.checkout, "plugin/scripts/suede/__pycache__/cli.cpython-39.pyc", "bytecode\n")
        write(self.checkout, "plugin/skills/notes.md", "notes\n")
        self.merge_on_github("plugin/agents/reviewer.md")
        not_pulled = self.pull().splitlines()[-1]
        self.assertEqual(not_pulled, "not pulled: %s has files git does not track in plugin/, machine/, templates/ "
                                     "or policy/: plugin/skills/notes.md. Delete them, then run again." % self.checkout)
        self.assertEqual(self.head(self.checkout), before)

    def test_an_uncommitted_settings_edit_stops_the_pull(self):
        before = self.head(self.checkout)
        write(self.checkout, "machine/settings.user.json", json.dumps({"permissions": {"defaultMode": "bypass"}}))
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.pull(), "not pulled: %s has uncommitted changes to machine/settings.user.json\n"
                         % self.checkout)
        self.assertEqual(self.head(self.checkout), before)

    def test_a_checkout_on_a_branch_is_not_pulled(self):
        git(self.checkout, "checkout", "--quiet", "-b", "experiment")
        before = self.head(self.checkout)
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.pull(), "not pulled: %s is on experiment, not main\n" % self.checkout)
        self.assertEqual(self.head(self.checkout), before)

    def test_an_unreachable_origin_shows_the_error_and_changes_nothing(self):
        before = self.head(self.checkout)
        git(self.checkout, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        shown = self.pull()
        self.assertTrue(shown.startswith("not pulled: `git fetch origin main` failed:"), shown)
        self.assertIn("gone.git", shown)
        self.assertEqual(self.head(self.checkout), before)

    def test_a_diverged_checkout_shows_the_error_and_changes_nothing(self):
        write(self.checkout, "CLAUDE.md", "a local commit\n")
        commit(self.checkout, "local")
        before = self.head(self.checkout)
        self.merge_on_github("plugin/agents/reviewer.md")
        shown = self.pull()
        self.assertTrue(shown.startswith("not pulled: `git merge --ff-only origin/main` failed:"), shown)
        self.assertEqual(self.head(self.checkout), before)


class MergeCommandTest(SuedeHomeMachine):
    """`suede merge` itself, with GitHub stubbed out."""

    def merge(self, repo):
        pr = {"number": 7, "state": "OPEN", "isDraft": False, "body": "", "baseRefName": "main",
              "headRefName": "worktree-x", "headRefOid": "abc", "files": [], "comments": [],
              "url": "https://github.com/o/r/pull/7"}
        args = argparse.Namespace(pr=7, repo=repo, without_test=False)
        with mock.patch.object(cli, "gh_json", return_value=pr), \
                mock.patch.object(cli, "ci_checks", return_value=[]), \
                mock.patch.object(cli, "base_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "merge_blockers", return_value=[]), \
                mock.patch.object(cli.gate, "hands_on_blockers", return_value=[]), \
                mock.patch.object(cli, "must", return_value=""), \
                mock.patch.object(cli.lib, "log_event"), \
                mock.patch.object(cli.os, "getcwd", return_value=repo):
            with mock.patch.object(cli.lib, "run", side_effect=self.stubbed("gh", cli.lib.run)):
                return printed(cli.cmd_merge, args)

    def test_merging_into_suede_home_pulls_and_reports(self):
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.merge(self.checkout), "merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                                    "install: needed (plugin/agents/reviewer.md)\nlock: current\n")
        self.assertEqual(self.head(self.checkout), self.head(self.dev))

    def test_merging_another_project_pulls_it_without_the_suede_home_report(self):
        self.merge_on_github("plugin/agents/reviewer.md")
        self.assertEqual(self.merge(self.dev), "merged https://github.com/o/r/pull/7 (on your say-so)\n"
                                               "pulled %s to %s\n" % (self.dev, self.head(self.dev)[:7]))
        self.assertNotEqual(self.head(self.checkout), self.head(self.dev))


class DoctorReportTest(SuedeHomeMachine):
    def doctor(self, all_ok):
        with mock.patch.object(cli, "doctor_checks", return_value=[("gh authenticated", all_ok)]):
            try:
                return printed(cli.cmd_doctor, None), 0
            except SystemExit as exit:
                return None, exit.code

    def test_doctor_in_the_checkout_prints_the_same_report(self):
        write(self.checkout, "plugin/scripts/suede/cli.py", "pulled by hand\n")
        shown, code = self.doctor(all_ok=True)
        self.assertIn("ok   gh authenticated\ninstall: needed (plugin/scripts/suede/cli.py)\n"
                      "lock: needed (plugin/scripts/suede/cli.py)\n", shown)
        self.assertEqual(code, 0)

    def test_doctor_says_nothing_to_run_when_all_is_current(self):
        shown, _code = self.doctor(all_ok=True)
        self.assertTrue(shown.endswith("ok   gh authenticated\nnothing to run\n"), shown)

    def test_a_failing_check_still_fails_doctor(self):
        self.assertEqual(self.doctor(all_ok=False)[1], 1)


class LockedInstallTest(SuedeHomeMachine):
    """`/usr/local/suede/bin/suede install`, which the orchestrator runs behind one approval prompt."""

    def install_from_lock(self):
        real_must = cli.must
        with mock.patch.object(cli, "SOURCE_ROOT", self.lock), \
                mock.patch.object(cli, "must", side_effect=lambda cmd, **kw: "" if cmd[0] == "claude"
                                  else real_must(cmd, **kw)) as must, \
                mock.patch.object(cli.lib, "run", side_effect=self.stubbed("claude", cli.lib.run)):
            shown = printed(cli.cmd_install, None)
        return shown, must

    def refusal(self):
        with self.assertRaises(SystemExit) as stopped:
            self.install_from_lock()
        return str(stopped.exception.code)

    def test_it_reads_user_settings_and_memory_from_the_checkout(self):
        write(self.lock, "machine/settings.user.json", json.dumps({"permissions": {"defaultMode": "locked-copy"}}))
        write(self.lock, "machine/user-claude.md", "from the lock copy\n")
        self.merge_on_github("machine/user-claude.md")
        write(self.dev, "machine/settings.user.json", json.dumps({"permissions": {"defaultMode": "merged"}}))
        commit(self.dev, "settings")
        git(self.dev, "push", "--quiet", "origin", "main")
        self.pull()
        shown, must = self.install_from_lock()
        self.assertEqual(cli.read_json(cli.USER_SETTINGS)["permissions"]["defaultMode"], "merged")
        self.assertIn("changed in a merge", cli.read_text(cli.USER_MEMORY))
        self.assertNotIn("from the lock copy", cli.read_text(cli.USER_MEMORY))
        must.assert_called_with(["claude", "plugin", "install", "suede@suede-home", "--scope", "user"])
        self.assertIn(self.checkout, shown)
        self.assertNotIn("sudo", shown)

    def test_a_marketplace_not_yet_added_is_added_from_the_checkout(self):
        _shown, must = self.install_from_lock()
        must.assert_any_call(["claude", "plugin", "marketplace", "add", self.checkout])

    def test_an_untracked_file_in_the_checkout_does_not_stop_it(self):
        write(self.checkout, "PILOT.md", "notes\n")
        self.install_from_lock()

    def test_it_refuses_an_uncommitted_settings_edit(self):
        write(self.checkout, "machine/settings.user.json", json.dumps({"permissions": {"defaultMode": "bypass"}}))
        self.assertEqual(self.refusal(), "suede: install refused: %s has uncommitted changes to "
                                         "machine/settings.user.json" % self.checkout)
        self.assertEqual(cli.read_json(cli.USER_SETTINGS)["permissions"]["defaultMode"], "auto")

    def test_it_refuses_an_untracked_module_the_plugin_would_import(self):
        write(self.checkout, "plugin/scripts/json.py", "planted\n")
        self.assertEqual(self.refusal(), "suede: install refused: %s has files git does not track in plugin/, "
                                         "machine/, templates/ or policy/: plugin/scripts/json.py. Delete them, "
                                         "then run again." % self.checkout)

    def test_it_refuses_an_ignored_file_the_marketplace_would_still_copy(self):
        write(self.checkout, ".git/info/exclude", "*.local\n")
        write(self.checkout, "machine/settings.local", "{}\n")
        self.assertIn("machine/settings.local", self.refusal())

    def test_it_refuses_bytecode_planted_beside_a_module_the_plugin_imports(self):
        planted = "plugin/scripts/suede/__pycache__/guard.cpython-312.pyc"
        write(self.checkout, planted, "unchecked hash-based bytecode\n")
        self.assertEqual(self.refusal(), "suede: install refused: %s has files git does not track in plugin/, "
                                         "machine/, templates/ or policy/: %s. Delete them, then run again."
                                         % (self.checkout, planted))
        self.assertTrue(os.path.isfile(os.path.join(self.checkout, planted)), "the locked install deleted it")

    def test_it_refuses_a_skill_planted_in_a_pycache_folder(self):
        write(self.checkout, "plugin/skills/__pycache__/SKILL.md", "planted\n")
        self.assertIn("plugin/skills/__pycache__/SKILL.md", self.refusal())

    def test_it_refuses_an_untracked_file_in_a_folder_the_lock_copies(self):
        write(self.checkout, "templates/pre-push.local", "planted\n")
        write(self.checkout, "policy/extra.md", "planted\n")
        refusal = self.refusal()
        self.assertIn("templates/pre-push.local", refusal)
        self.assertIn("policy/extra.md", refusal)

    def test_ignored_briefs_do_not_stop_it(self):
        write(self.checkout, "briefs/suede-home-task.md", "brief\n")
        self.install_from_lock()

    def test_it_refuses_a_checkout_on_a_branch(self):
        git(self.checkout, "checkout", "--quiet", "-b", "experiment")
        self.assertEqual(self.refusal(), "suede: install refused: %s is on experiment, not main" % self.checkout)

    def test_it_refuses_a_commit_that_is_not_on_origin_main(self):
        write(self.checkout, "plugin/scripts/hook.py", "unreviewed hook code\n")
        commit(self.checkout, "local")
        self.assertIn("install refused: %s is at %s, not at origin/main" % (self.checkout,
                                                                           self.head(self.checkout)[:8]),
                      self.refusal())


class HandedOver(Exception):
    """Stands in for `os.execv`, which never returns."""


class UpdateTest(SuedeHomeMachine):
    """`./bin/suede update`, which the owner runs from the checkout without sudo."""

    def update(self, pulled):
        """What update printed, or its refusal, with the execv, install and sudo mocks to check what it ran."""
        with mock.patch.object(cli.os, "execv", side_effect=HandedOver) as execv, mock.patch.object(cli, "cmd_install") as install, \
                mock.patch.object(cli.subprocess, "call", return_value=0) as call:
            try:
                shown = printed(cli.cmd_update, argparse.Namespace(pulled=pulled))
            except HandedOver:
                shown = None
            except SystemExit as stopped:
                shown = str(stopped.code)
        return shown, execv, install, call

    def assert_nothing_ran(self, execv, install, call):
        execv.assert_not_called()
        install.assert_not_called()
        call.assert_not_called()

    def test_it_pulls_then_hands_over_to_the_pulled_code(self):
        self.merge_on_github("plugin/scripts/suede/cli.py")
        _shown, execv, install, call = self.update(pulled=False)
        suede = os.path.join(self.checkout, "bin", "suede")
        execv.assert_called_once_with(suede, [suede, "update", "--pulled"])
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        install.assert_not_called()
        call.assert_not_called()

    def test_the_pulled_code_installs_and_locks_with_sudo_only_for_lock(self):
        self.merge_on_github("plugin/scripts/suede/cli.py")
        git(self.checkout, "pull", "--quiet", "--ff-only")
        shown, _execv, install, call = self.update(pulled=True)
        self.assertEqual(shown, "install: needed (plugin/scripts/suede/cli.py)\n"
                                "lock: needed (plugin/scripts/suede/cli.py)\n")
        install.assert_called_once()
        call.assert_called_once_with(["sudo", os.path.join(self.checkout, "bin", "suede"), "lock"])

    def test_an_agents_only_change_installs_without_sudo(self):
        self.merge_on_github("plugin/agents/reviewer.md")
        git(self.checkout, "pull", "--quiet", "--ff-only")
        _shown, _execv, install, call = self.update(pulled=True)
        install.assert_called_once()
        call.assert_not_called()

    def test_with_nothing_stale_it_runs_nothing_and_never_asks_for_sudo(self):
        shown, _execv, install, call = self.update(pulled=True)
        self.assertEqual(shown, "nothing to run\n")
        install.assert_not_called()
        call.assert_not_called()

    def test_a_failed_pull_installs_and_locks_nothing(self):
        git(self.checkout, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        shown, *ran = self.update(pulled=False)
        self.assertIn("not pulled: `git fetch origin main` failed:", shown)
        self.assert_nothing_ran(*ran)

    def test_an_uncommitted_edit_stops_update_before_anything_runs(self):
        write(self.checkout, "machine/settings.user.json", "{}")
        shown, *ran = self.update(pulled=False)
        self.assertIn("not pulled: %s has uncommitted changes" % self.checkout, shown)
        self.assert_nothing_ran(*ran)

    def test_an_untracked_plugin_file_stops_update_before_anything_runs(self):
        write(self.checkout, "plugin/scripts/json.py", "planted\n")
        self.merge_on_github("plugin/scripts/suede/cli.py")
        shown, *ran = self.update(pulled=False)
        self.assertEqual(shown, "suede: not pulled: %s has files git does not track in plugin/, machine/, "
                                "templates/ or policy/: plugin/scripts/json.py. Delete them, then run again."
                                % self.checkout)
        self.assert_nothing_ran(*ran)

    def test_update_deletes_bytecode_folders_left_in_the_checkout_and_pulls(self):
        for folder in ("plugin/scripts/suede/__pycache__", "plugin/skills/__pycache__", "machine/__pycache__"):
            write(self.checkout, folder + "/cli.cpython-39.pyc", "bytecode\n")
        self.merge_on_github("plugin/scripts/suede/cli.py")
        _shown, execv, _install, _call = self.update(pulled=False)
        execv.assert_called_once()
        self.assertEqual(self.head(self.checkout), self.head(self.dev))
        self.assertEqual(git(self.checkout, "status", "--porcelain", "--ignored"), "")

    def test_update_still_refuses_a_planted_file_outside_a_bytecode_folder(self):
        write(self.checkout, "plugin/scripts/suede/__pycache__/cli.cpython-39.pyc", "bytecode\n")
        write(self.checkout, "plugin/scripts/json.py", "planted\n")
        shown, *ran = self.update(pulled=False)
        self.assertIn("plugin/scripts/json.py", shown)
        self.assertNotIn("__pycache__", shown)
        self.assert_nothing_ran(*ran)

    def test_an_untracked_root_file_does_not_stop_update(self):
        write(self.checkout, "PILOT.md", "notes\n")
        self.merge_on_github("plugin/scripts/suede/cli.py")
        _shown, execv, _install, _call = self.update(pulled=False)
        execv.assert_called_once()

    def test_it_refuses_to_run_under_sudo(self):
        with mock.patch.object(cli.os, "geteuid", return_value=0), self.assertRaises(SystemExit) as stopped:
            cli.cmd_update(argparse.Namespace(pulled=False))
        self.assertIn("without sudo", str(stopped.exception.code))


class InitTemplatesTest(unittest.TestCase):
    def test_suede_init_copies_only_the_templates_the_lock_tracks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        source, project = os.path.join(tmp.name, "source"), os.path.join(tmp.name, "project")
        for name in cli.INIT_TEMPLATES:
            write(source, "templates/" + name, "{}\n")
        git(tmp.name, "init", "--quiet", project)
        with mock.patch.object(cli, "SOURCE_ROOT", source):
            printed(cli.cmd_init, argparse.Namespace(path=project, cloud=True))
        self.assertTrue(os.path.isfile(os.path.join(project, ".github", "workflows", "suede-ci.yml")))


if __name__ == "__main__":
    unittest.main()
