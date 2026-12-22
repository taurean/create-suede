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

from suede import cli, gate, host, ledger, lib
from tests import fake_github
from tests.copies import built, copy_into
from tests.test_checks_and_gate import GOOD_BODY

PR_URL = "https://github.com/o/demo/pull/7"


def git(cwd, *args):
    return subprocess.run(["git"] + list(args), cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()


def output_of(function, *args):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        function(*args)
    return buffer.getvalue()


def verdict(result, sha):
    return {"body": "%s\n**%s**: reviewed.\n" % (gate.REVIEW_MARKER % (result, sha), result.title())}


def ci_check(name="test", bucket="pass", workflow="suede-ci", link="", started="2026-12-16T10:00:00Z",
             completed="2026-12-16T10:02:00Z"):
    """One row of `gh pr checks --json`."""
    return {"name": name, "bucket": bucket, "workflow": workflow, "link": link, "startedAt": started,
            "completedAt": completed}


def commit(path, message):
    with open(os.path.join(path, message.replace(" ", "-") + ".txt"), "w") as handle:
        handle.write(message + "\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", message)
    return git(path, "rev-parse", "HEAD")


def scratch_layout(base):
    """A repository `demo` with a bare origin, and the task `list` pushed from its worktree on `worktree-list`."""
    origin, repo = os.path.join(base, "origin.git"), os.path.join(base, "demo")
    worktree = os.path.join(repo, ".claude", "worktrees", "list")
    git(base, "init", "-q", "--bare", "-b", "main", origin)
    git(base, "init", "-q", "-b", "main", repo)
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "remote", "add", "origin", origin)
    commit(repo, "init")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "worktree", "add", "-q", worktree, "-b", "worktree-list")
    commit(worktree, "increment one")
    git(worktree, "push", "-q", "-u", "origin", "worktree-list")


class ScratchRepo(unittest.TestCase):
    """Each test's own copy of the repositories `layout` builds, with fake `claude` and `gh`."""
    layout = staticmethod(scratch_layout)

    @classmethod
    def setUpClass(cls):
        built(cls.layout)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = os.path.realpath(temp.name)
        copy_into(base, self.layout)
        self.origin = os.path.join(base, "origin.git")
        self.repo = os.path.join(base, "demo")
        self.worktree = os.path.join(self.repo, ".claude", "worktrees", "list")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)

        tools = os.path.join(base, "bin")
        os.makedirs(tools)
        self.claude_log = os.path.join(base, "claude.log")
        for name, script in (("claude", 'echo "$PWD|$*" | tr "\\n" " " >> "$CLAUDE_LOG"\necho >> "$CLAUDE_LOG"\n'
                                       'case "$*" in *--resume*) if [ -n "$CLAUDE_REFUSES_RESUME" ]; then\n'
                                       '  echo "No conversation found with session ID: $3"; exit 1; fi;; esac\n'
                                       'echo started\n'),
                             ("gh", "echo WHOLE-DIFF\n")):
            with open(os.path.join(tools, name), "w") as handle:
                handle.write("#!/bin/sh\n" + script)
            os.chmod(os.path.join(tools, name), 0o755)
        env = mock.patch.dict(os.environ, {"PATH": tools + os.pathsep + os.environ["PATH"],
                                           "CLAUDE_LOG": self.claude_log})
        env.start()
        self.addCleanup(env.stop)

        self.brief = os.path.join(base, "brief.md")
        with open(self.brief, "w") as handle:
            handle.write("# list\n")
        self.pr = {"number": 7, "url": PR_URL, "title": "Add list", "state": "OPEN", "isDraft": False,
                   "body": "Adds a list.", "headRefName": "worktree-list", "baseRefName": "main", "comments": []}
        self.main_runs = []
        gh = fake_github.says(self.answer)
        gh.start()
        self.addCleanup(gh.stop)
        state = mock.patch.object(lib, "STATE_DIR", os.path.join(base, "state"))
        state.start()
        self.addCleanup(state.stop)

    def answer(self, args):
        return self.fake_api(args) if args[0] in ("api", "issue") else self.fake_gh(args)

    def fake_gh(self, args):
        if args[:2] == ["pr", "view"]:
            return dict(self.pr, headRefOid=git(self.repo, "rev-parse", "refs/remotes/origin/worktree-list"))
        return None

    def fake_api(self, args):
        """GitHub's answers about main: how far behind a commit is, from the real origin, and the test's `main_runs`."""
        if "/compare/" in args[1]:
            base, head = args[1].rsplit("/", 1)[1].split("...")
            return {"behind_by": int(git(self.origin, "rev-list", "--count", "%s..%s" % (head, base)))}
        assert args[1] == "repos/{owner}/{repo}/actions/runs?branch=main&event=push&per_page=100", args
        return {"workflow_runs": self.main_runs}

    def commit(self, path, message):
        return commit(path, message)

    def push(self):
        git(self.worktree, "push", "-q", "-f", "origin", "worktree-list")

    def record(self, task_id, **fields):
        tasks = lib.read_state("tasks")
        tasks[task_id] = dict({"project": "demo", "repo": self.repo, "task": "list", "role": "build", "tier": "R1",
                               "size": "M", "estimate_min": 30, "started": 0, "status": "pr_open", "pr_url": PR_URL},
                              **fields)
        lib.write_state("tasks", tasks)

    def record_dispatch(self, task_id, **fields):
        """Records a task with its dispatch in the ledger, as `suede dispatch` leaves them."""
        self.record(task_id, **fields)
        lib.log_event("task_dispatched", task_id=task_id, **lib.read_state("tasks")[task_id])

    def dispatch(self, role="build", final=False, cloud=False, fix_round=False):
        args = types.SimpleNamespace(repo=self.repo, task="list", tier="R1", size="M", brief=self.brief, role=role,
                                     cloud=cloud, force=False, final=final, fixes=None, issue=None, fix_round=fix_round)
        shown = output_of(cli.cmd_dispatch, args)
        return shown.split("task-id: ")[1].split()[0]

    def show(self, final=False):
        args = types.SimpleNamespace(pr=None, task="list", repo=self.repo, no_diff=False, final=final)
        return output_of(cli.cmd_show, args)

    def claude_calls(self):
        with open(self.claude_log) as handle:
            return handle.read().splitlines()


