import json
import os
import subprocess
import sys
import tempfile
import unittest

from tests.test_hooks import HOOK, git

INIT = "/usr/local/suede/bin/suede init"
HEREDOC = "cat > tests/test_setup.py <<'EOF'\n%s\nrun('%s --repo demo')\nEOF" % ("# a long test file\n" * 40, INIT)


class WorkerPromptsTest(unittest.TestCase):
    """What the PermissionRequest hook answers in a dispatched worker, and in a session a person is sitting at."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.realpath(tmp.name)
        self.repo, self.state = os.path.join(base, "demo"), os.path.join(base, "state")
        git(base, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-q", "--allow-empty",
            "-m", "init")
        os.makedirs(os.path.join(self.state, "state"))
        tasks = {}
        for worktree, task, role in (("list", "list", "build"), ("tester-list", "list", "test"),
                                     ("fonts", "fonts", "build")):
            git(self.repo, "worktree", "add", "-q", "--detach", self.worktree(worktree))
            tasks["demo-%s-1" % worktree] = {"project": "demo", "task": task, "role": role, "tier": "R0",
                                             "status": "running"}
        with open(os.path.join(self.state, "state", "tasks.json"), "w") as handle:
            json.dump(tasks, handle)

    def worktree(self, name):
        return os.path.join(self.repo, ".claude", "worktrees", name)

    def prompt(self, cwd, command, worker):
        """Feeds the hook a Bash approval prompt; returns what it printed."""
        env = dict(os.environ, SUEDE_STATE_DIR=self.state, **({"SUEDE_WORKER": "1"} if worker else {}))
        event = {"hook_event_name": "PermissionRequest", "session_id": "session-1", "cwd": cwd,
                 "permission_mode": "auto", "tool_name": "Bash", "tool_input": {"command": command}}
        proc = subprocess.run([sys.executable, HOOK, "permission-request"], input=json.dumps(event),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        return proc.stdout

    def denial(self, cwd, command):
        output = json.loads(self.prompt(cwd, command, worker=True))["hookSpecificOutput"]
        self.assertEqual((output["hookEventName"], output["decision"]["behavior"]), ("PermissionRequest", "deny"))
        self.assertNotIn("interrupt", output["decision"], "the worker carries on")
        return output["decision"]["message"]

    def logged(self):
        with open(os.path.join(self.state, "ledger", "events.jsonl")) as handle:
            return [json.loads(line) for line in handle]

    def test_a_tester_is_refused_at_once_and_told_to_carry_on_or_record_blocked(self):
        message = self.denial(self.worktree("tester-list"), INIT + " --help")
        self.assertIn(INIT + " --help", message)
        self.assertIn("nobody can approve it", message)
        self.assertIn("Carry on with the rest of the task", message)
        self.assertIn("blocked", message)
        self.assertIn("draft PR", message)

    def test_a_builder_whose_heredoc_only_mentions_the_command_learns_that_its_text_matched(self):
        message = self.denial(self.worktree("list"), HEREDOC)
        self.assertIn("cat > tests/test_setup.py", message)
        self.assertIn("match the command's text", message)
        self.assertIn("heredoc", message)

    def test_the_orchestrator_in_the_main_checkout_still_gets_the_prompt(self):
        self.assertEqual(self.prompt(self.repo, "/usr/local/suede/bin/suede merge --pr 7", worker=False), "")
        (event,) = self.logged()
        self.assertEqual(event["event"], "permission_request")
        self.assertNotIn("denied_for_worker", event)

    def test_a_person_in_a_worktree_that_also_has_a_dispatched_task_still_gets_the_prompt(self):
        self.assertEqual(self.prompt(self.worktree("list"), INIT, worker=False), "")
        (event,) = self.logged()
        self.assertEqual(event["task_id"], "demo-list-1", "the worktree does have a dispatched task")
        self.assertNotIn("denied_for_worker", event)

    def test_with_two_workers_running_the_ledger_names_only_the_denied_one(self):
        self.denial(self.worktree("fonts"), INIT)
        (event,) = self.logged()
        self.assertEqual((event["event"], event["task_id"], event["denied_for_worker"]),
                         ("permission_request", "demo-fonts-1", True))


if __name__ == "__main__":
    unittest.main()
