"""`suede setup`, `@home` and the user settings, from a scratch package onto a scratch disk."""
import json
import os
import shutil
import sys
import unittest
from unittest import mock

from suede import backup, cli, home, identity, installation, lib
from tests.github import SECRET
from tests.machine import ScratchMachine, write

AS_SUEDE = {identity.SWITCH: identity.SUEDE}
FILES = ["CLAUDE.md", "suede.md", "preferences.md", ".gitignore"]


class Killed(BaseException):
    """Stands in for `kill -9`: no handler in the code sees it."""


class NewPersonTest(ScratchMachine):
    def test_setup_puts_everything_in_place_and_says_so_step_by_step(self):
        said = self.set_up("--backup")
        shown = [line for line in said.splitlines() if line.startswith("\u2713")]
        self.assertEqual(shown, ["\u2713 Locked the guard", "\u2713 Installed the plugin and settings",
                                 "\u2713 Made " + self.at_home, "\u2713 Backed up to someone/at-home (private)"])
        self.assertTrue(said.startswith("Suede will add to this Mac:\n  " + self.lock), said)
        self.assertTrue(said.endswith("Next: cd %s && claude\n" % self.at_home), said)
        self.assertEqual(sorted(os.listdir(self.at_home)), sorted(FILES + ["briefs"]))
        self.assertEqual(sorted(self.github.files()), sorted(FILES))
        self.assertEqual(self.doctor(), [])

    def test_the_users_memory_holds_their_preferences_and_suedes_mechanics(self):
        self.set_up()
        self.assertEqual(self.read_at_home("preferences.md"), "## How to write to me\n\nBriefly.\n")
        self.assertEqual(lib.read_if_there(installation.USER_MEMORY),
                         "<!-- suede:begin -->\n## How to write to me\n\nBriefly.\n\n## Suede mechanics\n\n"
                         "- Never push to main.\n<!-- suede:end -->\n")

    def test_setup_and_update_again_ask_nothing_and_change_nothing(self):
        self.set_up("--backup")
        before = self.files_on_disk()
        self.assertEqual(self.suede("setup"), "Suede is already set up.\n")
        self.assertIn("is in place already", self.update())
        self.assertEqual(self.files_on_disk(), before)

    def test_without_a_backup_it_says_how_to_add_one_and_that_works_later(self):
        said = self.set_up("--no-backup")
        self.assertIn("`suede setup --backup` adds that later", said)
        self.assertEqual((self.github.calls(), self.doctor()), ([], []))
        self.assertIn("\u2713 Backed up to someone/at-home (private)", self.set_up("--backup"))
        self.assertEqual(sorted(self.github.files()), sorted(FILES))

    def test_the_backup_can_be_turned_off_and_on_again_and_github_keeps_what_it_has(self):
        self.set_up("--backup")
        self.assertIn("What is on GitHub stays there", self.set_up("--no-backup"))
        self.write_at_home("briefs/lamp.md", "a lamp\n")
        self.update()
        self.assertEqual(sorted(self.github.files()), sorted(FILES))
        self.set_up("--backup")
        self.assertIn("briefs/lamp.md", self.github.files())
        self.assertEqual(len(self.github.commits()), 2)


class QuestionTest(ScratchMachine):
    def test_yes_makes_the_backup(self):
        self.answer("y")
        self.assertIn("\u2713 Backed up to", self.suede("setup"))

    def test_enter_and_n_mean_no(self):
        for text in ("", "n"):
            self.answer(text)
            self.assertIn("`suede setup --backup` adds that later", self.suede("setup"))
            self.assertEqual(self.github.calls(), [])
            shutil.rmtree(self.disk)

    def test_ctrl_c_and_escape_change_nothing(self):
        for text in (KeyboardInterrupt(), "\x1b", EOFError()):
            self.answer(text)
            before = self.files_on_disk()
            said = self.suede("setup")
            self.assertTrue(said.rstrip().endswith("Cancelled. Nothing changed.\n1"), said)
            self.assertEqual((self.steps, self.files_on_disk()), ([], before))

    def test_a_flag_or_an_earlier_answer_settles_it(self):
        self.answer("y")
        self.set_up("--no-backup")
        self.write_at_home("suede.md", "")
        self.suede("setup")
        self.asked.assert_not_called()

    def test_without_a_terminal_both_flags_are_named_and_nothing_is_written(self):
        before = self.files_on_disk()
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: False)):
            said = self.suede("setup")
        self.assertIn("Answer with `suede setup --backup` or `suede setup --no-backup`", said)
        self.assertEqual((self.code, self.files_on_disk()), (1, before))


