import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from suede import cli, lib, project_settings, session_review_setting
from tests.mac import Mac, add_task, commit, git, write

SHELL_FUNCTION = os.path.join(lib.SOURCE_ROOT, "machine", "suede.sh")
# Moves to a folder with a space in its name for `go`, and fails with an exit code of its own for anything else.
SUEDE = """#!/bin/sh
[ "$1" = go ] || exit 7
printf %s "$HOME/two words" > "$SUEDE_MOVE_TO"
"""


class ProjectListTest(Mac):
    def test_remove_leaves_the_files_and_add_brings_the_project_back(self):
        said, code = self.suede("remove", "pantry")
        self.assertEqual(code, 0, said)
        self.assertIn("\u2713 pantry is off your list. Its files are still in ~/Developer/pantry.", said)
        self.assertEqual(cli.read_projects(), {})
        self.assertTrue(os.path.isdir(self.task))
        self.assertTrue(json.loads(self.suede("add", self.task)[0])["is_new"])
        self.assertEqual(cli.read_projects(), {"pantry": self.pantry})

    def test_a_project_stays_on_the_list_while_claude_works_in_it(self):
        self.record()
        said, code = self.suede("remove", "pantry")
        self.assertEqual((code, list(cli.read_projects())), (1, ["pantry"]))
        self.assertIn("Claude is working on 42-recipe-search in pantry", said)

    def test_a_project_that_moved_is_found_again_by_add_and_a_second_copy_is_refused(self):
        copy = os.path.join(self.home, "Developer", "copy")
        git(self.home, "clone", "-q", os.path.join(self.base, "origins", "pantry.git"), copy)
        write(copy, "suede.json", '{"project": "pantry"}')
        said, code = self.suede("add", copy)
        self.assertEqual((code, cli.read_projects()), (1, {"pantry": self.pantry}))
        self.assertIn("pantry is already on your list, at ~/Developer/pantry", said)
        shutil.rmtree(self.pantry)
        os.chdir(copy)
        self.assertEqual(self.suede("add", ".")[1], 0)
        self.assertEqual(cli.read_projects(), {"pantry": copy})

    def test_suedes_files_are_offered_only_where_the_person_can_push_and_has_none(self):
        def offered():
            return json.loads(self.suede("add", self.pantry)[0])["takes_files"]
        self.assertTrue(offered())
        with self.on_github() as pantry:
            pantry["permission"] = "READ"
        self.assertFalse(offered())
        with self.on_github() as pantry:
            pantry["permission"] = "ADMIN"
        write(self.pantry, "suede.json", '{"project": "pantry"}')
        self.assertFalse(offered())

    def test_the_projects_own_hooks_and_templates_survive_suedes_and_are_named(self):
        commit(self.pantry, "Own files", **{"docs/PULL_REQUEST_TEMPLATE.md": "own template",
                                            ".github/workflows/suede-ci.yml": "own workflow"})
        git(self.pantry, "push", "-q")
        write(self.pantry, ".git/hooks/pre-push", "own hook")
        folder = add_task(self.pantry, "add-suede")
        said, code = self.suede("init", folder, "--keep-existing")
        self.assertEqual(code, 0, said)
        for path, text in ((".git/hooks/pre-push", "own hook"),
                           (".claude/worktrees/add-suede/docs/PULL_REQUEST_TEMPLATE.md", "own template"),
                           (".claude/worktrees/add-suede/.github/workflows/suede-ci.yml", "own workflow")):
            self.assertEqual(lib.read_if_there(os.path.join(self.pantry, path)), text)
            self.assertIn("kept existing %s\n" % os.path.join(self.pantry, path), said)
        self.assertFalse(os.path.exists(os.path.join(folder, ".github", "pull_request_template.md")))
        self.assertTrue(os.path.exists(os.path.join(self.pantry, ".git/hooks/pre-commit")))
        self.assertEqual(git(self.pantry, "status", "--porcelain"), "")

    def test_hooks_that_a_project_keeps_in_a_folder_of_its_own_are_left_alone(self):
        git(self.pantry, "config", "core.hooksPath", ".husky")
        said, _code = self.suede("init", self.task, "--keep-existing")
        self.assertIn("kept existing git hooks, which this project has in .husky", said)
        self.assertFalse(os.path.exists(os.path.join(self.pantry, ".git/hooks/pre-commit")))

    def test_claude_cannot_change_the_list_or_a_setting(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            for command in (["remove", "pantry"], ["add", self.pantry], ["terminal", "on"],
                            ["versioning", "pantry", "chronver"], ["session-review-setting", "on"]):
                said, code = self.suede(*command)
                self.assertEqual(code, 1, said)
                self.assertIn("is for the person only", said)
        self.assertEqual(list(cli.read_projects()), ["pantry"])
        self.assertEqual(project_settings.versioning("pantry", self.pantry), "")
        self.assertIsNone(session_review_setting.on_since())

    def test_session_review_is_off_until_the_person_turns_it_on_and_needs_create_suede_on_the_list(self):
        def shown():
            return json.loads(self.suede("list", "--json", "--local")[0])["session_review"]
        self.assertFalse(shown())
        said, code = self.suede("session-review-setting", "on")
        self.assertEqual((code, shown()), (1, False))
        self.assertIn("no project called create-suede is on your list", said)
        self.register(**{"create-suede": self.pantry})
        self.assertEqual(self.suede("session-review-setting", "on")[1], 0)
        self.assertTrue(shown())
        self.assertEqual(self.suede("session-review-setting", "off")[1], 0)
        self.assertFalse(shown())


class TerminalTest(Mac):
    def shell(self, name, *args, **environment):
        if not shutil.which(name):
            self.skipTest("%s is not installed" % name)
        done = subprocess.run([name] + list(args), cwd=self.home, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, env=dict(os.environ, HOME=self.home, **environment))
        return done.stdout, done.returncode

    def assert_moves_and_keeps_the_exit_code(self, shell, *flags):
        write(self.base, "bin/suede", SUEDE)
        os.chmod(os.path.join(self.base, "bin", "suede"), 0o755)
        os.mkdir(os.path.join(self.home, "two words"))
        said, _code = self.shell(shell, *flags, "-c", '. "%s"; suede go; echo "$? $PWD"; suede fails; echo "$? $PWD"'
                                 % SHELL_FUNCTION, PATH=os.path.join(self.base, "bin") + os.pathsep + os.environ["PATH"],
                                 TMPDIR=self.base)
        there = os.path.join(self.home, "two words")
        self.assertEqual(said, "0 %s\n7 %s\n" % (there, there))
        self.assertEqual([name for name in os.listdir(self.base) if name.startswith("suede-move")], [])

    def test_the_function_moves_bash_and_keeps_the_exit_code(self):
        self.assert_moves_and_keeps_the_exit_code("bash", "--norc")

    def test_the_function_moves_zsh_and_keeps_the_exit_code(self):
        self.assert_moves_and_keeps_the_exit_code("zsh", "-f")

    def test_a_linked_startup_file_gains_one_line_stays_a_link_and_loses_only_that_line(self):
        own = "alias ll='ls -l'\nexport EDITOR=vi"
        write(self.home, "dotfiles/profile", own)
        profile = os.path.join(self.home, ".profile")
        os.symlink("dotfiles/profile", profile)
        with mock.patch.dict(os.environ, {"SHELL": "/bin/bash"}):
            for _twice in range(2):
                self.assertEqual(self.suede("terminal", "on")[1], 0)
            self.assertEqual(os.readlink(profile), "dotfiles/profile")
            added = lib.read_if_there(profile)[len(own):].splitlines()
            self.assertEqual((added[0], len(added)), ("", 2))
            # The locked copy that the line loads is not there.
            self.assertEqual(self.shell("bash", "-l", "-c", "true"), ("", 0))
            self.suede("terminal", "off")
        self.assertTrue(os.path.islink(profile))
        self.assertEqual(lib.read_if_there(profile), own + "\n")


if __name__ == "__main__":
    unittest.main()
