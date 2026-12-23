"""What `suede new` and `suede move` have the locked copy do on Tangled, as the person."""
import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from suede import git_access, identity, tangled_client, tangled_login, tangled_session
from suede.host_types import Offline
from tests.tangled import ADA, STUDIO, SUEDE, WithTangled, git, stand_in

SETTINGS = "https://tangled.org/ada.example/diary/settings/pipelines"


class AsThePerson(WithTangled):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(tangled_client, "DECLARED_AFTER", (0, 0)))

    def ask(self, *words):
        with self.as_ada():
            return json.loads(self.suede("on-tangled", *words))

    def refuses(self, *words):
        with self.as_ada():
            return self.refused("on-tangled", *words)

    def made(self, name):
        return stand_in.Services(self.folder).called("ada.example/" + name)

    def signs_in_to(self, handle):
        stand_in.sign_in(self.folder, handle, os.path.join(self.base, "state", identity.SESSIONS, tangled_session.PERSON))
        stand_in.change_sessions(self.folder, handle, key="a key")


class OnTangledTest(AsThePerson):
    def test_a_private_repository_is_private_and_has_ci_from_the_start(self):
        said = self.ask("create", "ada.example/diary", "--visibility", "private")
        self.assertEqual(said, {"path": "ada.example/diary", "url": "https://tangled.org/ada.example/diary",
                                "ci_trouble": None})
        made = self.made("diary")
        self.assertEqual((made["visibility"], made["declared"], made["leased"]), ("private", True, True))
        self.assertEqual(self.ask("look-up", "ada.example/diary"), {
            "path": "ada.example/diary", "url": "https://tangled.org/ada.example/diary", "has_spindle": True,
            "visibility": "private"})
        self.ask("invite", "ada.example/diary", SUEDE)
        self.assertEqual(self.made("diary")["collaborators"], [SUEDE])

    def test_a_ci_that_does_not_know_it_at_once_is_asked_again_and_the_project_is_kept_when_it_never_does(self):
        stand_in.save(os.path.join(self.folder, "ci-refuses"), 2)
        self.assertIsNone(self.ask("create", "ada.example/notes", "--visibility", "private")["ci_trouble"])
        stand_in.save(os.path.join(self.folder, "ci-refuses"), 9)
        trouble = self.ask("create", "ada.example/diary", "--visibility", "private")["ci_trouble"]
        self.assertIn("does not see the repository yet", trouble)
        self.assertIn("choose the spindle again at " + SETTINGS, trouble)
        self.assertEqual(self.made("diary")["visibility"], "private")

    def test_a_knot_that_cannot_keep_it_private_is_not_asked_to_make_it(self):
        open(os.path.join(self.folder, "no-private-repos"), "w").close()
        self.assertIn("cannot hold private repositories. Nothing was made",
                      self.refuses("create", "ada.example/diary", "--visibility", "private"))
        self.assertIsNone(self.made("diary"))
        self.assertFalse([each for each in self.requests() if "createRepo" in each])

    def test_a_public_one_is_listed_for_everyone(self):
        self.ask("create", "ada.example/atlas", "--visibility", "public")
        self.assertEqual(self.made("atlas")["visibility"], "public")
        self.assertIn("org.tangled.repo.declaration/atlas",
                      stand_in.load(os.path.join(self.folder, "public.json"))[ADA])

    def test_the_login_that_owns_it_acts_though_another_is_newer(self):
        self.signs_in_to("studio.example")
        self.assertEqual([each["handle"] for each in self.ask("logins")["logins"]], ["studio.example", "ada.example"])
        self.ask("create", "ada.example/diary", "--visibility", "private")
        self.ask("create", "studio.example/diary", "--visibility", "private")
        self.assertIsNotNone(self.made("diary"))
        self.assertIn("Run `suede login bob.example`",
                      self.refuses("create", "bob.example/diary", "--visibility", "private"))

    def test_a_login_that_ended_is_not_offered_and_without_any_it_says_what_to_run(self):
        self.signs_in_to("studio.example")
        self.ends_login("studio.example")
        self.assertEqual([each["handle"] for each in self.ask("logins")["logins"]], ["ada.example"])
        self.ends_login("ada.example")
        self.assertIn("has ended. Run `suede login studio.example`", self.refuses("logins"))
        shutil.rmtree(os.path.join(self.base, "state", identity.SESSIONS, tangled_session.PERSON))
        self.assertIn("you are not signed in to Tangled. Run `suede login <handle>`", self.refuses("logins"))

    def test_an_account_that_is_named_holds_or_the_refusal_names_it_and_no_other(self):
        self.assertIn("you are not signed in as @bob.example. Run `suede login bob.example`",
                      self.refuses("login", "bob.example"))
        self.signs_in_to("studio.example")
        self.ends_login("studio.example")
        self.assertEqual(self.ask("login", "ada.example"), {"handle": "ada.example", "did": ADA})
        self.assertIn("the login of @studio.example on Tangled has ended. Run `suede login studio.example`",
                      self.refuses("login", "studio.example"))
        self.ends_login("ada.example")
        self.assertIn("Run `suede login bob.example`", self.refuses("login", "bob.example"))

    def test_one_that_the_person_may_not_see_is_not_found(self):
        services = stand_in.Services(self.folder)
        services.make(stand_in.STUDIO, "vault", private=True)
        self.assertIsNone(self.ask("look-up", "studio.example/vault"))
        self.assertIsNone(self.ask("look-up", "studio.example/nothing"))

    def test_one_that_may_be_seen_by_whom_suede_does_not_know_is_not_said_to_be_private(self):
        self.change(visibility="unlisted", declared=True, leased=True)
        self.assertEqual(self.ask("look-up", "ada.example/pantry")["visibility"], "unlisted")

    def test_the_run_of_a_push_names_the_step_that_failed_in_a_private_repository_too(self):
        head = self.base_head()
        for facts in ({}, {"visibility": "private", "declared": True, "leased": True}):
            self.change(**facts)
            for status, shown, step in (("running", "running", None), ("success", "passed", None),
                                        ("failed", "failed", "Suede checks")):
                self.change(commits={head: status})
                run = self.ask("pipeline", "ada.example/pantry", head)
                self.assertEqual((run["state"], run["failed_step"]), (shown, step))
                self.assertIn("https://tangled.org/ada.example/pantry/pipelines/", run["link"])
        self.assertIsNone(self.ask("pipeline", "ada.example/pantry", "0" * 40))

    def test_a_private_repository_that_ci_was_never_told_of_has_the_page_to_do_it_on(self):
        self.change(visibility="private", leased=True, declared=False)
        self.assertEqual(self.ask("pipeline", "ada.example/pantry", self.base_head()), {
            "link": "https://tangled.org/ada.example/pantry/settings/pipelines", "state": "unknown", "failed_step": None})

    def test_it_is_the_persons(self):
        self.assertIn("is for the person only", self.refused("on-tangled", "logins"))
        self.assertEqual(self.requests(), [])