class SetupRefusesTest(ScratchMachine):
    def assert_refused(self, *said, flags=("--backup",)):
        before = self.files_on_disk()
        shown = self.set_up(*flags)
        for part in said:
            self.assertIn(part, shown)
        after = {path: when for path, when in self.files_on_disk().items() if "/github/" not in path}
        self.assertEqual((self.code, self.steps, after), (1, [], before))

    def test_without_claude_it_names_the_fix(self):
        self.missing = {"claude"}
        self.assert_refused("Claude Code is not installed", "https://claude.ai/install.sh", "Nothing was changed")

    def test_on_another_system_than_macos(self):
        with mock.patch.object(lib, "ROOT", ""), mock.patch.object(sys, "platform", "linux"):
            self.assert_refused("this is not a Mac")

    def test_when_home_is_a_suede_home_checkout(self):
        self.write_at_home("plugin/scripts/suede/cli.py", "")
        self.assert_refused("is a suede-home checkout", "Nothing was changed")

    def test_when_home_is_a_file(self):
        write(self.disk, "home/Developer/@home", "")
        self.assert_refused("is not a folder")

    def test_when_the_name_is_taken_on_github(self):
        self.set_up("--backup")
        shutil.rmtree(self.disk)
        os.makedirs(self.disk)
        self.assert_refused("gh repo clone someone/at-home ~/Developer/@home", "suede setup --backup <other name>",
                            "Nothing was changed")

    def test_a_name_that_github_would_change(self):
        self.assert_refused("someone/notes cannot be the name", flags=("--backup", "someone/notes"))

    def test_at_night(self):
        with mock.patch.dict(os.environ, {lib.NIGHT_MARKER: "1"}), self.running_from(self.package):
            for command in (["setup"], ["setup", "--no-backup"]):
                with self.assertRaises(SystemExit) as stopped:
                    cli.main(command)
                self.assertIn("the night session cannot run `suede setup`", str(stopped.exception.code))
        self.assertFalse(os.path.exists(self.at_home))

    def test_answers_that_cannot_be_read_are_not_taken_for_none(self):
        write(self.disk, "home/.suede/setup.json", "{ half")
        self.assert_refused("home/.suede/setup.json is not valid JSON")

    def test_user_settings_that_cannot_be_read_are_named_and_left_alone(self):
        write(self.disk, installation.USER_SETTINGS, "{}")
        os.chmod(installation.USER_SETTINGS, 0)
        self.assert_refused("cannot read %s (Permission denied)" % installation.USER_SETTINGS)


class BackupLaterTest(ScratchMachine):
    """Whatever is wrong with the backup, Suede itself is set up, and the next update makes the backup."""

    def assert_made_by_the_next_update(self, said, fix):
        self.assertIn("\u2717 Not backed up: ", said)
        self.assertIn(fix, said)
        self.assertEqual((self.code, self.doctor(), self.github.has_repository()), (0, [], False))
        self.missing, self.github.signed_in = set(), True
        self.assertIn("\u2713 Backed up to someone/at-home (private)", self.update())
        self.assertEqual(sorted(self.github.files()), sorted(FILES))

    def test_without_a_github_sign_in(self):
        self.github.signed_in = False
        self.assert_made_by_the_next_update(self.set_up("--backup"), "gh auth login")

    def test_without_gitleaks(self):
        self.missing = {"gitleaks"}
        said = self.set_up("--backup")
        self.missing = set()
        self.assert_made_by_the_next_update(said, "brew install gitleaks")

    def test_a_file_that_is_held_back_is_named(self):
        self.write_at_home("briefs/keys.md", SECRET)
        said = self.set_up("--backup")
        self.assertIn("briefs/keys.md: gitleaks found a secret in it", said)
        self.assertNotIn(SECRET, said)
        self.assertNotIn("briefs/keys.md", self.github.files())


class StoppedSetupTest(ScratchMachine):
    def stop_at(self, module, name):
        with mock.patch.object(module, name, side_effect=Killed), self.assertRaises(Killed):
            self.set_up("--backup")

    def assert_the_next_run_finishes(self, *words):
        with mock.patch("sys.stdin", mock.Mock(isatty=lambda: False)):
            said = self.suede(*words)
        self.assertEqual((self.code, self.doctor()), (0, []), said)
        self.assertEqual(sorted(self.github.files()), sorted(FILES))
        self.assertEqual(len([call for call in self.github.calls() if "user/repos" in call]), 1)
        self.assertIn("is in place already", self.update())

    def test_before_the_lock(self):
        self.stop_at(installation, "stage")
        self.assert_the_next_run_finishes("setup")

    def test_after_the_lock(self):
        self.stop_at(installation, "cmd_install")
        self.assert_the_next_run_finishes("update")

    def test_after_home_was_made(self):
        self.stop_at(installation, "back_up")
        self.assert_the_next_run_finishes("update")

    def test_between_making_the_repository_and_noting_it(self):
        self.stop_at(backup, "remember_repository")
        self.assert_the_next_run_finishes("update")


