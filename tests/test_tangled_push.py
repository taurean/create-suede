"""Where Suede and a person may push on Tangled, what lets Suede in, and what `suede dispatch` opens for a worker."""
import json
import os
import subprocess
from unittest import mock

from suede import host, lib, tangled
from tests.tangled import ADA, AS_SUEDE, BOB, STAND_IN, STUDIO, commit, git, stand_in
from tests.test_tangled_access import DID, FROM_THE_PAGE, AccessTest
from tests.test_tangled_commands import CommandTest

WAY_IN = "its owner lets Suede, which is @suede.example, in at https://tangled.org/%s/settings/access"
SHUT_OUT = "Suede's account cannot push to %s: " + WAY_IN
# Tangled, asked as `git`, refuses the key of an account that may push nowhere.
KNOWS_NO_KEY_AS_GIT = """#!/bin/sh
for last; do :; done
case "$last" in git-*) echo "git@tangled.org: Permission denied (publickey)." >&2; exit 255;; esac
exec "%s" "$@"
"""


class PushTest(AccessTest):
    def setUp(self):
        super().setUp()
        self.origin("git@tangled.org:ada.example/pantry")

    def moves_to(self, owner):
        """The repository belongs to `studio.example` now, or to another of the accounts."""
        handle = stand_in.ACCOUNTS[owner]["handle"]
        folder = os.path.dirname(self.file)
        stand_in.save(os.path.join(folder, handle + ".pantry.json"), dict(self.on_tangled(), owner=owner))
        os.remove(self.file)
        os.makedirs(os.path.join(self.folder, "knot", handle))
        os.rename(self.knot, os.path.join(self.folder, "knot", handle, "pantry"))
        self.origin("git@tangled.org:%s/pantry" % handle)

    def makes(self, name, **how):
        """Ada makes another repository."""
        stand_in.Services(self.folder).make(ADA, name, **how)


class MayPushTest(PushTest):
    def test_gits_answer_counts_for_an_organisation_too_and_asking_changes_nothing(self):
        self.moves_to(STUDIO)
        hook = os.path.join(self.repo, ".git", "hooks", "pre-push")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as handle:
            handle.write("#!/bin/sh\ntouch '%s/hook-ran'\nexit 1\n" % self.base)
        os.chmod(hook, 0o755)
        knot = os.path.join(self.folder, "knot", "studio.example", "pantry")
        before = git(knot, "for-each-ref"), git(self.repo, "for-each-ref")
        self.assertTrue(host.can_push(self.repo))
        self.assertEqual((git(knot, "for-each-ref"), git(self.repo, "for-each-ref")), before)
        self.assertFalse(os.path.exists(os.path.join(self.base, "hook-ran")))

    def test_a_person_is_asked_about_as_git_with_their_own_key_also_from_an_https_address(self):
        for name, address, may in (("ada", "https://tangled.org/ada.example/pantry", True),
                                   ("bob", FROM_THE_PAGE, False)):
            self.origin(address)
            with self.as_ada(), self.as_person(name):
                self.assertIs(host.can_push(self.repo), may, name)
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key(name)) for name in ("ada", "bob")])

    def test_a_new_repository_can_be_pushed_to_before_either_side_has_a_commit(self):
        self.makes("attic")
        new = os.path.join(self.base, "attic")
        git(self.base, "init", "-q", new)
        git(new, "remote", "add", "origin", "git@tangled.org:ada.example/attic")
        self.assertFalse(host.can_push(new))
        with self.as_ada(), self.as_person("ada"):
            self.assertTrue(host.can_push(new))

    def test_no_push_access_is_told_with_the_page_that_gives_it(self):
        self.assertIsNone(host.worker_trouble(self.repo))
        self.change(collaborators=[])
        self.assertEqual(host.worker_trouble(self.repo), SHUT_OUT % (("ada.example/pantry",) * 2))

    def test_a_public_repository_that_suede_only_reads_takes_no_push(self):
        self.change(collaborators=[])
        self.assertFalse(host.can_push(self.repo))

    def test_without_an_answer_it_is_not_said_that_one_cannot(self):
        self.goes_offline()
        with self.assertRaises(host.Offline) as raised:
            host.can_push(self.repo)
        self.assertEqual(str(raised.exception), "Tangled could not be reached")


