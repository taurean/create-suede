"""The locked copy, the managed settings and the plugin, as `suede setup` and `suede update` put them in place from a
scratch package onto a scratch disk."""
import argparse
import json
import os
import re
import shutil
import subprocess
import unittest
from unittest import mock

from suede import cli, identity, installation, lib
from tests.machine import CHECK_GUARD, FILES, GUARD, HOOK, RULES, ScratchMachine, read, write

AS_SUEDE = {identity.SWITCH: identity.SUEDE}
COMPANY_HOOK = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/company/audit"}]}
COMPANY = {"companyAnnouncements": ["from the admin"], "sandbox": {"enabled": False, "failIfUnavailable": True},
           "permissions": {"deny": ["Read(//etc/company/**)", "Read(//diary/**)"]},
           "hooks": {"PreToolUse": [COMPANY_HOOK]}}
OTHER_HOOK = {"matcher": "Bash|Read", "hooks": [dict(HOOK["hooks"][0], timeout=30)]}


def rules(**changes):
    return {"machine/managed-settings.json": json.dumps({**RULES, **changes})}


class FirstInstallTest(ScratchMachine):
    def test_it_sets_up_everything_and_doctor_passes(self):
        self.set_up()
        self.assertEqual(self.doctor(), [])
        self.assertEqual(self.managed(), RULES)
        self.assertEqual(read(self.lock, "SOURCE"), "create-suede 0.14.0\n")

    def test_the_locked_copy_holds_every_shipped_file_and_the_path_the_guard_hook_names(self):
        self.set_up()
        for path, text in FILES.items():
            self.assertEqual(read(self.lock, path), text)
        self.assertEqual(read(self.disk + installation.GUARD_HOOK), FILES["plugin/scripts/hook.py"])
        self.assertTrue(os.access(os.path.join(self.lock, "bin", "suede"), os.X_OK))

    def test_the_marketplace_is_the_locked_copy(self):
        self.set_up()
        self.assertEqual(self.claude_calls,
                         ["marketplace add " + self.lock, "install suede@suede --scope user"])

    def test_running_it_again_does_nothing(self):
        self.set_up()
        before = self.files_on_disk()
        self.assertEqual(self.update(), "installed: 0.14.0\nnew:       0.14.0\nSuede 0.14.0 is in place already.\n")
        self.assertEqual((self.steps, self.files_on_disk()), ([], before))

    def test_a_persons_own_settings_and_memory_stay(self):
        installation.write_json(installation.USER_SETTINGS, {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}})
        write(self.disk, installation.USER_MEMORY, "my own notes\n")
        self.set_up()
        self.assertEqual(installation.read_json(installation.USER_SETTINGS),
                         {"model": "opus", "permissions": {"allow": ["Bash(ls)"], "defaultMode": "auto"},
                          "env": AS_SUEDE})
        self.assertTrue(read(installation.USER_MEMORY).startswith("my own notes\n"))
        self.assertIn("How to write to me", read(installation.USER_MEMORY))

    def test_a_marketplace_named_suede_from_elsewhere_is_replaced(self):
        installation.write_json(installation.KNOWN_MARKETPLACES,
                                {"suede": {"source": {"source": "directory", "path": "/some/other/folder"}}})
        self.set_up()
        self.assertEqual(self.claude_calls[0], "marketplace add " + self.lock)