class OwnCopyTest(ScratchRepo):
    """Whatever one test does to its repositories, the next one starts from the same commits, in folders of its own."""

    def setUp(self):
        super().setUp()
        self.commits = self.refs(self)

    def next_test(self):
        test = ScratchRepo()
        self.addCleanup(test.doCleanups)
        test.setUp()
        return test

    def refs(self, test):
        """Every branch, as `test`'s checkout and its origin each see it."""
        return [git(repo, "for-each-ref", "--format=%(refname) %(objectname)") for repo in (test.repo, test.origin)]

    def test_the_next_test_starts_no_process_to_get_its_repositories(self):
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("started a process")):
            self.next_test()

    def test_a_commit_and_a_force_push_do_not_reach_the_next_test(self):
        git(self.worktree, "commit", "-q", "--amend", "-m", "rewritten")
        self.push()
        self.assertEqual(git(self.origin, "log", "-1", "--format=%s", "worktree-list"), "rewritten")
        after = self.next_test()
        self.assertEqual(self.refs(after), self.commits)
        self.assertEqual(git(after.worktree, "log", "--format=%s"), "increment one\ninit")
        self.assertEqual(git(after.worktree, "status", "--porcelain"), "")

    def test_a_deleted_worktree_and_a_moved_main_do_not_reach_the_next_test(self):
        shutil.rmtree(self.worktree)
        self.commit(self.repo, "main moves")
        git(self.repo, "push", "-q", "origin", "main")
        after = self.next_test()
        self.assertEqual(self.refs(after), self.commits)
        self.assertTrue(os.path.isfile(os.path.join(after.worktree, "increment-one.txt")))

    def test_a_commit_and_a_push_in_the_next_test_stay_in_its_own_folders(self):
        after = self.next_test()
        listed = git(after.repo, "worktree", "list", "--porcelain").splitlines()
        self.assertEqual([line for line in listed if line.startswith("worktree ")],
                         ["worktree " + after.repo, "worktree " + after.worktree])
        pushed = after.commit(after.worktree, "increment two")
        after.push()
        self.assertEqual(git(after.origin, "rev-parse", "worktree-list"), pushed)
        self.assertEqual(self.refs(self), self.commits)