class LetInTest(PushTest):
    """What `suede dispatch`, `suede init` and `suede add` say when Suede may not push."""

    def setUp(self):
        super().setUp()
        self.change(collaborators=[BOB])

    def test_a_person_and_a_claude_session_are_told_the_same_page_and_the_persons_login_is_left_alone(self):
        with self.as_ada(), self.as_person("ada"):
            told = host.worker_trouble(self.repo)
        self.assertEqual((told, host.worker_trouble(self.repo)), (SHUT_OUT % (("ada.example/pantry",) * 2),) * 2)
        self.assertFalse([each for each in self.requests() if each.startswith(ADA)])

    def test_for_an_organisation_it_is_the_page_of_its_repository(self):
        self.moves_to(STUDIO)
        self.assertEqual(host.worker_trouble(self.repo), SHUT_OUT % (("studio.example/pantry",) * 2))

    def test_without_push_access_no_task_starts_and_there_is_no_worktree(self):
        brief = os.path.join(self.base, "brief.md")
        with open(brief, "w") as handle:
            handle.write("# Sort")
        said = self.refused("dispatch", "--repo", self.repo, "--task", "sort", "--tier", "R1", "--size", "S",
                            "--brief", brief)
        self.assertTrue(said.startswith("suede: no session started: Suede's account cannot push to"), said)
        self.assertIn(WAY_IN % "ada.example/pantry", said)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude", "worktrees", "sort")))

    def test_a_refused_push_says_it_too(self):
        said = self.refused_push()
        self.assertIn("aren't authorized to push", said)
        self.assertIn(WAY_IN % "ada.example/pantry", said)
        self.assertNotIn("Suede's own key", said)

    def refused_push(self):
        with self.assertRaises(tangled.git_access.Failure) as raised:
            tangled.git_access.run(["push", "origin", "HEAD:refs/heads/more"], self.repo)
        return str(raised.exception)

    def test_an_account_that_may_push_nowhere_is_let_in_and_does_not_sign_in_again(self):
        folder = os.path.join(self.base, "strict")
        os.mkdir(folder)
        with open(os.path.join(folder, "ssh"), "w") as handle:
            handle.write(KNOWS_NO_KEY_AS_GIT % os.path.join(os.path.dirname(STAND_IN), "ssh"))
        os.chmod(os.path.join(folder, "ssh"), 0o755)
        with mock.patch.dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"]):
            said = host.worker_trouble(self.repo)
        self.assertIn(WAY_IN % "ada.example/pantry", said)
        self.assertNotIn("suede setup", said)


class PrivateTest(PushTest):
    def setUp(self):
        super().setUp()
        self.change(visibility="private", declared=True, leased=True)

    def test_where_suede_is_let_in_nothing_is_in_its_way(self):
        self.assertIsNone(host.worker_trouble(self.repo))

    def test_not_let_in_it_cannot_be_told_from_one_that_is_not_there(self):
        self.change(collaborators=[])
        says = "ada.example/pantry is private or does not exist. If it is private, " + WAY_IN % "ada.example/pantry"
        self.assertEqual(host.worker_trouble(self.repo), says)
        for command in (["issues"], ["issues", "1"], ["results", "--pr", "1"]):
            self.assertIn(says, self.refused(*command))


class ReachTest(PushTest):
    """`suede reach`, which `src/` asks before a project's `origin` changes."""

    def setUp(self):
        super().setUp()
        self.origin("git@github.com:ada/pantry.git")

    def reach(self, address="git@tangled.org:ada.example/pantry"):
        with self.as_ada(), self.as_person("ada"):
            return json.loads(self.suede("reach", address, "--from", self.repo, "--json"))

    def test_an_address_that_suede_can_work_at_has_no_trouble_and_the_checkout_stays_as_it_was(self):
        def checkout():
            return lib.read_if_there(os.path.join(self.repo, ".git", "config")), git(self.repo, "for-each-ref"), \
                git(self.repo, "status", "--porcelain")
        before = checkout()
        self.assertEqual(self.reach(), {"trouble": None, "checked": True})
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key("suede"))])
        self.assertEqual(checkout(), before)

    def test_a_knot_of_ones_own_is_asked_as_tangled(self):
        self.assertEqual(self.reach("git@knot.example:" + DID), {"trouble": None, "checked": True})

    def test_what_is_in_the_way_comes_bare(self):
        self.change(collaborators=[])
        self.assertEqual(self.reach(), {"trouble": SHUT_OUT % (("ada.example/pantry",) * 2), "checked": True})

    def test_offline_nothing_was_checked(self):
        self.goes_offline()
        self.assertEqual(self.reach(), {"trouble": "Tangled could not be reached", "checked": False})

    def test_it_is_the_persons(self):
        with mock.patch.dict(os.environ, AS_SUEDE):
            self.assertIn("is for the person only", self.refused(
                "reach", "git@tangled.org:ada.example/pantry", "--from", self.repo, "--json"))
        self.assertEqual(self.signed_in(), [])


class WorkerHostsTest(CommandTest):
    def test_a_worker_reaches_tangled_the_knot_and_the_spindle_beside_what_the_project_allows(self):
        os.chdir(self.repo)
        commit(self.repo, "suede.json", json.dumps({"project": "pantry", "allowed_hosts": ["fonts.example"]}))
        started, kept = [], lib.run

        def run(command, **given):
            if command[0] != "claude":
                return kept(command, **given)
            started.append(command)
            return 0, "started"
        self.patch(mock.patch.object(lib, "run", run))
        self.suede("dispatch", "--repo", self.repo, "--task", "sort", "--tier", "R1", "--size", "S", "--brief",
                   self.written("brief.md", "# Sort"))
        settings = json.loads(started[0][started[0].index("--settings") + 1])
        self.assertEqual(settings["sandbox"]["network"]["allowedDomains"],
                         ["fonts.example", "tangled.org", "api.tangled.org", "knot.example", "spindle.example"])

    def test_each_form_of_a_spindle_gives_its_host(self):
        for spindle, own in (("did:web:spindle.tangled.network", ["spindle.tangled.network"]),
                             ("did:web:spindle.example%3A6555", ["spindle.example"]),
                             ("https://spindle.example:6555/", ["spindle.example"]), (None, [])):
            self.change(spindle=spindle)
            tangled.forget()
            self.assertEqual(tangled.worker_hosts(self.repo)[2:], ["knot.example"] + own, spindle)
