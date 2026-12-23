"""What `suede new` and `suede move` have the locked copy do on Tangled, as the person."""
import json
import os
import shutil
import unittest
from unittest import mock

from suede import git_access, identity, tangled_client, tangled_session
from tests.tangled import ADA, SUEDE, WithTangled, git, stand_in

SETTINGS = "https://tangled.org/ada.example/diary/settings/pipelines"


class OnTangledTest(WithTangled):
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

    def test_a_private_repository_is_private_and_has_ci_from_the_start(self):
        said = self.ask("create", "ada.example/diary", "--visibility", "private")
        self.assertEqual(said, {"path": "ada.example/diary", "url": "https://tangled.org/ada.example/diary",
                                "ci_trouble": None, "let_in": []})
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

    def test_a_key_of_another_account_of_theirs_can_push_to_what_an_organisation_owns(self):
        """git goes there with the person's ssh key, which is Ada's here."""
        self.signs_in_to("studio.example")

        def as_ada_may(folder):
            owner = "studio.example" if "studio" in git(folder, "remote", "get-url", "origin") else "ada.example"
            made = stand_in.Services(self.folder).called(owner + "/diary")
            if ADA not in [made["owner"]] + made["collaborators"]:
                raise git_access.Failure("no such repository", git_access.MISSING)
        with mock.patch.object(git_access, "check_push", as_ada_may):
            self.assertEqual(self.ask("create", "ada.example/diary", "--visibility", "private")["let_in"], [])
            self.assertEqual(self.ask("create", "studio.example/diary", "--visibility", "private")["let_in"],
                             ["ada.example"])
        self.assertEqual(self.made("diary")["collaborators"], [], "an account that needs nothing got something")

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


if __name__ == "__main__":
    unittest.main()
