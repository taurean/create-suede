"""Where Suede and a person may push on Tangled, what lets Suede in, and what `suede dispatch` opens for a worker."""
import json
import os
import subprocess
from unittest import mock

from suede import host, lib, tangled
from tests.tangled import ADA, AS_SUEDE, BOB, PASSWORD, STAND_IN, STUDIO, SUEDE, commit, git, stand_in
from tests.test_tangled_access import DID, FROM_THE_PAGE, AccessTest
from tests.test_tangled_commands import CommandTest

COMMAND = "tangled repo collaborator add %s --repo ada.example/pantry" % SUEDE
SHUT_OUT = "Suede's account cannot push to ada.example/pantry. You let it in with this command:\n  " + COMMAND
PAGE = "https://tangled.org/%s/settings, under Settings \u2192 Access: add suede.example"
NO_PRIVATE = "Tangled's command line cannot work with private repositories yet"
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

    def ada_signs_in_as(self, handle):
        stand_in.answer(["auth", "login", handle, "--password", PASSWORD],
                        dict(os.environ, TANGLED_STATE_DIR=os.path.join(self.folder, "login")))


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
        self.assertFalse([call for call in self.calls() if "collaborator" in call])

    def test_a_person_is_asked_about_as_git_with_their_own_key_also_from_an_https_address(self):
        for name, address, may in (("ada", "https://tangled.org/ada.example/pantry", True),
                                   ("bob", FROM_THE_PAGE, False)):
            self.origin(address)
            with self.as_ada(), self.as_person(name):
                self.assertIs(host.can_push(self.repo), may, name)
        self.assertEqual(self.signed_in(), [("git", "tangled.org", self.key(name)) for name in ("ada", "bob")])

    def test_a_new_repository_can_be_pushed_to_before_either_side_has_a_commit(self):
        stand_in.answer(["repo", "create", "attic"], dict(
            os.environ, TANGLED_USER=ADA, TANGLED_STATE_DIR=os.path.join(self.folder, "login")))
        new = os.path.join(self.base, "attic")
        git(self.base, "init", "-q", new)
        git(new, "remote", "add", "origin", "git@tangled.org:ada.example/attic")
        self.assertFalse(host.can_push(new))
        with self.as_ada(), self.as_person("ada"):
            self.assertTrue(host.can_push(new))

    def test_no_push_access_is_told_with_the_command_that_gives_it(self):
        self.assertIsNone(host.worker_trouble(self.repo))
        self.change(collaborators=[])
        self.assertIn("tangled repo collaborator add did:plc:suede --repo ada.example/pantry",
                      host.worker_trouble(self.repo))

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

    def trouble_at_the_terminal(self):
        with self.as_ada(), self.as_person("ada"):
            return host.worker_trouble(self.repo)

    def test_the_owner_at_the_terminal_gets_the_command(self):
        self.assertEqual(self.trouble_at_the_terminal(), SHUT_OUT)

    def test_the_command_names_the_login_that_owns_it_when_another_is_current(self):
        self.ada_signs_in_as("studio.example")
        self.assertTrue(self.trouble_at_the_terminal().endswith("\n  %s --user ada.example" % COMMAND))

    def test_for_an_organisation_it_is_the_settings_page(self):
        self.moves_to(STUDIO)
        self.assertEqual(self.trouble_at_the_terminal(), "Suede's account cannot push to studio.example/pantry. "
                         "studio.example lets it in at " + PAGE % "studio.example/pantry")

    def test_a_claude_session_names_both_and_leaves_the_persons_login_alone(self):
        said = host.worker_trouble(self.repo)
        self.assertIn("\n  %s\n" % COMMAND, said)
        self.assertTrue(said.endswith("at " + PAGE % "ada.example/pantry"), said)
        self.assertFalse([call for call in self.calls() if call.startswith(ADA)])

    def test_without_push_access_no_task_starts_and_there_is_no_worktree(self):
        brief = os.path.join(self.base, "brief.md")
        with open(brief, "w") as handle:
            handle.write("# Sort")
        said = self.refused("dispatch", "--repo", self.repo, "--task", "sort", "--tier", "R1", "--size", "S",
                            "--brief", brief)
        self.assertTrue(said.startswith("suede: no session started: Suede's account cannot push to"), said)
        self.assertIn(COMMAND, said)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude", "worktrees", "sort")))

    def test_a_refused_push_says_it_too(self):
        said = self.refused_push()
        self.assertIn("aren't authorized to push", said)
        self.assertIn("\n  %s\n" % COMMAND, said)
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
        self.assertIn(COMMAND, said)
        self.assertNotIn("suede setup", said)


class PrivateTest(PushTest):
    """Git reaches a private repository for whoever is let in. The `tangled` command finds it for nobody."""

    def setUp(self):
        super().setUp()
        self.change(visibility="private")

    def test_where_suede_may_push_the_command_line_is_the_reason_and_not_access(self):
        self.assertEqual(host.worker_trouble(self.repo), "Suede may push to ada.example/pantry, but it is private, and "
                         + NO_PRIVATE)

    def test_not_let_in_it_cannot_be_told_from_one_that_is_not_there(self):
        self.change(collaborators=[])
        said = host.worker_trouble(self.repo)
        self.assertIn("does not see ada.example/pantry: it is private, or there is no such repository. "
                      + NO_PRIVATE, said)
        self.assertIn("https://tangled.org/ada.example/pantry/settings", said)
        self.assertNotIn("collaborator add", said)

    def test_the_commands_that_ask_tangled_say_it(self):
        for command in (["issues"], ["issues", "1"], ["results", "--pr", "1"]):
            self.assertIn("the project's repository is private or does not exist. " + NO_PRIVATE,
                          self.refused(*command))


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
        self.assertEqual(self.reach(), {"trouble": SHUT_OUT, "checked": True})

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