class KeyTest(AsThePerson):
    """git goes to Tangled with the person's ssh key, which is Ada's unless a test says otherwise. `studio.example` is an
    organisation that she is signed in to as well, and `diary` is its new private repository."""

    def setUp(self):
        super().setUp()
        self.signs_in_to("studio.example")
        self.key_on, self.asked, self.commands = {"ada.example"}, [], []
        self.patch(mock.patch.object(tangled_login, "run_program", self.greets))
        self.patch(mock.patch.object(git_access, "check_push", self.takes_the_key_as_adas))
        stand_in.Services(self.folder).make(STUDIO, "diary", private=True)

    def greets(self, command):
        """What `ssh -T <handle>@tangled.org` says."""
        handle = command[-1].partition("@")[0]
        self.asked.append(handle)
        self.commands.append(command)
        if self.key_on is None:
            raise subprocess.TimeoutExpired(command, 20)
        said = "Hi @%s!" % handle if handle in self.key_on else "Permission denied (publickey)."
        return subprocess.CompletedProcess(command, 0, said)

    def takes_the_key_as_adas(self, _folder, address):
        made = self.studios(address.rpartition("/")[2])
        if ADA not in made["collaborators"]:
            raise git_access.Failure("no such repository", git_access.MISSING)

    def studios(self, name="diary"):
        return stand_in.Services(self.folder).called("studio.example/" + name)

    def let_in_ada(self):
        return self.ask("let-in", "studio.example/diary", ADA)

    def test_a_key_that_the_owner_has_is_asked_about_nowhere_else(self):
        self.key_on = {"ada.example", "studio.example"}
        self.assertEqual(self.ask("key-holder", "studio.example"), {"state": "owner"})
        self.assertEqual(self.asked, ["studio.example"])

    def test_the_other_account_that_has_it_is_named_though_its_login_is_the_oldest_and_has_ended(self):
        self.signs_in_to("bob.example")
        self.ends_login("ada.example")
        self.refuses("login", "ada.example")
        self.assertEqual(self.ask("key-holder", "studio.example"),
                         {"state": "another", "account": {"handle": "ada.example", "did": ADA}})
        self.assertEqual(self.asked, ["studio.example", "bob.example", "ada.example"])

    def test_a_key_that_every_account_refuses_is_nobodys_and_without_an_answer_it_is_not_known(self):
        self.key_on = set()
        self.assertEqual(self.ask("key-holder", "studio.example"), {"state": "nobody"})
        self.key_on, self.asked = None, []
        self.assertEqual(self.ask("key-holder", "studio.example"), {"state": "unknown"})
        self.assertEqual(self.asked, ["studio.example"])

    def test_the_key_is_the_one_that_git_uses_in_the_project_and_never_suedes(self):
        git(self.repo, "config", "core.sshCommand", "ssh -i ~/work")
        with mock.patch.dict(os.environ):
            os.environ.pop("GIT_SSH_COMMAND", None)
            self.ask("key-holder", "ada.example", "--from", self.repo)
            self.ask("key-holder", "ada.example")
        in_project, without_one = [" ".join(command) for command in self.commands]
        self.assertIn("ssh -i ~/work -o BatchMode=yes", in_project)
        self.assertNotIn("~/work", without_one)
        self.assertNotIn("suede-key", in_project + without_one)

    def test_the_account_that_makes_the_push_work_stays_and_one_that_does_not_is_removed(self):
        self.assertEqual(self.let_in_ada(), {"state": "added"})
        self.assertEqual(self.studios()["collaborators"], [ADA])
        with mock.patch.object(git_access, "check_push", side_effect=git_access.Failure("no", git_access.REFUSED)):
            self.assertEqual(self.let_in_ada(), {"state": "removed"})
        self.assertEqual(self.studios()["collaborators"], [])

    def test_one_that_cannot_be_removed_is_said_to_be_there_still_with_the_reason(self):
        with mock.patch.object(git_access, "check_push", side_effect=git_access.Failure("no", git_access.REFUSED)), \
                mock.patch.object(tangled_client.Client, "remove", side_effect=Offline("the knot did not answer")):
            self.assertEqual(self.let_in_ada(), {"state": "stuck", "why": "the knot did not answer"})
        self.assertEqual(self.studios()["collaborators"], [ADA])

    def test_it_stays_when_nobody_can_tell_whether_it_helped(self):
        with mock.patch.object(git_access, "check_push", side_effect=git_access.Failure("no", git_access.UNKNOWN_HOST)):
            self.assertEqual(self.let_in_ada(), {"state": "added"})
        self.assertEqual(self.studios()["collaborators"], [ADA])

    def test_a_key_of_two_accounts_that_git_counts_as_the_others_is_found_out_and_changes_nothing(self):
        self.key_on = {"ada.example", "studio.example"}
        self.assertEqual(self.ask("key-taken-as", "studio.example/diary"), {"handle": "ada.example", "did": ADA})
        self.assertEqual(self.studios()["collaborators"], [])

    def test_a_push_that_is_refused_for_a_passing_reason_names_nobody_and_is_not_tried_again(self):
        self.key_on = {"studio.example"}
        with mock.patch.object(git_access, "check_push", side_effect=git_access.Failure("no", git_access.REFUSED)) as push:
            self.assertIsNone(self.ask("key-taken-as", "studio.example/diary"))
        self.assertEqual((push.call_count, self.studios()["collaborators"]), (1, []))


if __name__ == "__main__":
    unittest.main()
