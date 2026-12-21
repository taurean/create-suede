import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from suede import attestation, cli, guard, lib, session

WORKER_SETTINGS = {"env": {"SUEDE_WORKER": "1"}}


def git(cwd, *args):
    subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def output_of(function, *args):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        function(*args)
    return buffer.getvalue()


class TaskStateTest(unittest.TestCase):
    def setUp(self):
        lib.write_state("tasks", {
            "demo-list-1": {"project": "demo", "task": "list", "role": "build", "tier": "T1", "status": "pr_open",
                            "pr_url": "https://github.com/o/demo/pull/7", "repo": "/moved/or/deleted",
                            "started": 0},
            "demo-list-2": {"project": "demo", "task": "list", "role": "review", "tier": "T1", "status": "running",
                            "started": 0, "session": "s"},
        })
        self.addCleanup(lib.write_state, "tasks", {})

    def test_a_merge_made_in_the_github_ui_clears_the_task_from_status(self):
        with mock.patch.object(cli, "gh_json", return_value={"state": "MERGED"}):
            shown = output_of(cli.cmd_status, None)
        self.assertEqual(lib.read_state("tasks")["demo-list-1"]["status"], "merged")
        self.assertNotIn("demo-list-1", shown)

    def test_status_survives_a_task_whose_repository_is_gone(self):
        fake = os.path.join(tempfile.mkdtemp(), "gh")
        with open(fake, "w") as handle:
            handle.write("#!/bin/sh\necho '{\"state\": \"OPEN\"}'\n")
        os.chmod(fake, 0o755)
        with mock.patch.dict(os.environ, {"PATH": os.path.dirname(fake) + os.pathsep + os.environ["PATH"]}):
            self.assertIn("demo-list-1", output_of(cli.cmd_status, None))

    def test_an_open_pr_stays_listed(self):
        with mock.patch.object(cli, "gh_json", return_value={"state": "OPEN"}):
            self.assertIn("demo-list-1", output_of(cli.cmd_status, None))

    def test_a_task_dispatched_before_the_rename_shows_its_r_tier(self):
        with mock.patch.object(cli, "gh_json", return_value={"state": "OPEN"}):
            shown = output_of(cli.cmd_status, None)
        self.assertIn("demo · list  R1 build", shown)
        self.assertIn("demo · list  R1 review", shown)

    def test_recording_a_verdict_finishes_the_review_task(self):
        pr = {"headRefOid": "abc123", "headRefName": "worktree-list", "url": "https://github.com/o/demo/pull/7"}
        worktree = tempfile.TemporaryDirectory()
        self.addCleanup(worktree.cleanup)
        subprocess.run(["git", "init", "-q", worktree.name], check=True)
        with tempfile.NamedTemporaryFile("w", suffix=".md", dir=worktree.name) as body:
            body.write("**Pass**: does what the brief asks.\n")
            body.flush()
            attestation.issue("s", "demo-list-2", 7, "pass", False, attestation.body_digest(body.name))
            args = types.SimpleNamespace(result="pass", pr=7, body_file=body.name, repo=None, raised=False)
            with mock.patch.object(cli, "gh_json", return_value=pr), mock.patch.object(cli, "must", return_value=""), \
                    mock.patch.object(os, "getcwd", return_value=worktree.name), \
                    mock.patch.object(cli.lib, "project_name", return_value="demo"), \
                    mock.patch.object(cli.lib, "task_name", return_value="review-list"), \
                    mock.patch.object(cli, "dispatched_session", return_value="demo-list-2"):
                output_of(cli.cmd_verdict, args)
        tasks = lib.read_state("tasks")
        self.assertEqual((tasks["demo-list-2"]["status"], tasks["demo-list-2"]["verdict"]), ("reviewed", "pass"))
        with mock.patch.object(cli, "gh_json", return_value={"state": "MERGED"}):
            self.assertEqual(output_of(cli.cmd_status, None).strip(), "no open tasks")


