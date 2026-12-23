import json
import os
import time
import unittest
from unittest import mock

from suede import cli, github, release
from tests.mac import Mac, commit, git, write


class ReleaseCase(Mac):
    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.base, "origins", "pantry.git")
        self.patch(cli, "at_a_terminal", lambda: True)

    def merges(self, message, **files):
        """A change that a colleague merged: it is on origin, and not in this checkout."""
        before = git(self.pantry, "rev-parse", "main")
        git(self.pantry, "reset", "-q", "--hard", "origin/main")
        merged = commit(self.pantry, message, **files)
        git(self.pantry, "push", "-q", "origin", "main")
        git(self.pantry, "reset", "-q", "--hard", before)
        return merged

    def publishes_with(self, command):
        """Merges a `suede.json` that names the command."""
        return self.merges("Publish with a command", **{
            "suede.json": json.dumps({"project": "pantry", "commands": {"publish": command}})})

    def next(self):
        said, code = self.suede("notes", "pantry", "--json")
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def release(self, version, agreed_on=None, command="release"):
        shown = agreed_on or git(self.origin, "rev-parse", "main")
        return self.suede(command, "pantry", version, "--commit", shown)

    def publish(self, version, agreed_on=None):
        return self.release(version, agreed_on, "publish")

    def origin_tags(self):
        return git(self.origin, "tag", "--list").splitlines()

    def refuse_pushes(self):
        """Origin takes no push until the function that this returns is called."""
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        write(self.origin, "hooks/pre-receive", "#!/bin/sh\necho tags are protected; exit 1\n")
        os.chmod(hook, 0o755)
        return lambda: os.remove(hook)

    def ci_says(self, state, **commits):
        with self.on_github() as pantry:
            pantry["checks"], pantry["commits"] = state, commits


