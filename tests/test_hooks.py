import json
import os
import subprocess
import sys
import tempfile
import unittest

from tests.copies import built, copy_into
from tests.slow import slow

HOOK = os.path.join(os.path.dirname(__file__), "..", "plugin", "scripts", "hook.py")

CONTRACT = {
    "project": "demo",
    "commands": {
        "lint_file": "! grep -n 'var ' {file}",
        "test_scoped": "test ! -f FAIL_SCOPED",
        "test_all": "test ! -f FAIL_TESTS",
        "build": "test ! -f FAIL_BUILD",
    },
    "lint_globs": ["*.js"],
}


def git(cwd, *args):
    subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def add_list_layout(repo):
    """A project with the contract above, on the branch of task `add-list`."""
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    for name, text in (("suede.json", json.dumps(CONTRACT)), ("app.js", "const a = 1;\n")):
        with open(os.path.join(repo, name), "w") as handle:
            handle.write(text)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "checkout", "-q", "-b", "worktree-add-list")


class HookTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        built(add_list_layout)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.realpath(self.tmp.name)
        copy_into(self.repo, add_list_layout)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.repo, name)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def hook(self, name, env=None, **event):
        event.setdefault("cwd", self.repo)
        event.setdefault("session_id", "session-1")
        proc = subprocess.run([sys.executable, HOOK, name], input=json.dumps(event), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True, env=env)
        return proc.returncode, proc.stdout, proc.stderr

    def edit(self, name, text):
        path = self.write(name, text)
        return self.hook("lint-edit", tool_name="Write", tool_input={"file_path": path, "content": text})

    def test_lint_failure_sends_claude_back_with_exit_2(self):
        code, _out, err = self.edit("app.js", "var a = 1;\n")
        self.assertEqual(code, 2)
        self.assertIn("Lint failed for app.js", err)

    def test_clean_edit_passes(self):
        self.assertEqual(self.edit("app.js", "const b = 2;\n")[0], 0)

    def test_files_outside_lint_globs_are_not_linted(self):
        self.assertEqual(self.edit("notes.txt", "var is fine here\n")[0], 0)

    def test_stub_marker_in_new_code_is_rejected(self):
        code, _out, err = self.edit("app.js", "const a = 1; // TODO: validate input\n")
        self.assertEqual(code, 2)
        self.assertIn("TODO", err)

    def test_markers_in_markdown_are_allowed(self):
        self.assertEqual(self.edit("README.md", "Suede rejects TODO comments in code.\n")[0], 0)

    def test_repo_without_contract_is_left_alone(self):
        os.unlink(os.path.join(self.repo, "suede.json"))
        self.assertEqual(self.edit("app.js", "var a = 1; // TODO\n")[0], 0)

    def test_task_cannot_complete_while_scoped_tests_fail(self):
        self.write("app.js", "const a = 2;\n")
        self.write("FAIL_SCOPED", "")
        code, _out, err = self.hook("task-tests", task_subject="Add list")
        self.assertEqual(code, 2)
        self.assertIn("Add list", err)
        os.unlink(os.path.join(self.repo, "FAIL_SCOPED"))
        self.assertEqual(self.hook("task-tests", task_subject="Add list")[0], 0)

    @slow("starts the hook four times, once for each state the session goes through")
    def test_stop_is_refused_until_tests_and_build_pass(self):
        self.assertEqual(self.hook("session-start")[0], 0)
        self.write("app.js", "const a = 3;\n")
        self.write("FAIL_TESTS", "")
        code, _out, err = self.hook("stop")
        self.assertEqual(code, 2)
        self.assertIn("Tests fail", err)
        os.unlink(os.path.join(self.repo, "FAIL_TESTS"))
        self.write("FAIL_BUILD", "")
        code, _out, err = self.hook("stop")
        self.assertEqual(code, 2)
        self.assertIn("Build fails", err)
        os.unlink(os.path.join(self.repo, "FAIL_BUILD"))
        self.assertEqual(self.hook("stop")[0], 0)

    def test_stop_skips_the_suite_when_nothing_changed_this_session(self):
        self.write("FAIL_TESTS", "")
        self.assertEqual(self.hook("session-start")[0], 0)
        self.assertEqual(self.hook("stop")[0], 0)

    def test_stop_rejects_added_stub_markers(self):
        self.hook("session-start")
        self.write("app.js", "const a = 1;\n// FIXME: remove before release\n")
        code, _out, err = self.hook("stop")
        self.assertEqual(code, 2)
        self.assertIn("FIXME", err)

    def test_title_names_project_and_task(self):
        code, out, _err = self.hook("session-start")
        self.assertEqual(code, 0)
        self.assertIn("demo · add-list", json.loads(out)["terminalSequence"])

    def start(self, tasks, **env):
        state = tempfile.mkdtemp(prefix="suede-test-state-")
        os.makedirs(os.path.join(state, "state"))
        with open(os.path.join(state, "state", "tasks.json"), "w") as handle:
            json.dump(tasks, handle)
        code, out, err = self.hook("session-start", env=dict(os.environ, SUEDE_STATE_DIR=state, **env))
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def start_in_rex(self, tasks):
        return self.start(tasks, REX_BLOCK="block:7")

    def test_an_interactive_session_in_rex_is_told_not_to_rename_rex_sessions_or_tabs(self):
        out = self.start_in_rex({})
        note = out["hookSpecificOutput"]
        self.assertEqual(note["hookEventName"], "SessionStart")
        self.assertIn("Never run `rex session rename` or `rex window rename`", note["additionalContext"])
        self.assertIn("whatever Rex's start message says", note["additionalContext"])
        self.assertIn("demo · add-list", out["terminalSequence"])

    def assert_no_rex_note(self, branch):
        tasks = {"demo-add-list-%d" % number: {"project": "demo", "task": "add-list", "role": role, "tier": "R1"}
                 for number, role in enumerate(("build", "review", "test"))}
        git(self.repo, "checkout", "-q", "-B", branch)
        out = self.start_in_rex(tasks)
        self.assertEqual(list(out), ["terminalSequence"])
        self.assertEqual(out, self.start(tasks))

    def test_a_builder_in_rex_gets_no_rex_note_and_the_same_title(self):
        self.assert_no_rex_note("worktree-add-list")

    def test_a_reviewer_in_rex_gets_no_rex_note_and_the_same_title(self):
        self.assert_no_rex_note("worktree-review-add-list")

    def test_a_hands_on_tester_in_rex_gets_no_rex_note_and_the_same_title(self):
        self.assert_no_rex_note("worktree-tester-add-list")

    def test_a_session_outside_rex_gets_no_rex_note(self):
        self.assertEqual(list(json.loads(self.hook("session-start")[1])), ["terminalSequence"])

    def test_identity_comes_from_the_worktree_not_from_inherited_variables(self):
        state = os.environ["SUEDE_STATE_DIR"]
        os.makedirs(os.path.join(state, "state"), exist_ok=True)
        with open(os.path.join(state, "state", "tasks.json"), "w") as handle:
            json.dump({"demo-add-list-1": {"project": "demo", "task": "add-list", "role": "build", "tier": "T1"},
                       "demo-other-1": {"project": "demo", "task": "other", "role": "build", "tier": "R0"}}, handle)
        leaked = dict(os.environ, SUEDE_TASK="other", SUEDE_TASK_ID="demo-other-1", SUEDE_TIER="R0", SUEDE_ROLE="review")
        proc = subprocess.run([sys.executable, HOOK, "session-start"], env=leaked, universal_newlines=True,
                              input=json.dumps({"cwd": self.repo, "session_id": "leak-check"}),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertIn("demo · add-list", json.loads(proc.stdout)["terminalSequence"])
        with open(os.path.join(state, "ledger", "events.jsonl")) as handle:
            event = [json.loads(line) for line in handle if '"leak-check"' in line][-1]
        self.assertEqual((event["task"], event["task_id"], event["tier"], event["role"]),
                         ("add-list", "demo-add-list-1", "R1", "build"))

    def test_guard_blocks_with_exit_2_and_lets_the_rest_through(self):
        code, _out, err = self.hook("guard", tool_name="Bash", tool_input={"command": "sudo rm -rf /"})
        self.assertEqual(code, 2)
        self.assertIn("Blocked by Suede guard", err)
        self.assertEqual(self.hook("guard", tool_name="Bash", tool_input={"command": "npm test"})[0], 0)

    def test_guard_fails_closed(self):
        code, _out, _err = self.hook("guard", tool_name="Bash", tool_input={"command": ["not", "a", "string"]})
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
