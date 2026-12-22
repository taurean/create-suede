"""Who signs in to Tangled's git, and as whom: `tests/stand-ins/ssh` takes a key as Tangled does."""
import json
import os
import subprocess
import unittest
from unittest import mock

from suede import cli, git_access, identity, lib
from tests.slow import slow
from tests.tangled import ADA, BOB, STAND_IN, SUEDE, WithTangled, commit, git, layout, stand_in

DID = "did:plc:ada-pantry"
FROM_THE_PAGE = "ada.example@tangled.org:" + DID


def layout_with_keys(base):
    """Ada, Bob and Suede each have a key on their account."""
    layout(base)
    accounts = stand_in.load(os.path.join(base, "tangled", "accounts.json"))
    for name, did in (("ada", ADA), ("bob", BOB), ("suede", SUEDE)):
        key = os.path.join(base, name + "-key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        accounts[did]["keys"] = [lib.read_if_there(key + ".pub")]
    stand_in.save(os.path.join(base, "tangled", "accounts.json"), accounts)


class AccessTest(WithTangled):
    layout = staticmethod(layout_with_keys)

    def setUp(self):
        super().setUp()
        last = int(os.environ["GIT_CONFIG_COUNT"]) - 1  # sends git past ssh, straight to the repositories
        self.patch(mock.patch.dict(os.environ, GIT_CONFIG_COUNT=str(last), PATH=os.pathsep.join(
            [os.path.dirname(STAND_IN), os.environ["PATH"]])))
        record = os.path.join(self.base, "state", identity.RECORD)
        stand_in.save(record, dict(stand_in.load(record), key=self.key("suede")))
        os.chdir(self.repo)

    def key(self, name):
        return os.path.join(self.base, name + "-key")

    def origin(self, address):
        git(self.repo, "remote", "set-url", "origin", address)
        lib._origins.cache_clear()

    def as_person(self, name):
        """Whoever has this key works at the terminal."""
        return mock.patch.dict(os.environ, GIT_SSH_COMMAND="ssh -i " + self.key(name))

    def change_keys(self, did, *keys):
        path = os.path.join(self.folder, "accounts.json")
        accounts = stand_in.load(path)
        accounts[did]["keys"] = list(keys)
        stand_in.save(path, accounts)

    def signed_in(self):
        said = lib.read_if_there(os.path.join(self.folder, "signed-in")) or ""
        return sorted({tuple(line.split()) for line in said.splitlines()})


class SuedeTest(AccessTest):
    @slow("three real transfers over the stand-in for ssh")
    def test_from_the_address_of_tangleds_page_suede_fetches_and_pushes_as_git_with_its_own_key(self):
        self.origin(FROM_THE_PAGE)
        settings = lib.read_if_there(os.path.join(self.repo, ".git", "config"))
        self.suede("fetch")
        pushed = commit(self.worktree, "more.txt")
        git_access.run(["push", "origin", "HEAD"], self.worktree)
        self.assertIn(pushed, git_access.run(["ls-remote", "origin", "refs/heads/worktree-list"], self.worktree))
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key("suede"))])
        self.assertEqual(lib.read_if_there(os.path.join(self.repo, ".git", "config")), settings)

    def test_every_form_of_an_address_leads_to_the_same_login(self):
        git(self.repo, "config", "remote.origin.pushurl", "bob.example@tangled.org:" + DID)
        for written, meant in (
                (FROM_THE_PAGE, "git@tangled.org:" + DID),
                ("ada.example@tangled.org:ada.example/pantry", "git@tangled.org:ada.example/pantry"),
                ("git@tangled.org:" + DID, "git@tangled.org:" + DID),
                ("tangled.org:" + DID, "git@tangled.org:" + DID),
                ("https://tangled.org/" + DID, "git@tangled.org:" + DID),
                ("ssh://ada.example@tangled.org/" + DID, "ssh://git@tangled.org/" + DID)):
            self.origin(written)
            env = git_access.environment(self.repo)
            self.assertEqual(git_access.address_of("origin", self.repo, env), meant)
            self.assertEqual(git_access.address_of("origin", self.repo, env, pushes=True), "git@tangled.org:" + DID)

    def test_a_knot_of_ones_own_is_reached_as_git_too(self):
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            handle.write('{"project": "pantry", "host": "tangled"}')
        for written, meant in (("ada.example@knot.example:" + DID, "git@knot.example:" + DID),
                               ("ssh://ada@knot.example:2222/" + DID, "ssh://git@knot.example:2222/" + DID)):
            self.origin(written)
            self.assertEqual(git_access.address_of("origin", self.repo, git_access.environment(self.repo)), meant)