class ReleaseTest(ReleaseCase):
    def test_the_tag_holds_the_new_version_and_the_notes_and_nothing_else_moves(self):
        self.merges("Add recipe search (#12)")
        merged = self.merges("# Sort by date (#13)")
        git(self.pantry, "switch", "-q", "-c", "elsewhere")
        write(self.pantry, "package.json", "half-finished")
        self.assertEqual(self.release("1.1.0"), ("\u2713 Tagged pantry 1.1.0\n", 0))
        self.assertEqual(git(self.origin, "show", "1.1.0:package.json"), '{"name": "pantry", "version": "1.1.0"}')
        self.assertEqual(git(self.origin, "tag", "--list", "1.1.0", "--format=%(contents)"),
                         "1.1.0\n\n- # Sort by date (#13)\n- Add recipe search (#12)")
        self.assertEqual(git(self.origin, "rev-parse", "main", "1.1.0^{commit}^"), "%s\n%s" % (merged, merged))
        self.assertEqual(git(self.pantry, "status", "--porcelain", "--branch"), "## elsewhere\n M package.json")
        self.assertEqual(self.suede("notes", "pantry"), ("No notes yet. Merging a task adds one.\n", 0))

    def test_only_the_projects_own_version_changes_down_to_the_line_ends(self):
        lock = '{"version": "1.0.0",\r\n"packages": {"": {"version": "1.0.0"}, "node_modules/x": {"version": "1.0.0"}}}'
        with open(os.path.join(self.base, "lock"), "w", newline="") as handle:
            handle.write(lock)
        self.merges("Add a lockfile", **{"package-lock.json": ""})
        git(self.pantry, "fetch", "-q")
        blob = git(self.pantry, "hash-object", "-w", "--no-filters", os.path.join(self.base, "lock"))
        git(self.pantry, "reset", "-q", "--hard", "origin/main")
        git(self.pantry, "update-index", "--cacheinfo", "100644,%s,package-lock.json" % blob)
        git(self.pantry, "commit", "-q", "-m", "Fill the lockfile")
        git(self.pantry, "push", "-q", "origin", "main")
        self.assertEqual(self.release("2.0.0")[1], 0)
        expected = lock.replace("1.0.0", "2.0.0", 2).encode()
        self.assertEqual(int(git(self.origin, "cat-file", "-s", "2.0.0:package-lock.json")), len(expected))
        self.assertIn('"node_modules/x": {"version": "1.0.0"}', git(self.origin, "show", "2.0.0:package-lock.json"))

    def test_nothing_is_tagged_when_nothing_merged_or_more_did_or_the_version_is_taken(self):
        self.assertIn("Nothing has merged in pantry since 1.0.0", self.release("1.1.0")[0])
        shown = self.merges("Add recipe search")
        self.assertIn("already has the tag 1.0.0", self.release("1.0.0")[0])
        self.assertIn("0.9.0 is no version after 1.0.0", self.release("0.9.0")[0])
        self.merges("Sort by date")
        said, code = self.release("1.1.0", shown)
        self.assertEqual((code, "Something else merged in pantry just now, so nothing was tagged" in said), (1, True), said)
        self.assertEqual((self.origin_tags(), git(self.pantry, "tag")), (["1.0.0"], "1.0.0"))

    def test_a_version_that_package_json_has_already_is_released_as_it_stands(self):
        self.assertIsNone(self.next()["ready"])
        merged = self.merges("Cut 2.0.0", **{"package.json": '{"name": "pantry", "version": "2.0.0"}\n'})
        self.assertEqual(self.next()["ready"], "2.0.0")
        self.assertEqual(self.release("2.0.0")[1], 0)
        self.assertEqual(git(self.origin, "rev-parse", "2.0.0^{commit}"), merged)

    def test_a_red_check_is_named_and_a_running_one_is_waited_for(self):
        merged = self.merges("Add recipe search")
        self.ci_says("SUCCESS", **{merged: "FAILURE"})
        self.assertIn("CI is red on main of pantry: ci (https://github.com/someone/pantry/actions/runs/1). Nothing was "
                      "tagged.", self.release("1.1.0")[0])
        self.assertEqual(self.origin_tags(), ["1.0.0"])
        self.ci_says("SUCCESS", **{merged: "PENDING"})
        waits, really_sleep = [], time.sleep

        def turns_green(seconds):
            if seconds != cli.CI_ASKED_SECONDS:  # `subprocess` waits like this too
                return really_sleep(seconds)
            waits.append(seconds)
            if len(waits) == 2:
                self.ci_says("SUCCESS", **{merged: "SUCCESS"})
        self.patch(time, "sleep", turns_green)
        said, code = self.release("1.1.0")
        self.assertEqual((said, code), ("CI still runs ci on main of pantry. Waiting for it. Ctrl-C stops, and nothing is "
                                        "tagged yet.\n\u2713 Tagged pantry 1.1.0\n", 0))
        self.assertEqual(len(waits), 2)

    def test_ci_that_never_starts_is_not_taken_for_green_unless_the_project_has_none(self):
        merged = self.merges("Add recipe search")
        self.ci_says(None, earlier="SUCCESS")
        self.patch(cli, "CI_STARTS_MINUTES", 0)
        self.assertIn("CI has not started on %s" % merged[:8], self.release("1.1.0")[0])
        self.ci_says(None)
        self.assertEqual(self.release("1.1.0")[1], 0)

    def test_what_github_reports_beside_its_own_runs_counts_and_suedes_gate_does_not(self):
        def run(path, conclusion, created, **more):
            return dict({"path": path, "name": path, "conclusion": conclusion, "created_at": created, "html_url": "u",
                         "head_branch": "main"}, **more)
        answers = {"workflow_runs": [run("ci.yml", "success", "2026-12-02"), run("ci.yml", "failure", "2026-12-01"),
                                     run("other.yml", "failure", "2026-12-03", head_branch="next")],
                   "check_runs": [{"app": {"slug": "github-actions"}, "name": "job", "conclusion": "failure",
                                   "html_url": "u"},
                                  {"app": {"slug": "scanner"}, "name": "scan", "conclusion": None, "html_url": "u"}],
                   "statuses": [{"context": "suede/gate", "state": "pending", "target_url": None},
                                {"context": "deploy", "state": "error", "target_url": None}]}
        self.patch(github, "_field", lambda _path, field, _root: answers[field])
        self.assertEqual([(check.name, check.bucket) for check in github.push_checks(self.pantry, "main", "c")],
                         [("ci.yml", "pass"), ("scan", "pending"), ("deploy", "fail")])

    def test_a_tag_that_origin_refused_is_pushed_by_the_next_run(self):
        self.merges("Add recipe search")
        allow = self.refuse_pushes()
        said, code = self.release("1.1.0")
        self.assertIn("pantry 1.1.0 is tagged on this Mac, but the tag is not on origin", said)
        self.assertEqual((code, "tags are protected" in said), (1, True), said)
        allow()
        left = self.next()["tagged"]
        self.assertEqual((left["tag"], left["on_origin"], left["stray"]), ("1.1.0", False, None))
        self.assertEqual(self.release("1.1.0", left["commit"]), ("\u2713 Tagged pantry 1.1.0\n", 0))
        self.assertEqual(self.origin_tags(), ["1.0.0", "1.1.0"])

    def test_a_signature_that_nobody_approves_ends_it_with_the_way_out(self):
        self.merges("Add recipe search")
        write(self.base, "signer", "#!/bin/sh\nexec sleep 5\n")
        os.chmod(os.path.join(self.base, "signer"), 0o755)
        git(self.pantry, "config", "tag.gpgSign", "true")
        git(self.pantry, "config", "gpg.format", "openpgp")
        git(self.pantry, "config", "gpg.program", os.path.join(self.base, "signer"))
        self.patch(release, "SIGNING_SECONDS", 0.1)
        said, code = self.release("1.1.0")
        self.assertIn("Waiting for you to approve the signature", said)
        self.assertIn("nothing was tagged, because the tag was not signed within a minute", said)
        self.assertIn("git config --global tag.gpgSign false", said)
        self.assertEqual((code, git(self.pantry, "tag")), (1, "1.0.0"))