class NewVersionTest(ScratchMachine):
    def setUp(self):
        super().setUp()
        self.set_up()
        self.old = self.package

    def test_a_changed_skill_and_guard_are_named_and_both_arrive(self):
        said = self.update(self.new_package("0.15.0", {"plugin/skills/retro/SKILL.md": "retro, better\n",
                                                       "plugin/scripts/hook.py": GUARD % "second"}))
        self.assertIn("installed: 0.14.0\nnew:       0.15.0\nwill change:\n", said)
        for path in ("plugin/skills/retro/SKILL.md", "plugin/scripts/hook.py"):
            self.assertIn("  %s: %s\n" % (self.lock, path), said)
        self.assertNotIn("policy/tiers.md", said)
        self.assertEqual(self.steps, ["lock", "install"])
        self.assertIn("second", read(self.disk + installation.GUARD_HOOK))
        self.assertEqual(read(installation.installed_plugin_path(), "skills/retro/SKILL.md"), "retro, better\n")

    def test_it_all_still_works_once_npm_has_deleted_both_packages(self):
        self.update(self.new_package("0.15.0", {"plugin/skills/retro/SKILL.md": "retro, better\n"}))
        shutil.rmtree(self.old)
        shutil.rmtree(self.package)
        self.assertEqual(self.doctor(), [])

    def test_a_file_that_the_new_version_does_not_have_goes(self):
        said = self.update(self.new_package("0.15.0", {"plugin/commands/brief.md": None, "policy/tiers.md": None,
                                                       "policy/tests.md": "tests\n"}))
        self.assertIn("policy/tiers.md", said)
        self.assertFalse(os.path.exists(os.path.join(self.lock, "policy", "tiers.md")))
        self.assertFalse(os.path.exists(os.path.join(installation.installed_plugin_path(), "commands", "brief.md")))
        self.assertEqual(self.doctor(), [])

    def test_a_version_in_which_only_the_npm_commands_changed_is_recorded(self):
        self.update(self.new_package("0.15.0"))
        self.assertEqual((self.steps, read(self.lock, "SOURCE")), (["lock"], "create-suede 0.15.0\n"))
        self.assertIn("is in place already", self.update())

    def test_an_older_package_is_refused_with_both_versions_unless_asked_for(self):
        older, before = self.new_package("0.9.1", {"policy/tiers.md": "old tiers\n"}), self.files_on_disk()
        said = self.update(older)
        self.assertIn("0.9.1", said)
        self.assertIn("0.14.0", said)
        self.assertEqual((self.steps, self.files_on_disk()), ([], before))
        self.update(older, allow_older=True)
        self.assertEqual(read(self.lock, "SOURCE"), "create-suede 0.9.1\n")

    def test_versions_sort_as_semver_does(self):
        in_order = ["0.9.1", "0.14.0-beta.2", "0.14.0-beta.10", "0.14.0-rc.1", "0.14.0", "0.14.1", "1.0.0"]
        self.assertEqual(sorted(reversed(in_order), key=installation.version_order), in_order)

    def test_only_a_change_to_the_root_owned_files_asks_for_the_password(self):
        write(self.disk, installation.USER_MEMORY, "I deleted Suede's part\n")
        self.update()
        self.assertEqual(self.steps, ["install"])
        self.assertIn("How to write to me", read(installation.USER_MEMORY))

    def test_on_a_real_disk_the_lock_step_runs_under_sudo(self):
        with mock.patch.object(lib, "ROOT", ""), self.running_from("/package"):
            self.assertEqual(installation.lock_command("abc"),
                             ["sudo", "/usr/bin/python3", "/package/bin/suede", "lock", "--digest", "abc"])