class OwnFilesTest(ScratchMachine):
    """What the person wrote in `@home` is theirs."""

    def test_an_existing_home_keeps_its_files_and_gains_one_line(self):
        self.write_at_home("notes.md", "notes\n")
        self.write_at_home("CLAUDE.md", "Mine.\r\n")
        self.write_at_home(".gitignore", "drafts/")
        said = self.set_up()
        self.assertIn("the line `@suede.md` in your CLAUDE.md", said)
        self.assertEqual(self.read_at_home("notes.md"), "notes\n")
        self.assertEqual(lib.read_if_there(home.path_of("CLAUDE.md")), "@suede.md\n\nMine.\r\n")
        self.assertEqual(self.read_at_home(".gitignore"), "drafts/\nprojects.json\n.DS_Store\n")

    def test_a_newer_package_leaves_what_they_wrote_and_passes_their_preferences_on(self):
        self.set_up("--backup")
        self.write_at_home("briefs/shelf.md", "a shelf\n")
        self.write_at_home("preferences.md", "Write in verse.\n")
        self.write_at_home("CLAUDE.md", "No import, on purpose.\n")
        said = self.update(self.new_package("0.15.0", {"templates/at-home/suede.md": "# Better\n",
                                                       "templates/at-home/gitignore": "projects.json\n.DS_Store\ntmp/\n"}))
        for path in ("suede.md", ".gitignore"):
            self.assertIn("  %s: %s\n" % (self.at_home, path), said)
        self.assertIn("  the backup: briefs/shelf.md\n", said)
        self.assertIn("\u2713 Updated " + self.at_home, said)
        self.assertEqual([self.read_at_home(path) for path in ("briefs/shelf.md", "preferences.md", "CLAUDE.md")],
                         ["a shelf\n", "Write in verse.\n", "No import, on purpose.\n"])
        self.assertIn("Write in verse.\n\n## Suede mechanics", lib.read_if_there(installation.USER_MEMORY))
        self.assertTrue(self.read_at_home("suede.md").endswith("# Better\n"))
        self.assertTrue(self.read_at_home(".gitignore").endswith("tmp/\n"))
        self.assertNotIn("suede.edited.md", os.listdir(self.at_home))
        self.assertIn("briefs/shelf.md", self.github.files())

    def test_a_change_to_home_alone_is_backed_up_by_update(self):
        self.set_up("--backup")
        self.write_at_home("briefs/shelf.md", "a shelf\n")
        self.assertIn("\u2713 Backed up to", self.update())
        self.assertEqual(self.steps, [])

    def test_their_changes_to_suede_md_are_kept_beside_it(self):
        self.set_up()
        for number, name in enumerate(("suede.edited.md", "suede.edited.2.md")):
            edited = self.read_at_home("suede.md") + "And mine, %d.\n" % number
            self.write_at_home("suede.md", edited)
            said = self.update()
            self.assertIn("Your version is now %s: move your changes to CLAUDE.md" % home.path_of(name), said)
            self.assertEqual(self.read_at_home(name), edited)
            self.assertTrue(self.read_at_home("suede.md").endswith("\n# Orchestrator\n"))

    def test_the_first_line_of_suede_md_says_that_it_is_replaced(self):
        self.set_up()
        self.assertRegex(self.read_at_home("suede.md").splitlines()[0],
                         r"^<!-- Suede replaces this file on every update\. .*CLAUDE\.md\. sha256:[0-9a-f]{64} -->$")

    def test_with_home_gone_update_stops_and_setup_asks_for_the_backup_to_be_put_back(self):
        self.set_up("--backup")
        shutil.rmtree(self.at_home)
        before = self.files_on_disk()
        self.assertIn("is gone. Nothing was changed", self.update())
        self.assertIn("gh repo clone someone/at-home", self.suede("setup"))
        self.assertEqual(self.files_on_disk(), before)


def settings_with(**changes):
    shipped = {"permissions": {"defaultMode": "auto"}, "env": {"GIT_CONFIG_COUNT": "1"},
               "sandbox": {"network": {"allowedDomains": ["github.com", "pypi.org"]}}, **changes}
    return {"machine/settings.user.json": json.dumps(shipped)}