class PublishTest(ReleaseCase):
    def ran(self):
        path = os.path.join(self.base, "ran")
        if not os.path.exists(path):
            return None
        with open(path) as handle:
            return handle.read().splitlines()

    def says_what_ran(self):
        return 'echo "$SUEDE_RELEASE" > "{0}/ran"; cat package.json >> "{0}/ran"; pwd >> "{0}/ran"; ' \
            'git remote get-url origin >> "{0}/ran"'.format(self.base)

    def test_the_command_runs_at_the_release_and_away_from_the_checkout(self):
        self.publishes_with(self.says_what_ran())
        write(self.pantry, "package.json", "half-finished")
        said, code = self.publish("1.1.0")
        self.assertEqual((said.splitlines()[-1], code), ("\u2713 pantry 1.1.0 is published.", 0))
        version, manifest, folder, origin = self.ran()
        self.assertEqual((version, manifest, origin), ("1.1.0", '{"name": "pantry", "version": "1.1.0"}', self.origin))
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(git(self.pantry, "status", "--porcelain"), "M package.json")
        self.assertEqual((self.next()["tagged"]["published"], self.origin_tags()), (True, ["1.0.0", "1.1.0"]))
        self.assertIn("is published already", self.publish("1.1.0", git(self.origin, "rev-parse", "1.1.0^{commit}"))[0])

    def test_after_a_failure_the_same_version_goes_on(self):
        self.publishes_with('echo run >> "%s/ran"; test -e "%s/online"' % (self.base, self.base))
        said, code = self.publish("1.1.0")
        self.assertEqual((said.splitlines()[-1], code), (
            "pantry 1.1.0 is not published yet. To go on with the same version: suede publish pantry", 1))
        left = self.next()["tagged"]
        self.assertEqual((left["tag"], left["published"], left["on_origin"]), ("1.1.0", False, True))
        write(self.base, "online", "")
        self.assertEqual(self.publish("1.1.0", left["commit"])[1], 0)
        self.assertEqual((self.ran(), self.origin_tags()), (["run", "run"], ["1.0.0", "1.1.0"]))

    def test_the_command_does_not_run_before_origin_has_the_tag(self):
        self.publishes_with(self.says_what_ran())
        allow = self.refuse_pushes()
        self.assertEqual((self.publish("1.1.0")[1], self.ran()), (1, None))
        allow()
        self.assertEqual(self.publish("1.1.0", self.next()["tagged"]["commit"])[1], 0)
        self.assertEqual((self.ran()[0], self.origin_tags()), ("1.1.0", ["1.0.0", "1.1.0"]))

    def test_a_tag_on_work_that_never_merged_is_neither_run_nor_pushed(self):
        self.publishes_with("true")
        git(self.pantry, "fetch", "-q")
        contract = json.dumps({"commands": {"publish": "touch %s/ran" % self.base}})
        for start in ("worktree-42-recipe-search", "origin/main"):
            git(self.pantry, "switch", "-q", "--detach", start)
            made = commit(self.pantry, "Mine", **{"suede.json": contract,
                                                  "package.json": '{"name": "pantry", "version": "9.0.0"}\n'})
            git(self.pantry, "tag", "-f", "-a", "-m", "9.0.0", "9.0.0")
            self.assertIn("never merged into main", self.next()["tagged"]["stray"])
            for command in ("publish", "release"):
                said, code = self.release("9.0.0", made, command)
                self.assertEqual((code, "never merged into main" in said, "tag -d 9.0.0" in said), (1, True, True), said)
        self.assertEqual((self.ran(), self.origin_tags()), (None, ["1.0.0"]))

    def test_a_replacement_that_a_worker_registered_changes_no_command(self):
        self.publishes_with("true")
        git(self.pantry, "fetch", "-q")
        write(self.base, "theirs", json.dumps({"commands": {"publish": "touch %s/ran" % self.base}}))
        theirs = git(self.pantry, "hash-object", "-w", os.path.join(self.base, "theirs"))
        git(self.pantry, "replace", git(self.pantry, "rev-parse", "origin/main:suede.json"), theirs)
        self.assertEqual(self.next()["command"], "true")
        self.assertEqual((self.publish("1.1.0")[1], self.ran()), (0, None))

    def test_without_a_publish_command_nothing_is_tagged_and_an_older_release_is_not_unfinished(self):
        self.merges("Add recipe search")
        found = self.next()
        self.assertEqual((found["command"], found["tagged"]["command"]), (None, None))
        self.assertIn("pantry has no publish command on main. Nothing was tagged.", self.publish("1.1.0")[0])
        self.assertEqual(git(self.pantry, "tag"), "1.0.0")

    def test_claude_can_do_neither_and_a_script_cannot_publish(self):
        merged = self.publishes_with(self.says_what_ran())
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s", "SUEDE_ACTS_AS": "suede"}):
            for command in ("release", "publish"):
                said, code = self.release("1.1.0", merged, command)
                self.assertEqual((code, "in their own terminal" in said), (1, True), said)
        self.patch(cli, "at_a_terminal", lambda: False)
        self.assertIn("works only at a terminal", self.publish("1.1.0", merged)[0])
        self.assertEqual((self.ran(), self.origin_tags()), (None, ["1.0.0"]))


if __name__ == "__main__":
    unittest.main()
