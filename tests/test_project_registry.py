import argparse
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from suede import cli, git_access, installation, lib
from tests.test_increments import ScratchRepo, git, output_of


def make_repo(path, project=""):
    git(os.path.dirname(path), "init", "-q", "-b", "main", path)
    with open(os.path.join(path, "suede.json"), "w") as handle:
        json.dump({"project": project}, handle)
    return path


def name_project(path, project):
    with open(os.path.join(path, "suede.json"), "w") as handle:
        json.dump({"project": project}, handle)


def refused(function, *args):
    with mock.patch("sys.stdout"), unittest.TestCase().assertRaises(SystemExit) as stopped:
        function(*args)
    return str(stopped.exception)


class RegistryTest(unittest.TestCase):
    """A scratch registry file and task state, and folders for repositories."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.registry = os.path.join(self.base, "home", "projects.json")
        os.makedirs(os.path.dirname(self.registry))
        for patch in (mock.patch.dict(os.environ, {"SUEDE_PROJECTS": self.registry}),
                      mock.patch.object(lib, "STATE_DIR", os.path.join(self.base, "state"))):
            patch.start()
            self.addCleanup(patch.stop)

    def repo(self, folder, project=""):
        return make_repo(os.path.join(self.base, folder), project)

    def entries(self):
        with open(self.registry) as handle:
            return json.load(handle)

    def write_entries(self, entries):
        with open(self.registry, "w") as handle:
            json.dump(entries, handle)

    def resolve(self, name):
        return cli.repo_here(types.SimpleNamespace(project=name, repo=None))


class LocationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.at_home = os.path.join(self.base, "home", "Developer", "@home")
        for patch in (mock.patch.dict(os.environ), mock.patch.object(cli, "SOURCE_ROOT", "/lock"),
                      mock.patch.object(installation, "LOCK_ROOT", "/lock"), mock.patch.object(lib, "AT_HOME", self.at_home),
                      mock.patch.object(lib, "STATE_DIR", os.path.join(self.base, "state"))):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("SUEDE_PROJECTS", None)

    def test_the_locked_copy_registers_the_first_project_in_home_which_is_a_plain_folder(self):
        os.makedirs(self.at_home)
        self.assertIn("no projects are registered", refused(cli.project_repo, "kettle"))
        kettle = make_repo(os.path.join(self.base, "kettle"), "kettle")
        with mock.patch("sys.stdout"), mock.patch.object(cli, "SOURCE_ROOT", lib.SOURCE_ROOT), \
                mock.patch.object(installation, "LOCK_ROOT", lib.SOURCE_ROOT):
            cli.cmd_init(argparse.Namespace(path=kettle, cloud=False, keep_existing=False, hooks_only=False))
        with open(os.path.join(self.at_home, "projects.json")) as handle:
            self.assertEqual(json.load(handle), {"kettle": kettle})
        self.assertEqual(cli.project_repo("kettle"), kettle)

    def test_the_locked_copy_without_a_home_says_to_run_setup(self):
        self.assertIn("%s is missing. Ask the person to run `suede setup`" % self.at_home, refused(cli.projects_file))

    def test_a_checkouts_own_bin_suede_uses_that_checkout(self):
        with mock.patch.dict(os.environ), mock.patch.object(cli, "SOURCE_ROOT", "/some/checkout"):
            os.environ.pop("SUEDE_PROJECTS", None)
            self.assertEqual(cli.projects_file(), "/some/checkout/projects.json")


class DayToDayTest(ScratchRepo):
    """The orchestrator dispatches with --repo once, then names the project everywhere."""

    def setUp(self):
        super().setUp()
        registry = os.path.join(os.path.dirname(self.repo), "projects.json")
        env = mock.patch.dict(os.environ, {"SUEDE_PROJECTS": registry})
        env.start()
        self.addCleanup(env.stop)

    def dispatch_with(self, **where):
        args = types.SimpleNamespace(task="list", tier="R1", size="M", brief=self.brief, role="build", cloud=False,
                                     force=False, final=False, fixes=None, issue=None, fix_round=False, **where)
        return output_of(cli.cmd_dispatch, args)

    def test_dispatch_results_and_merge_by_name_act_on_the_repo(self):
        self.dispatch_with(repo=self.repo, project=None)
        lib.write_state("tasks", {})
        self.dispatch_with(repo=None, project="demo")
        calls = self.claude_calls()
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call.startswith(self.repo + "|") for call in calls), calls)
        for command in ("results", "merge"):
            args = cli.build_parser().parse_args([command, "--project", "demo", "--pr", "12"])
            self.assertEqual(cli.repo_here(args), self.repo)

    def test_update_branch_by_name_merges_in_the_named_repo(self):
        self.dispatch_with(repo=self.repo, project=None)
        lib.write_state("tasks", {})
        shown = output_of(cli.cmd_update_branch, types.SimpleNamespace(repo=None, project="demo", task="list"))
        self.assertIn("already has origin/main", shown)


class ParserTest(unittest.TestCase):
    COMMANDS = {
        "dispatch": ["--task", "t", "--tier", "R1", "--size", "S", "--brief", "b.md"],
        "update-branch": ["--task", "t"],
        "drift": [],
        "show": [],
        "results": ["--pr", "1"],
        "issues": [],
        "issue-create": ["--title", "x", "--body-file", "b.md"],
        "issue-close": ["--issue", "60", "--fixed-by", "61"],
        "tier": [],
        "merge": ["--pr", "1"],
        "automerge": ["--pr", "1"],
    }

    def parse(self, argv):
        return cli.build_parser().parse_args(argv)

    def usage_error(self, argv):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
            cli.main(argv)
        self.assertEqual(stopped.exception.code, 2, argv)

    def test_every_repo_command_takes_a_project_name(self):
        for command, rest in self.COMMANDS.items():
            self.assertEqual(self.parse([command, "--project", "kettle"] + rest).project, "kettle", command)

    def test_project_and_repo_together_are_a_usage_error(self):
        for command, rest in self.COMMANDS.items():
            self.usage_error([command, "--project", "kettle", "--repo", "/x"] + rest)
        self.usage_error(["work", "--project", "kettle", "/x", "t"])

    def test_commands_that_need_a_repo_need_exactly_one_of_the_two(self):
        for command in ("dispatch", "update-branch", "drift"):
            self.usage_error([command] + self.COMMANDS[command])
        self.usage_error(["work", "t"])

    def test_optional_repo_commands_still_default_to_the_current_directory(self):
        args = self.parse(["results", "--pr", "1"])
        self.assertEqual((args.repo, args.project), (None, None))

    def test_work_takes_a_repo_or_a_project_name(self):
        by_path = self.parse(["work", "/x", "t"])
        by_name = self.parse(["work", "--project", "kettle", "t"])
        self.assertEqual((by_path.repo, by_path.project, by_path.task), ("/x", None, "t"))
        self.assertEqual((by_name.repo, by_name.project, by_name.task), (None, "kettle", "t"))

    def test_verdict_takes_no_project_name(self):
        self.usage_error(["verdict", "pass", "--pr", "1", "--body-file", "b.md", "--project", "kettle"])


class ResolveTest(RegistryTest):
    def test_an_unknown_name_lists_the_known_names_sorted(self):
        self.write_entries({"trail-log": self.repo("sj"), "field-notes": self.repo("hr")})
        message = refused(self.resolve, "field-noets")
        self.assertIn("field-noets", message)
        self.assertIn("field-notes, trail-log", message)

    def test_a_typo_dispatches_nothing_and_writes_no_state(self):
        self.write_entries({"field-notes": self.repo("hr")})
        before = self.entries()
        args = types.SimpleNamespace(repo=None, project="field-noets", task="t", tier="R1", size="S", brief="b.md",
                                     role="build", cloud=False, force=False, final=False, fixes=None, issue=None,
                                     fix_round=False)
        with mock.patch.object(lib, "run") as ran, mock.patch.object(os, "getcwd", return_value=self.base):
            self.assertIn("field-notes", refused(cli.cmd_dispatch, args))
        ran.assert_not_called()
        self.assertEqual(lib.read_state("tasks"), {})
        self.assertEqual(self.entries(), before)

    def test_an_empty_registry_says_to_pass_repo_to_the_first_dispatch(self):
        self.write_entries({})
        self.assertIn("pass --repo <path> to the first dispatch", refused(self.resolve, "kettle"))

    def test_a_moved_folder_names_the_missing_path_and_the_way_out(self):
        gone = os.path.join(self.base, "moved-away")
        self.write_entries({"trail-log": gone})
        message = refused(self.resolve, "trail-log")
        self.assertIn(gone, message)
        self.assertIn("pass --repo <new path> to the next dispatch", message)

    def test_a_hand_edited_file_that_is_not_json_fails_with_its_path_and_is_never_reseeded(self):
        lib.write_state("tasks", {"j-1": {"project": "kettle", "repo": self.repo("kettle", "kettle"), "started": 1}})
        with open(self.registry, "w") as handle:
            handle.write('{"kettle": "/x",}')
        message = refused(self.resolve, "kettle")
        self.assertIn(self.registry, message)
        self.assertIn("line 1", message)
        with open(self.registry) as handle:
            self.assertEqual(handle.read(), '{"kettle": "/x",}')

    def test_a_dispatch_by_path_over_a_hand_edited_file_starts_nothing_and_records_no_task(self):
        with open(self.registry, "w") as handle:
            handle.write('{"a":')
        args = types.SimpleNamespace(repo=self.repo("hr", "field-notes"), project=None, task="t", tier="R2",
                                     size="S", brief="b.md", role="build", cloud=True, force=False, final=False,
                                     fixes=None, issue=None, fix_round=False)
        started, run = [], lib.run

        def run_without_claude(cmd, *rest, **options):
            if cmd[0] == "claude":
                started.append(cmd)
                return 0, "started"
            return run(cmd, *rest, **options)

        with mock.patch.object(lib, "run", side_effect=run_without_claude), \
                mock.patch.object(os, "getcwd", return_value=self.base), \
                mock.patch.object(git_access, "check"), \
                mock.patch.object(cli, "read_text", return_value="# t\n"):
            self.assertIn(self.registry, refused(cli.cmd_dispatch, args))
        self.assertEqual(started, [])
        self.assertEqual(lib.read_state("tasks"), {})


class SeedTest(RegistryTest):
    def test_the_first_read_seeds_from_task_state_and_skips_deleted_folders(self):
        kettle_old, kettle = self.repo("kettle-old", "kettle"), self.repo("kettle", "kettle")
        haiku = self.repo("field", "field-notes")
        deleted = os.path.join(self.base, "trail-log")
        lib.write_state("tasks", {
            "a": {"project": "kettle", "repo": kettle_old, "started": 1},
            "b": {"project": "kettle", "repo": kettle, "started": 5},
            "c": {"project": "field-notes", "repo": haiku, "started": 2},
            "d": {"project": "trail-log", "repo": deleted, "started": 3},
        })
        self.assertEqual(self.resolve("field-notes"), haiku)
        self.assertEqual(self.entries(), {"kettle": kettle, "field-notes": haiku})
        self.assertIn("field-notes, kettle", refused(self.resolve, "trail-log"))

    def test_seeding_skips_a_path_that_now_names_another_project(self):
        renamed = self.repo("app", "new-name")
        lib.write_state("tasks", {"a": {"project": "old-name", "repo": renamed, "started": 1}})
        refused(self.resolve, "old-name")
        self.assertEqual(self.entries(), {})

    def test_an_existing_file_is_never_reseeded(self):
        self.write_entries({})
        lib.write_state("tasks", {"a": {"project": "kettle", "repo": self.repo("kettle", "kettle"), "started": 1}})
        self.assertIn("pass --repo <path> to the first dispatch", refused(self.resolve, "kettle"))
        self.assertEqual(self.entries(), {})


class RegisterTest(RegistryTest):
    def init(self, path):
        with mock.patch("sys.stdout"):
            cli.cmd_init(argparse.Namespace(path=path, cloud=False, keep_existing=False, hooks_only=False))

    def test_a_new_project_registers_on_init_and_is_rekeyed_once_named(self):
        app = self.repo("new-app")
        self.init(app)
        self.assertEqual(self.entries(), {"new-app": app})
        name_project(app, "fresh-app")
        cli.register_project(app)
        self.assertEqual(self.entries(), {"fresh-app": app})

    def test_a_moved_folder_is_replaced_by_the_next_dispatch_path(self):
        self.write_entries({"trail-log": os.path.join(self.base, "old-place")})
        moved = self.repo("new-place", "trail-log")
        cli.register_project(moved)
        self.assertEqual(self.resolve("trail-log"), moved)

    def test_a_second_clone_does_not_take_the_name_from_the_first(self):
        first, second = self.repo("kettle", "kettle"), self.repo("kettle-copy", "kettle")
        cli.register_project(first)
        shown = output_of(cli.register_project, second)
        self.assertEqual(len(shown.splitlines()), 1)
        self.assertIn(first, shown)
        self.assertIn(second, shown)
        self.assertEqual(self.resolve("kettle"), first)

    def test_a_first_clone_that_names_another_project_now_gives_up_the_name(self):
        first, second = self.repo("kettle", "kettle"), self.repo("kettle-copy", "kettle")
        cli.register_project(first)
        name_project(first, "kettle-fork")
        cli.register_project(second)
        self.assertEqual(self.resolve("kettle"), second)

    def test_init_in_a_worktree_registers_the_main_checkout(self):
        app = self.repo("app", "app")
        git(app, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "i")
        worktree = os.path.join(app, ".claude", "worktrees", "t")
        git(app, "worktree", "add", "-q", worktree)
        self.init(worktree)
        self.assertEqual(self.entries(), {"app": app})

    def test_two_dispatches_back_to_back_both_survive(self):
        self.write_entries({"kettle": self.repo("kettle", "kettle")})
        haiku, trail = self.repo("field", "field-notes"), self.repo("sj", "trail-log")
        cli.register_project(haiku)
        cli.register_project(trail)
        self.assertEqual(sorted(self.entries()), ["field-notes", "kettle", "trail-log"])
        self.assertEqual(os.listdir(os.path.dirname(self.registry)), ["projects.json"])


if __name__ == "__main__":
    unittest.main()
