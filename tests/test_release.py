import json
import os
import unittest
from unittest import mock

from suede import project_settings
from tests.mac import Mac, commit, git, write


class ReleaseCase(Mac):
    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.base, "origins", "pantry.git")

    def merges(self, message, **files):
        """A change that a colleague merged: it is on origin, and not in this checkout."""
        before = git(self.pantry, "rev-parse", "main")
        git(self.pantry, "reset", "-q", "--hard", "origin/main")
        merged = commit(self.pantry, message, **files)
        git(self.pantry, "push", "-q", "origin", "main")
        git(self.pantry, "reset", "-q", "--hard", before)
        return merged

    def next(self):
        said, code = self.suede("notes", "pantry", "--json")
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def release(self, version, agreed_on=None):
        return self.suede("release", "pantry", version, "--commit", agreed_on or self.next()["commit"])

    def origin_tags(self):
        return git(self.origin, "tag", "--list").splitlines()


class ReleaseTest(ReleaseCase):
    def test_the_tag_holds_the_new_version_and_the_notes_and_nothing_else_moves(self):
        self.merges("Add recipe search (#12)")
        merged = self.merges("# Sort by date (#13)")
        git(self.pantry, "switch", "-q", "-c", "elsewhere")
        self.assertEqual(self.suede("notes", "pantry"), ("- # Sort by date (#13)\n- Add recipe search (#12)\n", 0))
        self.assertEqual(self.release("1.1.0"), ("\u2713 Tagged pantry 1.1.0\n", 0))
        self.assertEqual(git(self.origin, "show", "1.1.0:package.json"), '{"name": "pantry", "version": "1.1.0"}')
        self.assertEqual(git(self.origin, "tag", "--list", "1.1.0", "--format=%(contents)"),
                         "1.1.0\n\n- # Sort by date (#13)\n- Add recipe search (#12)")
        self.assertEqual(git(self.origin, "rev-parse", "main", "1.1.0^{commit}^"), "%s\n%s" % (merged, merged))
        self.assertEqual(git(self.pantry, "status", "--porcelain", "--branch"), "## elsewhere")
        self.assertEqual(self.suede("notes", "pantry"), ("No notes yet. Merging a task adds one.\n", 0))

    def test_a_lockfile_gets_the_version_too_and_its_dependencies_keep_theirs(self):
        lock = '{"version": "1.0.0", "packages": {"": {"version": "1.0.0"}, "node_modules/x": {"version": "1.0.0"}}}\n'
        self.merges("Add a lockfile", **{"package-lock.json": lock})
        self.release("2.0.0")
        self.assertEqual(git(self.origin, "show", "2.0.0:package-lock.json") + "\n",
                         lock.replace("1.0.0", "2.0.0", 2))

    def test_nothing_is_tagged_when_nothing_merged_or_more_did_or_the_tag_exists(self):
        self.assertEqual(self.release("1.1.0"), ("suede: Nothing has merged in pantry since 1.0.0.\n", 1))
        agreed_on = self.merges("Add recipe search")
        self.assertIn("already has the tag 1.0.0", self.release("1.0.0")[0])
        self.merges("Sort by date")
        self.assertIn("something merged in pantry just now", self.release("1.1.0", agreed_on)[0])
        self.assertEqual(self.origin_tags(), ["1.0.0"])

    def test_ci_that_is_not_green_is_named_and_stops_it(self):
        merged = self.merges("Add recipe search")
        for state, says in (("FAILURE", "CI fails on main of pantry: checks."),
                            ("PENDING", "CI still runs on main of pantry: checks."), (None, "CI has not run on")):
            with self.on_github() as pantry:
                pantry["commits"] = {merged: state, "an earlier one": "SUCCESS"}
            self.assertIn(says, self.release("1.1.0")[0])
        self.assertEqual(self.origin_tags(), ["1.0.0"])

    def test_a_tag_that_origin_refuses_is_taken_away_so_that_it_can_be_tried_again(self):
        self.merges("Add recipe search")
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        write(self.origin, "hooks/pre-receive", "#!/bin/sh\necho tags are protected; exit 1\n")
        os.chmod(hook, 0o755)
        said, code = self.release("1.1.0")
        self.assertEqual((code, "tags are protected" in said), (1, True), said)
        os.remove(hook)
        self.assertEqual(self.release("1.1.0")[1], 0)


class PublishTest(ReleaseCase):
    def publish(self, command):
        """Runs `suede publish` as the npm package does after a yes. The command writes to the file `ran`."""
        project_settings.change("pantry", self.pantry, publish={"how": "command", "command": command})
        return self.suede("publish", "pantry", "--tag", "1.0.0", "--command", command)

    def ran(self):
        with open(os.path.join(self.base, "ran")) as handle:
            return handle.read().splitlines()

    def test_the_command_runs_at_the_release_and_away_from_the_checkout(self):
        commit(self.pantry, "Not released", **{"package.json": '{"version": "9.9.9"}'})
        said, code = self.publish('cat package.json > "%s/ran"; pwd >> "%s/ran"; git remote get-url origin >> "%s/ran"'
                                  % ((self.base,) * 3))
        self.assertEqual((said, code), ("\u2713 pantry 1.0.0 is published.\n", 0))
        manifest, folder, origin = self.ran()
        self.assertIn('"1.0.0"', manifest)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(origin, self.origin)
        self.assertTrue(json.loads(self.suede("publish", "pantry", "--json")[0])["published"])

    def test_after_a_failure_the_release_is_not_published_and_can_be_tried_again(self):
        said, code = self.publish("exit 7")
        self.assertIn("ended with code 7, so pantry 1.0.0 is not published", said)
        self.assertFalse(json.loads(self.suede("publish", "pantry", "--json")[0])["published"])
        self.assertEqual((code, self.publish("true")[1]), (1, 0))

    def test_only_the_command_that_was_saved_runs(self):
        self.publish("true")
        said, code = self.suede("publish", "pantry", "--tag", "1.0.0", "--command", "touch %s/ran" % self.base)
        self.assertEqual((code, os.path.exists(os.path.join(self.base, "ran"))), (1, False), said)

    def test_claude_can_read_the_notes_and_neither_release_nor_publish(self):
        merged = self.merges("Add recipe search")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s"}):
            self.assertEqual(self.suede("notes", "pantry"), ("- Add recipe search\n", 0))
            for args in (["release", "pantry", "1.1.0", "--commit", merged],
                         ["publish", "pantry", "--tag", "1.0.0", "--command", "true"]):
                said, code = self.suede(*args)
                self.assertEqual((code, "is for the person only" in said), (1, True), said)
        self.assertEqual(self.origin_tags(), ["1.0.0"])


if __name__ == "__main__":
    unittest.main()