class UserSettingsTest(ScratchMachine):
    def setUp(self):
        super().setUp()
        self.package = self.new_package("0.14.0", settings_with())

    def change(self, **settings):
        installation.write_json(installation.USER_SETTINGS, {**self.settings(), **settings})

    def domains(self):
        return self.settings()["sandbox"]["network"]["allowedDomains"]

    def test_what_the_person_changed_or_removed_since_stays_so(self):
        self.set_up()
        self.change(permissions={"defaultMode": "plan"}, sandbox={"network": {"allowedDomains": ["github.com"]}})
        self.assertIn("is in place already", self.update())
        self.update(self.new_package("0.15.0", settings_with(
            permissions={"defaultMode": "other"},
            sandbox={"network": {"allowedDomains": ["github.com", "pypi.org", "jsr.io"]}})))
        self.assertEqual(self.settings()["permissions"], {"defaultMode": "plan"})
        self.assertEqual(self.domains(), ["github.com", "jsr.io"])

    def test_a_whole_section_that_the_person_removed_stays_removed(self):
        self.set_up()
        settings = self.settings()
        del settings["sandbox"]
        installation.write_json(installation.USER_SETTINGS, settings)
        self.update(self.new_package("0.15.0", settings_with(model="opus")))
        self.assertNotIn("sandbox", self.settings())
        self.assertEqual(self.settings()["model"], "opus")

    def test_a_line_that_suede_no_longer_ships_goes_unless_it_was_the_persons_own(self):
        installation.write_json(installation.USER_SETTINGS,
                                {"sandbox": {"network": {"allowedDomains": ["pypi.org", "example.org"]}}, "hooks": {}})
        self.set_up()
        self.assertEqual(self.domains(), ["pypi.org", "example.org", "github.com"])
        self.update(self.new_package("0.15.0", settings_with(env={}, sandbox={"network": {"allowedDomains": []}})))
        self.assertEqual(self.domains(), ["pypi.org", "example.org"])
        self.assertNotIn("GIT_CONFIG_COUNT", self.settings()["env"])
        self.assertEqual(self.settings()["hooks"], {})

    def test_a_changed_value_arrives_when_the_person_left_it_alone(self):
        self.set_up()
        self.update(self.new_package("0.15.0", settings_with(permissions={"defaultMode": "other"})))
        self.assertEqual(self.settings()["permissions"], {"defaultMode": "other"})

    def test_commits_are_unsigned_and_a_person_who_signs_is_told_how_to_change_that(self):
        self.signs_commits = True
        self.assertIn("`suede setup --sign-commits`", self.set_up())
        self.assertEqual(self.settings()["env"], {"GIT_CONFIG_COUNT": "1", **AS_SUEDE})
        self.assertNotIn("--sign-commits", self.set_up("--sign-commits"))
        self.assertEqual(self.settings()["env"], AS_SUEDE)
        self.assertIn("is in place already", self.update())

    def test_signed_commits_leave_the_rest_of_the_environment_that_suede_ships(self):
        self.set_up("--no-backup", "--sign-commits")
        shipped = json.loads(settings_with()["machine/settings.user.json"])["env"]
        self.update(self.new_package("0.15.0", settings_with(env={**shipped, "PAGER": "cat"})))
        self.assertEqual(self.settings()["env"], {"PAGER": "cat", **AS_SUEDE})

    def test_the_mark_that_suede_acts_in_claudes_sessions_comes_back_when_it_was_changed_or_removed(self):
        self.set_up()
        for changed in ({**AS_SUEDE, identity.SWITCH: "ada"}, {}):
            self.change(env={"MINE": "1", **changed})
            self.assertEqual(self.doctor(), ["Claude's sessions act as Suede"])
            self.assertIn(installation.USER_SETTINGS, self.update())
            self.assertEqual((self.settings()["env"], self.doctor()), ({"MINE": "1", **AS_SUEDE}, []))

    def test_a_person_who_does_not_sign_hears_nothing_of_it(self):
        self.assertNotIn("sign", self.set_up())

    def test_settings_behind_a_link_stay_behind_it(self):
        write(self.tmp, "dotfiles/settings.json", "{}")
        os.symlink(os.path.join(self.tmp, "dotfiles", "settings.json"), installation.USER_SETTINGS)
        self.set_up()
        self.assertTrue(os.path.islink(installation.USER_SETTINGS))
        self.assertEqual(self.settings()["permissions"], {"defaultMode": "auto"})


class UpdateBeforeSetupTest(ScratchMachine):
    def test_update_says_to_run_setup_and_changes_nothing(self):
        before = self.files_on_disk()
        self.assertIn("Suede is not set up in %s. Run `suede --root %s setup`" % (self.disk, self.disk), self.update())
        self.assertEqual((self.code, self.files_on_disk()), (1, before))


if __name__ == "__main__":
    unittest.main()
