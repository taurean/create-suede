import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from suede import guard, installation, lib, passes, rogue


class NothingMerges(unittest.TestCase):
    def test_every_spelling_of_a_merge_is_refused(self):
        for command in ("gh pr merge 5", "gh pr merge 5 --auto", "gh -R a/b pr merge 5", "/opt/homebrew/bin/gh pr merge 5",
                        "bash -c 'gh pr merge 5'", "bash -lc 'gh pr merge 5 --auto'", "env -u CLAUDECODE gh pr merge 5",
                        "cd x && sudo gh pr merge 5", "echo $(gh pr merge 5)", "/usr/local/suede/bin/suede automerge --pr 5",
                        "suede merge --pr 5", "gh api -X PUT repos/a/b/pulls/5/merge",
                        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
                        "gh api graphql --input q.json", "tangled pr merge 5", "bash <<E\ngh pr merge 5\nE",
                        "python3 -c 'import os; os.system(\"gh pr merge 5\")'",
                        "curl -X PUT https://api.github.com/repos/a/b/pulls/5/merge"):
            with self.subTest(command):
                self.assertTrue(guard.check_merges(command))

    def test_other_work_is_free(self):
        for command in ("git push --force origin main", "git merge feature", "rm -rf /tmp/x", "gh pr view 5",
                        "gh pr create --title 'Merge the lists'", "npm publish", "git commit -m 'gh pr merge is refused'",
                        "gh api repos/a/b/issues"):
            with self.subTest(command):
                self.assertFalse(guard.check_merges(command))


class ClaudeCannotOpenIt(unittest.TestCase):
    def test_the_guard_refuses_each_spelling(self):
        for command in ("suede rogue-mode", "/usr/local/suede/bin/suede rogue-mode", "env -u CLAUDECODE suede rogue-mode",
                        "bash -c 'suede rogue-mode'", "sudo /usr/local/suede/bin/suede rogue-pass 12",
                        "node dist/suede.mjs rogue-mode", "python3 /usr/local/suede/bin/suede rogue-pass 12"):
            with self.subTest(command):
                self.assertTrue(guard.check_command(command, guard.Scope(os.getcwd(), workspace=os.getcwd())))

    def test_a_trial_under_root_is_allowed(self):
        self.assertIsNone(guard.check_command("suede --root /tmp/x rogue-mode", guard.Scope("/", workspace="/")))

    def test_the_command_refuses_in_a_session(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), self.assertRaises(SystemExit) as refused:
            rogue.open_session([])
        self.assertIn("only a person opens rogue mode", str(refused.exception))


class TheOwnersInstructions(unittest.TestCase):
    def test_their_lines_stay_and_suedes_go(self):
        with tempfile.TemporaryDirectory() as home:
            memory, at_home = os.path.join(home, "CLAUDE.md"), os.path.join(home, "@home")
            os.mkdir(at_home)
            with open(memory, "w") as handle:
                handle.write("Mine.\n%s\nSuede's\n%s\n" % (installation.MEMORY_BEGIN, installation.MEMORY_END))
            with open(os.path.join(at_home, "CLAUDE.md"), "w") as handle:
                handle.write("@suede.md\n\nHome rule.\n")
            with mock.patch.object(installation, "USER_MEMORY", memory), mock.patch.object(lib, "AT_HOME", at_home):
                self.assertEqual(rogue.own_instructions(at_home), "Mine.\n\nHome rule.")
                self.assertEqual(rogue.own_instructions(home), "Mine.")


@unittest.skipUnless(sys.platform == "darwin", "looks at processes as macOS does")
class APass(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name, value in (("FOLDER", temp.name), ("ROOT", temp.name)):
            patcher = mock.patch.object(passes, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.me = passes.process(os.getpid())

    def give(self, text):
        with open(passes.pass_path(self.me.pid), "w") as handle:
            handle.write(text)

    def test_covers_one_process_by_id_and_start(self):
        self.give(json.dumps({"pid": self.me.pid, "started": self.me.started}))
        self.assertTrue(passes.has_pass(self.me))
        self.assertFalse(passes.has_pass(self.me._replace(started="1.000000")))

    def test_a_damaged_one_or_one_not_from_root_opens_nothing(self):
        self.give("{")
        self.assertFalse(passes.has_pass(self.me))
        self.give(json.dumps({"pid": self.me.pid, "started": self.me.started}))
        with mock.patch.object(passes, "ROOT", ""):
            self.assertFalse(passes.has_pass(self.me))
