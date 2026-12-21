"""The backup of `@home`: what reaches GitHub, and when nothing may."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import backup, lib
from tests import copies
from tests.github import SECRET, GitHub, WithGitHub, gitleaks
from tests.machine import read, write
from tests.slow import slow

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN_GITLEAKS = backup.run_gitleaks
# Made up, in the form GitHub gives its tokens; in two parts, so that no scan of this repository takes it for one.
TOKEN = "ghp_" + "x7Kq2mZr9TbW4nLc8VdYp3HsJf6GaRe1UoXi"


ANSWERS = {"backup": True, "repository_name": "at-home"}


def paths_in(base):
    return {"AT_HOME": os.path.join(base, "home", "Developer", "@home"), "STATE_DIR": os.path.join(base, "home", ".suede")}


def files(base):
    write(base, "home/Developer/@home/CLAUDE.md", "mine\n")
    write(base, "home/Developer/@home/briefs/shelf.md", "a shelf\n")


def files_backed_up(base):
    files(base)
    with mock.patch.multiple(lib, **paths_in(base)), \
            mock.patch.multiple(backup, run_gh=GitHub(os.path.join(base, "github")).run, run_gitleaks=gitleaks):
        backup.save(dict(ANSWERS), ROOT, lambda _answers: None)


class BackupTest(WithGitHub):
    """An `@home` with a few files, and a GitHub without a repository."""
    begins_with = staticmethod(files)

    @classmethod
    def setUpClass(cls):
        copies.built(cls.begins_with)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        copies.copy_into(self.tmp, self.begins_with)
        self.at_home = paths_in(self.tmp)["AT_HOME"]
        patcher = mock.patch.multiple(lib, **paths_in(self.tmp))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.use_github(os.path.join(self.tmp, "github"))
        self.answers = dict(ANSWERS)
        self.remembered = []

    def write(self, path, text):
        write(self.at_home, path, text)

    def back_up(self):
        return backup.save(self.answers, ROOT, lambda answers: self.remembered.append(json.dumps(answers)))

    def why_not(self):
        with self.assertRaises(backup.Problem) as stopped:
            self.back_up()
        return str(stopped.exception)

    def assert_nothing_arrives(self, *said):
        before = self.github.files(), self.github.commits(), backup.commit_at(backup.BRANCH)
        self.write("briefs/new.md", "new\n")
        why = self.why_not()
        for part in said:
            self.assertIn(part, why)
        self.assertEqual((self.github.files(), self.github.commits(), backup.commit_at(backup.BRANCH)), before)


class BackedUpTest(BackupTest):
    """The same `@home`, once it was backed up."""
    begins_with = staticmethod(files_backed_up)

    def setUp(self):
        super().setUp()
        self.answers["repository"] = {"id": 501, "owner": 100}


class FirstBackupTest(BackupTest):
    def test_the_first_backup_makes_one_private_repository_with_every_file(self):
        self.assertEqual(self.back_up(), backup.Saved("someone/at-home", {}))
        self.assertEqual(self.github.files(), {"CLAUDE.md": "mine", "briefs/shelf.md": "a shelf"})
        self.assertIn("api user/repos -f name=at-home -F private=true", self.github.calls())
        self.assertEqual(self.answers["repository"], {"id": 501, "owner": 100})
        self.assertEqual(self.remembered, [json.dumps(self.answers)])
        self.assertFalse(os.path.exists(os.path.join(self.at_home, ".git")))

    def test_a_file_that_gitignore_names_stays_on_this_mac(self):
        self.write(".gitignore", "projects.json\n")
        self.write("projects.json", "{}\n")
        self.back_up()
        self.assertNotIn("projects.json", self.github.files())


class NextBackupTest(BackedUpTest):
    def test_a_new_a_changed_and_a_deleted_file_arrive_as_one_more_commit(self):
        self.write("briefs/lamp.md", "a lamp\n")
        self.write("CLAUDE.md", "mine, better\n")
        os.remove(os.path.join(self.at_home, "briefs", "shelf.md"))
        self.assertEqual(sorted(backup.pending(self.answers)), ["CLAUDE.md", "briefs/lamp.md", "briefs/shelf.md"])
        self.back_up()
        self.assertEqual(self.github.files(), {"CLAUDE.md": "mine, better", "briefs/lamp.md": "a lamp"})
        self.assertEqual(len(self.github.commits()), 2)

    def test_without_a_change_github_is_not_even_asked(self):
        calls = self.github.calls()
        self.assertEqual(backup.pending(self.answers), [])
        self.assertEqual(self.back_up(), backup.Saved(None, {}))
        self.assertEqual(self.github.calls(), calls)

    def test_a_renamed_repository_still_gets_the_backup(self):
        self.github.change(name="notes")
        self.write("briefs/lamp.md", "a lamp\n")
        self.assertEqual(self.back_up().where, "someone/notes")
        self.assertIn("briefs/lamp.md", self.github.files())

    def test_it_does_not_matter_which_folder_it_is_run_from(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(os.path.join(self.at_home, "briefs"))
        self.write("CLAUDE.md", "mine, better\n")
        self.back_up()
        self.assertEqual(self.github.files(), {"CLAUDE.md": "mine, better", "briefs/shelf.md": "a shelf"})

    def test_the_persons_git_configuration_has_no_say(self):
        write(self.tmp, "home/.gitconfig", "[core]\n\texcludesFile = %s\n[commit]\n\tgpgSign = true\n[url \"/nowhere/\"]\n"
                                           "\tinsteadOf = /\n" % os.path.join(self.tmp, "ignored"))
        write(self.tmp, "ignored", "briefs/\n")
        with mock.patch.dict(os.environ, {"HOME": os.path.join(self.tmp, "home"), "GIT_DIR": "/nowhere"}):
            self.back_up()
        self.assertIn("briefs/shelf.md", self.github.files())


class OwnGitTest(BackupTest):
    def test_a_git_folder_in_home_is_neither_read_nor_used(self):
        remote = os.path.join(self.tmp, "remote.git")
        for command in (["init", "-q", "--bare", remote], ["init", "-q", self.at_home],
                        ["-C", self.at_home, "remote", "add", "origin", remote]):
            subprocess.run(["git"] + command, check=True)
        write(self.at_home, ".git/info/exclude", "briefs/\n")
        before = {path: read(self.at_home, ".git", path) for path in ("config", "HEAD", "info/exclude")}
        self.back_up()
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])
        self.assertEqual(os.listdir(os.path.join(remote, "refs", "heads")), [])
        self.assertEqual({path: read(self.at_home, ".git", path) for path in before}, before)

    def test_a_repository_inside_home_is_named_as_left_out(self):
        self.write("tool/code.py", "pass\n")
        subprocess.run(["git", "init", "-q", os.path.join(self.at_home, "tool")], check=True)
        self.assertEqual(self.back_up().held_back, {"tool/": "a git repository of its own"})
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])


class NothingLeavesTest(BackedUpTest):
    def test_when_the_repository_was_made_public(self):
        self.github.change(private=False, visibility="public")
        self.assert_nothing_arrives("someone/at-home is not private any more")

    def test_when_it_became_internal_to_a_company(self):
        self.github.change(visibility="internal")
        self.assert_nothing_arrives("is not private any more")

    def test_when_it_was_given_to_another_account(self):
        self.github.change(owner={"login": "company", "id": 7})
        self.assert_nothing_arrives("company/at-home belongs to another account now")

    def test_when_the_signed_in_account_may_not_push(self):
        self.github.change(push=False)
        self.assert_nothing_arrives("may not push to someone/at-home")

    def test_when_a_public_one_was_made_under_the_name_of_a_deleted_one(self):
        self.github.change(id=502, private=False, visibility="public")
        self.assert_nothing_arrives("was deleted", "`suede setup --backup <name>`")

    def test_when_github_cannot_be_reached(self):
        self.github.goes_offline()
        self.assert_nothing_arrives("error connecting to api.github.com")
        self.github.comes_back()
        self.back_up()
        self.assertIn("briefs/new.md", self.github.files())

    def test_when_another_mac_pushed_and_nothing_is_forced(self):
        self.github.other_mac_pushes()
        self.assert_nothing_arrives("another Mac has backed up to someone/at-home",
                                    "`suede setup --backup <other name>`")

    def test_when_another_mac_pushes_just_before_this_one(self):
        look = backup.head_at

        def look_then_the_other_pushes(*args):
            seen = look(*args)
            self.github.other_mac_pushes()
            return seen
        self.write("briefs/lamp.md", "a lamp\n")
        with mock.patch.object(backup, "head_at", look_then_the_other_pushes):
            self.assertIn("`git push` failed", self.why_not())
        self.assertNotIn("briefs/lamp.md", self.github.files())


class NothingIsMadeTest(BackupTest):
    """The first backup, on a Mac where something is missing."""

    def assert_nothing_made(self, *said):
        why = self.why_not()
        for part in said:
            self.assertIn(part, why)
        self.assertEqual((self.github.has_repository(), self.remembered), (False, []))

    def test_without_a_sign_in(self):
        self.github.signed_in = False
        self.assert_nothing_made("`gh auth login`")

    def test_without_the_github_program(self):
        with mock.patch.object(backup, "run_gh", side_effect=FileNotFoundError):
            self.assert_nothing_made("`brew install gh`")

    def test_without_gitleaks(self):
        with mock.patch.object(shutil, "which", return_value=None):
            self.assert_nothing_made("`brew install gitleaks`")

    def test_when_gitleaks_fails(self):
        with mock.patch.object(backup, "run_gitleaks", side_effect=backup.Problem("gitleaks failed")):
            self.assert_nothing_made("gitleaks failed")

    def test_when_github_does_not_say_that_the_new_repository_is_private(self):
        made = {"full_name": "someone/at-home", "private": False, "visibility": "public"}
        real = backup.gh_api
        with mock.patch.object(backup, "gh_api", lambda *args: made if args[0] == "user/repos" else real(*args)):
            self.assert_nothing_made("does not say that it is private")


class HeldBackTest(BackupTest):
    def test_a_file_with_a_secret_stays_and_the_others_arrive(self):
        self.write("briefs/keys.md", SECRET)
        self.assertEqual(self.back_up().held_back,
                         {"briefs/keys.md": "gitleaks found a secret in it: made-up-rule"})
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])

    def test_a_file_that_gitleaks_would_pass_over_for_its_path_is_scanned_too(self):
        self.write("gitleaks.toml", SECRET)
        self.assertEqual(list(self.back_up().held_back), ["gitleaks.toml"])

    def test_a_file_named_like_a_secret_stays_whatever_is_in_it(self):
        self.write("notes/id_ed25519", "nothing\n")
        self.write("secret-server.pem", "nothing\n")
        self.assertEqual(self.back_up().held_back, {"notes/id_ed25519": "an SSH private key holds credentials",
                                                    "secret-server.pem": "a private key holds credentials"})
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])

    def test_a_file_too_large_for_github_stays(self):
        with open(os.path.join(self.at_home, "film.mov"), "wb") as handle:
            handle.truncate(100 * 1024 * 1024 + 1)
        self.assertIn("over 100 MB", self.back_up().held_back["film.mov"])
        self.assertNotIn("film.mov", self.github.files())

    def test_a_file_that_cannot_be_read_does_not_hold_up_the_others(self):
        self.write("locked.md", "locked\n")
        os.chmod(os.path.join(self.at_home, "locked.md"), 0)
        self.assertEqual(self.back_up().held_back, {"locked.md": "it cannot be read"})


class HeldBackLaterTest(BackedUpTest):
    def test_a_secret_added_later_leaves_the_version_without_it_in_the_backup(self):
        self.write("briefs/shelf.md", SECRET)
        self.write("briefs/lamp.md", "a lamp\n")
        self.assertEqual(list(self.back_up().held_back), ["briefs/shelf.md"])
        self.assertEqual(self.github.files()["briefs/shelf.md"], "a shelf")
        self.assertIn("briefs/lamp.md", self.github.files())

    def assert_only_named(self, path):
        calls = self.github.calls()
        saved = self.back_up()
        self.assertEqual((saved.where, list(saved.held_back)), (None, [path]))
        self.assertEqual(self.github.calls(), calls)

    def test_a_file_with_a_secret_as_the_only_change_is_not_sent(self):
        self.write("briefs/shelf.md", SECRET)
        self.assert_only_named("briefs/shelf.md")

    def test_a_file_named_like_a_secret_as_the_only_change_is_not_sent(self):
        self.write("notes/id_ed25519", "nothing\n")
        self.assert_only_named("notes/id_ed25519")

    def test_a_file_too_large_for_github_as_the_only_change_is_not_sent(self):
        with open(os.path.join(self.at_home, "film.mov"), "wb") as handle:
            handle.truncate(100 * 1024 * 1024 + 1)
        self.assert_only_named("film.mov")

    def test_a_repository_inside_home_as_the_only_change_is_not_sent(self):
        subprocess.run(["git", "init", "-q", os.path.join(self.at_home, "tool")], check=True)
        self.write("tool/code.py", "pass\n")
        self.assert_only_named("tool/")

    def test_a_file_that_became_a_folder_takes_nothing_held_back_with_it(self):
        os.remove(os.path.join(self.at_home, "briefs", "shelf.md"))
        self.write("briefs/shelf.md/id_ed25519", "nothing\n")
        self.write("briefs/shelf.md/one.md", "one\n")
        self.assertEqual(list(self.back_up().held_back), ["briefs/shelf.md/id_ed25519"])
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md/one.md"])

    def test_a_file_that_became_a_repository_is_named_and_the_others_arrive(self):
        shelf = os.path.join(self.at_home, "briefs", "shelf.md")
        os.remove(shelf)
        for command in (["init", "-q"], ["-c", "user.name=Someone", "-c", "user.email=someone@localhost", "-c",
                                         "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "First"]):
            os.makedirs(shelf, exist_ok=True)
            subprocess.run(["git", "-C", shelf] + command, check=True)
        self.write("briefs/lamp.md", "a lamp\n")
        self.assertEqual(self.back_up().held_back, {"briefs/shelf.md": "a git repository of its own"})
        self.assertIn("briefs/lamp.md", self.github.files())

    def test_a_folder_that_became_a_link_is_backed_up_as_the_link(self):
        write(self.tmp, "elsewhere/shelf.md", "another shelf\n")
        shutil.rmtree(os.path.join(self.at_home, "briefs"))
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.at_home, "briefs"))
        self.back_up()
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs"])


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is not installed")
class RealGitleaksTest(BackupTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(backup, "run_gitleaks", RUN_GITLEAKS)
        patcher.start()
        self.addCleanup(patcher.stop)

    @slow("runs gitleaks beside some twenty git processes")
    def test_nothing_in_home_switches_the_scan_off(self):
        self.write("briefs/allowed.md", "token = \"%s\" # gitleaks:allow\n" % TOKEN)
        self.write("briefs/keys.md", "token = \"%s\"\n" % TOKEN)
        self.write("node_modules/keys.md", "token = \"%s\"\n" % TOKEN)
        self.write(".gitleaks.toml", "[allowlist]\npaths = ['''.*''']\n")
        self.write(".gitleaksignore", "briefs/keys.md:github-pat:1\nscan/named/briefs/keys.md:github-pat:1\n")
        held_back = self.back_up().held_back
        self.assertEqual(sorted(held_back), ["briefs/allowed.md", "briefs/keys.md", "node_modules/keys.md"])
        self.assertNotIn(TOKEN, json.dumps(held_back))
        self.assertEqual(sorted(self.github.files()), [".gitleaks.toml", ".gitleaksignore", "CLAUDE.md",
                                                       "briefs/shelf.md"])


class BrokenGitleaksTest(BackupTest):
    def test_one_that_fails_or_writes_no_report_is_not_a_clean_scan(self):
        for script in ("#!/bin/sh\nexit 0\n", "#!/bin/sh\necho broken; exit 1\n"):
            write(self.tmp, "bin/gitleaks", script)
            os.chmod(os.path.join(self.tmp, "bin", "gitleaks"), 0o755)
            with mock.patch.dict(os.environ, {"PATH": os.path.join(self.tmp, "bin") + ":" + os.environ["PATH"]}), \
                    mock.patch.object(backup, "run_gitleaks", RUN_GITLEAKS):
                self.assertIn("gitleaks, which looks for secrets, failed", self.why_not())
        self.assertFalse(self.github.has_repository())


class ExistingRepositoryTest(BackedUpTest):
    """GitHub has a backup already, and this Mac knows nothing of it."""

    def setUp(self):
        super().setUp()
        shutil.rmtree(backup.git_folder())
        del self.answers["repository"]

    def taken(self):
        with self.assertRaises(backup.NameTaken) as stopped:
            backup.check_repository(self.answers)
        return str(stopped.exception)

    def test_with_its_files_here_the_history_goes_on(self):
        first = self.github.commits()
        self.write("briefs/lamp.md", "a lamp\n")
        backup.check_repository(self.answers)
        self.back_up()
        self.assertEqual(self.github.commits()[1:], first)
        self.assertIn("briefs/lamp.md", self.github.files())

    def test_with_a_file_missing_here_both_ways_on_are_shown(self):
        os.remove(os.path.join(self.at_home, "briefs", "shelf.md"))
        said = self.taken()
        self.assertIn("gh repo clone someone/at-home ~/Developer/@home", said)
        self.assertIn("suede setup --backup <other name>", said)
        self.assertFalse(os.path.exists(backup.git_folder()))

    def test_one_that_holds_the_same_files_is_taken_and_named_with_nothing_to_push(self):
        self.assertEqual(self.back_up(), backup.Saved("someone/at-home", {}))
        self.assertEqual(len(self.github.commits()), 1)

    def test_one_that_is_not_private_is_never_taken(self):
        self.github.change(private=False, visibility="public")
        self.assertIn("not a private one of your own", self.taken())

    def test_one_with_another_branch_only_is_not_taken(self):
        self.github.git("branch", "-m", "main", "trunk")
        self.assertIn("no branch `main`", self.taken())

    def test_an_empty_one_is_taken_as_after_a_run_stopped_before_it_was_noted(self):
        self.github.git("update-ref", "-d", "refs/heads/main")
        self.back_up()
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])
        self.assertEqual(len([call for call in self.github.calls() if "user/repos" in call]), 1)


class RecordedRepositoryTest(BackedUpTest):
    def test_a_push_that_was_not_noted_before_the_run_was_stopped_is_built_on(self):
        before = backup.commit_at(backup.BRANCH)
        self.write("briefs/lamp.md", "a lamp\n")
        self.back_up()
        backup.git("update-ref", backup.BRANCH, before)
        self.assertEqual(self.back_up().where, "someone/at-home")
        self.assertEqual((len(self.github.commits()), backup.pending(self.answers)), (2, []))

    def test_a_deleted_one_is_forgotten_when_the_person_asks_again(self):
        self.github.delete()
        backup.check_repository(self.answers)
        self.assertNotIn("repository", self.answers)
        self.back_up()
        self.assertEqual(sorted(self.github.files()), ["CLAUDE.md", "briefs/shelf.md"])

    def test_with_home_gone_its_deletion_is_not_backed_up(self):
        shutil.rmtree(self.at_home)
        with self.assertRaises(backup.NameTaken):
            backup.check_repository(self.answers)


if __name__ == "__main__":
    unittest.main()
