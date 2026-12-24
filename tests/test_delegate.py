import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from suede import cli, installation, lib
from tests.mac import Mac, git, write

GOAL = ["Describe the goal", 'Search the recipes.\n\n"Fast", with `grep` and $(date) 🍲 ']
CURVEBALLS = ["Curveballs to consider", "Some recipes have no title."]
STANDING_TEXT = "Raise only those, at most three, most costly first"


class DelegateTest(Mac):
    """Project `pantry` is on GitHub, `lantern` has no remote, and Claude Code is a stand-in that notes how it was
    started."""

    def setUp(self):
        super().setUp()
        # The locked copy starts sessions in `@home`, and a checkout in itself.
        self.patch(installation, "LOCK_ROOT", cli.SOURCE_ROOT)
        self.started, self.claude_says = [], subprocess.CompletedProcess(
            [], 0, "backgrounded · 1a2b3c4d · delegate · pantry\n", "")
        os.environ.update(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="orchestrator")
        self.addCleanup(lambda: [os.environ.pop(name, None) for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")])
        self.notes = os.path.join(self.base, "notes.md")
        write(self.base, "notes.md", "Search the recipes.\n\nMind the ones without a title.\n")

    def program(self, run):
        others = super().program(run)

        def run_or_start(command, *args, **kwargs):
            if isinstance(command, list) and command[:2] == ["claude", "--bg"]:
                self.started.append((kwargs["cwd"], command))
                if isinstance(self.claude_says, OSError):
                    raise self.claude_says
                return self.claude_says
            return others(command, *args, **kwargs)
        return run_or_start

    def choose(self, project, value):
        write(cli.read_projects()[project], "suede.json", json.dumps({"project": project, "delegate": value}))

    def add_lantern(self):
        folder = os.path.join(self.home, "Developer", "lantern")
        git(self.base, "init", "-q", folder)
        self.register(lantern=folder)

    def prompt(self, *project, answers=(GOAL,)):
        """What the npm package's `suede` gets to open Claude with."""
        said, code = self.suede("delegate", "--json", "--answers", json.dumps(answers), "--", *project)
        self.assertEqual(code, 0, said)
        return json.loads(said)

    def assert_nothing_started(self, *args, because):
        said, code = self.suede("delegate", *args)
        self.assertEqual((code, self.started), (1, []), said)
        self.assertIn(because, said)


class PromptTest(DelegateTest):
    def test_it_has_the_project_each_answer_under_its_question_and_the_standing_text(self):
        prompt = self.prompt("pantry", answers=[GOAL, CURVEBALLS])["prompt"]
        self.assertIn("Project: pantry, in ~/Developer/pantry", prompt)
        self.assertIn("## %s\n\n%s\n\n## %s\n\n%s\n" % (*GOAL, *CURVEBALLS), prompt)
        self.assertIn(STANDING_TEXT, prompt)
        self.assertNotIn("Starting shape", prompt)
        self.assertEqual(self.started, [])

    def test_it_says_ask_unless_the_project_says_auto(self):
        self.assertIn("is `ask`", self.prompt("pantry")["prompt"])
        self.choose("pantry", "auto")
        self.assertEqual(self.prompt("pantry")["warnings"], [])
        self.assertIn("is `auto`", self.prompt("pantry")["prompt"])

    def test_any_other_value_counts_as_ask_and_is_named_with_the_two_that_may_be(self):
        for value in ("Auto", True, ["auto"]):
            self.choose("pantry", value)
            told = self.prompt("pantry")
            self.assertIn("is `ask`", told["prompt"])
            warning, = told["warnings"]
            for part in ("pantry", json.dumps(value), '"ask"', '"auto"'):
                self.assertIn(part, warning)

    def test_without_one_project_it_names_those_that_are_set_to_auto(self):
        self.assertIn("No project is set to `auto`", self.prompt()["prompt"])
        self.add_lantern()
        self.choose("lantern", "auto")
        self.choose("pantry", "Auto")
        told = self.prompt()
        self.assertIn("Project: more than one, or not sure", told["prompt"])
        self.assertIn("Set to `auto`: lantern.", told["prompt"])
        self.assertNotIn("pantry", told["prompt"])
        self.assertIn("pantry", told["warnings"][0])

    def test_a_project_on_no_host_is_said_to_take_no_issue_and_one_on_a_host_is_not(self):
        self.add_lantern()
        self.assertIn("lantern has no GitHub or Tangled remote", self.prompt("lantern")["prompt"])
        self.github.goes_offline()
        self.assertNotIn("remote", self.prompt("pantry")["prompt"])


class HandOverTest(DelegateTest):
    def test_a_claude_session_starts_one_that_waits_at_home_for_the_person(self):
        said, code = self.suede("delegate", "pantry", "--from", self.notes)
        self.assertEqual(code, 0, said)
        (folder, command), = self.started
        self.assertEqual(folder, lib.AT_HOME)
        self.assertIn("Search the recipes.\n\nMind the ones without a title.\n", command[-1])
        self.assertIn(STANDING_TEXT, command[-1])
        self.assertIn("Project: pantry", command[-1])
        # A background session moves into a worktree before its first edit, where `suede dispatch` refuses.
        self.assertEqual(json.loads(command[command.index("--settings") + 1]), {"worktree": {"bgIsolation": "none"}})
        name = command[command.index("-n") + 1]
        for part in (name, "1a2b3c4d", "~/Developer/@home", "waits there for the person"):
            self.assertIn(part, said)

    def test_without_a_project_it_is_not_sure_which(self):
        said, code = self.suede("delegate", "--from", self.notes)
        self.assertEqual(code, 0, said)
        self.assertIn("Project: more than one, or not sure", self.started[0][1][-1])

    def test_a_wrong_setting_is_named_there_too(self):
        self.choose("pantry", "Auto")
        self.assertIn('"Auto"', self.suede("delegate", "pantry", "--from", self.notes)[0])

    def test_without_text_that_can_be_read_nothing_starts(self):
        write(self.base, "empty.md", " \n\n")
        with open(os.path.join(self.base, "picture.png"), "wb") as handle:
            handle.write(b"\x89PNG\x00")
        write(self.base, "null.md", "a\0b")
        self.assert_nothing_started("pantry", because="--from <file>")
        for name, because in (("gone.md", "No such file"), ("empty.md", "is empty"), ("picture.png", "is not text"),
                              ("null.md", "is not text"), ("", "directory")):
            path = os.path.join(self.base, name)
            self.assert_nothing_started("pantry", "--from", path, because=because)
            self.assert_nothing_started("pantry", "--from", path, because=path)

    def test_an_unknown_project_starts_nothing(self):
        self.assert_nothing_started("pantyr", "--from", self.notes, because="No project called pantyr")

    def test_a_worker_and_the_night_session_are_refused(self):
        os.chdir(self.task)
        self.assert_nothing_started("pantry", "--from", self.notes, because="orchestrator's")
        os.chdir(self.pantry)
        with mock.patch.dict(os.environ, {lib.NIGHT_MARKER: "1"}):
            self.assert_nothing_started("pantry", "--from", self.notes, because="the night session cannot run")

    def test_a_person_may_hand_over_a_goal_from_the_worktree_of_their_own_task(self):
        os.chdir(self.task)
        for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
            del os.environ[name]
        self.assertIn("Project: pantry", self.prompt("pantry")["prompt"])

    def test_when_claude_does_not_start_it_says_why_and_how_to_install_it(self):
        self.claude_says = FileNotFoundError(2, "No such file or directory", "claude")
        said, code = self.suede("delegate", "pantry", "--from", self.notes)
        self.assertEqual(code, 1)
        self.assertIn("https://claude.ai/install.sh", said)
        self.claude_says = subprocess.CompletedProcess([], 1, "Not signed in\n", "")
        said, code = self.suede("delegate", "pantry", "--from", self.notes)
        self.assertEqual(code, 1)
        self.assertIn("Not signed in", said)


if __name__ == "__main__":
    unittest.main()