class ContinuedBuildTest(ScratchRepo):
    def test_a_second_build_runs_in_the_existing_worktree_and_replaces_the_first_in_status(self):
        self.record("demo-list-1")
        task_id = self.dispatch()
        (call,) = self.claude_calls()
        self.assertIn("--worktree list ", call)
        self.assertIn("increment one", git(self.worktree, "log", "--format=%s"))
        with mock.patch.object(cli, "reconcile_with_host"):
            shown = output_of(cli.cmd_status, None)
        self.assertEqual(lib.read_state("tasks")["demo-list-1"]["status"], "continued")
        self.assertNotIn("[demo-list-1]", shown)
        self.assertIn("increment 2", shown)
        self.assertIn(task_id, shown)

    def test_a_missing_worktree_is_recreated_from_the_pushed_branch(self):
        self.record("demo-list-1")
        git(self.repo, "worktree", "remove", "--force", self.worktree)
        git(self.repo, "branch", "-q", "-D", "worktree-list")
        self.dispatch()
        self.assertEqual(git(self.worktree, "branch", "--show-current"), "worktree-list")
        self.assertIn("increment one", git(self.worktree, "log", "--format=%s"))

    def test_a_build_still_running_is_not_dispatched_again(self):
        self.record("demo-list-1", status="running")
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        self.assertIn("still running", str(stopped.exception))
        self.assertFalse(os.path.exists(self.claude_log))

    def test_reusing_a_merged_slug_whose_worktree_is_still_there_asks_for_a_new_slug(self):
        self.pr["state"] = "MERGED"
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        self.assertIn("pick a new slug", str(stopped.exception))

    def test_an_increment_cannot_run_in_the_cloud(self):
        self.record("demo-list-1")
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch(cloud=True)
        self.assertIn("--cloud", str(stopped.exception))

    def test_the_later_session_updates_the_open_pr_and_ends_its_own_wait(self):
        self.record("demo-list-1")
        task_id = self.dispatch()
        self.commit(self.worktree, "increment two")
        commands, bodies = [], []

        def change(cmd):
            commands.append(cmd)
            if "--body-file" in cmd:
                bodies.append(open(cmd[cmd.index("--body-file") + 1]).read())

        with tempfile.NamedTemporaryFile("w", suffix=".md") as body, \
                mock.patch.object(cli, "must", return_value=""), fake_github.says({}, change), \
                mock.patch.object(os, "getcwd", return_value=self.worktree):
            body.write(GOOD_BODY)
            body.flush()
            output_of(cli.cmd_pr, types.SimpleNamespace(title="Add list, part two", body_file=body.name, tier=None,
                                                        draft=False))
        pr_calls = [cmd for cmd in commands if cmd[:2] == ["gh", "pr"]]
        self.assertEqual([cmd[:4] for cmd in pr_calls], [["gh", "pr", "edit", "7"]])
        self.assertIn("--title", pr_calls[0])
        self.assertIn("<!-- suede: tier=R1 task=list -->", bodies[0])
        shown = output_of(cli.cmd_wait, types.SimpleNamespace(task_id=task_id, timeout=1))
        self.assertIn("pr_open %s" % PR_URL, shown)
        self.assertEqual(lib.read_state("tasks")["demo-list-1"]["status"], "continued")


class TaskDispatchedBeforeTheRenameTest(ScratchRepo):
    """A builder dispatched before the rename has `tasks.json` saying T1 or T2, and runs `suede pr` with no --tier."""

    def open_pr(self):
        """Runs `suede pr` from the worktree; returns (PR body, printed text, the pr_opened event's tier)."""
        bodies = []

        def change(cmd):
            if "--body-file" in cmd:
                bodies.append(open(cmd[cmd.index("--body-file") + 1]).read())

        with tempfile.NamedTemporaryFile("w", suffix=".md") as body, \
                mock.patch.object(cli, "must", return_value=""), fake_github.says({}, change), \
                mock.patch.object(os, "getcwd", return_value=self.worktree), \
                mock.patch.object(lib, "log_event") as log:
            body.write(GOOD_BODY)
            body.flush()
            shown = output_of(cli.cmd_pr, types.SimpleNamespace(title="Add list", body_file=body.name, tier=None,
                                                                draft=False))
        return bodies[0], shown, log.call_args.kwargs["tier"]

    def test_a_t1_record_opens_an_r1_pr_without_a_raised_from_line(self):
        self.record("demo-list-1", tier="T1", status="running")
        body, shown, logged = self.open_pr()
        self.assertIn("<!-- suede: tier=R1 task=list -->", body)
        self.assertEqual(shown, "%s\ntier: R1\n" % PR_URL)
        self.assertEqual((logged, lib.read_state("tasks")["demo-list-1"]["tier"]), ("R1", "R1"))

    def test_a_t2_record_opens_an_r0_pr_over_a_standard_floor(self):
        self.record("demo-list-1", tier="T2", status="running")
        body, shown, logged = self.open_pr()
        self.assertIn("<!-- suede: tier=R0 task=list -->", body)
        self.assertEqual(shown, "%s\ntier: R0\n" % PR_URL)
        self.assertEqual(logged, "R0")