class BadPackageTest(ScratchMachine):
    """A package that must not reach the guard: the copy in place stays as it is, and works."""

    def setUp(self):
        super().setUp()
        self.set_up()
        checked = mock.patch.object(installation, "check_guard", CHECK_GUARD)
        checked.start()
        self.addCleanup(checked.stop)

    def assert_refused(self, package, *said):
        before = self.files_on_disk()
        shown = self.update(package)
        for part in said:
            self.assertIn(part, shown)
        self.assertEqual(self.files_on_disk(), before)
        self.assertEqual(self.doctor(), [])

    def test_a_guard_with_a_syntax_error_is_named(self):
        self.assert_refused(self.new_package("0.15.0", {"plugin/scripts/hook.py": "def broken(:\n"}),
                            "the new guard did not refuse `git push", "hook.py", "SyntaxError")

    def test_a_guard_that_lets_everything_through_is_refused(self):
        self.assert_refused(self.new_package("0.15.0", {"plugin/scripts/hook.py": "pass\n"}),
                            "the new guard did not refuse `git push")

    def test_a_guard_that_refuses_everything_is_refused(self):
        always = "import sys; print('Blocked by Suede guard: no.', file=sys.stderr); sys.exit(2)\n"
        self.assert_refused(self.new_package("0.15.0", {"plugin/scripts/hook.py": always}),
                            "the new guard did not allow `ls`")

    def test_a_file_lost_in_a_broken_download_is_named(self):
        package = self.new_package("0.15.0")
        os.remove(os.path.join(package, "plugin/skills/retro/SKILL.md"))
        self.assert_refused(package, "incomplete: plugin/skills/retro/SKILL.md is missing", "npm install -g")

    def test_a_package_without_its_file_list_is_refused(self):
        package = self.new_package("0.15.0")
        shutil.rmtree(os.path.join(package, "dist"))
        self.assert_refused(package, "dist/suede-files.json")

    def test_a_file_that_changes_after_the_list_was_shown_stops_the_lock(self):
        for path in ("plugin/skills/retro/SKILL.md", "package.json", "dist/suede-files.json"):
            package = self.new_package("0.15.0", {"policy/tiers.md": "new tiers\n"})
            changed = json.dumps(["bin/suede"] if path.startswith("dist") else {"version": "0.16.0"})

            def change_first(digest, lock=self.lock_step):
                write(package, path, changed)
                lock(digest)

            with self.subTest(changed=path), mock.patch.object(self, "lock_step", change_first):
                self.assert_refused(package, "changed after `suede update` showed what it would do")

    def test_a_file_planted_beside_the_shipped_ones_is_not_copied(self):
        package = self.new_package("0.15.0")
        write(package, "plugin/skills/planted/SKILL.md", "planted\n")
        self.update(package)
        self.assertEqual(self.steps, ["lock"])
        self.assertFalse(os.path.exists(os.path.join(self.lock, "plugin/skills/planted")))


class CompanyRulesTest(ScratchMachine):
    """`managed-settings.json` held an administrator's rules before Suede came."""

    def setUp(self):
        super().setUp()
        installation.write_json(installation.MANAGED_SETTINGS, COMPANY)
        self.set_up()

    def deny(self):
        return self.managed()["permissions"]["deny"]

    def assert_company_and_suede(self):
        managed = self.managed()
        self.assertEqual(managed["companyAnnouncements"], ["from the admin"])
        self.assertIn("Read(//etc/company/**)", self.deny())
        self.assertIn(COMPANY_HOOK, managed["hooks"]["PreToolUse"])
        self.assertEqual(managed["sandbox"], {"enabled": True, "failIfUnavailable": True})
        self.assertEqual(len(self.guard_hooks()), 1)
        self.assertEqual(self.doctor(), [])

    def test_they_are_still_there_after_every_update(self):
        self.assert_company_and_suede()
        for version in ("0.15.0", "0.16.0"):
            self.update(self.new_package(version, {"policy/tiers.md": version}))
            self.assert_company_and_suede()

    def test_a_guard_hook_that_changed_replaces_the_old_one(self):
        self.update(self.new_package("0.15.0", rules(hooks={"PreToolUse": [OTHER_HOOK]})))
        self.assertEqual(self.managed()["hooks"]["PreToolUse"], [COMPANY_HOOK, OTHER_HOOK])

    def test_a_rule_that_suede_drops_goes_unless_the_company_has_it_too(self):
        self.update(self.new_package("0.15.0", rules(permissions={"deny": ["Read(//new/**)"]}, sandbox={})))
        self.assertEqual(self.deny(), ["Read(//etc/company/**)", "Read(//diary/**)", "Read(//new/**)"])
        self.assertEqual(self.managed()["sandbox"], COMPANY["sandbox"])

    def test_a_rule_the_company_adds_later_stays_and_needs_no_password(self):
        managed = self.managed()
        managed["permissions"]["deny"].append("Read(//etc/late/**)")
        managed["cleanupPeriodDays"] = 7
        installation.write_json(installation.MANAGED_SETTINGS, managed)
        self.assertIn("is in place already", self.update())
        self.update(self.new_package("0.15.0", rules(model="opus")))
        self.assertIn("Read(//etc/late/**)", self.deny())
        self.assertEqual((self.managed()["cleanupPeriodDays"], self.managed()["model"]), (7, "opus"))

    def test_suedes_rules_come_back_when_the_company_writes_its_own_file_again(self):
        installation.write_json(installation.MANAGED_SETTINGS, COMPANY)
        self.assertEqual(len(self.doctor()), 3)
        self.assertIn(installation.MANAGED_SETTINGS, self.update())
        self.assert_company_and_suede()

    def test_one_guard_hook_is_left_when_the_locked_copy_was_deleted_by_hand(self):
        shutil.rmtree(self.lock)
        self.update(self.new_package("0.15.0", rules(hooks={"PreToolUse": [OTHER_HOOK]})))
        self.assertEqual(self.managed()["hooks"]["PreToolUse"], [COMPANY_HOOK, OTHER_HOOK])

    def test_a_file_that_is_not_json_is_named_and_left_alone(self):
        write(self.disk, installation.MANAGED_SETTINGS, "{ half a file")
        self.assertIn("%s is not valid JSON" % installation.MANAGED_SETTINGS, self.update())
        self.assertEqual((self.steps, read(installation.MANAGED_SETTINGS)), ([], "{ half a file"))