class RefusalTest(AccessTest):
    def why(self):
        with self.assertRaises(git_access.Failure) as raised:
            git_access.check(self.repo)
        return str(raised.exception)

    def test_suedes_names_the_address_it_tried_and_the_command_that_signs_it_in(self):
        self.origin(FROM_THE_PAGE)
        self.change_keys(SUEDE)
        why = self.why()
        self.assertIn("(git@tangled.org:%s, over ssh): login refused" % DID, why)
        self.assertIn("Tangled refused Suede's own key.", why)
        self.assertIn("`suede setup --tangled suede.example`", why)

    def test_a_person_with_someone_elses_name_in_origin_gets_the_command_that_replaces_it(self):
        self.origin(FROM_THE_PAGE)
        with self.as_ada(), self.as_person("bob"):
            why = self.why()
            self.assertIn("(%s, over ssh): login refused" % FROM_THE_PAGE, why)
            command = "git -C %s remote set-url origin git@tangled.org:%s" % (self.repo, DID)
            self.assertTrue(why.endswith("\n  " + command), why)
            self.assertNotIn("Suede", why)
            subprocess.run(["sh", "-c", command], check=True)
            git_access.check(self.repo)
        self.assertEqual(self.signed_in(), [("ada.example", "tangled.org", self.key("bob")),
                                            ("git", "tangled.org", self.key("bob"))])

    def test_a_person_goes_by_origin_as_written_with_their_own_key(self):
        self.origin(FROM_THE_PAGE)
        with self.as_ada(), self.as_person("ada"):
            git_access.check(self.repo)
        self.assertEqual(self.signed_in(), [("ada.example", "tangled.org", self.key("ada"))])


class NewProjectTest(AccessTest):
    """`suede init` and `suede add`, which the person runs."""

    def setUp(self):
        super().setUp()
        self.origin(FROM_THE_PAGE)

    def init(self):
        with self.as_ada(), self.as_person("ada"):
            said = self.suede("init", self.repo)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "suede.json")))
        self.assertIn("\nnext: fill in suede.json", said)
        return said

    def add(self):
        with self.as_ada(), self.as_person("ada"):
            added = json.loads(self.suede("add", self.repo))
        self.assertEqual(list(cli.read_projects().values()), [self.repo])
        return added["trouble"]

    def test_with_suede_let_in_init_does_not_say_a_word_of_it(self):
        self.assertNotIn("Suede can", self.init())
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key("suede"))])

    def test_with_suede_let_in_add_reports_no_trouble(self):
        self.assertIsNone(self.add())
        # `add` offers Suede's files where the person may push, so it asks that as them.
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key(name)) for name in ("ada", "suede")])

    def assert_says_how_suede_becomes_a_collaborator(self, said):
        self.assertIn("Suede cannot work on ada-pantry yet.", said)
        self.assertIn("its owner lets Suede, which is @suede.example, in at "
                      "https://tangled.org/ada.example/pantry/settings/access\n", said)

    def test_before_suede_is_a_collaborator_init_says_how_it_becomes_one(self):
        self.change(collaborators=[])
        self.assert_says_how_suede_becomes_a_collaborator(self.init())

    def test_before_suede_is_a_collaborator_add_says_how_it_becomes_one(self):
        self.change(collaborators=[])
        self.assert_says_how_suede_becomes_a_collaborator(self.add())

    def test_a_repository_that_suede_does_not_see_may_be_private_or_not_exist_and_it_says_how_suede_is_let_in(self):
        for change in (lambda: self.change(visibility="private", collaborators=[]), lambda: os.remove(self.file)):
            change()
            said = self.add()
            self.assertIn("%s is private or does not exist. If it is private, its owner lets Suede, which is "
                          "@suede.example, in at Settings \u2192 Access on its page on https://tangled.org" % DID, said)

    def test_a_key_that_tangled_does_not_know_is_told_apart(self):
        self.change_keys(SUEDE)
        self.assertIn("`suede setup --tangled suede.example`", self.add())

    def test_offline_both_finish_and_say_what_to_do(self):
        self.goes_offline()
        for said in (self.init(), self.add()):
            self.assertIn("It was not checked whether Suede can work on ada-pantry: Tangled could not be reached\n"
                          "Once that is cleared, `suede add %s` checks it again." % self.repo, said)

    def test_without_an_account_init_finishes_and_says_what_to_do(self):
        os.remove(os.path.join(self.base, "state", identity.RECORD))
        self.assertIn("`suede setup --tangled <handle> --key <path>`", self.init())

    def test_without_an_origin_or_on_github_nothing_is_asked_or_said(self):
        git(self.repo, "remote", "set-url", "origin", "git@github.com:ada/pantry.git")
        self.assertNotIn("Suede can", self.init())
        os.remove(os.path.join(self.repo, "suede.json"))
        git(self.repo, "remote", "remove", "origin")
        lib._origins.cache_clear()
        self.assertNotIn("Suede can", self.init())
        self.assertIsNone(self.add())
        self.assertEqual((self.signed_in(), self.requests()), ([], []))


if __name__ == "__main__":
    unittest.main()