class ReviewScopeTest(ScratchRepo):
    def test_without_a_verdict_the_reviewer_sees_the_whole_diff(self):
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: whole diff"), shown)
        self.assertIn("WHOLE-DIFF", shown)

    def test_after_a_pass_the_reviewer_sees_only_the_next_increment(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        self.commit(self.worktree, "increment two")
        self.push()
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: 1 commit since the pass verdict on "), shown)
        self.assertIn("increment two", shown)
        self.assertNotIn("increment one", shown)
        self.assertNotIn("WHOLE-DIFF", shown)

    def test_after_a_fail_the_reviewer_sees_only_the_fix(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        failed = self.commit(self.worktree, "increment two")
        self.push()
        self.pr["comments"].append(verdict("fail", failed))
        self.commit(self.worktree, "fix for review")
        self.push()
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: 1 commit since the fail verdict on %s" % failed[:8]), shown)
        self.assertIn("fix for review", shown)
        self.assertNotIn("increment two", shown)

    def test_commits_merged_in_from_main_are_left_out(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        self.commit(self.repo, "someone else on main")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.worktree, "fetch", "-q", "origin")
        git(self.worktree, "merge", "-q", "--no-edit", "origin/main")
        self.commit(self.worktree, "increment two")
        self.push()
        shown = self.show()
        self.assertIn("increment two", shown)
        self.assertNotIn("someone else on main", shown)

    def merge_main(self, edit=None):
        """Merge origin/main into the task branch, after `edit` (a path and text) if given, and push."""
        git(self.worktree, "fetch", "-q", "origin")
        merging = subprocess.run(["git", "merge", "-q", "--no-commit", "origin/main"], cwd=self.worktree,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(merging.returncode != 0, edit is not None and edit[0] == "shared.txt")
        if edit:
            with open(os.path.join(self.worktree, edit[0]), "w") as handle:
                handle.write(edit[1])
            git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "--no-edit")
        self.push()
        return git(self.worktree, "rev-parse", "HEAD")

    def main_moves_on(self, path="main-work.txt", text="someone else on main\n"):
        with open(os.path.join(self.repo, path), "w") as handle:
            handle.write(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "someone else on main")
        git(self.repo, "push", "-q", "origin", "main")
        return git(self.repo, "rev-parse", "HEAD")

    def test_a_clean_merge_from_main_alone_is_reviewed_as_a_clean_merge(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        self.main_moves_on()
        merged = self.merge_main()
        self.dispatch(role="review")
        self.assertEqual(len(self.claude_calls()), 1)
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: only 1 merge since the pass verdict on "), shown)
        self.assertIn("%s Merge remote-tracking branch 'origin/main' into worktree-list: merged cleanly, "
                      "with no changes of its own." % merged[:8], shown)
        self.assertNotIn("someone else on main", shown)
        self.assertNotIn("diff --git", shown)
        self.pr["comments"].append(verdict("pass", merged))
        self.assertTrue(gate.passed(cli.standing_results(self.repo, host.pull_request(self.repo, 7))[0]))

    def test_a_merge_conflict_shows_how_the_builder_resolved_it(self):
        with open(os.path.join(self.worktree, "shared.txt"), "w") as handle:
            handle.write("branch line\n")
        git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-q", "-m", "branch edits shared")
        self.push()
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        from_main = self.main_moves_on("shared.txt", "main line\n")
        self.merge_main(edit=("shared.txt", "resolved by hand\n"))
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: only 1 merge since the pass verdict on "), shown)
        self.assertIn("+resolved by hand", shown)
        self.assertNotIn("merged cleanly", shown)
        self.assertNotIn("commit " + from_main, shown)

    def test_an_edit_slipped_into_a_clean_merge_is_shown(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        self.main_moves_on()
        self.merge_main(edit=("slipped-in.txt", "unrelated edit\n"))
        shown = self.show()
        self.assertIn("+unrelated edit", shown)
        self.assertNotIn("merged cleanly", shown)
        self.assertNotIn("+someone else on main", shown)

    def test_a_fix_and_a_merge_after_a_fail_show_the_fix_then_the_merge(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        failed = self.commit(self.worktree, "increment two")
        self.push()
        self.pr["comments"].append(verdict("fail", failed))
        self.commit(self.worktree, "fix for review")
        self.main_moves_on()
        self.merge_main()
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: 1 commit and 1 merge since the fail verdict on %s" % failed[:8]),
                        shown)
        self.assertIn("+fix for review", shown)
        self.assertNotIn("increment two", shown)
        self.assertNotIn("someone else on main", shown)
        self.assertLess(shown.index("+fix for review"), shown.index("merged cleanly"))

    def test_a_force_push_that_dropped_the_reviewed_commit_shows_the_whole_diff(self):
        reviewed = git(self.worktree, "rev-parse", "HEAD")
        self.pr["comments"] = [verdict("pass", reviewed)]
        git(self.worktree, "reset", "-q", "--hard", "HEAD~1")
        self.commit(self.worktree, "increment one, rewritten")
        self.push()
        shown = self.show()
        self.assertTrue(shown.startswith("Scope: whole diff"), shown)
        self.assertIn(reviewed[:8], shown.splitlines()[0])
        self.assertIn("is no longer on the branch", shown.splitlines()[0])
        self.assertIn("WHOLE-DIFF", shown)

    def test_a_review_with_nothing_new_since_the_verdict_is_refused(self):
        reviewed = git(self.worktree, "rev-parse", "HEAD")
        self.pr["comments"] = [verdict("fail", reviewed)]
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch(role="review")
        self.assertIn(reviewed[:8], str(stopped.exception))
        self.assertFalse(os.path.exists(self.claude_log))

    def test_the_final_review_sees_the_whole_diff_and_the_earlier_verdicts(self):
        self.pr["comments"] = [verdict("pass", git(self.worktree, "rev-parse", "HEAD"))]
        task_id = self.dispatch(role="review", final=True)
        (call,) = self.claude_calls()
        self.assertIn("suede show --task list --final", call)
        self.assertTrue(lib.read_state("tasks")[task_id]["final"])
        shown = self.show(final=True)
        self.assertTrue(shown.startswith("Scope: whole diff; final review"), shown)
        self.assertIn("**Pass**: reviewed.", shown)
        self.assertIn("WHOLE-DIFF", shown)


class DraftTest(ScratchRepo):
    def run_pr(self, draft, existing):
        """`suede pr` from the task's worktree; returns the `gh pr` commands it ran."""
        commands = []
        views = iter([existing, {}])
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body, \
                mock.patch.object(cli, "must", return_value=""), \
                fake_github.says(lambda args: next(views), commands.append), \
                mock.patch.object(os, "getcwd", return_value=self.worktree):
            body.write(GOOD_BODY)
            body.flush()
            output_of(cli.cmd_pr, types.SimpleNamespace(title="Add list", body_file=body.name, tier=None,
                                                        draft=draft))
        return [cmd for cmd in commands if cmd[:2] == ["gh", "pr"]]

    def wait(self, task_id):
        return output_of(cli.cmd_wait, types.SimpleNamespace(task_id=task_id, timeout=1))

    def test_a_stopped_builder_opens_a_draft_that_wait_and_status_call_draft(self):
        self.record("demo-list-1", status="running")
        (create,) = self.run_pr(draft=True, existing=None)
        self.assertEqual(create[:3], ["gh", "pr", "create"])
        self.assertIn("--draft", create)
        self.assertIn("is draft %s" % PR_URL, self.wait("demo-list-1"))
        with mock.patch.object(cli, "reconcile_with_host"):
            self.assertTrue(output_of(cli.cmd_status, None).startswith("draft "))

    def test_an_open_pr_goes_back_to_draft(self):
        self.record("demo-list-1", status="running")
        commands = self.run_pr(draft=True, existing={"isDraft": False})
        self.assertIn(["gh", "pr", "ready", "7", "--undo"], commands)
        self.assertNotIn("create", [cmd[2] for cmd in commands])

    def test_the_next_increment_marks_the_draft_ready(self):
        self.record("demo-list-1", status="running", draft=True)
        commands = self.run_pr(draft=False, existing={"isDraft": True})
        self.assertIn(["gh", "pr", "ready", "7"], commands)
        self.assertIn("is pr_open %s" % PR_URL, self.wait("demo-list-1"))

    def test_show_says_the_pr_is_a_draft(self):
        self.pr["isDraft"] = True
        self.assertIn("#7 Add list [OPEN, draft]", self.show())

    def test_merging_a_draft_is_refused(self):
        def gh(args):
            if args[:2] == ["pr", "view"]:
                return dict(self.fake_gh(args), body=GOOD_BODY, files=[], isDraft=True,
                            comments=[verdict("pass", self.fake_gh(args)["headRefOid"])])
            return self.answer(args) if args[0] == "api" else [ci_check()]

        with fake_github.says(gh), self.assertRaises(SystemExit) as stopped:
            cli.cmd_merge(types.SimpleNamespace(pr=7, repo=self.repo, without_test=False))
        self.assertIn("PR is a draft", str(stopped.exception))


class StopBeforeFirstCommitTest(ScratchRepo):
    """A builder stops before writing anything: its branch has no commits ahead of main."""

    def setUp(self):
        super().setUp()
        git(self.worktree, "reset", "-q", "--hard", "origin/main")
        git(self.worktree, "push", "-q", "-f", "origin", "worktree-list")
        self.record("demo-list-1", status="running")

    def run_pr(self, draft, existing=None):
        """`suede pr` from the worktree, with git for real against the local origin; returns the `gh pr` commands."""
        commands = []
        views = iter([existing, {}])
        with tempfile.NamedTemporaryFile("w", suffix=".md") as body, \
                fake_github.says(lambda args: next(views), commands.append), \
                mock.patch.object(os, "getcwd", return_value=self.worktree):
            body.write(GOOD_BODY)
            body.flush()
            output_of(cli.cmd_pr, types.SimpleNamespace(title="Add list", body_file=body.name, tier=None,
                                                        draft=draft))
        return [cmd for cmd in commands if cmd[:2] == ["gh", "pr"]]

    def branch_log(self, ref="worktree-list"):
        return git(self.worktree, "log", "--format=%s", "origin/main.." + ref).splitlines()

    def test_a_draft_on_an_empty_branch_pushes_one_stop_commit_and_opens_the_draft(self):
        (create,) = self.run_pr(draft=True)
        self.assertEqual(create[:3], ["gh", "pr", "create"])
        self.assertIn("--draft", create)
        self.assertEqual(self.branch_log("origin/worktree-list"), ["Stop: list"])
        self.assertEqual(git(self.worktree, "diff", "--name-only", "origin/main", "HEAD"), "")

    def test_a_second_stop_adds_no_second_empty_commit_and_updates_the_pr(self):
        self.run_pr(draft=True)
        commands = self.run_pr(draft=True, existing={"isDraft": True})
        self.assertEqual([cmd[:4] for cmd in commands], [["gh", "pr", "edit", "7"]])
        self.assertEqual(self.branch_log(), ["Stop: list"])

    def test_real_work_after_the_stop_marks_the_same_pr_ready_and_keeps_the_stop_commit(self):
        self.run_pr(draft=True)
        self.commit(self.worktree, "increment one")
        commands = self.run_pr(draft=False, existing={"isDraft": True})
        self.assertIn(["gh", "pr", "ready", "7"], commands)
        self.assertEqual(self.branch_log("origin/worktree-list"), ["increment one", "Stop: list"])

    def test_a_ready_pr_on_an_empty_branch_is_refused_and_opens_nothing(self):
        with self.assertRaises(SystemExit) as stopped:
            self.run_pr(draft=False)
        self.assertIn("nothing to review", str(stopped.exception))
        self.assertEqual(len(str(stopped.exception).strip().splitlines()), 1)
        self.assertEqual(self.branch_log(), [])
        self.assertEqual(lib.read_state("tasks")["demo-list-1"]["status"], "running")


FINDINGS = "**Fail**: two findings.\n\n1. `--all` drops the last item.\n2. The empty list prints `None`."
SESSION = "11111111-2222-4333-8444-555555555555"


def tested(result, sha, text):
    return {"body": "%s\n%s\n" % (gate.TEST_MARKER % (result, sha), text)}


def flattened(text):
    """The fake `claude` logs its arguments on one line."""
    return text.replace("\n", " ")


class FixRoundTest(ScratchRepo):
    """The open PR of `list` has a failed review on its head; the first build ran as session SESSION."""

    refuses_resume = ""
    checks = None

    def setUp(self):
        super().setUp()
        with open(lib.state_path("ledger", "events.jsonl"), "w") as events:
            for task_id, session in (("demo-list-1", SESSION), ("demo-other-1", "99999999-0000-4000-8000-000000000000")):
                events.write(json.dumps({"ts": 1, "event": "session_start", "session": session, "task_id": task_id})
                             + "\n")
        self.record("demo-list-1")
        self.record("demo-other-1", task="other")
        self.head = git(self.worktree, "rev-parse", "HEAD")
        self.pr["comments"] = [{"body": "%s\n%s\n" % (gate.REVIEW_MARKER % ("fail", self.head), FINDINGS)}]

    def fix_round(self):
        """Dispatches with --fix-round; returns what it printed."""
        args = types.SimpleNamespace(repo=self.repo, task="list", tier="R1", size="M", brief=self.brief, role="build",
                                     cloud=False, force=False, final=False, fixes=None, issue=None, fix_round=True)
        with mock.patch.dict(os.environ, {"CLAUDE_REFUSES_RESUME": self.refuses_resume}):
            return output_of(cli.cmd_dispatch, args)

    def refusal(self, **dispatch):
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch(fix_round=True, **dispatch)
        self.assertFalse(os.path.exists(self.claude_log), "a session was started")
        return str(stopped.exception)

    def test_a_failed_review_resumes_the_builder_session_in_its_worktree_with_the_findings_verbatim(self):
        shown = self.fix_round()
        (call,) = self.claude_calls()
        where, command = call.split("|", 1)
        self.assertEqual(where, self.worktree)
        self.assertTrue(command.startswith("--bg --resume %s " % SESSION), command)
        for flags in ("--model opus ", "--permission-mode auto ", "--agent suede:builder "):
            self.assertIn(flags, command)
        self.assertNotIn("--worktree", command)
        self.assertNotIn("# list", command, "the resumed session already has the brief")
        self.assertTrue(command.rstrip().endswith(flattened(FINDINGS)), command)
        self.assertNotIn("suede-review", command)
        self.assertNotIn("could not resume", shown)

    def test_the_resume_prompt_is_one_instruction_line_then_the_verdict_as_results_prints_it(self):
        with mock.patch.object(lib, "run", wraps=lib.run) as run:
            self.fix_round()
        (claude,) = [call for call in run.call_args_list if call.args[0][0] == "claude"]
        instruction, verdict_text = claude.args[0][-1].split("\n\n", 1)
        self.assertNotIn("\n", instruction)
        self.assertEqual(verdict_text, FINDINGS)

    def test_the_resume_keeps_the_projects_allowed_hosts(self):
        with open(os.path.join(self.repo, lib.CONTRACT_FILE), "w") as contract:
            json.dump({"allowed_hosts": ["fonts.gstatic.com"]}, contract)
        self.commit(self.repo, "hosts")
        self.fix_round()
        (call,) = self.claude_calls()
        self.assertIn('"sandbox": {"network": {"allowedDomains": ["fonts.gstatic.com"]}}', call)

    def test_the_resumed_builder_is_marked_as_a_worker_so_its_prompts_are_denied(self):
        self.fix_round()
        (call,) = self.claude_calls()
        self.assertIn('--settings {"env": {"SUEDE_WORKER": "1"}} ', call)

    def test_a_failed_hands_on_test_after_a_passing_review_sends_the_testers_text(self):
        self.pr["comments"] = [verdict("pass", self.head), tested("fail", self.head, "Step 3: the page is blank.")]
        self.fix_round()
        (call,) = self.claude_calls()
        self.assertTrue(call.rstrip().endswith("Step 3: the page is blank."), call)
        self.assertNotIn("reviewed.", call)

    def test_the_latest_session_among_the_tasks_builds_is_resumed(self):
        later = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self.record("demo-list-2", status="continued")
        lib.log_event("session_start", session=later, task_id="demo-list-2")
        lib.log_event("session_start", session="99999999-0000-4000-8000-000000000001", task_id="demo-other-1")
        self.fix_round()
        (call,) = self.claude_calls()
        self.assertIn("--resume %s " % later, call)

    def test_the_fix_round_is_a_new_running_build_that_wait_follows(self):
        task_id = self.fix_round().split("task-id: ")[1].split()[0]
        tasks = lib.read_state("tasks")
        self.assertEqual((tasks[task_id]["status"], tasks[task_id]["role"]), ("running", "build"))
        self.assertEqual(tasks["demo-list-1"]["status"], "continued")
        dispatched = [event for event in ledger.read_events() if event["event"] == "task_dispatched"]
        self.assertEqual([(event["task_id"], event["role"]) for event in dispatched], [(task_id, "build")])

    def test_a_refused_resume_falls_back_to_a_cold_session_with_the_brief_and_the_findings(self):
        self.refuses_resume = "1"
        shown = self.fix_round()
        self.assertIn("could not resume %s: No conversation found with session ID: %s; starting a cold session"
                      % (SESSION, SESSION), shown)
        _resume, cold = self.claude_calls()
        self.assertIn("--worktree list ", cold)
        self.assertIn("# list", cold)
        self.assertTrue(cold.rstrip().endswith(flattened(FINDINGS)), cold)
        self.assertIn("task-id: ", shown)

    def test_with_no_recorded_session_the_cold_session_gets_the_findings(self):
        open(lib.state_path("ledger", "events.jsonl"), "w").close()
        shown = self.fix_round()
        self.assertIn("could not resume list: no builder session is recorded; starting a cold session", shown)
        (cold,) = self.claude_calls()
        self.assertIn("--worktree list ", cold)
        self.assertTrue(cold.rstrip().endswith(flattened(FINDINGS)), cold)

    def test_a_removed_worktree_falls_back_to_a_cold_session(self):
        git(self.repo, "worktree", "remove", "--force", self.worktree)
        git(self.repo, "branch", "-q", "-D", "worktree-list")
        shown = self.fix_round()
        self.assertIn("could not resume %s: its worktree %s is gone; starting a cold session"
                      % (SESSION, self.worktree), shown)
        (cold,) = self.claude_calls()
        self.assertIn("--worktree list ", cold)

    def test_a_second_fix_round_while_the_first_runs_is_refused(self):
        self.fix_round()
        with self.assertRaises(SystemExit) as stopped:
            self.fix_round()
        self.assertIn("still running", str(stopped.exception))
        self.assertEqual(len(self.claude_calls()), 1)

    def test_a_passing_blocked_or_missing_verdict_is_refused(self):
        for comments in ([verdict("pass", self.head)],
                         [verdict("pass", self.head), tested("blocked", self.head, "No browser.")],
                         [verdict("fail", self.head), verdict("pass", self.head)],
                         [{"body": "Looks fine to me."}]):
            self.pr["comments"] = comments
            self.assertIn("--fix-round", self.refusal())

    def red_ci(self):
        self.checks = [ci_check(name="lint"), ci_check(bucket="fail", link="https://github.com/o/demo/actions/runs/1/job/5")]
        with open(os.path.join(os.path.dirname(self.claude_log), "bin", "gh"), "w") as handle:
            handle.write('#!/bin/sh\n[ "$*" = "run view --job 5 --log-failed" ] && echo "FAIL: the list is empty"\n')

    def fake_gh(self, args):
        return self.checks if args[:2] == ["pr", "checks"] else super().fake_gh(args)

    def test_red_ci_on_the_head_resumes_the_builder_with_the_check_and_its_log(self):
        """The incident: CI was red on the head, and nothing had been reviewed yet."""
        self.red_ci()
        for comments in ([], [verdict("pass", self.head)], [verdict("fail", "0" * 40)]):
            self.pr["comments"] = comments
            self.record("demo-list-1")
            self.fix_round()
            call = self.claude_calls()[-1]
            self.assertIn("--resume %s " % SESSION, call)
            self.assertIn("CI failed on %s" % self.head[:8], call)
            self.assertTrue(call.rstrip().endswith("Log: test FAIL: the list is empty"), call)
            lib.write_state("tasks", {})

    def test_a_failed_verdict_and_red_ci_on_the_same_commit_both_reach_the_builder(self):
        self.red_ci()
        self.fix_round()
        (call,) = self.claude_calls()
        self.assertIn(flattened(FINDINGS), call)
        self.assertTrue(call.rstrip().endswith("Log: test FAIL: the list is empty"), call)

    def test_with_nothing_failed_it_says_how_both_stand(self):
        self.pr["comments"] = [verdict("pass", self.head)]
        self.assertIn("the latest verdict is pass on %s, and CI: no checks reported" % self.head[:8], self.refusal())
        self.pr["comments"], self.checks = [], [ci_check(bucket="pending")]
        self.assertIn("no verdict is recorded, and CI: pending", self.refusal())

    def test_fix_round_is_refused_in_the_cloud_and_for_reviews_and_tests(self):
        self.assertIn("--cloud", self.refusal(cloud=True))
        self.assertIn("--role review", self.refusal(role="review"))
        self.assertIn("--role test", self.refusal(role="test"))

    def test_a_planned_increment_without_the_flag_is_still_a_cold_session_with_its_brief(self):
        self.pr["comments"] = [verdict("pass", self.head)]
        self.dispatch()
        (call,) = self.claude_calls()
        self.assertNotIn("--resume", call)
        self.assertIn("--worktree list ", call)
        self.assertIn("# list", call)


if __name__ == "__main__":
    unittest.main()