class Killed(BaseException):
    """Stands in for `kill -9`: no handler in the code sees it."""


class StoppableMachine(ScratchMachine):
    """Runs `setup` or `update` and kills it at one of its steps, on a machine with a company's rules."""

    # The call at which each step begins, counted from the start of the lock step.
    COPYING = (shutil, "copyfile", 5)
    MOVING_THE_OLD_COPY_ASIDE = (os, "rename", 1)
    BETWEEN_THE_RENAMES = (os, "rename", 2)
    WRITING_THE_SETTINGS = (os, "fsync", 1)
    PUTTING_THE_SETTINGS_IN_PLACE = (os, "replace", 1)
    REMOVING_THE_OLD_COPY = (shutil, "rmtree", 1)

    def kill(self, step, run, *args):
        module, name, call = step
        real, calls = getattr(module, name), []

        def killing(*args, **kwargs):
            calls.append(args)
            if len(calls) == call:
                raise Killed
            return real(*args, **kwargs)

        with mock.patch.object(module, name, killing), self.assertRaises(Killed):
            run(*args)

    def assert_guarded(self):
        """The managed settings start one guard, and it refuses a push: the old one, the new one, or, when there is no
        script to run, Python's own exit code 2, which Claude Code takes as a refusal."""
        self.assertEqual(len(self.guard_hooks()), 1)
        self.assertIn(COMPANY_HOOK, self.managed()["hooks"]["PreToolUse"])
        event = json.dumps({"tool_input": {"command": "git push origin main"}})
        proc = subprocess.run(["/usr/bin/python3", self.disk + installation.GUARD_HOOK, "guard"], input=event,
                              stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(proc.returncode, 2, proc.stderr)


class StoppedUpdateTest(StoppableMachine):
    def setUp(self):
        super().setUp()
        installation.write_json(installation.MANAGED_SETTINGS, COMPANY)
        self.set_up()
        self.newer = self.new_package("0.15.0", {"plugin/scripts/hook.py": GUARD % "second",
                                                 **rules(hooks={"PreToolUse": [OTHER_HOOK]})})

    def assert_finished(self, version, hook):
        self.assertEqual(self.doctor(), [])
        self.assertEqual(read(self.lock, "SOURCE"), "create-suede %s\n" % version)
        self.assertEqual(self.managed()["hooks"]["PreToolUse"], [COMPANY_HOOK, hook])
        self.assertEqual(os.listdir(os.path.dirname(self.lock)), ["suede"])
        self.assertIn("is in place already", self.update())

    def assert_the_next_update_finishes(self, step):
        self.kill(step, self.update, self.newer)
        self.assert_guarded()
        self.update()
        self.assert_finished("0.15.0", OTHER_HOOK)

    def test_during_the_copy(self):
        self.assert_the_next_update_finishes(self.COPYING)

    def test_before_the_old_copy_is_moved_aside(self):
        self.assert_the_next_update_finishes(self.MOVING_THE_OLD_COPY_ASIDE)

    def test_between_the_two_renames(self):
        self.assert_the_next_update_finishes(self.BETWEEN_THE_RENAMES)

    def test_before_the_settings_are_written(self):
        self.assert_the_next_update_finishes(self.WRITING_THE_SETTINGS)

    def test_before_the_settings_are_in_place(self):
        self.assert_the_next_update_finishes(self.PUTTING_THE_SETTINGS_IN_PLACE)

    def test_before_the_old_copy_is_removed(self):
        self.assert_the_next_update_finishes(self.REMOVING_THE_OLD_COPY)

    def test_a_still_newer_version_finishes_it_too(self):
        third = self.new_package("0.16.0", {"plugin/scripts/hook.py": GUARD % "third"})
        self.kill(self.WRITING_THE_SETTINGS, self.update, self.newer)
        self.kill(self.BETWEEN_THE_RENAMES, self.update, third)
        self.assert_guarded()
        self.update()
        self.assert_finished("0.16.0", HOOK)

    def test_a_first_install_is_finished_by_the_next_update(self):
        shutil.rmtree(self.lock)
        installation.write_json(installation.MANAGED_SETTINGS, COMPANY)
        self.kill(self.WRITING_THE_SETTINGS, self.update, self.newer)
        self.update()
        self.assert_finished("0.15.0", OTHER_HOOK)


class SwitchTest(StoppableMachine):
    """A machine whose Suede was locked from a suede-home checkout moves to the npm package."""

    OLD_RULES = {**RULES, "permissions": {"deny": ["Read(//diary/**)", "Read(//old/**)"]},
                 "hooks": {"PreToolUse": [OTHER_HOOK]}}
    OLD_MEMORY = "my own notes\n\n<!-- suede:begin -->\nold preferences\n<!-- suede:end -->\n"
    PREFERENCES = "## How to write to me\n\nIn verse \u2014 always.\n\n- `code` stays code\n"

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.disk, "home", ".claude", "plugins", "cache", "suede-home")
        for root, path, text in (
            (self.lock, "SOURCE", "/somewhere/suede-home at abc1234 A commit\n"),
            (self.lock, "scripts/hook.py", GUARD % "old"),
            (self.lock, "machine/managed-settings.json", json.dumps(self.OLD_RULES)),
            (self.cache, "skills/retro/SKILL.md", "old retro\n"),
            (self.plugin_data("suede@suede-home"), "notes.json", "{}"),
            (self.disk, installation.USER_MEMORY, self.OLD_MEMORY),
            (lib.STATE_DIR, "ledger/tasks.jsonl", '{"task": "lamp"}\n'),
            (lib.STATE_DIR, "attestations/1.json", "{}"),
            (self.at_home, "preferences.md", self.PREFERENCES),
            (self.at_home, "projects.json", "{}"),
            (self.at_home, "briefs/lamp.md", "a lamp\n"),
            (self.at_home, "loose notes.txt", "loose\n"),
        ):
            write(root, path, text)
        source = {"source": "directory", "path": "/somewhere/suede-home"}
        for path, data in (
            (installation.MANAGED_SETTINGS, installation.deep_merge(COMPANY, self.OLD_RULES)),
            (installation.KNOWN_MARKETPLACES, {"suede-home": {"source": source}, "other": {}}),
            (installation.INSTALLED_PLUGINS, {"plugins": {"suede@suede-home": [{"installPath": self.cache}]}}),
            (installation.USER_SETTINGS, {
                "model": "opus", "enabledPlugins": {"suede@suede-home": True, "lsp@other": True},
                "extraKnownMarketplaces": {"suede-home": {"source": source}, "other": {}}}),
        ):
            installation.write_json(path, data)
        self.theirs = {path: read(path) for path in self.files_on_disk()
                       if path.startswith((lib.STATE_DIR, self.at_home, self.plugin_data("suede@suede-home")))}

    def assert_switched(self):
        self.assertEqual(read(self.lock, "SOURCE"), "create-suede 0.14.0\n")
        self.assertEqual(self.managed()["hooks"]["PreToolUse"], [COMPANY_HOOK, HOOK])
        self.assertNotIn("Read(//old/**)", self.managed()["permissions"]["deny"])
        self.assertEqual(list(installation.read_json(installation.INSTALLED_PLUGINS)["plugins"]), ["suede@suede"])
        self.assertEqual(sorted(installation.read_json(installation.KNOWN_MARKETPLACES)), ["other", "suede"])
        self.assertEqual(self.settings()["enabledPlugins"], {"lsp@other": True})
        self.assertEqual(self.settings()["extraKnownMarketplaces"], {"other": {}})
        self.assertEqual(self.doctor(), [])
        self.assertEqual({path: read(path) for path in self.theirs}, self.theirs)
        self.assertEqual(self.suede("setup"), "Suede is already set up.\n")
        self.assertIn("is in place already", self.update())

    def test_one_setup_replaces_the_old_suede_and_keeps_every_file(self):
        self.assertIn("suede@suede-home", self.set_up())
        self.assertEqual(self.steps, ["lock", "install"])
        self.assert_switched()

    def test_the_preferences_reach_the_memory_word_for_word_in_the_one_block(self):
        self.set_up()
        self.assertEqual(lib.read_if_there(installation.USER_MEMORY),
                         "my own notes\n\n<!-- suede:begin -->\n" + self.PREFERENCES
                         + "\n## Suede mechanics\n\n- Never push to main.\n<!-- suede:end -->\n")

    def test_stopped_between_the_two_renames_it_stays_guarded_and_the_next_setup_finishes_it(self):
        self.kill(self.BETWEEN_THE_RENAMES, self.set_up)
        self.assert_guarded()
        self.set_up()
        self.assert_switched()

    def test_stopped_before_the_new_settings_it_stays_guarded_and_the_next_setup_finishes_it(self):
        self.kill(self.PUTTING_THE_SETTINGS_IN_PLACE, self.set_up)
        self.assert_guarded()
        self.set_up()
        self.assert_switched()

    def test_when_claude_fails_the_new_guard_is_in_place_and_the_next_setup_finishes_it(self):
        self.claude_fails_at = "install"
        self.assertIn("the plugin step failed", self.set_up())
        self.assertIn("suede@suede-home", installation.read_json(installation.INSTALLED_PLUGINS)["plugins"])
        self.assert_guarded()
        self.claude_fails_at = None
        self.set_up()
        self.assert_switched()

    def assert_the_old_plugin_is_removed_by(self, finish):
        self.claude_fails_at = "remove"
        self.assertIn("the plugin step failed", self.set_up())
        self.assertEqual(self.doctor(), ["suede@suede-home removed"])
        self.claude_fails_at = None
        self.assertNotIn("is in place already", finish())
        self.assertEqual(self.steps, ["install"])
        self.assert_switched()

    def test_an_old_plugin_that_is_left_fails_doctor_until_the_next_setup_removes_it(self):
        self.assert_the_old_plugin_is_removed_by(self.set_up)

    def test_an_old_plugin_that_is_left_fails_doctor_until_the_next_update_removes_it(self):
        self.assert_the_old_plugin_is_removed_by(self.update)

    def test_a_line_that_is_left_in_the_settings_alone_goes_too(self):
        old = {name: self.settings()[name] for name in ("enabledPlugins", "extraKnownMarketplaces")}
        self.set_up()
        installation.write_json(installation.USER_SETTINGS, {**self.settings(), **old})
        self.assertEqual(self.doctor(), ["suede@suede-home removed"])
        self.assertIn("suede@suede-home", self.update())
        self.assert_switched()