class ProjectNameTest(unittest.TestCase):
    """A checkout at field-notes/main, so the folder name says nothing about the project."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.repo = os.path.join(os.path.realpath(base.name), "field-notes", "main")
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")

    def test_the_contract_name_wins_over_the_remote(self):
        git(self.repo, "remote", "add", "origin", "https://github.com/o/field-notes.git")
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"project": "field"}, handle)
        self.assertEqual(lib.project_name(self.repo), "field")

    def test_without_a_contract_the_github_repository_names_the_project(self):
        git(self.repo, "remote", "add", "origin", "https://github.com/o/placeholder")
        for url in ["https://github.com/o/field-notes.git",
                    "https://github.com/o/field-notes",
                    "https://github.com/o/field-notes/",
                    "git@github.com:o/field-notes.git",
                    "git@github.com:o/field-notes",
                    "ssh://git@github.com/o/field-notes.git"]:
            git(self.repo, "remote", "set-url", "origin", url)
            self.assertEqual(lib.project_name(self.repo), "field-notes", url)

    def test_a_dot_in_the_repository_name_is_kept(self):
        git(self.repo, "remote", "add", "origin", "git@github.com:o/example.work.git")
        self.assertEqual(lib.project_name(self.repo), "example.work")

    def test_a_worktree_is_named_after_the_same_repository(self):
        git(self.repo, "remote", "add", "origin", "git@github.com:o/field-notes.git")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")
        worktree = os.path.join(self.repo, ".claude", "worktrees", "add-list")
        git(self.repo, "worktree", "add", "-q", worktree, "-b", "worktree-add-list")
        self.assertEqual(lib.project_name(worktree), "field-notes")

    def test_without_a_remote_the_folder_names_the_project(self):
        self.assertEqual(lib.project_name(self.repo), "main")


class ReviewerIdentityTest(unittest.TestCase):
    def test_a_detached_review_worktree_keeps_its_identity_and_ends_its_task(self):
        with tempfile.TemporaryDirectory() as base:
            repo = os.path.join(os.path.realpath(base), "demo")
            git(base, "init", "-q", "-b", "main", repo)
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            git(repo, "commit", "-q", "--allow-empty", "-m", "init")
            worktree = os.path.join(repo, ".claude", "worktrees", "review-list")
            git(repo, "worktree", "add", "-q", worktree, "-b", "worktree-review-list")
            git(worktree, "checkout", "-q", "--detach")
            lib.write_state("tasks", {"demo-list-2": {"project": "demo", "task": "list", "role": "review",
                                                      "tier": "T1", "status": "running"}})
            self.addCleanup(lib.write_state, "tasks", {})
            details = session.context({"cwd": worktree, "session_id": "s"})
            self.assertEqual((details["task"], details["task_id"], details["role"], details["tier"]),
                             ("review-list", "demo-list-2", "review", "R1"))
            lib.log_event("session_start", source="startup", session="s", task_id="demo-list-2")
            session.end({"cwd": worktree, "session_id": "s"})
            self.assertEqual(lib.read_state("tasks")["demo-list-2"]["status"], "ended")


class TierArgumentTest(unittest.TestCase):
    def setUp(self):
        lib.write_state("tasks", {})
        self.addCleanup(lib.write_state, "tasks", {})

    def refused(self, argv):
        """Runs `suede` with argv; returns what it printed to stderr, after checking nothing ran or was written."""
        stderr = io.StringIO()
        with mock.patch.object(lib, "run") as run, mock.patch.object(lib, "log_event") as log, \
                contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            cli.main(argv)
        self.assertEqual((run.call_args_list, log.call_args_list), ([], []))
        self.assertEqual(lib.read_state("tasks"), {})
        return stderr.getvalue()

    def test_an_old_tier_label_is_refused_with_its_new_name(self):
        brief = ["--repo", ".", "--task", "t", "--size", "M", "--brief", "b"]
        self.assertIn("T2 is now R0 (sensitive)", self.refused(["dispatch", "--tier", "T2"] + brief))
        self.assertIn("T1 is now R1 (standard)", self.refused(["estimate", "--tier", "T1", "--size", "M"]))
        self.assertIn("T0 is now R2 (routine)", self.refused(["pr", "--tier", "T0", "--title", "t", "--body-file", "b"]))

    def test_the_r_tiers_are_accepted(self):
        parser = cli.build_parser()
        for tier in ("R0", "R1", "R2"):
            self.assertEqual(parser.parse_args(["estimate", "--project", "demo", "--tier", tier, "--size", "M"]).tier, tier)
            self.assertEqual(parser.parse_args(["pr", "--tier", tier, "--title", "t", "--body-file", "b"]).tier, tier)


class ToolWarningTest(unittest.TestCase):
    """`git` and `claude` warn on stderr each time they are called, and do their work. In `demo`, `list.txt` differs
    between main and `task`, and `new.txt` is untracked."""

    @classmethod
    def setUpClass(cls):
        base = tempfile.TemporaryDirectory()
        cls.addClassCleanup(base.cleanup)
        cls.repo = os.path.join(os.path.realpath(base.name), "demo")
        cls.tools = os.path.join(base.name, "bin")
        git(base.name, "init", "-q", "-b", "main", cls.repo)
        cls.write(".git/config", "[user]\n\temail = test@example.com\n\tname = Test\n"
                                 "[remote \"origin\"]\n\turl = https://github.com/o/recipes.git\n")
        cls.write("list.txt", "one\n")
        git(cls.repo, "add", "list.txt")
        git(cls.repo, "commit", "-q", "-m", "one")
        git(cls.repo, "switch", "-q", "-c", "task")
        cls.write("list.txt", "task\n", "w")
        git(cls.repo, "commit", "-q", "-a", "-m", "task")
        git(cls.repo, "switch", "-q", "main")
        cls.write("list.txt", "main\n", "w")
        git(cls.repo, "commit", "-q", "-a", "-m", "main")
        git(cls.repo, "update-ref", "refs/remotes/origin/main", "main")
        cls.write("new.txt", "")
        os.mkdir(cls.tools)
        for name, does in (("git", 'exec "%s" "$@"' % shutil.which("git")),
                           ("claude", "echo '[{\"id\": \"1a2b\"}]'")):
            path = os.path.join(cls.tools, name)
            cls.write(path, "#!/bin/sh\necho 'warning: the cache is read-only' >&2\n%s\n" % does)
            os.chmod(path, 0o755)

    @classmethod
    def write(cls, name, text, mode="a"):
        with open(os.path.join(cls.repo, name), mode) as handle:
            handle.write(text)

    def setUp(self):
        path = mock.patch.dict(os.environ, {"PATH": self.tools + os.pathsep + os.environ["PATH"]})
        path.start()
        self.addCleanup(path.stop)

    def test_what_suede_reads_from_git_is_without_the_warning(self):
        self.assertEqual((lib.repo_root(self.repo), lib.current_branch(self.repo), lib.project_name(self.repo)),
                         (self.repo, "main", "recipes"))
        self.assertEqual(lib.changed_files(self.repo, "main"), ["new.txt"])
        self.assertRegex(cli.must(["git", "rev-parse", "HEAD"], cwd=self.repo), "^[0-9a-f]{40}$")

    def test_the_guard_still_sees_that_a_commit_is_on_main(self):
        reason = guard.check_command("git commit -m x", guard.Scope(self.repo))
        self.assertIn("committing on `main` is not allowed", reason or "allowed")

    def test_a_conflict_names_only_the_file(self):
        self.assertEqual(cli.conflicted_files(self.repo, "main", "task"), ["list.txt"])

    def test_the_sessions_claude_lists_are_read(self):
        self.assertEqual(cli.listed_sessions(self.repo), ([{"id": "1a2b"}], ""))


class DispatchTest(unittest.TestCase):
    """`suede dispatch` against a repository `demo` with `claude` stubbed, so the command it builds is visible."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.repo = os.path.join(os.path.realpath(base.name), "demo")
        git(base.name, "init", "-q", "-b", "main", self.repo)
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")
        origin = os.path.join(os.path.realpath(base.name), "origin.git")
        git(base.name, "init", "-q", "--bare", "-b", "main", origin)
        git(self.repo, "remote", "add", "origin", origin)
        git(self.repo, "push", "-q", "origin", "main")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.brief = os.path.join(base.name, "brief.md")
        with open(self.brief, "w") as handle:
            handle.write("# fonts\n")
        self.commands = []
        real_run = lib.run

        def run(cmd, **kwargs):
            if cmd[0] == "claude":
                self.commands.append(cmd)
                return 0, "started"
            return real_run(cmd, **kwargs)

        for patch in (mock.patch.object(lib, "run", side_effect=run),
                      mock.patch.object(cli, "gh_json", return_value=None),
                      mock.patch.object(cli, "pr_ready_for_test", return_value={"number": 7})):
            patch.start()
            self.addCleanup(patch.stop)
        lib.write_state("tasks", {})
        self.addCleanup(lib.write_state, "tasks", {})

    def commit_contract(self, cwd, contract):
        with open(os.path.join(cwd, "suede.json"), "w") as handle:
            json.dump(contract, handle)
        git(cwd, "add", "suede.json")
        git(cwd, "commit", "-q", "-m", "contract")

    def dispatch(self, task="fonts", role="build", cloud=False, tier="R0", final=False):
        args = types.SimpleNamespace(repo=self.repo, task=task, tier=tier, size="M", brief=self.brief, role=role,
                                     cloud=cloud, final=final, force=False, fixes=None, issue=None, fix_round=False)
        return output_of(cli.cmd_dispatch, args)

    def refusal(self, **kwargs):
        with self.assertRaises(SystemExit) as raised:
            self.dispatch(**kwargs)
        self.assertEqual(self.commands, [], "no session should start")
        self.assertEqual(lib.read_state("tasks"), {}, "no task should be recorded")
        return str(raised.exception.code)

    def settings(self, command):
        self.assertEqual(command.index("--settings"), len(command) - 3, "the prompt stays last")
        return json.loads(command[command.index("--settings") + 1])

    def test_a_repo_without_allowed_hosts_gets_only_the_worker_marker_as_settings(self):
        self.dispatch()
        self.assertEqual(self.commands[0][:-2], [
            "claude", "--bg", "--worktree", "fonts", "-n", "demo · fonts", "--model", "opus",
            "--permission-mode", "auto", "--agent", "suede:builder", "--effort", "high", "--settings"])
        self.assertEqual(self.settings(self.commands[0]), WORKER_SETTINGS)
        self.assertTrue(self.commands[0][-1].startswith("You are the builder for task `fonts`"))

    def worktree(self, name):
        path = os.path.join(self.repo, ".claude", "worktrees", name)
        git(self.repo, "worktree", "add", "-q", "--detach", path)
        return path

    def test_a_builder_in_its_worktree_cannot_dispatch_its_own_reviewer(self):
        with mock.patch.object(os, "getcwd", return_value=self.worktree("fonts")):
            refused = self.refusal(role="review")
        self.assertIn("`suede dispatch` is the orchestrator's", refused)

    def test_a_worker_in_its_worktree_cannot_merge_or_open_a_session(self):
        reviewer = self.worktree("review-fonts")
        commands = ((cli.cmd_merge, types.SimpleNamespace(pr=7, repo=self.repo, without_test=False), "merge"),
                    (cli.cmd_automerge, types.SimpleNamespace(pr=7, repo=self.repo), "automerge"),
                    (cli.cmd_work, types.SimpleNamespace(repo=self.repo, task="fonts"), "work"))
        for handler, args, name in commands:
            with mock.patch.object(os, "getcwd", return_value=reviewer), mock.patch.object(os, "execvp") as started, \
                    mock.patch.dict(os.environ, {"CLAUDECODE": "1"}), self.assertRaises(SystemExit) as refused:
                handler(args)
            self.assertIn("`suede %s` is the orchestrator's" % name, str(refused.exception))
            started.assert_not_called()
            cli.gh_json.assert_not_called()

    def model_and_effort(self, command):
        effort = command[command.index("--effort") + 1] if "--effort" in command else None
        return command[command.index("--model") + 1], effort

    def test_an_r0_review_starts_on_fable_at_the_default_effort(self):
        self.dispatch(role="review")
        self.assertEqual(self.model_and_effort(self.commands[0]), ("fable", None))
        (record,) = lib.read_state("tasks").values()
        self.assertEqual(record["model"], "fable")

    def test_the_final_review_of_an_r0_goal_starts_on_fable_at_the_default_effort(self):
        self.dispatch(role="review", final=True)
        self.assertEqual(self.model_and_effort(self.commands[0]), ("fable", None))

    def test_r1_and_r2_builds_and_reviews_keep_their_models_at_the_default_effort(self):
        for tier, role in (("R1", "build"), ("R1", "review"), ("R2", "build"), ("R2", "review")):
            lib.write_state("tasks", {})
            self.dispatch(role=role, tier=tier)
        self.assertEqual([self.model_and_effort(command) for command in self.commands],
                         [("opus", None), ("opus", None), ("sonnet", None), ("sonnet", None)])

    def test_an_empty_list_allows_no_hosts(self):
        self.commit_contract(self.repo, {"allowed_hosts": []})
        self.dispatch(role="review")
        self.assertEqual(self.settings(self.commands[0]), WORKER_SETTINGS)

    def test_every_local_role_may_reach_the_hosts_the_project_lists(self):
        self.commit_contract(self.repo, {"allowed_hosts": ["fonts.googleapis.com", "fonts.gstatic.com"]})
        for role in ("build", "review", "test"):
            lib.write_state("tasks", {})
            self.dispatch(role=role)
        hosts = {"network": {"allowedDomains": ["fonts.googleapis.com", "fonts.gstatic.com"]}}
        self.assertEqual([self.settings(command) for command in self.commands],
                         [dict(WORKER_SETTINGS, sandbox=hosts)] * 3)

    def test_a_wildcard_subdomain_is_allowed(self):
        self.commit_contract(self.repo, {"allowed_hosts": ["*.example.com"]})
        self.dispatch()
        self.assertIn('"allowedDomains": ["*.example.com"]', self.commands[0][self.commands[0].index("--settings") + 1])

    def test_a_host_added_on_a_branch_waits_until_it_is_merged(self):
        self.commit_contract(self.repo, {"allowed_hosts": []})
        worktree = os.path.join(self.repo, ".claude", "worktrees", "fonts")
        git(self.repo, "worktree", "add", "-q", worktree, "-b", "worktree-fonts")
        self.commit_contract(worktree, {"allowed_hosts": ["cdn.example.com"]})
        with open(os.path.join(self.repo, "suede.json"), "w") as handle:
            json.dump({"allowed_hosts": ["cdn.example.com"]}, handle)
        self.dispatch()
        lib.write_state("tasks", {})
        self.dispatch(role="test")
        self.assertEqual([self.settings(command) for command in self.commands], [WORKER_SETTINGS] * 2)

    def test_an_entry_that_is_not_a_hostname_is_refused_by_name(self):
        for entry in ["https://cdn.example.com/", "*", "*.com", "cdn.example.com:443", "cdn.example.com/fonts",
                      "", 443]:
            self.commit_contract(self.repo, {"allowed_hosts": ["fonts.gstatic.com", entry]})
            for cloud in (False, True):
                message = self.refusal(cloud=cloud)
                self.assertIn(json.dumps(entry), message)
                self.assertIn("allowed_hosts", message)

    def test_an_ip_address_or_a_wildcard_over_digits_is_refused_by_name(self):
        for entry in ["0.0.0.0", "127.0.0.1", "*.0.1", "*.168.1.1"]:
            self.commit_contract(self.repo, {"allowed_hosts": ["fonts.gstatic.com", entry]})
            for cloud in (False, True):
                message = self.refusal(cloud=cloud)
                self.assertIn(json.dumps(entry), message)
                self.assertIn("allowed_hosts", message)

    def test_a_single_host_written_as_a_string_is_refused(self):
        self.commit_contract(self.repo, {"allowed_hosts": "fonts.gstatic.com"})
        self.assertIn("a list", self.refusal())

    def test_a_cloud_dispatch_names_the_hosts_and_says_where_to_allow_them(self):
        self.commit_contract(self.repo, {"allowed_hosts": ["fonts.googleapis.com", "fonts.gstatic.com"]})
        shown = self.dispatch(cloud=True)
        self.assertIn("fonts.googleapis.com, fonts.gstatic.com", shown)
        self.assertIn("claude.ai/code", shown)
        self.assertEqual(self.commands[0][:2], ["claude", "--cloud"])
        self.assertNotIn("--settings", self.commands[0])

    def test_a_cloud_dispatch_without_hosts_says_nothing_about_them(self):
        self.assertNotIn("claude.ai/code", self.dispatch(cloud=True))

    def test_a_build_slug_that_reads_as_another_role_is_refused(self):
        for task, role in (("tester-browser", "test"), ("review-fixes", "review")):
            message = self.refusal(task=task)
            self.assertIn(task, message)
            self.assertIn("%s session" % role, message)
            self.assertIn("suede pr", message)


if __name__ == "__main__":
    unittest.main()