class PluginStepTest(ScratchMachine):
    def assert_the_next_update_finishes(self):
        self.missing, self.claude_fails_at = set(), None
        self.assertIn("suede@suede installed", self.doctor())
        self.update()
        self.assertEqual((self.steps, self.doctor()), (["install"], []))

    def test_without_claude_the_message_names_the_step_and_the_fix(self):
        self.set_up()
        shutil.rmtree(os.path.join(self.disk, "home", ".claude", "plugins"))
        self.missing = {"claude"}
        said = self.update()
        self.assertIn("the plugin step failed: `claude` is not on your PATH. Install Claude Code, then run `suede "
                      "update` again", said)
        self.assertNotIn("is in place", said)
        self.assert_the_next_update_finishes()

    def test_a_failure_of_claude_shows_what_it_said(self):
        self.claude_fails_at = "install"
        self.assertIn("the plugin step failed: `claude plugin install suede@suede --scope user` said:\nthe marketplace "
                      "is on fire\n", self.set_up())
        self.assert_the_next_update_finishes()


class RefusalTest(ScratchMachine):
    def assert_changes_nothing(self, function, *said):
        before = self.files_on_disk()
        with self.assertRaises(SystemExit) as stopped:
            function()
        for part in said:
            self.assertIn(part, str(stopped.exception.code))
        self.assertEqual(self.files_on_disk(), before)

    def assert_every_command_refuses(self, folder, said):
        args = argparse.Namespace(allow_older=True, digest="abc", backup=None, no_backup=True, sign_commits=False)
        for command in (installation.cmd_setup, installation.cmd_update, installation.cmd_lock):
            with self.subTest(command=command.__name__), self.running_from(folder):
                self.assert_changes_nothing(lambda: command(args), said)

    def test_a_copy_that_does_not_say_where_it_came_from_is_left_alone(self):
        write(self.lock, "scripts/hook.py", "someone's guard\n")
        self.assert_every_command_refuses(self.package, "leaves it alone: nothing was changed")

    def test_a_copy_that_names_neither_the_package_nor_a_commit_is_left_alone(self):
        write(self.lock, "SOURCE", "someone's own guard\n")
        self.assert_every_command_refuses(self.package, "leaves it alone: nothing was changed")

    def test_claude_is_told_to_ask_the_person_whatever_its_sandbox_allows(self):
        for variable in ("CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
            for command, instead in ((["setup"], "setup"), (["setup", "--backup"], "setup"), (["update"], "update"),
                                     (["lock"], "update"), (["lock", "--digest", "abc"], "update")):
                with self.subTest(variable=variable, command=command), \
                        mock.patch.dict(os.environ, {variable: "1"}), mock.patch.object(lib, "ROOT", ""), \
                        mock.patch.object(lib, "STATE_DIR", "/dev/null/unwritable"), self.running_from(self.package):
                    self.assert_changes_nothing(lambda: cli.main(command), "Ask the person to run `suede %s`" % instead)

    def test_a_scratch_disk_can_be_updated_from_a_claude_session(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            installation.refuse_in_a_claude_session("update")

    def test_neither_setup_nor_update_runs_under_sudo(self):
        args = argparse.Namespace(allow_older=False)
        with mock.patch.object(lib, "ROOT", ""), mock.patch.object(os, "geteuid", return_value=0), \
                self.running_from(self.package):
            for command in (installation.cmd_setup, installation.cmd_update):
                self.assert_changes_nothing(lambda: command(args), "without sudo")

    def test_the_locked_copy_updates_and_locks_nothing_itself(self):
        self.set_up()
        self.assert_every_command_refuses(self.lock, "suede ")

    def test_the_package_installs_only_through_the_locked_copy(self):
        self.set_up()
        with self.running_from(self.package):
            self.assert_changes_nothing(lambda: installation.cmd_install(None), self.lock + "/bin/suede install")


class DoctorTest(ScratchMachine):
    def setUp(self):
        super().setUp()
        self.set_up()

    def doctor_says(self):
        said, code = [], 0
        with self.running_from(self.lock), mock.patch("builtins.print", said.append):
            try:
                installation.cmd_doctor(None)
            except SystemExit as stopped:
                code = stopped.code
        return "\n".join(said), code

    def test_it_names_the_version_and_passes(self):
        said, code = self.doctor_says()
        self.assertEqual(code, 0, said)
        self.assertIn("locked from create-suede 0.14.0\n", said)
        self.assertNotIn("FAIL", said)

    def test_the_github_sign_in_is_checked_except_on_a_scratch_disk_which_has_none(self):
        self.assertIn("skip gh authenticated", self.doctor_says()[0])
        with mock.patch.object(lib, "ROOT", ""), self.running_from(self.lock):
            self.assertIn("gh authenticated", [check.label for check in installation.doctor_checks()])

    def assert_fails(self, *labels):
        said, code = self.doctor_says()
        self.assertEqual((re.findall(r"^FAIL (.*?): ", said, re.M), code), (list(labels), 1))

    def test_a_plugin_left_from_an_older_version_fails(self):
        write(self.lock, "plugin/skills/retro/SKILL.md", "newer\n")
        self.assert_fails("installed plugin matches the locked copy")

    def test_a_note_that_claude_code_leaves_in_the_plugin_does_not_fail(self):
        write(installation.installed_plugin_path(), ".orphaned_at", "1797746400000")
        self.assertEqual(self.doctor(), [])

    def test_only_the_plugin_of_another_marketplace_fails(self):
        installed = installation.read_json(installation.INSTALLED_PLUGINS)["plugins"]
        installation.write_json(installation.INSTALLED_PLUGINS,
                                {"plugins": {"suede@suede-home": installed["suede@suede"]}})
        self.assert_fails("suede@suede installed", "installed plugin matches the locked copy",
                          "suede@suede-home removed")

    def test_a_second_guard_hook_fails(self):
        managed = self.managed()
        managed["hooks"]["PreToolUse"].append(dict(HOOK, matcher="Read"))
        installation.write_json(installation.MANAGED_SETTINGS, managed)
        self.assertIn("one guard hook in the managed settings", self.doctor())

    def test_a_deny_rule_that_went_missing_fails(self):
        installation.write_json(installation.MANAGED_SETTINGS,
                                {**self.managed(), "permissions": {"deny": ["Read(//diary/**)"]}})
        self.assert_fails("managed settings hold the locked copy's rules")

    def test_a_sandbox_that_is_switched_off_fails(self):
        for sandbox in ({"enabled": False}, None):
            installation.write_json(installation.MANAGED_SETTINGS, {**self.managed(), "sandbox": sandbox})
            self.assert_fails("safety floor locked (managed settings present)",
                              "managed settings hold the locked copy's rules")

    def test_auto_mode_that_is_not_the_default_fails(self):
        installation.write_json(installation.USER_SETTINGS, {"permissions": {"defaultMode": "plan"}, "env": AS_SUEDE})
        os.remove(installation.settings_record())
        self.assert_fails("auto mode is the default")

    def test_a_default_mode_that_the_person_chose_is_a_note(self):
        for permissions in ({"defaultMode": "plan"}, {}):
            installation.write_json(installation.USER_SETTINGS, {"permissions": permissions, "env": AS_SUEDE})
            said, code = self.doctor_says()
            self.assertEqual(code, 0, said)
            self.assertIn("note auto mode is not the default: ", said)

    def test_each_failure_says_what_clears_it(self):
        os.remove(installation.MANAGED_SETTINGS)
        self.run_program(["claude", "plugin", "uninstall", "suede@suede"])
        self.missing.add("gitleaks")
        update = "run `suede --root %s update`" % self.disk
        self.assertEqual(re.findall(r"^FAIL (.*?): (.*)$", self.doctor_says()[0], re.M), [
            ("safety floor locked (managed settings present)", update),
            ("one guard hook in the managed settings", update),
            ("managed settings hold the locked copy's rules", update),
            ("suede@suede installed", update),
            ("installed plugin matches the locked copy", update),
            ("gitleaks installed (secret scanning)", "run `brew install gitleaks`")])
        self.missing.remove("gitleaks")
        self.update()
        self.assertEqual(self.doctor(), [])


if __name__ == "__main__":
    unittest.main()
